/** 内嵌的、默认关闭的本机 MCP 服务。SDK 与依赖单独打成 CJS 随 App 分发。 */
import { createMcpHandler, McpServer, type CallToolResult } from "@modelcontextprotocol/server";
import { toNodeHandler } from "@modelcontextprotocol/node";
import * as z from "zod/v4";
import { randomBytes, timingSafeEqual } from "node:crypto";
import { AsyncLocalStorage } from "node:async_hooks";
import { constants, promises as fs } from "node:fs";
import { createServer, type Server, type ServerResponse } from "node:http";
import path from "node:path";
import { MCP_CONSENT_SCOPE, type McpInteraction, type McpInteractionResult, type McpOcrMode, type McpOcrResult, type McpScreenshot, type McpState } from "../shared/mcp";
import { isMcpPlatformSupported, isPrivateFileMode } from "./desktop-platform";

export const MCP_PORT = 31987;
const MAX_BODY_BYTES = 32 * 1024;
const MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024;
const MAX_OCR_ITEMS = 200;
const MAX_OCR_TEXT_CHARS = 2000;
const MAX_OCR_RESULT_BYTES = 512 * 1024;
const OCR_TOOL_TIMEOUT_MS = 45_000;
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/u;

const ERRORS: Readonly<Record<string, string>> = {
  disabled: "MCP 已关闭，请在 Phone Media 设置中开启。",
  unsupported: "手机投屏 MCP 仅支持 macOS 与 Windows。",
  busy: "手机正在执行另一个 MCP 请求，请等待完成后重新截图。",
  cancelled: "操作已取消，请重新截图；不要自动重试点击。",
  stale_capture: "截图已过期、已使用或手机方向已变化，请重新截图。",
  device_changed: "当前手机已切换，请打开目标手机的 USB 投屏并重新截图。",
  mirror_unavailable: "请先选择已授权的 Android 或 iPhone 手机，并打开高清 USB 投屏。",
  ios_control_required: "请开启 iPhone 投屏控制，并确认 CoreDevice USB 控制已连接；MCP 不会启动控制或准备开发者镜像。",
  ios_portrait_required: "iPhone 的 MCP 目前只支持正向竖屏，请把 iPhone 转回竖屏后再截图。",
  backlight_off: "请先点亮 iPhone 屏幕后再截图。",
  ios_capture_unavailable: "当前 iPhone USB 连接无法读取原始截图，请保持手机解锁，检查开发者截图服务后重试。",
  orientation_unavailable: "无法确认手机屏幕方向；iPhone 请保持正向竖屏，再重新截图。",
  manual_control: "用户正在手动操作，AI 已让出控制；请稍后重新截图。",
  invalid_request: "操作参数不正确；坐标须在截图范围内，滑动须提供终点。",
  invalid_image: "未取得有效手机截图，请检查 USB 连接后重试。",
  too_large: "截图超过大小或像素上限，已拒绝处理。",
  ocr_unavailable: "本机 OCR 组件不可用，请确认 Phone Media 安装完整后重试。",
  ocr_failed: "文字识别失败，请保持手机解锁并重新截图后再试。",
  ocr_timeout: "文字识别超时，请重新截图后再试。",
  ocr_too_large: "截图或文字识别结果超过 OCR 上限，已拒绝处理。",
  ocr_language_missing: "Windows 系统 OCR 语言包不可用：请安装简体中文 OCR 语言包后重试。",
  timeout: "手机请求超时，已取消；请重新截图，不要自动重试点击。",
  disconnected: "手机连接已断开，请检查 USB 连接后重新截图。",
  input_failed: "手势发送失败，可能已部分执行；请重新截图，不要自动重试。",
  internal_error: "手机操作失败，请检查连接并重新截图；不要自动重试点击。",
};

export class McpUserError extends Error {
  constructor(public readonly code: string) {
    super(ERRORS[code] ?? ERRORS.internal_error);
  }
}

export interface McpBackend {
  configure(grant: string | null): Promise<void>;
  screenshot(grant: string, operationId: string, signal: AbortSignal): Promise<McpScreenshot>;
  ocr(grant: string, operationId: string, mode: McpOcrMode, signal: AbortSignal): Promise<McpOcrResult>;
  interact(grant: string, operationId: string, event: McpInteraction, signal: AbortSignal): Promise<McpInteractionResult>;
  cancel(grant: string, operationId: string): Promise<void>;
}

interface McpOptions {
  platform: string;
  version: string;
  settingsPath: string;
  backend: McpBackend;
  onState?: (state: McpState) => void;
  /** 测试可用 0 请求随机端口，产品使用固定的 127.0.0.1:31987。 */
  port?: number;
}

const interactionSchema = z.object({
  captureId: z.string().regex(/^[A-Za-z0-9_-]{16,128}$/u).describe("最近一次 phone_screenshot 返回的 captureId；只能使用一次，有效期 60 秒。"),
  action: z.enum(["tap", "long_press", "swipe", "drag"]).describe("点击、长按、滑动或拖拽。"),
  x: z.number().int().min(0).max(16383).describe("截图像素坐标，左上角为 (0,0)，不是电脑窗口坐标。"),
  y: z.number().int().min(0).max(16383).describe("截图中的纵向像素坐标。"),
  endX: z.number().int().min(0).max(16383).optional().describe("swipe / drag 的终点横坐标。"),
  endY: z.number().int().min(0).max(16383).optional().describe("swipe / drag 的终点纵坐标。"),
  durationMs: z.number().int().min(50).max(2000).optional().describe("手势总时长，50–2000 毫秒；tap 最多 250，long_press 至少 500，drag 至少 600（含 500 毫秒起手长按）。"),
}).strict().superRefine((value, ctx) => {
  const moving = value.action === "swipe" || value.action === "drag";
  if (moving && (value.endX === undefined || value.endY === undefined)) {
    ctx.addIssue({ code: "custom", message: "滑动/拖拽需要 endX 和 endY。" });
  } else if (!moving && (value.endX !== undefined || value.endY !== undefined)) {
    ctx.addIssue({ code: "custom", message: "点击/长按不接受终点坐标。" });
  }
  if (value.action === "long_press" && value.durationMs !== undefined && value.durationMs < 500) {
    ctx.addIssue({ code: "custom", message: "长按至少 500 毫秒。" });
  }
  if (value.action === "drag" && value.durationMs !== undefined && value.durationMs < 600) {
    ctx.addIssue({ code: "custom", message: "拖拽至少 600 毫秒（含起手长按）。" });
  }
  if (value.action === "tap" && value.durationMs !== undefined && value.durationMs > 250) {
    ctx.addIssue({ code: "custom", message: "点击最多 250 毫秒，请用 long_press 表达长按。" });
  }
});

const metadataSchema = z.object({
  captureId: z.string(), width: z.number().int(), height: z.number().int(),
  rotation: z.number().int(), capturedAt: z.string(), expiresInMs: z.number().int(),
}).strict();

const ocrBoxSchema = z.object({
  x: z.number().finite(), y: z.number().finite(), w: z.number().finite(), h: z.number().finite(),
}).strict();
const ocrItemSchema = z.object({
  text: z.string().min(1).max(MAX_OCR_TEXT_CHARS),
  confidence: z.number().finite().min(0).max(1),
  box: ocrBoxSchema,
  normalized: ocrBoxSchema,
}).strict();
const ocrResultSchema = metadataSchema.extend({
  items: z.array(ocrItemSchema).max(MAX_OCR_ITEMS),
  elapsedMs: z.number().int().min(0),
}).strict();

function reject(res: ServerResponse, status: number): void {
  res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store", "Connection": "close",
    ...(status === 401 ? { "WWW-Authenticate": 'Bearer realm="phone-media-mcp"' } : {}),
    ...(status === 405 ? { Allow: "POST" } : {}),
  });
  res.end(JSON.stringify({ error: "MCP request rejected", status }));
}

/** 独立于 Electron，便于用真实 HTTP/SDK 做权限、协议和停止回归。 */
export class PhoneMcpService {
  private readonly options: McpOptions;
  private server: Server | null = null;
  private handler: ReturnType<typeof createMcpHandler> | null = null;
  private enabled = false;
  private phase: McpState["phase"] = "off";
  private error: string | null = null;
  private token = "";
  private grant: string | null = null;
  private port: number;
  private changing = false;
  private operation: AbortController | null = null;
  private loaded = false;
  private requestedEnabled = false;
  private epoch = 0;
  private httpRequest = new AsyncLocalStorage<AbortSignal>();

  constructor(options: McpOptions) {
    this.options = options;
    this.port = options.port ?? MCP_PORT;
  }

  state(): McpState {
    return { supported: isMcpPlatformSupported(this.options.platform), enabled: this.enabled, phase: this.phase,
      busy: this.operation !== null, url: this.enabled ? `http://127.0.0.1:${this.port}/mcp` : null,
      error: this.error };
  }

  /** 不通过状态 IPC 暴露凭证。只有主进程能把它放入用户主动复制的配置。 */
  connectionConfig(): { url: string; token: string } | null {
    const { url } = this.state();
    return url === null ? null : { url, token: this.token };
  }

  private emit(): void { this.options.onState?.(this.state()); }

  abortActive(): void { this.operation?.abort(); }

  private async load(): Promise<void> {
    if (this.loaded) return;
    try {
      const flags = this.options.platform === "win32"
        ? constants.O_RDONLY
        : constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK;
      const handle = await fs.open(this.options.settingsPath, flags);
      try {
        const stat = await handle.stat();
        if (!stat.isFile() || stat.size > 4096 || !isPrivateFileMode(stat.mode, this.options.platform)) throw new Error("invalid settings");
        const raw: unknown = JSON.parse(await handle.readFile("utf8"));
        if (typeof raw !== "object" || raw === null) throw new Error("invalid settings");
        const record = raw as Record<string, unknown>;
        if (record.scope !== MCP_CONSENT_SCOPE) throw new Error("consent required");
        this.requestedEnabled = record.enabled === true;
        if (typeof record.token !== "string" || !TOKEN_PATTERN.test(record.token)) throw new Error("invalid token");
        this.token = record.token;
      } finally { await handle.close(); }
    } catch (error) {
      if (!(typeof error === "object" && error !== null && "code" in error && error.code === "ENOENT")) {
        this.requestedEnabled = false; // 损坏的设置只回退关闭，不能静默启用。
      }
    }
    if (!this.token) this.token = randomBytes(32).toString("base64url");
    this.loaded = true;
  }

  private async persist(enabled: boolean): Promise<void> {
    await fs.mkdir(path.dirname(this.options.settingsPath), { recursive: true });
    const temporary = this.options.settingsPath + "." + randomBytes(8).toString("hex") + ".tmp";
    try {
      await fs.writeFile(temporary, JSON.stringify({ scope: MCP_CONSENT_SCOPE, enabled, token: this.token }) + "\n", { mode: 0o600, flag: "wx" });
      await fs.rename(temporary, this.options.settingsPath);
    } finally { await fs.unlink(temporary).catch(() => undefined); }
  }

  async restore(): Promise<McpState> {
    if (!isMcpPlatformSupported(this.options.platform)) return this.state();
    const epoch = this.epoch;
    await this.load();
    if (epoch === this.epoch && this.requestedEnabled) await this.setEnabled(true);
    return this.state();
  }

  async setEnabled(value: boolean): Promise<McpState> {
    if (typeof value !== "boolean") throw new McpUserError("invalid_request");
    if (value && !isMcpPlatformSupported(this.options.platform)) throw new McpUserError("unsupported");
    if (this.changing) throw new McpUserError("busy");
    this.changing = true;
    const epoch = ++this.epoch;
    try {
      await this.load();
      if (epoch !== this.epoch) throw new McpUserError("cancelled");
      if (value && this.enabled) return this.state();
      this.error = null;
      this.phase = value ? "starting" : "stopping";
      this.emit();
      if (value) {
        this.grant = randomBytes(32).toString("base64url");
        await this.options.backend.configure(this.grant);
        if (epoch !== this.epoch) throw new McpUserError("cancelled");
        await this.listen();
        if (epoch !== this.epoch) throw new McpUserError("cancelled");
        await this.persist(true);
        if (epoch !== this.epoch) throw new McpUserError("cancelled");
        this.enabled = true;
        this.phase = "on";
      } else {
        this.requestedEnabled = false;
        // 即便 sidecar 已断线、取消未获应答，应用下次也不能按先前的开启状态启动。
        try { await this.stopRuntime(); }
        finally { await this.persist(false); }
        this.phase = "off";
      }
      this.requestedEnabled = value;
    } catch {
      await this.stopRuntime().catch(() => undefined);
      this.phase = epoch === this.epoch ? "error" : "off";
      this.error = epoch !== this.epoch ? null : value
        ? "MCP 启动失败：请检查本机端口 31987 是否被占用，以及设置目录是否可写。"
        : "MCP 已停止监听，但保存设置或取消手机操作失败；请检查设备连接后重试关闭。";
    } finally { this.changing = false; this.emit(); }
    return this.state();
  }

  private async stopRuntime(): Promise<void> {
    this.enabled = false;
    this.grant = null;
    this.operation?.abort();
    const server = this.server;
    this.server = null;
    const handler = this.handler;
    this.handler = null;
    const closed = server === null ? Promise.resolve() : new Promise<void>((resolve) => {
      server.close(() => resolve());
      server.closeAllConnections();
    });
    // 无在飞请求也撤销 Python 权限，防止旧 JSONL 请求晚到。
    await Promise.all([this.options.backend.configure(null), closed, handler?.close()]);
  }

  /** 应用退出只停服务，不把用户持久开关改成关闭。 */
  async close(): Promise<void> {
    this.epoch += 1;
    await this.stopRuntime();
    this.phase = "off";
    this.emit();
  }

  private async runTool<T>(signal: AbortSignal, run: (grant: string, operationId: string, signal: AbortSignal) => Promise<T>, timeoutMs = 20_000): Promise<T> {
    if (!this.enabled || this.grant === null) throw new McpUserError("disabled");
    if (this.operation !== null) throw new McpUserError("busy");
    const controller = new AbortController();
    const httpSignal = this.httpRequest.getStore();
    const combined = AbortSignal.any([signal, controller.signal, ...(httpSignal ? [httpSignal] : [])]);
    const grant = this.grant;
    const operationId = randomBytes(18).toString("base64url");
    this.operation = controller;
    this.emit();
    let cancellation: Promise<void> | null = null;
    const cancel = (): void => { cancellation ??= this.options.backend.cancel(grant, operationId).catch(() => undefined); };
    combined.addEventListener("abort", cancel, { once: true });
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    timeout.unref();
    try {
      if (combined.aborted) throw new McpUserError("cancelled");
      const result = await run(grant, operationId, combined);
      if (combined.aborted || !this.enabled || grant !== this.grant) throw new McpUserError("cancelled");
      return result;
    } catch (error) {
      // JSONL 超时或未知错误同样取消，不让已返回失败的请求继续在手机上执行。
      controller.abort();
      await cancellation;
      throw error;
    } finally {
      clearTimeout(timeout);
      combined.removeEventListener("abort", cancel);
      if (this.operation === controller) this.operation = null;
      this.emit();
    }
  }

  private async result(run: () => Promise<CallToolResult>): Promise<CallToolResult> {
    try { return await run(); }
    catch (error) {
      const message = error instanceof McpUserError ? error.message : ERRORS.internal_error;
      return { isError: true, content: [{ type: "text", text: message }] };
    }
  }

  private buildServer(): McpServer {
    const server = new McpServer({ name: "phone-media-mcp-server", version: this.options.version });
    server.registerTool("phone_screenshot", {
      title: "截取当前投屏手机的屏幕",
      description: "截取 Phone Media 当前选中且正在高清 USB 投屏的 Android 或 iPhone 屏幕。iPhone 需要已连接 CoreDevice USB 控制、保持正向竖屏。返回 PNG 与 captureId/像素宽高/方向/时间；不截取电脑桌面，不修改剪贴板。每次交互前必须截图。截图可能包含隐私，请勿交给未授权的模型。",
      inputSchema: z.object({}).strict(), outputSchema: metadataSchema,
      annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
    }, async (_input, ctx) => this.result(async () => {
      const screenshot = await this.runTool(ctx.mcpReq.signal, (grant, id, signal) => this.options.backend.screenshot(grant, id, signal));
      const { data, ...metadata } = screenshot;
      if (typeof data !== "string" || data.length > Math.ceil(MAX_SCREENSHOT_BYTES / 3) * 4) throw new McpUserError("too_large");
      return { content: [{ type: "image", data, mimeType: "image/png" }, { type: "text", text: JSON.stringify(metadata) }], structuredContent: metadata };
    }));
    server.registerTool("phone_ocr", {
      title: "识别当前投屏手机屏幕上的文字",
      description: "截取 Phone Media 当前选中且正在高清 USB 投屏的 Android 或 iPhone 屏幕，并用本机系统 OCR 识别文字（macOS 为 Apple Vision，Windows 为 Windows.Media.Ocr，后者依赖系统 OCR 语言包）；不返回图片。一次返回截图 captureId/像素宽高/方向/时间和 items（文字、置信度、像素框 box、归一化框 normalized）及 elapsedMs。macOS 默认识别简体中文和英文，Windows 需安装简体中文 OCR 语言包；mode=accurate 为默认，mode=fast 适合低延迟但准确率较低。坐标原点在左上角；box 为截图像素，normalized 为 0..1。返回的 captureId 仍可在 60 秒内用于 phone_interact，OCR 不会消费它。文字只在本机处理，不写入日志或业务后端；截图可能包含隐私，请勿交给未授权的模型。",
      inputSchema: z.object({ mode: z.enum(["accurate", "fast"]).optional().describe("accurate（默认）或 fast。") }).strict(),
      outputSchema: ocrResultSchema,
      annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: true },
    }, async (input, ctx) => this.result(async () => {
      const result = await this.runTool(ctx.mcpReq.signal, (grant, id, signal) => this.options.backend.ocr(grant, id, input.mode ?? "accurate", signal), OCR_TOOL_TIMEOUT_MS);
      if (!Array.isArray(result.items) || result.items.length > MAX_OCR_ITEMS) throw new McpUserError("ocr_too_large");
      const serialized = JSON.stringify(result);
      if (Buffer.byteLength(serialized) > MAX_OCR_RESULT_BYTES) throw new McpUserError("ocr_too_large");
      return { content: [{ type: "text", text: serialized }], structuredContent: result };
    }));
    server.registerTool("phone_interact", {
      title: "操作当前投屏手机",
      description: "依据最近一次截图的像素坐标点击、长按、滑动或拖拽，只控制该截图绑定的 Android 或 iPhone 投屏会话。captureId 有效 60 秒且仅能使用一次。等待手势发送结束才返回；不保证页面业务成功。操作可能部分执行，失败/超时不可自动重试，必须重新截图确认。不能输入文字、执行命令或读取文件；敏感操作需用户确认。",
      inputSchema: interactionSchema,
      outputSchema: z.object({ completed: z.literal(true), captureId: z.string(), action: z.enum(["tap", "long_press", "swipe", "drag"]), verification: z.string() }).strict(),
      annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true },
    }, async (event, ctx) => this.result(async () => {
      const result = await this.runTool(ctx.mcpReq.signal, (grant, id, signal) => this.options.backend.interact(grant, id, event, signal));
      return { content: [{ type: "text", text: JSON.stringify(result) }], structuredContent: { ...result } };
    }));
    return server;
  }

  private async listen(): Promise<void> {
    const handler = createMcpHandler(() => this.buildServer(), { responseMode: "json", maxRequestBodySize: MAX_BODY_BYTES });
    this.handler = handler;
    const nodeHandler = toNodeHandler(handler, { maxRequestBodySize: MAX_BODY_BYTES });
    let inFlight = 0;
    const requests: number[] = [];
    const server = createServer({ maxHeaderSize: 8192 }, (req, res) => {
      res.setHeader("Cache-Control", "no-store");
      if (!this.enabled) { reject(res, 503); return; }
      // 不信任 CORS：浏览器请求一律拒绝，并校验 Host 防 DNS rebinding。
      if (req.headers.origin !== undefined || ![`127.0.0.1:${this.port}`, `localhost:${this.port}`].includes(req.headers.host ?? "")) {
        reject(res, 403); return;
      }
      const auth = req.headers.authorization;
      const expected = "Bearer " + this.token;
      if (typeof auth !== "string" || Buffer.byteLength(auth) !== Buffer.byteLength(expected)
          || !timingSafeEqual(Buffer.from(auth), Buffer.from(expected))) {
        reject(res, 401); return;
      }
      if (req.url !== "/mcp") { reject(res, 404); return; }
      if (req.method !== "POST") { reject(res, 405); return; }
      const now = Date.now();
      while (requests.length && requests[0] < now - 60_000) requests.shift();
      if (requests.length >= 120 || inFlight >= 4) { reject(res, 429); return; }
      requests.push(now);
      inFlight += 1;
      const abort = new AbortController();
      res.once("close", () => { if (!res.writableFinished) abort.abort(); });
      // 旧版协议 fallback 不总是传递 Request.signal；HTTP 生命周期仍须取消手机动作。
      void this.httpRequest.run(abort.signal, () => nodeHandler(req, res))
        .catch(() => { if (!res.destroyed) res.destroy(); }).finally(() => { inFlight -= 1; });
    });
    server.maxConnections = 16;
    server.headersTimeout = 5000;
    server.requestTimeout = 5000;
    server.keepAliveTimeout = 3000;
    server.setTimeout(60_000, (socket) => socket.destroy());
    server.on("clientError", (_error, socket) => socket.destroy());
    this.server = server;
    await new Promise<void>((resolve, rejectListen) => {
      server.once("error", rejectListen);
      server.listen(this.port, "127.0.0.1", () => {
        server.removeListener("error", rejectListen);
        const address = server.address();
        if (address !== null && typeof address === "object") this.port = address.port;
        resolve();
      });
    });
    server.on("error", () => { void this.close().catch(() => undefined); });
  }
}
