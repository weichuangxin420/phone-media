/**
 * Python sidecar 客户端。
 *
 * desktop/python/sidecar.py 通过 stdin/stdout 的 JSON Lines 协议暴露真实设备与
 * 媒体能力。本模块负责：
 * - 以仓库根目录为工作目录启动 Python 子进程（便于 sidecar import app）；
 * - 按请求 id 关联响应，每个方法有独立超时；
 * - stderr 写入有界滚动日志（artifacts/logs/sidecar.log，单文件不超过 512KB）；
 * - 子进程意外退出时拒绝全部 pending 请求，并按上限自动重启；
 * - 应用退出时先发 shutdown，再用 SIGTERM / SIGKILL 兜底回收。
 *
 * 日志与错误文案不得包含设备序列号或媒体文件名。
 */
import { spawn, type ChildProcess } from "node:child_process";
import {
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  renameSync,
  rmSync,
  statSync,
  writeSync,
} from "node:fs";
import path from "node:path";
import { SIDECAR_METHODS, type SidecarEventFrame } from "../shared/contract";
import { isPreviewToken } from "./preview-protocol";
import { splitStderrLines } from "./stderr-lines";

/** 各 sidecar 方法的超时时间（毫秒），未列出的方法使用默认值。 */
const METHOD_TIMEOUTS: Readonly<Record<string, number>> = {
  [SIDECAR_METHODS.ping]: 5_000,
  [SIDECAR_METHODS.devicesRefresh]: 30_000,
  [SIDECAR_METHODS.devicesSelect]: 30_000,
  [SIDECAR_METHODS.mediaList]: 45_000,
  [SIDECAR_METHODS.mediaThumbnail]: 60_000,
  [SIDECAR_METHODS.mediaPreview]: 60_000,
  [SIDECAR_METHODS.mediaReleasePreview]: 10_000,
  // 视频原文件要先从手机下载（上限 150MB），给足 AFC/ADB 传输时间。
  [SIDECAR_METHODS.mediaCopySource]: 180_000,
  // Android adb / 鸿蒙 HDC 截屏预算 20 秒，另留编码、文件校验和清理时间。
  [SIDECAR_METHODS.deviceCaptureScreen]: 30_000,
  // 截图已先写入剪贴板；相册步骤包含 adb push、媒体扫描与 MediaStore 确认。
  [SIDECAR_METHODS.deviceCaptureScreenSaveGallery]: 45_000,
  // sidecar 内部总预算 40 秒 + 清理余量，确保 sidecar 总先于主进程超时返回。
  [SIDECAR_METHODS.harmonyClipboardPaste]: 50_000,
  [SIDECAR_METHODS.apkInstall]: 30_000,
  [SIDECAR_METHODS.apkCancel]: 30_000,
  [SIDECAR_METHODS.automationRun]: 30_000,
  // 停止要等待脚本进程组退出（SIGTERM 后最多再等 SIGKILL），留足余量。
  [SIDECAR_METHODS.automationStop]: 20_000,
  // 只向已等待的脚本 stdin 写入一行 next，正常应立即返回；留出锁等待余量。
  [SIDECAR_METHODS.automationNext]: 10_000,
  // 首次 iPhone 采集：helper 允许 60 秒授权等待 + 设备发现 + 20 秒首帧。
  // 外层 RPC 不能在默认 30 秒先放弃等待，留下仍在启动的后台会话。
  [SIDECAR_METHODS.mirrorStart]: 100_000,
  // 退出时可能要等待在途截屏的单步 HDC 和远端清理（最多 17 秒）。
  [SIDECAR_METHODS.shutdown]: 20_000,
};

const DEFAULT_REQUEST_TIMEOUT_MS = 30_000;
const MAX_RESTARTS = 5;
const MAX_STDOUT_BUFFER_CHARS = 2 * 1024 * 1024;
const MAX_STDERR_CHUNK_CHARS = 16 * 1024;
const DEFAULT_STDERR_LOG_MAX_BYTES = 512 * 1024;

/** 启动 sidecar 所需的全部路径与可调参数。 */
export interface SidecarOptions {
  /** Python 解释器命令（可含绝对路径）。 */
  pythonPath: string;
  /** sidecar.py 的绝对路径。 */
  scriptPath: string;
  /** 子进程工作目录（仓库根，便于 import app）。 */
  workingDirectory: string;
  /** 追加到 PATH 前面的目录；打包应用从 Finder 启动时 PATH 很短。 */
  pathPrefix?: readonly string[];
  /** sidecar stderr 日志文件路径。 */
  stderrLogPath: string;
  /** 单份 stderr 日志上限，默认 512KB。 */
  stderrLogMaxBytes?: number;
  /** 崩溃自动重启次数上限，默认 5。 */
  maxRestarts?: number;
  /** 仅用于主进程控制台的诊断回调；不得传入设备信息。 */
  onLog?: (message: string) => void;
  /** 逐行 stderr 回调：用于把投屏行复制到 mirror.log；行已去空白并截断，不得包含设备信息。 */
  onStderrLine?: (line: string) => void;
  /** sidecar 主动推送的事件帧（automation.* / apk.event）。 */
  onEvent?: (frame: SidecarEventFrame) => void;
  /** sidecar 子进程意外退出（不含主动 shutdown）时的回调；用于兜底中断状态。 */
  onProcessGone?: (detail: string) => void;
}

interface PendingRequest {
  readonly method: string;
  readonly resolve: (value: unknown) => void;
  readonly reject: (error: Error) => void;
  readonly timer: NodeJS.Timeout;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 简易有界滚动日志；写失败时静默降级，绝不影响主流程。 */
export class BoundedLogFile {
  private fd: number | null = null;
  private size = 0;

  constructor(
    private readonly filePath: string,
    private readonly maxBytes: number,
  ) {}

  write(chunk: string): void {
    if (this.fd === null) this.open();
    if (this.fd === null) return;
    try {
      const chunkBytes = Buffer.byteLength(chunk, "utf8");
      if (this.size + chunkBytes > this.maxBytes) this.rotate();
      if (this.fd === null) return;
      writeSync(this.fd, chunk);
      this.size += chunkBytes;
    } catch {
      this.close();
    }
  }

  close(): void {
    if (this.fd === null) return;
    try {
      closeSync(this.fd);
    } catch {
      // 忽略关闭失败。
    }
    this.fd = null;
    this.size = 0;
  }

  private open(): void {
    try {
      mkdirSync(path.dirname(this.filePath), { recursive: true });
      let existingSize = 0;
      if (existsSync(this.filePath)) {
        try {
          existingSize = statSync(this.filePath).size;
        } catch {
          existingSize = 0;
        }
      }
      if (existingSize >= this.maxBytes) {
        this.rotateExisting();
        existingSize = 0;
      }
      this.fd = openSync(this.filePath, "a");
      this.size = existingSize;
    } catch {
      this.fd = null;
      this.size = 0;
    }
  }

  private rotate(): void {
    this.close();
    this.rotateExisting();
    this.open();
  }

  private rotateExisting(): void {
    const backupPath = this.filePath + ".1";
    try {
      rmSync(backupPath, { force: true });
      if (existsSync(this.filePath)) renameSync(this.filePath, backupPath);
    } catch {
      // 轮转失败时继续使用原文件，最多略微超出上限。
    }
  }
}

/** 把进程退出事件转成不含设备信息的简短描述。 */
function describeProcessEvent(code: number | null, signal: NodeJS.Signals | null): string {
  if (signal) return "信号 " + signal;
  if (typeof code === "number") return "退出码 " + String(code);
  return "未知状态";
}

/** 子进程是否已经退出（normal exit 或 signal 终止）。 */
function hasExited(child: ChildProcess): boolean {
  return child.exitCode !== null || child.signalCode !== null;
}

/** 等待 promise 完成并带超时；超时返回 false。 */
function raceWithTimeout(promise: Promise<void>, timeoutMs: number): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const timer = setTimeout(() => resolve(false), timeoutMs);
    timer.unref();
    promise
      .then(() => {
        clearTimeout(timer);
        resolve(true);
      })
      .catch(() => {
        clearTimeout(timer);
        resolve(true);
      });
  });
}

/**
 * sidecar 进程客户端：一个实例对应一个 Python 子进程，可自动重启。
 *
 * 使用顺序：start() -> request(method, params) ... -> shutdown()。
 * request 在子进程尚未启动时会尝试惰性启动，便于渲染层轮询期间恢复。
 */
export class SidecarClient {
  private readonly pythonPath: string;
  private readonly scriptPath: string;
  private readonly pathPrefix: readonly string[];
  private readonly workingDirectory: string;
  private readonly stderrLog: BoundedLogFile;
  private readonly maxRestarts: number;
  private readonly onLog: (message: string) => void;
  private readonly onEvent: (frame: SidecarEventFrame) => void;
  private readonly onProcessGone: (detail: string) => void;
  private readonly onStderrLine: ((line: string) => void) | undefined;
  /** 上一块 stderr 末尾不完整的行，等下一块拼接后再回调。 */
  private stderrRemainder = "";

  private child: ChildProcess | null = null;
  private readonly pending = new Map<number, PendingRequest>();
  private readonly expiredCaptures = new Set<number>();
  private nextRequestId = 1;
  private stdoutBuffer = "";
  private restartTimer: NodeJS.Timeout | null = null;
  /** 连续异常退出次数；收到任意成功响应后归零。 */
  private restartCount = 0;
  private disposed = false;
  private shuttingDown = false;

  constructor(options: SidecarOptions) {
    this.pythonPath = options.pythonPath;
    this.scriptPath = options.scriptPath;
    this.pathPrefix = options.pathPrefix ?? [];
    this.workingDirectory = options.workingDirectory;
    this.maxRestarts = Math.max(0, options.maxRestarts ?? MAX_RESTARTS);
    this.onLog = options.onLog ?? (() => undefined);
    this.onEvent = options.onEvent ?? (() => undefined);
    this.onProcessGone = options.onProcessGone ?? (() => undefined);
    this.onStderrLine = options.onStderrLine;
    this.stderrLog = new BoundedLogFile(
      options.stderrLogPath,
      Math.max(64 * 1024, options.stderrLogMaxBytes ?? DEFAULT_STDERR_LOG_MAX_BYTES),
    );
  }

  /** sidecar 子进程当前是否在运行。 */
  get isRunning(): boolean {
    return this.child !== null && this.child.exitCode === null && this.child.signalCode === null;
  }

  /** 启动 sidecar；重复调用安全。 */
  start(): void {
    if (this.disposed || this.child !== null) return;
    try {
      const env: NodeJS.ProcessEnv = {
        ...process.env,
        PYTHONUNBUFFERED: "1",
        PYTHONIOENCODING: "utf-8",
        PYTHONUTF8: "1",
        // 不让 Python 往应用包（签名资源区）写 __pycache__，避免运行后
        // codesign 封印被运行期 .pyc 破坏。
        PYTHONDONTWRITEBYTECODE: "1",
      };
      if (this.pathPrefix.length > 0) {
        env.PATH = [...this.pathPrefix, process.env.PATH ?? ""]
          .filter((item) => item.length > 0)
          .join(path.delimiter);
      }
      this.writeDiagnostic("正在启动 Python sidecar。");
      const child = spawn(this.pythonPath, [this.scriptPath], {
        cwd: this.workingDirectory,
        env,
        stdio: ["pipe", "pipe", "pipe"],
        windowsHide: true,
      });
      this.child = child;
      this.stdoutBuffer = "";
      this.writeDiagnostic("sidecar 进程已启动 pid=" + String(child.pid ?? "unknown") + "。");

      child.stdout?.setEncoding("utf8");
      child.stderr?.setEncoding("utf8");
      child.stdout?.on("data", (chunk: string) => this.handleStdout(chunk));
      child.stderr?.on("data", (chunk: string) => this.appendStderr(chunk));
      // 子进程异常时 stdin 写入会触发 EPIPE，由超时与退出流程统一处理。
      child.stdin?.on("error", () => undefined);
      child.on("error", (error: Error) => {
        const message = error.message.replace(/\s+/g, " ").trim().slice(0, 300);
        this.writeDiagnostic("启动 Python sidecar 失败：" + message);
        this.handleChildGone(child, "启动失败");
      });
      child.on("exit", (code, signal) => {
        this.handleChildGone(child, describeProcessEvent(code, signal));
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      this.writeDiagnostic("创建 Python sidecar 进程失败：" + message.slice(0, 300));
      this.handleChildGone(null, "启动失败");
    }
  }

  /**
   * 发送一次 RPC 请求。
   * @param method SIDECAR_METHODS 中的方法名。
   * @param params 请求参数，必须可 JSON 序列化。
   * @param timeoutOverrideMs 可选覆盖超时（仅测试/特殊场景使用）。
   */
  request<T = unknown>(
    method: string,
    params: Record<string, unknown> = {},
    timeoutOverrideMs?: number,
  ): Promise<T> {
    if (this.disposed) {
      return Promise.reject(new Error("桌面端正在退出，无法再请求设备服务。"));
    }
    if (!this.ensureRunning()) {
      return Promise.reject(new Error("设备服务暂不可用，请稍后重试。"));
    }
    const child = this.child;
    const stdin = child?.stdin ?? null;
    if (!child || !stdin || stdin.destroyed || !stdin.writable) {
      return Promise.reject(new Error("设备服务连接不可用，请稍后重试。"));
    }
    const requestId = this.nextRequestId;
    this.nextRequestId += 1;
    const timeoutMs = timeoutOverrideMs ?? METHOD_TIMEOUTS[method] ?? DEFAULT_REQUEST_TIMEOUT_MS;
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        if (!this.pending.delete(requestId)) return;
        if (method === SIDECAR_METHODS.deviceCaptureScreen || method === SIDECAR_METHODS.iosScreenshotCapture) {
          // 只为已超时的截屏回收令牌，正常请求的重复响应不能释放还在用的 PNG。
          if (this.expiredCaptures.size >= 32) {
            this.expiredCaptures.delete(this.expiredCaptures.values().next().value!);
          }
          this.expiredCaptures.add(requestId);
        }
        this.writeDiagnostic(
          "请求超时 method=" + method + " timeoutMs=" + String(timeoutMs) + "。",
        );
        reject(new Error("设备服务响应超时，请稍后重试。"));
      }, timeoutMs);
      timer.unref();
      this.pending.set(requestId, {
        method,
        resolve: (value: unknown) => resolve(value as T),
        reject,
        timer,
      });
      const frame = JSON.stringify({ id: requestId, method, params }) + "\n";
      try {
        stdin.write(frame, (error) => {
          if (!error) return;
          this.failPending(requestId, "向设备服务发送请求失败，请重试。");
        });
      } catch {
        this.failPending(requestId, "向设备服务发送请求失败，请重试。");
      }
    });
  }

  /** 优雅关闭：先发 shutdown，再按需 SIGTERM/SIGKILL；重复调用安全。 */
  async shutdown(): Promise<void> {
    if (this.disposed) return;
    this.shuttingDown = true;
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    const child = this.child;
    if (!child) {
      this.dispose();
      return;
    }
    const exited = new Promise<void>((resolve) => {
      if (child.exitCode !== null || child.signalCode !== null) {
        resolve();
        return;
      }
      child.once("exit", () => resolve());
    });
    try {
      await this.request(SIDECAR_METHODS.shutdown, {}, METHOD_TIMEOUTS[SIDECAR_METHODS.shutdown]);
    } catch {
      this.writeDiagnostic("sidecar 未响应 shutdown 请求，改为直接结束进程。");
    }
    if (!hasExited(child)) {
      try {
        child.kill("SIGTERM");
      } catch {
        // 忽略。
      }
      await raceWithTimeout(exited, 2_000);
    }
    if (!hasExited(child)) {
      try {
        child.kill("SIGKILL");
      } catch {
        // 忽略。
      }
      await raceWithTimeout(exited, 1_000);
    }
    this.dispose();
  }

  /** 拒绝全部 pending 请求并立即结束子进程；用于异常退出兜底。 */
  disposeNow(): void {
    this.dispose();
  }

  private ensureRunning(): boolean {
    if (this.child !== null) return true;
    if (this.disposed || this.shuttingDown) return false;
    if (this.restartCount >= this.maxRestarts) return false;
    this.start();
    return this.child !== null;
  }

  private handleStdout(chunk: string): void {
    this.stdoutBuffer += chunk;
    if (this.stdoutBuffer.length > MAX_STDOUT_BUFFER_CHARS) {
      this.stdoutBuffer = "";
      this.writeDiagnostic("sidecar 标准输出缓冲超过上限，已丢弃未成帧数据。");
      return;
    }
    let newlineIndex = this.stdoutBuffer.indexOf("\n");
    while (newlineIndex >= 0) {
      const line = this.stdoutBuffer.slice(0, newlineIndex).trim();
      this.stdoutBuffer = this.stdoutBuffer.slice(newlineIndex + 1);
      if (line) this.handleFrameLine(line);
      newlineIndex = this.stdoutBuffer.indexOf("\n");
    }
  }

  private handleFrameLine(line: string): void {
    let frame: unknown;
    try {
      frame = JSON.parse(line);
    } catch {
      this.writeDiagnostic("sidecar 返回了无法解析的数据行，已忽略。");
      return;
    }
    if (!isRecord(frame)) {
      this.writeDiagnostic("sidecar 返回的响应帧不是对象，已忽略。");
      return;
    }
    const requestId = frame.id;
    if (typeof requestId !== "number" || !Number.isInteger(requestId) || requestId <= 0) {
      this.handleEventFrame(frame);
      return;
    }
    const pending = this.pending.get(requestId);
    if (!pending) {
      if (this.expiredCaptures.delete(requestId) && !this.shuttingDown && isRecord(frame.result)
          && isPreviewToken(frame.result.token)) {
        void this.request(SIDECAR_METHODS.mediaReleasePreview, { token: frame.result.token })
          .catch(() => this.writeDiagnostic("迟到截图的临时文件释放失败。"));
        return;
      }
      this.writeDiagnostic("sidecar 返回了迟到或重复的响应帧，已忽略。");
      return;
    }
    this.pending.delete(requestId);
    clearTimeout(pending.timer);
    if (isRecord(frame.error)) {
      const rawMessage = typeof frame.error.message === "string" ? frame.error.message.trim() : "";
      pending.reject(new Error(rawMessage.slice(0, 300) || "设备服务返回未知错误。"));
      return;
    }
    this.restartCount = 0;
    pending.resolve(frame.result);
  }

  /**
   * 处理无 id 的事件帧；id=0 的非法请求回应没有 event 字段，仍按诊断忽略。
   * 事件内容只在主进程内转发，不写入 sidecar stderr 日志。
   */
  private handleEventFrame(frame: Record<string, unknown>): void {
    const eventName = frame.event;
    if (typeof eventName !== "string" || eventName.length === 0 || eventName.length > 120) {
      this.writeDiagnostic("sidecar 返回了无法关联到请求的响应帧，已忽略。");
      return;
    }
    if (!isRecord(frame.data)) {
      this.writeDiagnostic("sidecar 返回的事件帧缺少对象数据，已忽略。");
      return;
    }
    this.onEvent({ event: eventName, data: frame.data });
  }

  private appendStderr(chunk: string): void {
    const text =
      chunk.length > MAX_STDERR_CHUNK_CHARS
        ? chunk.slice(0, MAX_STDERR_CHUNK_CHARS) + "\n[stderr 单块过长已截断]\n"
        : chunk;
    this.stderrLog.write(text);
    const handler = this.onStderrLine;
    if (handler === undefined) return;
    const split = splitStderrLines(this.stderrRemainder, text);
    this.stderrRemainder = split.remainder;
    for (const line of split.lines) {
      try {
        handler(line);
      } catch {
        // 回调异常绝不能影响 stderr 落盘与子进程读取。
      }
    }
  }

  private handleChildGone(child: ChildProcess | null, detail: string): void {
    if (child !== null && this.child !== child) return;
    this.child = null;
    this.stdoutBuffer = "";
    this.expiredCaptures.clear();
    this.rejectAllPending("与设备服务的连接已中断，请稍后重试。");
    if (this.shuttingDown || this.disposed) {
      this.writeDiagnostic("sidecar 进程已退出（" + detail + "）。");
      return;
    }
    try {
      this.onProcessGone(detail);
    } catch {
      // 兜底回调异常不影响自动重启。
    }
    if (this.restartCount >= this.maxRestarts) {
      this.writeDiagnostic("sidecar 连续异常退出次数已达上限，停止自动重启。");
      return;
    }
    this.restartCount += 1;
    const attempt = this.restartCount;
    const delayMs = Math.min(5_000, 400 * attempt);
    this.writeDiagnostic("sidecar 异常退出（" + detail + "），" + String(delayMs) + "ms 后进行第 " + String(attempt) + " 次自动重启。");
    const timer = setTimeout(() => {
      this.restartTimer = null;
      if (this.disposed || this.shuttingDown) return;
      this.start();
    }, delayMs);
    timer.unref();
    this.restartTimer = timer;
  }

  private failPending(requestId: number, message: string): void {
    const pending = this.pending.get(requestId);
    if (!pending) return;
    this.pending.delete(requestId);
    clearTimeout(pending.timer);
    pending.reject(new Error(message));
  }

  private rejectAllPending(message: string): void {
    if (this.pending.size === 0) return;
    const entries = Array.from(this.pending.values());
    this.pending.clear();
    for (const pending of entries) {
      clearTimeout(pending.timer);
      pending.reject(new Error(message));
    }
  }

  private writeDiagnostic(message: string): void {
    try {
      this.stderrLog.write("[sidecar-client] " + message + "\n");
    } catch {
      // 日志失败不影响主流程。
    }
    this.onLog(message);
  }

  private dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.shuttingDown = true;
    if (this.restartTimer !== null) {
      clearTimeout(this.restartTimer);
      this.restartTimer = null;
    }
    this.rejectAllPending("桌面端正在退出，设备服务已关闭。");
    const child = this.child;
    this.child = null;
    if (child && child.exitCode === null && child.signalCode === null) {
      try {
        child.kill("SIGKILL");
      } catch {
        // 忽略。
      }
    }
    this.stdoutBuffer = "";
    this.stderrLog.close();
  }
}
