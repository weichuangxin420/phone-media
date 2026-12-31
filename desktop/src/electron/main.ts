/**
 * Electron 主进程入口。
 *
 * 职责：
 * - 在启动早期把 userData / sessionData 重定向到 desktop/artifacts/app-data，
 *   保证沙箱环境下也能写入；
 * - 单实例锁、窗口创建、导航与 window.open 加固；
 * - IPC 网关：environment / listDevices / selectDevice / listMedia /
 *   loadThumbnail / openPreview / releasePreview / copyImage / reportReady、
 *   自动化脚本控制台（打开/列出预设脚本/运行/停止/状态/事件推送）、
 *   传输文字（主进程 GET/POST 真实后端、成功后写系统剪贴板）、
 *   视频文件剪贴板、Android 当前屏幕截图，以及 APK 拖放/系统“打开方式”安装（非阻塞事件）；
 * - 通过 SidecarClient 复用 Python 侧真实设备与媒体能力；
 * - --self-check 自检模式：显示窗口、等待渲染层 ready、轮询 __PMD_STATE__、
 *   截图并输出 DESKTOP_SELF_CHECK_OK / FAIL。
 *
 * 隐私要求：日志与自检产物不得写入设备序列号或媒体文件名。
 */
import {
  app,
  BrowserWindow,
  ClipboardItem,
  clipboard,
  dialog,
  ipcMain,
  Menu,
  screen,
  nativeImage,
  net,
  session,
  shell,
  type IpcMainInvokeEvent,
  type MenuItemConstructorOptions,
  type WebContents,
} from "electron";
import { checkIphoneDriver, startInstalledMux } from "./iphone-driver";
import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import {
  closeSync,
  constants as fsConstants,
  existsSync,
  mkdirSync,
  openSync,
  promises as fsPromises,
  readFileSync,
  readSync,
  statSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import type { McpBackend, PhoneMcpService } from "./mcp-server";
import { isMcpPlatformSupported, isPrivateFileMode, ocrHelperCandidates, windowsOcrHelperArgs } from "./desktop-platform";
import { MCP_CONSENT_SCOPE, type McpInteractionResult, type McpOcrItem, type McpOcrMode, type McpOcrResult, type McpScreenshot, type McpScreenshotMetadata, type McpState } from "../shared/mcp";
import {
  AUTOMATION_MAX_LINE_CHARS,
  DESKTOP_PROTOCOL_VERSION,
  DEVICE_TEXT_MAX_MESSAGE_BYTES,
  DEVICE_TEXT_MAX_RESPONSE_BYTES,
  DEVICE_TEXT_TIMEOUT_MS,
  IPC,
  MAX_CLIPBOARD_VIDEO_BYTES,
  MAX_SCREENSHOT_BYTES,
  PREVIEW_URL_PREFIX,
  SIDECAR_EVENTS,
  SIDECAR_METHODS,
  clampThumbnailSize,
  isAndroidScrcpySession,
  type AdbDiagnostics,
  type AutomationDevice,
  type AutomationEvent,
  type AutomationScriptOption,
  type ApkInstallEvent,
  type ApkOpenRequest,
  type IosAppInstallEvent,
  type AutomationState,
  type AutomationStatus,
  type CaptureGalleryResult,
  type CaptureScreenResult,
  type CopyResult,
  type DeviceInfo,
  type DeviceKind,
  type DeviceTextResult,
  type DeviceTextSendResult,
  type DevicesSnapshot,
  type EnvironmentInfo,
  type MediaItemInfo,
  type MediaKind,
  type MediaSnapshot,
  type MirrorChromeState,
  type MirrorControlTransport,
  type MirrorInputErrorEvent,
  type MirrorControlState,
  type MirrorInputEvent,
  type MirrorInputRequest,
  type MirrorKey,
  type MirrorQuality,
  type MirrorRecordingAutoStopReason,
  type MirrorRecordingStatus,
  type MirrorRecordingSummary,
  type MirrorRecordSaveResult,
  type MirrorRenderStats,
  type MirrorSessionInfo,
  type MirrorStatus,
  type MirrorWindowState,
  type PreviewPayload,
  type RendererState,
  type SidecarEventFrame,
  type SidecarPreviewResult,
  type SidecarScreenCaptureResult,
  type SidecarVideoCopySource,
  type ThumbnailPayload,
  type UploadLogsResult,
} from "../shared/contract";
import { buildDiagnosticPayload, type DiagnosticLogFile } from "../shared/diagnostics";
import { clipboardWatchTarget, iosClipboardTarget } from "../shared/clipboard-watch";
import {
  AUTOMATION_MAX_SCRIPT_PATH_LENGTH,
  listAutomationScripts,
  resolveAutomationScriptPath,
} from "../shared/automation-scripts";
import {
  QR_CLIPBOARD_MAX_BYTES,
  QR_CLIPBOARD_PNG_PREFIX,
  isQrClipboardSizeAllowed,
  safeQrExternalUrl,
  type QrClipboardReadResult,
} from "../shared/qr-tool";
import { MirrorClipboard, checkedClipboardText, type ClipboardContext } from "./mirror-clipboard";
import { MacosTrackpadFilter, normalizeTrackpadBounds } from "./macos-trackpad";
import { findApkPathInArgv, getInstallPackageKind } from "./apk-open-args";
import { normalizeTextApiOrigin, textApiLogsUrl, textApiMessageUrl } from "../shared/text-api";
import {
  MONITOR_RECENT_VISITS_MAX_MINUTES,
  MONITOR_RECENT_VISITS_MIN_MINUTES,
  MONITOR_RECENT_VISITS_MINUTES_ERROR,
  MONITOR_SERVICE_DEFAULT_ORIGIN,
  MONITOR_TOOL_PATHS,
  getMonitorRecentVisitsPreset,
  parseMonitorApiEnvelope,
  parseRetryAfterSeconds,
  type MonitorHttpOutcome,
  type MonitorRecentVisitsQueryRequest,
} from "../shared/tools-monitor";
import {
  UPDATE_ASSET_MAX_BYTES,
  UPDATE_CHECK_TIMEOUT_MS,
  UPDATE_DOWNLOAD_TIMEOUT_MS,
  UPDATE_MANIFEST_MAX_BYTES,
  buildUpdateLatestUrl,
  isNewerVersion,
  parseUpdateManifest,
  updateArchForNode,
  updatePlatformForNode,
  type UpdateArch,
  type UpdateAsset,
  type UpdateCheckResult,
  type UpdateDownloadResult,
  type UpdateInstallMode,
  type UpdateManifest,
  type UpdatePlatform,
} from "../shared/update";
import {
  buildMacInstallScript,
  buildWindowsInstallCommand,
  buildWindowsLauncherScript,
  buildWindowsUpdateEnvironment,
} from "../shared/update-install";
import { PreviewProtocol, isPreviewToken, registerPreviewScheme } from "./preview-protocol";
import { BoundedLogFile, SidecarClient } from "./sidecar";
import { MirrorWarningNotifier } from "./mirror-warning";
import { canFilterIosScreenshots, normalizeScannedAt, normalizeScreenshotScan } from "../shared/media-refresh";
import {
  createMirrorSessionTrace,
  formatMirrorSessionSummary,
  noteMirrorTraceFirstFrame,
  noteMirrorTraceRender,
  noteMirrorTraceStatus,
  type MirrorSessionTrace,
} from "./mirror-trace";

const APP_TITLE = "Phone Media";
const SELF_CHECK_ARG = "--self-check";
const IS_SELF_CHECK = process.argv.includes(SELF_CHECK_ARG);
const WINDOW_BACKGROUND = "#ffffff";
/** 主进程从模块加载起算，用于性能日志；只记耗时，不记设备 ID 或媒体名。 */
const PROCESS_STARTED_AT = Date.now();

const SELF_CHECK_READY_TIMEOUT_MS = 15_000;
const SELF_CHECK_MEDIA_TIMEOUT_MS = 30_000;
const SELF_CHECK_POLL_INTERVAL_MS = 500;
const SELF_CHECK_MIN_ITEMS = 1;
const SELF_CHECK_MIN_THUMBNAILS = 8;
const SELF_CHECK_WATCHDOG_MS = 120_000;
const RENDERER_STATE_QUERY_TIMEOUT_MS = 2_000;
const SELF_CHECK_PREVIEW_TIMEOUT_MS = 20_000;
const SELF_CHECK_RELEASE_TIMEOUT_MS = 8_000;
const SELF_CHECK_COPY_TIMEOUT_MS = 6_000;
const SELF_CHECK_POLL_MS = 200;
/** 单次上传最多读取并发送 2 MB 诊断日志；日志本身在主进程内已有滚动上限。 */
const MAX_LOG_UPLOAD_BYTES = 2 * 1024 * 1024;
const LOG_UPLOAD_TIMEOUT_MS = 30_000;
/** 单个日志文件最多读取 1 MB，超过时只发送尾部。 */
const MAX_DIAGNOSTIC_LOG_FILE_BYTES = 1024 * 1024;

const MAX_DEVICES = 64;
const MAX_MEDIA_ITEMS = 1_000;
const MAX_THUMBNAIL_BASE64_CHARS = 6 * 1024 * 1024;
const MAX_COPY_IMAGE_BYTES = 64 * 1024 * 1024;
/** 标注合成图以 base64 PNG data URL 传回主进程，24 MiB 字符约等于 18 MiB 图片字节。 */
const MAX_ANNOTATED_IMAGE_DATA_URL_CHARS = 24 * 1024 * 1024;
const ANNOTATED_IMAGE_DATA_URL_PREFIX = "data:image/png;base64,";
const MAX_ID_LENGTH = 512;
const AUTOMATION_MAX_GOODS_IDS_LENGTH = 8000;
const AUTOMATION_MAX_EXPECTED_TEXT_LENGTH = 1000;
const AUTOMATION_MAX_MULTILANG_TARGETS_LENGTH = 2000;
const SELF_CHECK_STARTED_AT = Date.now();

/** 打包安装后允许追加到 PATH 的目录数量上限。 */
const MAX_RUNTIME_PATH_DIRS = 16;

// 自动化脚本控制台：窗口尺寸、脚本后缀与日志事件边界。
const AUTOMATION_WINDOW_TITLE = "自动化脚本 · Phone Media";
const MIRROR_WINDOW_TITLE = "屏幕投屏 · Phone Media";
// 投屏画面只允许来自本机回环地址；端口由 sidecar 随机分配，token 至少 16 字符。
const MIRROR_STREAM_URL_PATTERN = /^http:\/\/127\.0\.0\.1:(\d{2,5})\/stream\/[A-Za-z0-9_-]{16,128}$/;
/** 音频与视频同源同端口，只是路径换成 /audio/<token>。 */
const MIRROR_AUDIO_URL_PATTERN = /^http:\/\/127\.0\.0\.1:(\d{2,5})\/audio\/[A-Za-z0-9_-]{16,128}$/;
const MIRROR_AUDIO_CODECS = ["pcm_s16le"] as const;
// 投屏窗口按手机画面比例布局：窗口内容高度 = 顶栏 36 + 画面本身；
// 画面宽度 = 内容宽度 - 右侧 Dock 宽度（收起时为 0），不再额外留白或加边框。
const MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH = 560;
const MIRROR_WINDOW_MIN_CONTENT_WIDTH = 360;
const MIRROR_WINDOW_MAX_CONTENT_WIDTH = 720;
const MIRROR_WINDOW_MIN_CONTENT_HEIGHT = 280;
const MIRROR_WINDOW_TOPBAR_HEIGHT = 36;
// 右侧 Wormhole 风格 Dock 占 44px 固定宽度，画面区域要扣掉它再按比例计算。
const MIRROR_WINDOW_DOCK_WIDTH = 44;
// 设置页沿用主窗口 560px 面板：遮罩左右各 24px 留白，内容宽度至少 608px。
const MIRROR_WINDOW_SETTINGS_CONTENT_WIDTH = 608;
// 共窗脚本面板宽度；需与 renderer/styles/automation-panel.css 的 --mirror-automation-panel-width 一致。
const MIRROR_WINDOW_AUTOMATION_PANEL_WIDTH = 420;
const MIRROR_WINDOW_SCREEN_MARGIN = 24;
const AUTOMATION_MAX_DEVICE_NAME_LENGTH = 200;
const AUTOMATION_SUFFIXES_BY_PLATFORM: Readonly<Record<string, readonly string[]>> = {
  darwin: [".py", ".sh", ".command"],
  win32: [".py", ".bat", ".cmd", ".ps1"],
  linux: [".py", ".sh"],
};
const AUTOMATION_STATUSES: readonly AutomationStatus[] = [
  "idle",
  "running",
  "stopping",
  "succeeded",
  "failed",
  "stopped",
];
const AUTOMATION_ACTIVE_STATUSES: readonly AutomationStatus[] = ["running", "stopping"];

/**
 * 打包安装后的运行配置，由 desktop/scripts/package_macos_app.sh /
 * package_windows_app.sh 写入应用包内的 runtime.json：从 Finder 或开始菜单启动时
 * PATH 很短，需要显式记录 Python 解释器与工具目录。
 *
 * macOS 包写入绝对路径；Windows 安装包无法在构建时知道用户安装目录，因此写入
 * 相对应用目录（resources/app）的路径，装载时再解析成绝对路径。
 */
interface RuntimeConfig {
  /** 是否读到应用包内的 runtime.json（安装版应用包的标记）。 */
  loaded: boolean;
  /** 打包时检测到的 Python 解释器绝对路径。 */
  pythonPath: string | null;
  /** 需要追加到 PATH 前面的目录（adb / idevice / hdc / ffmpeg 所在目录）。 */
  pathDirs: string[];
}

/**
 * 解析 runtime.json 里的路径：绝对路径原样规范化；相对路径按应用目录解析，
 * 但不允许用 .. 逃出应用目录（runtime.json 属于安装包内容，仍做最小校验）。
 */
function resolveRuntimePath(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  const appRoot = app.getAppPath();
  const resolved = path.resolve(appRoot, trimmed);
  if (path.isAbsolute(trimmed)) return resolved;
  const relative = path.relative(appRoot, resolved);
  if (!relative || relative.startsWith("..") || path.isAbsolute(relative)) return null;
  return resolved;
}

/**
 * 只读取受限字段；文件缺失或损坏时退回默认值，不影响开发态启动。
 * 不依赖 app.isPackaged：直接运行 .app 内 Electron 二进制时该值可能为 false。
 */
function readRuntimeConfig(): RuntimeConfig {
  const empty: RuntimeConfig = { loaded: false, pythonPath: null, pathDirs: [] };
  try {
    const configPath = path.join(app.getAppPath(), "runtime.json");
    if (!existsSync(configPath)) return empty;
    const parsed: unknown = JSON.parse(readFileSync(configPath, "utf8"));
    if (typeof parsed !== "object" || parsed === null) return empty;
    const record = parsed as Record<string, unknown>;
    const pythonPath = resolveRuntimePath(record.pythonPath);
    const pathDirs = Array.isArray(record.pathDirs)
      ? record.pathDirs
          .map((item) => resolveRuntimePath(item))
          .filter((item): item is string => item !== null)
          .slice(0, MAX_RUNTIME_PATH_DIRS)
      : [];
    return { loaded: true, pythonPath, pathDirs };
  } catch {
    return empty;
  }
}

// 路径全部由 app.getAppPath() 推导：electron . 启动时它就是 desktop/ 目录。
const DESKTOP_ROOT = app.getAppPath();
const RUNTIME_CONFIG = readRuntimeConfig();
/** 安装到 Applications 后应用包通常不可写，产物目录改用用户数据目录。 */
const DEFAULT_USER_DATA_DIR = app.getPath("userData");
const ARTIFACTS_DIR = path.resolve(
  trimOrDefault(
    process.env.PMD_ARTIFACTS_DIR,
    RUNTIME_CONFIG.loaded || app.isPackaged
      ? path.join(DEFAULT_USER_DATA_DIR, "artifacts")
      : path.join(DESKTOP_ROOT, "artifacts"),
  ),
);
const APP_DATA_DIR = path.join(ARTIFACTS_DIR, "app-data");
const LOGS_DIR = path.join(ARTIFACTS_DIR, "logs");
const CRASH_DUMPS_DIR = path.join(APP_DATA_DIR, "crash-dumps");
/** 启动/首帧耗时日志：1 MiB 滚动，字段尽量短，禁止写入设备序列号与媒体名。 */
const PERFORMANCE_LOG = new BoundedLogFile(path.join(LOGS_DIR, "performance.log"), 1024 * 1024);
/** 投屏专项日志：主进程事件、sidecar 的 mirror 行与渲染层性能行汇到一处，1 MiB 滚动。 */
const MIRROR_LOG = new BoundedLogFile(path.join(LOGS_DIR, "mirror.log"), 1024 * 1024);
/** 外部文本（stderr / console）不可信：压成一行后截断，避免把多行或超长内容写进日志。 */
const MIRROR_LOG_MAX_LINE_CHARS = 400;
const loggedPerformanceEvents = new Set<string>();

function logPerformance(event: string, detail = ""): void {
  const elapsedMs = Date.now() - PROCESS_STARTED_AT;
  const line = new Date().toISOString() + " +" + String(elapsedMs) + "ms " + event + (detail ? " " + detail : "") + "\n";
  PERFORMANCE_LOG.write(line);
  // 投屏事件同时进 mirror.log：排查投屏时只看一个文件，不必在两份日志间对齐时间戳。
  if (event.startsWith("mirror")) MIRROR_LOG.write(line);
}

/** 写一行投屏日志；source 标明来源（sidecar / renderer），文本压成一行并截断。 */
function writeMirrorText(source: "sidecar" | "renderer", message: string): void {
  const line = message.replace(/[\r\n]+/g, " ").trim();
  if (line.length === 0) return;
  MIRROR_LOG.write(
    new Date().toISOString() + " " + source + " " + line.slice(0, MIRROR_LOG_MAX_LINE_CHARS) + "\n",
  );
}

function logPerformanceOnce(event: string, detail = ""): void {
  if (loggedPerformanceEvents.has(event)) return;
  loggedPerformanceEvents.add(event);
  logPerformance(event, detail);
}
const RENDERER_INDEX_PATH = path.join(DESKTOP_ROOT, "dist", "index.html");
const SIDECAR_SCRIPT_PATH = path.join(DESKTOP_ROOT, "python", "sidecar.py");
const REPOSITORY_ROOT = path.resolve(DESKTOP_ROOT, "..");
const SELF_CHECK_SCREENSHOT_PATH = path.join(ARTIFACTS_DIR, "self-check.png");
const SELF_CHECK_PREVIEW_SCREENSHOT_PATH = path.join(ARTIFACTS_DIR, "self-check-preview.png");
const SELF_CHECK_REPORT_PATH = path.join(ARTIFACTS_DIR, "self-check.json");
/** 与 desktop/python/sidecar.py 的 PREVIEW_DIR 保持一致：Python tempfile 与 Node os.tmpdir 同源。 */
const PREVIEW_TEMP_DIR = path.join(os.tmpdir(), "phone-media-desktop", "desktop-preview");

/** Python 解释器：环境变量优先，其次打包时的 runtime.json，最后是系统默认命令。 */
const PYTHON_COMMAND =
  trimOrDefault(process.env.PHONE_MEDIA_PYTHON, "") ||
  RUNTIME_CONFIG.pythonPath ||
  (process.platform === "win32" ? "python" : "python3");

interface SanitizedRendererState {
  ready: boolean;
  devices: number;
  items: number;
  thumbnailsLoaded: number;
  thumbnailsFailed: number;
  previewOpen: boolean;
  activeKeyPresent: boolean;
  lastError: string | null;
}

/**
 * 自检覆盖的真实链路。boolean 表示通过/失败；
 * null 表示当前设备形态不适用（例如首项是视频时不做图片复制检查）。
 */
interface SelfCheckChecks {
  grid: boolean;
  previewOpened: boolean;
  previewImageLoaded: boolean;
  previewProtocolFull: boolean;
  previewProtocolRange: boolean;
  previewProtocolUnknown: boolean;
  copyToClipboard: boolean | null;
  clipboardRestored: boolean | null;
  previewReleased: boolean;
  previewTempFilesCleaned: boolean | null;
}

/** 渲染层预览层探针结果。 */
interface SelfCheckPreviewProbe {
  overlay: boolean;
  kind: "image" | "video" | null;
  imageWidth: number;
  imageHeight: number;
  videoReadyState: number;
}

interface SelfCheckReport {
  ok: boolean;
  startedAt: string;
  completedAt: string | null;
  durationMs: number;
  appVersion: string;
  electronVersion: string;
  chromeVersion: string;
  nodeVersion: string;
  platform: string;
  arch: string;
  python: string;
  packaged: boolean;
  installed: boolean;
  sidecarProtocol: number;
  sidecarRunning: boolean;
  screenshot: string | null;
  previewScreenshot: string | null;
  previewDurationMs: number;
  checks: SelfCheckChecks | null;
  rendererState: SanitizedRendererState | null;
  error: string | null;
}

const previewProtocol = new PreviewProtocol();
const selfCheckReport: SelfCheckReport = buildSelfCheckReport();

let mainWindow: BrowserWindow | null = null;
let sidecar: SidecarClient | null = null;
let appStarted = false;
let ipcRegistered = false;
let quitting = false;
const mirrorWarnings = new MirrorWarningNotifier(async (warning) => {
    // No session/window dependency: this also runs after close/cancel and
    // while shutdown is waiting for USB restoration. Never echo sidecar text.
    await dialog.showMessageBox({ ...warning, type: "warning", buttons: ["知道了"], noLink: true });
}, (message) => console.error(message));
let rendererReady = false;
let rendererReadyResolver: (() => void) | null = null;
/** 系统“打开方式”交来的 APK：渲染层 ready 前先缓冲，避免冷启动时丢请求。 */
let pendingApkOpenRequest: ApkOpenRequest | null = null;
let lastRendererState: RendererState | null = null;
let selfCheckSettled = false;
let selfCheckWatchdog: NodeJS.Timeout | null = null;

let automationWindow: BrowserWindow | null = null;
let mirrorWindow: BrowserWindow | null = null;
/** 当前这次投屏是否真的隐藏了首页；只有确实隐藏过，关闭投屏时才恢复首页焦点。 */
let mirrorHidMainWindow = false;
let activeMirrorContext: MirrorSessionInfo | null = null;
let activeMirrorControl: MirrorControlState | null = null;
let mcpService: PhoneMcpService | null = null;
let iosMcpPolicyRevision = 0;
let iosMcpAllowed: { sessionId: string; deviceKey: string } | null = null;

interface StoredMirrorRecording {
  recordingId: string;
  path: string;
  size: number;
  durationMs: number;
  width: number | null;
  height: number | null;
  autoStopReason: MirrorRecordingAutoStopReason | null;
  createdAt: number;
}

const MAX_STORED_MIRROR_RECORDINGS = 2;
const mirrorRecordings = new Map<string, StoredMirrorRecording>();
let mirrorRecordingSaveInFlight = false;

function formatMirrorRecordingFileName(timestampMs: number): string {
  const date = new Date(timestampMs);
  const pad = (n: number): string => String(n).padStart(2, "0");
  const stamp =
    String(date.getFullYear()) +
    pad(date.getMonth() + 1) +
    pad(date.getDate()) +
    "-" +
    pad(date.getHours()) +
    pad(date.getMinutes()) +
    pad(date.getSeconds());
  return "Phone-Media-录屏-" + stamp + ".mp4";
}

function toMirrorRecordingSummary(entry: StoredMirrorRecording): MirrorRecordingSummary {
  return {
    recordingId: entry.recordingId,
    size: entry.size,
    durationMs: entry.durationMs,
    width: entry.width,
    height: entry.height,
    canCopy: entry.size > 0 && entry.size <= MAX_CLIPBOARD_VIDEO_BYTES,
    autoStopReason: entry.autoStopReason,
  };
}

async function releaseMirrorRecordingById(recordingId: string): Promise<void> {
  const entry = mirrorRecordings.get(recordingId);
  mirrorRecordings.delete(recordingId);
  if (entry !== undefined) {
    try {
      await fsPromises.rm(entry.path, { force: true });
    } catch {
      // 忽略单个临时文件删除失败。
    }
  }
  const client = sidecar;
  if (client !== null && client.isRunning) {
    try {
      await client.request(SIDECAR_METHODS.mirrorRecordRelease, { token: recordingId }, 5_000);
    } catch {
      // sidecar 释放失败不阻塞界面。
    }
  }
}

async function releaseAllMirrorRecordings(): Promise<void> {
  const ids = Array.from(mirrorRecordings.keys());
  for (const id of ids) {
    await releaseMirrorRecordingById(id);
  }
}

function registerMirrorRecordingEntry(raw: unknown): MirrorRecordingSummary {
  if (!isRecord(raw)) throw new Error("录屏结果格式不正确。");
  const token = typeof raw.token === "string" ? raw.token : "";
  if (!isPreviewToken(token)) throw new Error("录屏句柄无效，请重新录制。");
  const existing = mirrorRecordings.get(token);
  if (existing !== undefined) {
    return toMirrorRecordingSummary(existing);
  }
  const filePath =
    typeof raw.path === "string" && raw.path.length > 0 && path.isAbsolute(raw.path)
      ? raw.path
      : "";
  if (filePath.length === 0) throw new Error("录屏文件尚未准备完成。");
  const size = typeof raw.size === "number" && Number.isFinite(raw.size) ? Math.round(raw.size) : 0;
  if (size <= 0) throw new Error("录屏文件尚未准备完成。");
  const durationMs =
    typeof raw.durationMs === "number" && Number.isFinite(raw.durationMs)
      ? Math.max(1, Math.round(raw.durationMs))
      : 1;
  const width = optionalMirrorDimension(raw.width);
  const height = optionalMirrorDimension(raw.height);
  const reason = raw.autoStopReason;
  const autoStopReason: MirrorRecordingAutoStopReason | null =
    reason === "size_limit" || reason === "duration_limit" || reason === "rotation"
      ? reason
      : null;

  while (mirrorRecordings.size >= MAX_STORED_MIRROR_RECORDINGS) {
    const oldestKey = mirrorRecordings.keys().next().value;
    if (typeof oldestKey !== "string") break;
    void releaseMirrorRecordingById(oldestKey);
  }
  const stored: StoredMirrorRecording = {
    recordingId: token,
    path: filePath,
    size,
    durationMs,
    width,
    height,
    autoStopReason,
    createdAt: Date.now(),
  };
  mirrorRecordings.set(token, stored);
  return toMirrorRecordingSummary(stored);
}

function normalizeMirrorRecordingStatus(raw: unknown): MirrorRecordingStatus | undefined {
  if (!isRecord(raw)) return undefined;
  const active = raw.active === true;
  const recordingId = isPreviewToken(raw.recordingId) ? raw.recordingId : null;
  const durationMs =
    typeof raw.durationMs === "number" && Number.isFinite(raw.durationMs) && raw.durationMs >= 0
      ? Math.round(raw.durationMs)
      : 0;
  const bytes =
    typeof raw.bytes === "number" && Number.isFinite(raw.bytes) && raw.bytes >= 0
      ? Math.round(raw.bytes)
      : 0;
  let completed: MirrorRecordingSummary | null = null;
  if (isRecord(raw.completed)) {
    try {
      completed = registerMirrorRecordingEntry(raw.completed);
    } catch {
      completed = null;
    }
  }
  return { active, recordingId, durationMs, bytes, completed };
}
/**
 * 读取系统剪贴板的纯文本。
 *
 * 返回 null 表示剪贴板里是图片/文件等非文本内容——调用方不得把它覆盖成文字；
 * 返回 "" 表示剪贴板为空，可以安全写入手机文字。两者不能混为一谈，否则电脑
 * 剪贴板为空时手机复制的内容会被永久丢掉。
 */
async function readSystemClipboardText(): Promise<string | null> {
  // Electron 45 使用异步 ClipboardItem；先看 MIME，不解码图片/文件载荷。
  const items = await clipboard.read();
  if (items.length === 0) return "";
  const formats = items.flatMap((item) => item.types);
  if (formats.some((format) => /image\/|public[./](png|tiff|file-url)|text\/uri-list|file[-_/ ]?(url|list|name)|CF_HDROP/i.test(format))) return null;
  const item = items.find((entry) => entry.types.includes("text/plain"));
  if (!item) return null;
  const blob = await item.getType("text/plain");
  if (!(blob instanceof Blob)) return null;
  if (blob.size > 64 * 1024) throw new Error("剪贴板文字不能超过 64 KB。");
  return checkedClipboardText(await blob.text());
}

const mirrorClipboard = new MirrorClipboard({
  readLocal: () => readSystemClipboardText(),
  writeLocal: (text) => clipboard.writeText(checkedClipboardText(text)),
  readRemote: async (context, copy = false) => {
    const raw = await requireSidecar().request<{ text: unknown }>(SIDECAR_METHODS.mirrorClipboardGet, { ...context, copy }, 5_000);
    return raw.text === null ? null : checkedClipboardText(raw.text);
  },
  writeRemote: async (context, text, paste) => {
    await requireSidecar().request(SIDECAR_METHODS.mirrorClipboardSet, { ...context, text: checkedClipboardText(text), paste }, 5_000);
  },
  isCurrent: (context) => activeMirrorContext?.sessionId === context.sessionId && activeMirrorContext?.deviceKey === context.deviceKey
    && (isAndroidScrcpySession(activeMirrorContext, activeMirrorControl)
      || (activeMirrorContext?.deviceKind === "iphone" && activeMirrorControl?.transport === "coredevice" && activeMirrorControl.ready === true && activeMirrorControl.clipboard === true))
    && sidecar?.isRunning === true,
  isFocused: () => mirrorWindow !== null && !mirrorWindow.isDestroyed() && mirrorWindow.isFocused() && mirrorWindow.isVisible(),
  isVisible: () => mirrorWindow !== null && !mirrorWindow.isDestroyed() && mirrorWindow.isVisible(),
});
/** 已为哪段投屏会话启动「手机 → 电脑」自动剪贴板同步；启动失败时下一轮状态轮询会重试。 */
let mirrorAutoClipboardSessionId: string | null = null;

/** 启动手机 → 电脑自动剪贴板同步；同一会话幂等，失败由下一轮状态轮询重试。 */
function startMirrorClipboardAuto(context: MirrorSessionInfo): void {
  if (mirrorAutoClipboardSessionId === context.sessionId) return;
  const clipboardContext: ClipboardContext = { deviceKey: context.deviceKey, sessionId: context.sessionId };
  void mirrorClipboard.startAuto(clipboardContext).then((started) => {
    if (started && activeMirrorContext?.sessionId === context.sessionId) mirrorAutoClipboardSessionId = context.sessionId;
  }).catch(() => undefined);
}

/** 停掉剪贴板互通与自动同步，并允许下一段会话重新启动自动同步。 */
function stopMirrorClipboard(): void {
  mirrorClipboard.stop();
  mirrorAutoClipboardSessionId = null;
}

/**
 * 无投屏时的 Android 剪贴板同步。
 *
 * 当前设备是 Android 且没有投屏会话时，主进程保持一条控制-only scrcpy 会话
 * （不抓屏、不编码画面），每 500 ms 读一次手机剪贴板，把手机新复制的内容映射
 * 到电脑剪贴板。复用 MirrorClipboard 的基线语义：电脑侧同时有新内容时电脑
 * 优先，图片/文件剪贴板不被覆盖，只同步 ≤64 KiB 纯文本。
 */
let clipboardWatchSessionId: string | null = null;
let clipboardWatchDeviceKey: string | null = null;
/** 启动失败后的退避截止时间：设备抖动时不至于每 3 秒重开一条 scrcpy 会话。 */
let clipboardWatchRetryAt = 0;
/** 连续读取失败次数：通道真的断了就重开会话，而不是静默失效。 */
let clipboardWatchFailures = 0;
let clipboardWatchTimer: NodeJS.Timeout | null = null;
/** 启动/停止串行化：设备轮询与定时器可能同时触发。 */
let clipboardWatchChain: Promise<void> = Promise.resolve();
/** 停止代次：启动请求在飞时被停止（如开始投屏），返回后必须丢弃这次会话。 */
let clipboardWatchEpoch = 0;

const watchClipboard = new MirrorClipboard({
  readLocal: () => readSystemClipboardText(),
  writeLocal: (text) => clipboard.writeText(checkedClipboardText(text)),
  readRemote: async (context) => {
    try {
      const raw = await requireSidecar().request<{ text: unknown }>(SIDECAR_METHODS.clipboardWatchRead, { sessionId: context.sessionId }, 5_000);
      clipboardWatchFailures = 0;
      return raw.text === null ? null : checkedClipboardText(raw.text);
    } catch (error) {
      clipboardWatchFailures += 1;
      throw error;
    }
  },
  // 无投屏快捷粘贴：文字由主进程从系统剪贴板读取，再经控制-only 会话写入并触发粘贴。
  writeRemote: async (context, text, paste) => {
    await requireSidecar().request(
      SIDECAR_METHODS.clipboardWatchSet,
      { deviceKey: context.deviceKey, sessionId: context.sessionId, text: checkedClipboardText(text), paste },
      20_000,
    );
  },
  isCurrent: (context) => clipboardWatchSessionId === context.sessionId
    && clipboardWatchDeviceKey === context.deviceKey
    && lastDevicesSnapshot?.activeKey === context.deviceKey
    && sidecar?.isRunning === true,
  // 后台同步不依赖任何窗口：只要设备在线就一直读。
  isFocused: () => true,
  isVisible: () => true,
});

function desiredClipboardWatchDevice(): string | null {
  return clipboardWatchTarget(lastDevicesSnapshot, {
    mirrorActive: activeMirrorContext !== null,
    sidecarRunning: sidecar?.isRunning === true,
    quitting,
  });
}

/**
 * 停掉后台同步；sidecar 侧会话尽力回收，失败不影响本地状态。
 *
 * force 用于「start 请求可能已在 sidecar 建了会话、但本地还没记下 sessionId」的路径：
 * 例如 start 在飞时开始投屏，本地没有会话记录，只靠 hadSession 判断就不会给 sidecar 发 stop，
 * 结果留下一个控制-only 通道（adb 子进程 + 手机端 JAR；后台只读，手动粘贴时才写入）直到下次 start 才被替换回收。
 */
function stopClipboardWatch(force = false): void {
  const hadSession = clipboardWatchSessionId !== null;
  clipboardWatchEpoch += 1;
  clipboardWatchSessionId = null;
  clipboardWatchDeviceKey = null;
  clipboardWatchFailures = 0;
  watchClipboard.stop();
  if (!hadSession && !force) return;
  try {
    void requireSidecar().request(SIDECAR_METHODS.clipboardWatchStop, {}, 5_000).catch(() => undefined);
  } catch {
    /* sidecar 已退出。 */
  }
}

interface ClipboardWatchEnsureOptions {
  /** 手动快捷粘贴等不起退避时，立即尝试（失败仍写退避）。 */
  force?: boolean;
  /** 手动触发时把启动失败抛回调用方，用于显示中文错误。 */
  strict?: boolean;
}

async function ensureClipboardWatch(options: ClipboardWatchEnsureOptions = {}): Promise<string | null> {
  const force = options.force === true;
  const strict = options.strict === true;
  const desired = desiredClipboardWatchDevice();
  if (desired === null) {
    if (clipboardWatchSessionId !== null) stopClipboardWatch();
    return null;
  }
  if (clipboardWatchSessionId !== null) {
    if (clipboardWatchDeviceKey !== desired) {
      stopClipboardWatch();
    } else if (clipboardWatchFailures >= 3) {
      // 连续读失败（拔线/ADB 重连）：重开会话，别让同步静默失效。
      stopClipboardWatch();
      if (!force) {
        clipboardWatchRetryAt = Date.now() + 3_000;
        return null;
      }
    } else {
      return clipboardWatchSessionId;
    }
  }
  if (!force && Date.now() < clipboardWatchRetryAt) return null;
  const epoch = clipboardWatchEpoch;
  const sessionId = randomUUID();
  try {
    await requireSidecar().request(SIDECAR_METHODS.clipboardWatchStart, { deviceKey: desired, sessionId }, 20_000);
    if (epoch !== clipboardWatchEpoch || desiredClipboardWatchDevice() !== desired) {
      // 启动期间开始投屏/切设备：start 请求已经成功，sidecar 侧确实建了会话，
      // 必须强制回收（本地没有 sessionId，普通 stop 不会发请求）。
      stopClipboardWatch(true);
      if (strict) throw new Error("设备已切换，请重新粘贴文字。");
      return null;
    }
    clipboardWatchSessionId = sessionId;
    clipboardWatchDeviceKey = desired;
    clipboardWatchFailures = 0;
    clipboardWatchRetryAt = 0;
    const started = await watchClipboard.startAuto({ deviceKey: desired, sessionId });
    if (!started && clipboardWatchSessionId === sessionId) {
      clipboardWatchRetryAt = Date.now() + 3_000;
      stopClipboardWatch();
      if (strict) throw new Error("Android 剪贴板通道尚未就绪，请稍后重试。");
      return null;
    }
    return clipboardWatchSessionId;
  } catch (error) {
    clipboardWatchSessionId = null;
    clipboardWatchDeviceKey = null;
    clipboardWatchRetryAt = Date.now() + 15_000;
    // 请求超时/响应丢失时 sidecar 可能已经建好会话，尽力回收一次。
    stopClipboardWatch(true);
    console.warn("后台剪贴板同步启动失败：" + describeError(error));
    if (strict) throw error instanceof Error ? error : new Error("Android 剪贴板通道尚未就绪，请稍后重试。");
    return null;
  }
}

/** 触发一次检查（异步排队，不阻塞设备轮询）。 */
function scheduleClipboardWatchCheck(): void {
  clipboardWatchChain = clipboardWatchChain.then(async () => {
    await ensureClipboardWatch();
  }).catch(() => undefined);
}

/** 手动快捷粘贴前按需确保控制-only 会话已就绪；与定时检查共用同一条串行链。 */
async function ensureClipboardWatchForManualPaste(): Promise<string | null> {
  const run = clipboardWatchChain.then(() => ensureClipboardWatch({ force: true, strict: true }));
  clipboardWatchChain = run.then(() => undefined, () => undefined);
  return run;
}

/**
 * 未投屏时的 iPhone 剪贴板常驻会话（仅服务手动粘贴）。
 *
 * 与 Android 的后台双向同步不同：iPhone 会话预热后只做健康确认，绝不在后台读取
 * 手机剪贴板或改写电脑剪贴板；只有用户按 Cmd(Ctrl)+V 才写入文字并触发 Cmd+V。
 * 投屏（含启动中）、切换设备、通道切换、退出应用时立即释放，避免与投屏控制抢会话。
 */
let iosClipboardReadyKey: string | null = null;
let iosClipboardRetryAt = 0;
let iosClipboardBackoffMs = 10_000;
let iosClipboardEpoch = 0;
let iosClipboardEnsureInFlight = 0;
let iosClipboardLastHealthCheckAt = 0;
let iosClipboardChain: Promise<void> = Promise.resolve();
let iosClipboardManualChain: Promise<void> = Promise.resolve();

function desiredIosClipboardDevice(): string | null {
  return iosClipboardTarget(lastDevicesSnapshot, {
    mirrorActive: activeMirrorContext !== null || mirrorStartedAt !== null,
    sidecarRunning: sidecar?.isRunning === true,
    quitting,
  });
}

/** 释放常驻会话；force 用于「本地未记下 ready、但 ensure 可能已在 sidecar 建连」的路径。 */
function stopIosClipboardSession(force = false): void {
  const hadSession = iosClipboardReadyKey !== null;
  const pending = iosClipboardEnsureInFlight > 0;
  iosClipboardEpoch += 1;
  iosClipboardReadyKey = null;
  if (!hadSession && !force && !pending) return;
  if (sidecar === null || !sidecar.isRunning) return;
  void sidecar.request(SIDECAR_METHODS.iosClipboardStop, {}, 5_000).catch(() => undefined);
}

function resetIosClipboardSessionLocal(): void {
  // sidecar 进程已消失，无需向旧进程发 stop；本地代次递增让在飞回调失效，重启后重建。
  iosClipboardEpoch += 1;
  iosClipboardReadyKey = null;
}

async function ensureIosClipboardSession(options: { force?: boolean; strict?: boolean } = {}): Promise<boolean> {
  const force = options.force === true;
  const strict = options.strict === true;
  const desired = desiredIosClipboardDevice();
  if (desired === null) {
    if (iosClipboardReadyKey !== null || iosClipboardEnsureInFlight > 0) stopIosClipboardSession();
    return false;
  }
  if (!force && Date.now() < iosClipboardRetryAt) return false;
  // 已就绪会话只在 15 秒健康检查间隔到期后向 sidecar 确认一次；确认只读 sidecar 内存状态，不访问手机。
  if (!force && iosClipboardReadyKey === desired && Date.now() - iosClipboardLastHealthCheckAt < 15_000) {
    return true;
  }
  const epoch = iosClipboardEpoch;
  iosClipboardEnsureInFlight += 1;
  try {
    const raw = await requireSidecar().request<unknown>(
      SIDECAR_METHODS.iosClipboardEnsure,
      { deviceKey: desired },
      22_000,
    );
    if (epoch !== iosClipboardEpoch || desiredIosClipboardDevice() !== desired) {
      stopIosClipboardSession(true);
      if (strict) {
        throw new Error(
          activeMirrorContext !== null || mirrorStartedAt !== null
            ? "投屏期间请在投屏窗口粘贴文字。"
            : "设备已切换，请重新粘贴文字。",
        );
      }
      return false;
    }
    const record = isRecord(raw) ? raw : {};
    if (record.ready === true) {
      iosClipboardReadyKey = desired;
      iosClipboardLastHealthCheckAt = Date.now();
      iosClipboardRetryAt = 0;
      iosClipboardBackoffMs = 10_000;
      return true;
    }
    iosClipboardReadyKey = null;
    // 未挂开发者镜像、未开开发者模式、iOS<27、手机锁屏或刚投屏结束的 aux 流未释放都会走到这里：
    // 指数退避（20s → 60s 封顶），避免每 3 秒重开一次 CoreDevice 子进程；手动粘贴用 force 绕过。
    iosClipboardBackoffMs = Math.min(Math.max(iosClipboardBackoffMs * 2, 20_000), 60_000);
    iosClipboardRetryAt = Date.now() + iosClipboardBackoffMs;
    if (strict) {
      const message = typeof record.message === "string" && record.message
        ? record.message
        : "iPhone USB 剪贴板尚未就绪，请稍后重试。";
      throw new Error(message);
    }
    return false;
  } catch (error) {
    iosClipboardReadyKey = null;
    iosClipboardBackoffMs = Math.min(Math.max(iosClipboardBackoffMs * 2, 20_000), 60_000);
    iosClipboardRetryAt = Date.now() + iosClipboardBackoffMs;
    if (strict) {
      throw error instanceof Error ? error : new Error("iPhone USB 剪贴板尚未就绪，请稍后重试。");
    }
    return false;
  } finally {
    iosClipboardEnsureInFlight -= 1;
  }
}

function scheduleIosClipboardCheck(): void {
  const desired = desiredIosClipboardDevice();
  if (desired === null) {
    if (iosClipboardReadyKey !== null || iosClipboardEnsureInFlight > 0) stopIosClipboardSession();
    else iosClipboardEpoch += 1;
    return;
  }
  iosClipboardChain = iosClipboardChain.then(() => ensureIosClipboardSession()).then(() => undefined, () => undefined);
}

/** 未投屏 iPhone 粘贴：主进程读系统剪贴板纯文本，确保常驻会话后经 sidecar 写手机并触发 Cmd+V。 */
async function handlePasteToIosWithoutMirror(deviceKey: string): Promise<void> {
  const text = await readSystemClipboardText();
  if (text === null || !text) throw new Error("电脑剪贴板没有可粘贴的纯文本。");
  checkedClipboardText(text);
  if (activeMirrorContext !== null || mirrorStartedAt !== null) throw new Error("投屏期间请在投屏窗口粘贴文字。");
  if (lastDevicesSnapshot?.activeKey !== deviceKey) throw new Error("设备已切换，请重新选择手机。");
  const run = iosClipboardManualChain.then(async () => {
    const ready = await ensureIosClipboardSession({ force: true, strict: true });
    if (!ready) throw new Error("iPhone USB 剪贴板尚未就绪，请稍后重试。");
    if (activeMirrorContext !== null || mirrorStartedAt !== null) throw new Error("投屏期间请在投屏窗口粘贴文字。");
    if (lastDevicesSnapshot?.activeKey !== deviceKey) throw new Error("设备已切换，请重新选择手机。");
    await requireSidecar().request(
      SIDECAR_METHODS.iosClipboardPaste,
      { deviceKey, text, paste: true },
      20_000,
    );
  });
  iosClipboardManualChain = run.then(() => undefined, () => undefined);
  await run;
}
/** 串行化未投屏 HarmonyOS 手动粘贴，避免并发输入打乱焦点内容顺序。 */
let harmonyClipboardManualChain: Promise<void> = Promise.resolve();
/** 校验未投屏 HarmonyOS 手动操作的目标当前仍在线、已授权且处于就绪态。 */
function assertHarmonyDeviceReady(deviceKey: string, action: "粘贴文字" | "截图"): void {
  if (activeMirrorContext !== null || mirrorStartedAt !== null) throw new Error(`投屏期间请在投屏窗口${action}。`);
  const snapshot = lastDevicesSnapshot;
  if (snapshot === null || snapshot.activeKey !== deviceKey) throw new Error("设备已切换，请重新选择手机。");
  const device = snapshot.devices.find((item) => item.key === deviceKey);
  if (device === undefined) throw new Error("该设备已经断开，请刷新设备列表。");
  if (device.kind !== "harmony") throw new Error("当前设备不是 HarmonyOS 设备。");
  const detail = device.detail;
  const detailLower = detail.toLowerCase();
  if (detail.includes("未授权") || detail.includes("等待 USB 调试授权") || detailLower.includes("unauthorized")) {
    throw new Error("请解锁鸿蒙设备，并在开发者选项中允许 USB 调试授权。");
  }
  if (detail.includes("离线") || detailLower.includes("offline")) {
    throw new Error("鸿蒙设备当前离线，请重新连接后重试。");
  }
  if (detailLower.includes("hdc ") && !detailLower.includes("hdc usb 调试已连接")) {
    throw new Error("鸿蒙设备当前不可用，请重新连接并解锁设备后重试。");
  }
}
/** 未投屏 HarmonyOS 手动粘贴：只由主进程读系统剪贴板纯文本并交给 sidecar 注入。 */
async function handlePasteToHarmonyWithoutMirror(deviceKey: string): Promise<void> {
  const text = await readSystemClipboardText();
  if (text === null || !text) throw new Error("电脑剪贴板没有可粘贴的纯文本。");
  checkedClipboardText(text);
  assertHarmonyDeviceReady(deviceKey, "粘贴文字");
  const run = harmonyClipboardManualChain.then(async () => {
    assertHarmonyDeviceReady(deviceKey, "粘贴文字");
    await requireSidecar().request(
      SIDECAR_METHODS.harmonyClipboardPaste,
      { deviceKey, text },
      50_000,
    );
  });
  harmonyClipboardManualChain = run.then(() => undefined, () => undefined);
  await run;
}
/** 已按哪组画面尺寸调整过投屏窗口；避免每次状态轮询都跟用户手动缩放打架。 */
let mirrorWindowStreamKey: string | null = null;
/**
 * 投屏窗口的界面状态：Dock 是否收起、设置页是否打开、共窗脚本面板是否可见/已挂载。
 * 脚本面板与 Dock 一样占用窗口宽度；面板打开过之后保持挂载，收起面板不会停止运行中的脚本。
 */
interface MirrorChromeInternalState extends MirrorChromeState {
  automationPanelOpen: boolean;
  automationPanelMounted: boolean;
}
function createDefaultMirrorChromeState(): MirrorChromeInternalState {
  return { dockCollapsed: false, settingsOpen: false, automationPanelOpen: false, automationPanelMounted: false };
}
let mirrorChromeState: MirrorChromeInternalState = createDefaultMirrorChromeState();
/**
 * macOS 投屏窗口自定义顶栏拖动：投屏渲染层只通知开始/结束，主进程按系统光标
 * 移动窗口（统计用 DIP，跨屏同一坐标系）。不再依赖 -webkit-app-region: drag。
 */
interface MirrorWindowDragState {
  window: BrowserWindow;
  startCursorX: number;
  startCursorY: number;
  startX: number;
  startY: number;
  width: number;
  height: number;
  timer: ReturnType<typeof setInterval>;
}
let mirrorWindowDrag: MirrorWindowDragState | null = null;
const MIRROR_WINDOW_DRAG_INTERVAL_MS = 16;
/** 横向至少保留可见的宽度：拖到屏幕边缘时仍能抓住顶栏左侧品牌区。 */
const MIRROR_WINDOW_DRAG_KEEP_VISIBLE_WIDTH = 160;
const mirrorTrackpad = new MacosTrackpadFilter(process.platform, () => {
  const packaged = path.join(DESKTOP_ROOT, "native", "pmd-trackpad-filter.node");
  const development = path.join(DESKTOP_ROOT, "build", "native", "pmd-trackpad-filter.node");
  return require(existsSync(packaged) ? packaged : development);
});
let mirrorTrackpadStatsKey = "";
/** 最近一次拿到的手机画面尺寸；界面状态变化时用它重新贴合窗口。 */
let mirrorStreamSize: { width: number; height: number } | null = null;
/** 投屏首帧耗时：start 请求发起时记起点，第一次在 status 里看到 frames>0 时写一行。 */
let mirrorStartedAt: number | null = null;
let mirrorFirstFrameLogged = false;
/** 当前投屏会话的性能汇总；null 既表示没有会话，也用作 mirror-summary 的防重复标记。 */
let mirrorTrace: MirrorSessionTrace | null = null;
/** 投屏窗口的关闭来源：渲染层请求关闭、加载失败或用户直接关闭窗口。 */
let mirrorWindowCloseReason: "user" | "ipc" | "load-failed" = "user";
let automationState: AutomationState = createIdleAutomationState();
let automationCloseApproved = false;
/** 已确认停止共窗脚本并关闭投屏窗口时放行 close；用户取消确认时保持 false。 */
let mirrorWindowCloseApproved = false;
let automationFallbackSeq = 0;
let lastDevicesSnapshot: DevicesSnapshot | null = null;
/** 最近一次真实媒体列表，仅用于上传日志前替换媒体文件名。 */
let lastMediaSnapshot: MediaSnapshot | null = null;
/** 传输文字同一时间只处理一个请求，避免连点造成并发写剪贴板或跨设备串台。 */
let deviceTextRequestInFlight = false;
let logUploadInFlight = false;
/** 更新包同一时间只下载一次，避免重复下载和并发写同一文件。 */
let updateDownloadInFlight: Promise<UpdateDownloadResult> | null = null;
let videoCopyInFlight = false;
let screenCaptureInFlight = false;
let deviceSelectionEpoch = 0;
/** APK 或鸿蒙安装包是否处于进行中（由 sidecar 事件驱动，进程中断时兜底为失败）。 */
let apkInstallActive = false;
let apkInstallKind: "android" | "harmony" = "android";
/** iOS 应用安装是否处于进行中；事件同样由 sidecar 驱动。 */
let iosAppInstallActive = false;
/** 正在等待设备确认/启动 sidecar 的窗口，防止两个 IPC 在 await 期间同时通过检查。 */
let iosAppInstallStarting = false;
/** 当前 iOS 安装的不透明标识；事件带上它，渲染层据此过滤旧安装。 */
let iosAppInstallId: string | null = null;

// ---------- 通用工具 ----------

function trimOrDefault(value: string | undefined, fallback: string): string {
  if (typeof value !== "string") return fallback;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : fallback;
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, milliseconds);
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 错误转成简短文案；只用于日志与自检产物，长度有界。 */
function describeError(error: unknown): string {
  if (error instanceof Error) {
    const message = error.message.replace(/\s+/g, " ").trim();
    return (message.length > 0 ? message : error.name).slice(0, 400);
  }
  if (typeof error === "string") return error.replace(/\s+/g, " ").trim().slice(0, 400);
  return "未知错误";
}

/** 面向渲染层的中文错误；非中文底层错误统一替换为 fallback。 */
function toChineseError(error: unknown, fallback: string): Error {
  const rawMessage = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  const message = rawMessage.replace(/\s+/g, " ").trim();
  if (message.length === 0 || !/[\u4e00-\u9fff]/.test(message)) return new Error(fallback);
  return new Error(message.slice(0, 300));
}

async function invokeWithChineseError<T>(fallback: string, action: () => Promise<T>): Promise<T> {
  try {
    return await action();
  } catch (error) {
    throw toChineseError(error, fallback);
  }
}

/**
 * 内置 Apple USB 驱动包只随 Windows 安装包分发（打包脚本放进
 * resources/apple-usb-driver）。开发态没有该目录，返回 null，设置页据此
 * 显示「仅安装版提供」，而不是给出一个不存在的路径。
 */
function resolveAppleUsbDriverPath(): string | null {
  if (!app.isPackaged) return null;
  const driverDir = path.join(process.resourcesPath, "apple-usb-driver");
  return existsSync(driverDir) ? driverDir : null;
}

function buildEnvironmentInfo(): EnvironmentInfo {
  return {
    appVersion: app.getVersion(),
    electronVersion: process.versions.electron ?? "unknown",
    platform: process.platform,
    arch: process.arch,
    python: PYTHON_COMMAND,
    sidecarProtocol: DESKTOP_PROTOCOL_VERSION,
    automationSuffixes: automationScriptSuffixes(),
    appleUsbDriverPath: resolveAppleUsbDriverPath(),
    selfCheck: IS_SELF_CHECK,
  };
}

// ---------- 启动环境 ----------

/**
 * 尽早重定向 userData / sessionData / crashDumps 到 artifacts/app-data。
 * Electron 在沙箱或受限目录下会写不了默认用户目录，必须先于 ready 设置。
 */
function prepareAppEnvironment(): void {
  mkdirSync(APP_DATA_DIR, { recursive: true });
  mkdirSync(LOGS_DIR, { recursive: true });
  mkdirSync(CRASH_DUMPS_DIR, { recursive: true });
  app.setName(APP_TITLE);
  app.setPath("userData", APP_DATA_DIR);
  app.setPath("sessionData", APP_DATA_DIR);
  app.setPath("crashDumps", CRASH_DUMPS_DIR);
  if (process.platform === "win32") app.setAppUserModelId("com.phone-media.desktop");
  if (IS_SELF_CHECK) app.disableHardwareAcceleration();
}

// ---------- 安全加固 ----------

function installSecurityGuards(): void {
  app.on("web-contents-created", (_event, contents) => {
    // 禁止页面打开新窗口或跳转到外部地址。
    contents.setWindowOpenHandler(() => ({ action: "deny" }));
    contents.on("will-navigate", (event) => {
      event.preventDefault();
    });
    contents.on("will-attach-webview", (event) => {
      event.preventDefault();
    });
  });
}

function installSessionHardening(): void {
  const defaultSession = session.defaultSession;
  defaultSession.setPermissionRequestHandler((_webContents, _permission, callback) => callback(false));
  defaultSession.setPermissionCheckHandler(() => false);
}

function installMenus(): void {
  const template: MenuItemConstructorOptions[] = [];
  if (process.platform === "darwin") {
    template.push({ role: "appMenu" }, { role: "editMenu" });
  }
  Menu.setApplicationMenu(template.length > 0 ? Menu.buildFromTemplate(template) : null);
}

// ---------- 窗口 ----------

/** Windows 打包版把 PNG 图标放在 resources/app/icon.png；macOS 用 .icns，不需要该选项。 */
function windowIconOptions(): { icon?: string } {
  if (process.platform !== "win32") return {};
  const iconPath = path.join(DESKTOP_ROOT, "icon.png");
  return existsSync(iconPath) ? { icon: iconPath } : {};
}

const WINDOW_WORK_AREA_MARGIN = 24;

/** Windows 没有应用菜单，用 Ctrl+Q 对齐 macOS 的 ⌘Q；每个窗口都要注册。 */
function installWindowsCtrlQShortcut(window: BrowserWindow): void {
  if (process.platform !== "win32") return;
  // Windows 没有应用菜单，用 Ctrl+Q 对齐 macOS 的 ⌘Q；Ctrl+W 等其它组合保持
  // Chromium 默认行为，避免误关窗口。投屏隐藏首页时主窗口不在前台，因此每个
  // 窗口都要注册。
  window.webContents.on("before-input-event", (event, input) => {
    if (input.type !== "keyDown" || !input.control || input.alt || input.shift || input.meta) return;
    if (input.key.toLowerCase() !== "q") return;
    event.preventDefault();
    void shutdownAndExit(0);
  });
}

/**
 * 把有边框窗口夹回当前显示器工作区。
 *
 * macOS 的 hiddenInset 外框≈内容；Windows 使用系统边框，若只按 1280×820 创建，
 * 在 1366×768 或 150% 缩放下底部会超出工作区。创建后按工作区减去安全边距
 * 收缩并平移，避免首屏内容/提示落在屏幕外。
 */
function clampWindowToWorkArea(window: BrowserWindow): void {
  if (window.isDestroyed() || window.isFullScreen() || window.isMaximized()) return;
  const display = screen.getDisplayMatching(window.getBounds());
  const bounds = window.getBounds();
  const maxWidth = Math.max(320, display.workArea.width - WINDOW_WORK_AREA_MARGIN * 2);
  const maxHeight = Math.max(240, display.workArea.height - WINDOW_WORK_AREA_MARGIN * 2);
  // Electron 会按最小尺寸把 setBounds 抬回去。只有最小窗口连工作区都放不下时
  // 才放宽最小尺寸；否则优先保留用户/默认最小高度，宁愿牺牲 24px 边距。
  let [minWidth, minHeight] = window.getMinimumSize();
  if (minWidth > display.workArea.width || minHeight > display.workArea.height) {
    window.setMinimumSize(Math.min(minWidth, maxWidth), Math.min(minHeight, maxHeight));
    [minWidth, minHeight] = window.getMinimumSize();
  }
  const width = Math.min(
    Math.max(bounds.width, minWidth),
    Math.max(minWidth, maxWidth),
  );
  const height = Math.min(
    Math.max(bounds.height, minHeight),
    Math.max(minHeight, maxHeight),
  );
  const x = Math.min(
    Math.max(bounds.x, display.workArea.x),
    Math.max(display.workArea.x, display.workArea.x + display.workArea.width - width),
  );
  const y = Math.min(
    Math.max(bounds.y, display.workArea.y),
    Math.max(display.workArea.y, display.workArea.y + display.workArea.height - height),
  );
  if (width !== bounds.width || height !== bounds.height || x !== bounds.x || y !== bounds.y) {
    window.setBounds({ x, y, width, height });
  }
}

function createMainWindow(): BrowserWindow {
  const isMac = process.platform === "darwin";
  // 开发态与自检保留 DevTools；打包后的生产运行禁用。
  const allowDevTools = IS_SELF_CHECK || !app.isPackaged;
  const window = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 980,
    minHeight: 640,
    // 与 macOS 一样按内容尺寸创建：Windows 有系统边框，不能用外框尺寸冒充内容。
    useContentSize: true,
    show: false,
    title: APP_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    /* 52px 顶栏：红黄绿圆心对齐栏中线（原生按钮高约 13.5px，y=19 时圆心 25.75）。 */
    trafficLightPosition: isMac ? { x: 18, y: 19 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
    },
  });
  window.once("ready-to-show", () => {
    logPerformance("window-shown");
    clampWindowToWorkArea(window);
    if (!window.isDestroyed() && !window.isVisible()) window.show();
  });
  installWindowsCtrlQShortcut(window);
  window.on("close", (event) => {
    // 主窗口关闭即退出整个应用（含自动化控制台与在运行的脚本）；
    // 自检模式保留原有 window-all-closed 失败判定路径。
    if (quitting || IS_SELF_CHECK) return;
    event.preventDefault();
    void shutdownAndExit(0);
  });
  window.on("closed", () => {
    if (mainWindow === window) mainWindow = null;
  });
  installWindowDiagnostics(window, allowDevTools);
  trustRendererWindow(window);
  return window;
}

function installWindowDiagnostics(window: BrowserWindow, allowDevTools: boolean): void {
  if (!allowDevTools) {
    window.webContents.on("devtools-opened", () => {
      window.webContents.closeDevTools();
    });
  }
  window.webContents.on("did-fail-load", (_event, errorCode, errorDescription) => {
    console.error("界面加载失败（" + String(errorCode) + "）：" + errorDescription);
  });
  window.webContents.on("render-process-gone", (_event, details) => {
    console.error("界面进程异常退出：" + details.reason);
    if (IS_SELF_CHECK && !selfCheckSettled) {
      selfCheckReport.ok = false;
      selfCheckReport.error = "界面进程异常退出：" + details.reason;
      void settleSelfCheck(1);
    }
  });
}

/** 给 URL 追加查询参数（开发态热更新地址使用）。 */
function appendQuery(url: string, query: Record<string, string>): string {
  const params = new URLSearchParams(query).toString();
  if (params.length === 0) return url;
  return url + (url.includes("?") ? "&" : "?") + params;
}

/**
 * 加载渲染层：优先 PMD_RENDERER_URL（开发热更新），否则 dist/index.html。
 * query 用于同一份单页构建区分主窗口与自动化控制台。
 */
async function loadRenderer(window: BrowserWindow, query?: Record<string, string>): Promise<void> {
  const devUrl = trimOrDefault(process.env.PMD_RENDERER_URL, "");
  if (devUrl.length > 0 && !app.isPackaged) {
    await window.loadURL(query === undefined ? devUrl : appendQuery(devUrl, query));
    return;
  }
  if (!existsSync(RENDERER_INDEX_PATH)) {
    throw new Error("未找到前端构建产物 desktop/dist/index.html，请先执行 npm run build:renderer。");
  }
  if (query === undefined) {
    await window.loadFile(RENDERER_INDEX_PATH);
    return;
  }
  await window.loadFile(RENDERER_INDEX_PATH, { query });
}

/**
 * 打开投屏时把首页让出来：只隐藏不销毁，关闭投屏后原样回到前台。
 * 返回是否真的隐藏了首页，并记下这次投屏隐藏过，供关闭时决定是否恢复。
 */
function hideMainWindowForMirror(): boolean {
  if (mainWindow === null || mainWindow.isDestroyed() || !mainWindow.isVisible()) return false;
  mainWindow.hide();
  mirrorHidMainWindow = true;
  return true;
}

function focusMainWindow(): void {
  if (mainWindow === null || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

// ---------- sidecar ----------

function createSidecarClient(): SidecarClient {
  return new SidecarClient({
    pythonPath: PYTHON_COMMAND,
    scriptPath: SIDECAR_SCRIPT_PATH,
    workingDirectory: REPOSITORY_ROOT,
    pathPrefix: RUNTIME_CONFIG.pathDirs,
    stderrLogPath: path.join(LOGS_DIR, "sidecar.log"),
    // 诊断信息走 stderr，保证 --self-check 的标准输出只有 OK/FAIL 标记行。
    onLog: (message: string) => console.error(message),
    // 只把投屏相关的 stderr 行复制进 mirror.log；启动/设备日志仍留在 sidecar.log，避免重复膨胀。
    onStderrLine: (line: string) => {
      if (line.startsWith("[mirror]") || line.startsWith("[sidecar] mirror")) {
        writeMirrorText("sidecar", line);
      }
    },
    onEvent: (frame: SidecarEventFrame) => handleSidecarEvent(frame),
    onProcessGone: (detail: string) => handleSidecarProcessGone(detail),
  });
}

function ensureSidecar(): SidecarClient {
  if (sidecar === null) sidecar = createSidecarClient();
  if (!existsSync(SIDECAR_SCRIPT_PATH)) {
    console.error("未找到 Python sidecar 脚本：desktop/python/sidecar.py。");
  }
  sidecar.start();
  return sidecar;
}

function requireSidecar(): SidecarClient {
  if (sidecar === null) throw new Error("设备服务尚未启动，请稍后重试。");
  return sidecar;
}

// ---------- 用户显式开启的本机 MCP ----------

function mcpOffState(): McpState {
  return { supported: isMcpPlatformSupported(process.platform), enabled: false, phase: "off", busy: false,
    url: null, error: null };
}

function mcpModule(): typeof import("./mcp-server") {
  // 默认关闭时不加载 SDK/Schema，也不创建 HTTP 监听或额外手机连接。
  return require("./mcp-server") as typeof import("./mcp-server");
}

function mcpError(code: string): Error { return new (mcpModule().McpUserError)(code); }

async function requestMcpSidecar(method: string, params: Record<string, unknown>, timeout = 15_000): Promise<Record<string, unknown>> {
  let raw: unknown;
  try { raw = await requireSidecar().request(method, params, timeout); }
  catch {
    logPerformance("mcp.sidecar", "method=" + method + " error=internal_error");
    throw mcpError("internal_error");
  }
  if (!isRecord(raw)) throw mcpError("internal_error");
  if (typeof raw.errorCode === "string") {
    // 只记录固定错误码与 RPC 方法，不写设备 ID、画面或识别文字。
    logPerformance("mcp.sidecar", "method=" + method + " error=" + raw.errorCode);
    throw mcpError(raw.errorCode);
  }
  return raw;
}

function mcpMirrorContext(): MirrorSessionInfo {
  const context = activeMirrorContext;
  if (context === null || context.transport !== "h264" || !isMcpPlatformSupported(process.platform)
      || mirrorWindow === null || mirrorWindow.isDestroyed()) throw mcpError("mirror_unavailable");
  if (context.deviceKind === "android" && !isAndroidScrcpySession(context, activeMirrorControl)) {
    throw mcpError("mirror_unavailable");
  }
  if (lastDevicesSnapshot?.activeKey !== context.deviceKey) throw mcpError("device_changed");
  if (context.deviceKind === "iphone" && (iosMcpAllowed === null || iosMcpAllowed.sessionId !== context.sessionId
      || iosMcpAllowed.deviceKey !== context.deviceKey)) throw mcpError("ios_control_required");
  return context;
}

async function handleMirrorIosMcpPolicy(value: unknown): Promise<void> {
  const record = expectRecord(value, "iPhone 投屏控制策略不正确。");
  const context = activeMirrorContext;
  if (!isMcpPlatformSupported(process.platform) || context?.deviceKind !== "iphone" || context.transport !== "h264"
      || record.deviceKey !== context.deviceKey || record.sessionId !== context.sessionId
      || typeof record.allowed !== "boolean") throw new Error("iPhone 投屏会话已变化。");
  const revision = ++iosMcpPolicyRevision;
  if (!record.allowed) {
    iosMcpAllowed = null;
    mcpService?.abortActive();
  }
  const result = await requireSidecar().request(SIDECAR_METHODS.mcpIosPolicy, {
    sessionId: context.sessionId, deviceKey: context.deviceKey, allowed: record.allowed, revision,
  }, 5_000);
  if (!isRecord(result) || result.ok !== true) throw new Error("无法同步 iPhone 投屏控制开关。");
  if (record.allowed && revision === iosMcpPolicyRevision && context === activeMirrorContext) {
    iosMcpAllowed = { sessionId: context.sessionId, deviceKey: context.deviceKey };
  }
}

const MAX_OCR_ITEMS = 200;
const MAX_OCR_TEXT_CHARS = 2000;
const MAX_OCR_RESULT_BYTES = 512 * 1024;
const MAX_OCR_STDOUT_BYTES = 768 * 1024;
const OCR_HELPER_TIMEOUT_MS = 35_000;
const OCR_TEMP_PREFIX = "pmd-ocr-";
const OCR_TEMP_MAX_AGE_MS = 60 * 60 * 1000;

/** 安装包内 helper 位于 Resources/app/native；开发态位于 desktop/native（Windows 源文件在 native/windows）。 */
function resolveOcrHelperPath(): string | null {
  return ocrHelperCandidates(process.platform, DESKTOP_ROOT).find((candidate) => existsSync(candidate)) ?? null;
}

function ocrBox(value: unknown, width: number, height: number, normalized: boolean): McpOcrItem["box"] {
  if (!isRecord(value)) throw mcpError("ocr_failed");
  const { x, y, w, h } = value;
  if ([x, y, w, h].some((part) => typeof part !== "number" || !Number.isFinite(part))) throw mcpError("ocr_failed");
  const box = { x: x as number, y: y as number, w: w as number, h: h as number };
  if (box.x < 0 || box.y < 0 || box.w < 0 || box.h < 0) throw mcpError("ocr_failed");
  if (normalized) {
    if (box.x + box.w > 1.000001 || box.y + box.h > 1.000001 || box.x > 1 || box.y > 1) throw mcpError("ocr_failed");
  } else if (!Number.isInteger(box.x) || !Number.isInteger(box.y) || !Number.isInteger(box.w) || !Number.isInteger(box.h)
      || box.x + box.w > width || box.y + box.h > height) {
    throw mcpError("ocr_failed");
  }
  return box;
}

function parseOcrHelperOutput(stdout: string, width: number, height: number): { items: McpOcrItem[]; elapsedMs: number } {
  let raw: unknown;
  try { raw = JSON.parse(stdout); } catch { throw mcpError("ocr_failed"); }
  if (!isRecord(raw) || raw.width !== width || raw.height !== height
      || typeof raw.elapsedMs !== "number" || !Number.isInteger(raw.elapsedMs) || raw.elapsedMs < 0
      || !Array.isArray(raw.items)) throw mcpError("ocr_failed");
  if (raw.items.length > MAX_OCR_ITEMS) throw mcpError("ocr_too_large");
  const items: McpOcrItem[] = raw.items.map((value: unknown) => {
    if (!isRecord(value) || typeof value.text !== "string" || value.text.length === 0 || value.text.length > MAX_OCR_TEXT_CHARS
        || typeof value.confidence !== "number" || !Number.isFinite(value.confidence)
        || value.confidence < 0 || value.confidence > 1) throw mcpError("ocr_failed");
    return {
      text: value.text,
      confidence: value.confidence,
      box: ocrBox(value.box, width, height, false),
      normalized: ocrBox(value.normalized, width, height, true),
    };
  });
  const result = { items, elapsedMs: raw.elapsedMs };
  if (Buffer.byteLength(JSON.stringify(result)) > MAX_OCR_RESULT_BYTES) throw mcpError("ocr_too_large");
  return result;
}

/** 运行 helper 子进程并收集有界 stdout；macOS 传 stdin，Windows 传临时文件路径。 */
function runOcrHelperProcess(command: string, args: string[], payload: Buffer | null, signal: AbortSignal): Promise<string> {
  if (signal.aborted) return Promise.reject(mcpError("cancelled"));
  return new Promise((resolve, reject) => {
    let settled = false;
    let stdout = Buffer.alloc(0);
    let timer: NodeJS.Timeout | null = null;
    const child = spawn(command, args, { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    const finish = (action: () => void): void => {
      if (settled) return;
      settled = true;
      if (timer !== null) clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      action();
    };
    const onAbort = (): void => {
      child.kill("SIGKILL");
      finish(() => reject(mcpError("cancelled")));
    };
    signal.addEventListener("abort", onAbort, { once: true });
    timer = setTimeout(() => {
      child.kill("SIGKILL");
      finish(() => reject(mcpError("ocr_timeout")));
    }, OCR_HELPER_TIMEOUT_MS);
    timer.unref();
    child.on("error", (error: NodeJS.ErrnoException) => {
      finish(() => reject(mcpError(error.code === "ENOENT" ? "ocr_unavailable" : "ocr_failed")));
    });
    child.stdout?.on("data", (chunk: Buffer) => {
      if (stdout.length + chunk.length > MAX_OCR_STDOUT_BYTES) {
        child.kill("SIGKILL");
        finish(() => reject(mcpError("ocr_too_large")));
        return;
      }
      stdout = Buffer.concat([stdout, chunk]);
    });
    // helper 的 stderr 只用于诊断；不读取、不记录，避免把识别内容带进日志。
    child.stderr?.resume();
    child.stdin?.on("error", () => undefined);
    child.on("close", (code) => {
      if (settled) return;
      if (code !== 0) {
        // Windows helper 用 exit 4 表示 WinRT OCR 不可用或缺少简体中文语言包。
        const failure = process.platform === "win32" && code === 4 ? "ocr_language_missing" : "ocr_failed";
        finish(() => reject(mcpError(failure)));
        return;
      }
      finish(() => resolve(stdout.toString("utf8")));
    });
    if (payload === null) child.stdin?.end();
    else child.stdin?.end(payload);
  });
}

/** 清理崩溃/强杀遗留的 OCR 临时目录；只处理 1 小时前的 pmd-ocr-*，不碰正在使用的目录。 */
async function sweepOcrTempDirectories(): Promise<void> {
  let entries: string[];
  try {
    entries = await fsPromises.readdir(os.tmpdir());
  } catch {
    return;
  }
  let removed = 0;
  for (const name of entries) {
    if (!name.startsWith(OCR_TEMP_PREFIX)) continue;
    const directory = path.join(os.tmpdir(), name);
    try {
      const stat = await fsPromises.lstat(directory);
      if (!stat.isDirectory() || Date.now() - stat.mtimeMs < OCR_TEMP_MAX_AGE_MS) continue;
      await fsPromises.rm(directory, { recursive: true, force: true });
      removed += 1;
    } catch {
      // 其他进程可能正在使用；下次 OCR 再清。
    }
  }
  if (removed > 0) logPerformance("mcp.ocr", "temp sweep removed=" + removed);
}

/** Windows：PNG 写入主进程临时文件，交给 PowerShell helper；finally 删除，避免残留截图。 */
async function runWindowsOcrHelper(helper: string, png: Buffer, mode: McpOcrMode, signal: AbortSignal): Promise<string> {
  await sweepOcrTempDirectories();
  const directory = await fsPromises.mkdtemp(path.join(os.tmpdir(), OCR_TEMP_PREFIX));
  try {
    const imagePath = path.join(directory, "capture.png");
    await fsPromises.writeFile(imagePath, png, { mode: 0o600, flag: "wx" });
    return await runOcrHelperProcess("powershell.exe", windowsOcrHelperArgs(helper, imagePath, mode), null, signal);
  } finally {
    // Windows 上 PowerShell 被强杀后可能短暂占用文件句柄，重试删除，避免残留截图。
    let removed = false;
    for (let attempt = 0; attempt < 5 && !removed; attempt += 1) {
      try { await fsPromises.rm(directory, { recursive: true, force: true }); removed = true; }
      catch { await new Promise((resolve) => setTimeout(resolve, 100)); }
    }
    if (!removed) logPerformance("mcp.ocr", "temp cleanup failed");
  }
}

async function runOcrHelper(png: Buffer, mode: McpOcrMode, signal: AbortSignal): Promise<{ items: McpOcrItem[]; elapsedMs: number }> {
  if (signal.aborted) throw mcpError("cancelled");
  const helper = resolveOcrHelperPath();
  if (helper === null) throw mcpError("ocr_unavailable");
  const stdout = process.platform === "win32"
    ? await runWindowsOcrHelper(helper, png, mode, signal)
    : await runOcrHelperProcess(helper, mode === "fast" ? ["--fast"] : [], png, signal);
  return parseOcrHelperOutput(stdout, png.readUInt32BE(16), png.readUInt32BE(20));
}

/** Windows 不支持/无意义 O_NOFOLLOW/O_NONBLOCK；POSIX 保持两者，避免跟随符号链接并阻塞打开。 */
function privateReadFlags(): number {
  return process.platform === "win32"
    ? fsConstants.O_RDONLY
    : fsConstants.O_RDONLY | fsConstants.O_NOFOLLOW | fsConstants.O_NONBLOCK;
}

async function readMcpPng(filePath: string, expectedSize: number): Promise<Buffer> {
  const file = await fsPromises.open(filePath, privateReadFlags());
  try {
    const stat = await file.stat();
    if (!stat.isFile() || !isPrivateFileMode(stat.mode, process.platform)) throw mcpError("invalid_image");
    if (stat.size <= 0 || stat.size > MAX_SCREENSHOT_BYTES || stat.size !== expectedSize) throw mcpError("too_large");
    const png = Buffer.alloc(stat.size);
    let offset = 0;
    while (offset < png.length) {
      const part = await file.read(png, offset, png.length - offset, offset);
      if (part.bytesRead === 0) throw mcpError("invalid_image");
      offset += part.bytesRead;
    }
    if ((await file.read(Buffer.alloc(1), 0, 1, png.length)).bytesRead !== 0) throw mcpError("too_large");
    return png;
  } finally { await file.close(); }
}

interface CapturedMirrorPng {
  metadata: McpScreenshotMetadata;
  png: Buffer;
}

/** 截图并读回 PNG；释放临时预览令牌，但保留 sidecar 中供 phone_interact 使用的 captureId。 */
async function captureMirrorPng(grant: string, operationId: string, signal: AbortSignal): Promise<CapturedMirrorPng> {
  const context = mcpMirrorContext();
  const raw = await requestMcpSidecar(SIDECAR_METHODS.mcpCapture,
    { grant, operationId, sessionId: context.sessionId, deviceKey: context.deviceKey }, 25_000);
  try {
    if (signal.aborted) throw mcpError("cancelled");
    const capture = normalizeScreenCaptureResult(raw);
    if (!isPreviewToken(raw.captureId) || typeof raw.rotation !== "number" || ![0, 90, 180, 270].includes(raw.rotation)
        || typeof raw.capturedAt !== "string" || !Number.isFinite(Date.parse(raw.capturedAt)) || raw.expiresInMs !== 60_000) {
      throw mcpError("invalid_image");
    }
    const png = await readMcpPng(capture.path, capture.size);
    if (png.length < 33 || png.subarray(0, 8).toString("hex") !== "89504e470d0a1a0a"
        || png.readUInt32BE(16) !== capture.width || png.readUInt32BE(20) !== capture.height) throw mcpError("invalid_image");
    const current = mcpMirrorContext();
    if (signal.aborted || current.sessionId !== context.sessionId || current.deviceKey !== context.deviceKey) throw mcpError("cancelled");
    return {
      metadata: { captureId: raw.captureId, width: capture.width, height: capture.height,
        capturedAt: raw.capturedAt, rotation: raw.rotation, expiresInMs: 60_000 },
      png,
    };
  } finally {
    if (isPreviewToken(raw.token)) await releaseSidecarPreviewToken(raw.token);
  }
}

const mcpBackend: McpBackend = {
  configure: async (grant) => {
    if (grant === null && (sidecar === null || !sidecar.isRunning)) return;
    await requestMcpSidecar(SIDECAR_METHODS.mcpConfigure, { grant }, 5_000);
  },
  cancel: async (grant, operationId) => {
    if (sidecar === null || !sidecar.isRunning) return;
    await requestMcpSidecar(SIDECAR_METHODS.mcpCancel, { grant, operationId }, 3_000);
  },
  screenshot: async (grant, operationId, signal): Promise<McpScreenshot> => {
    const { metadata, png } = await captureMirrorPng(grant, operationId, signal);
    return { ...metadata, data: png.toString("base64") };
  },
  ocr: async (grant, operationId, mode, signal): Promise<McpOcrResult> => {
    const { metadata, png } = await captureMirrorPng(grant, operationId, signal);
    // 只记录平台、模式、字节数、耗时与固定错误码；不记录识别文字或图片。
    logPerformance("mcp.ocr", "start platform=" + process.platform + " mode=" + mode + " bytes=" + png.length);
    try {
      const result = await runOcrHelper(png, mode, signal);
      logPerformance("mcp.ocr", "done elapsedMs=" + result.elapsedMs + " items=" + result.items.length);
      return { ...metadata, ...result };
    } catch (error) {
      const code = (error as { code?: unknown }).code;
      logPerformance("mcp.ocr", "error code=" + (typeof code === "string" ? code : "ocr_failed"));
      throw error;
    }
  },
  interact: async (grant, operationId, event, signal): Promise<McpInteractionResult> => {
    const context = mcpMirrorContext();
    if (signal.aborted) throw mcpError("cancelled");
    const raw = await requestMcpSidecar(SIDECAR_METHODS.mcpInteract, { grant, operationId, event }, 8_000);
    const current = mcpMirrorContext();
    if (signal.aborted || current.sessionId !== context.sessionId || current.deviceKey !== context.deviceKey) throw mcpError("cancelled");
    if (raw.completed !== true || raw.captureId !== event.captureId || raw.action !== event.action || typeof raw.verification !== "string") {
      throw mcpError("internal_error");
    }
    return { completed: true, captureId: event.captureId, action: event.action, verification: raw.verification };
  },
};

function getMcpService(): PhoneMcpService {
  if (mcpService === null) {
    mcpService = new (mcpModule().PhoneMcpService)({
      platform: process.platform, version: app.getVersion(),
      settingsPath: path.join(APP_DATA_DIR, "mcp.json"), backend: mcpBackend,
      onState: (state) => {
        for (const window of [mainWindow, mirrorWindow]) {
          if (window !== null && !window.isDestroyed()) window.webContents.send(IPC.mcpState, state);
        }
      },
    });
  }
  return mcpService;
}

async function restoreMcpService(): Promise<void> {
  if (!isMcpPlatformSupported(process.platform) || IS_SELF_CHECK) return;
  // 无配置/默认关闭的启动路径只读一个小文件，不加载 MCP 运行时。
  try {
    const file = await fsPromises.open(path.join(APP_DATA_DIR, "mcp.json"), privateReadFlags());
    let raw: unknown;
    try {
      const stat = await file.stat();
      if (!stat.isFile() || stat.size > 4096 || !isPrivateFileMode(stat.mode, process.platform)) return;
      raw = JSON.parse(await file.readFile("utf8"));
    } finally { await file.close(); }
    if (isRecord(raw) && raw.scope === MCP_CONSENT_SCOPE && raw.enabled === true) await getMcpService().restore();
  } catch { /* 配置损坏或不存在时保持关闭，不影响主应用启动。 */ }
}

function assertMcpSettingsSender(event: IpcMainInvokeEvent): void {
  if (event.sender !== mainWindow?.webContents && event.sender !== mirrorWindow?.webContents) {
    throw new Error("只有应用设置页可以管理 MCP。");
  }
}

async function copyMcpConfig(): Promise<{ ok: boolean }> {
  const config = mcpService?.connectionConfig();
  if (!config) throw new Error("请先开启 MCP。");
  await clipboard.writeText(JSON.stringify({ mcpServers: { phone_media: {
    url: config.url, headers: { Authorization: "Bearer " + config.token },
  } } }, null, 2));
  return { ok: true };
}

// ---------- 参数校验与结果规范化 ----------

function expectRecord(value: unknown, message: string): Record<string, unknown> {
  if (!isRecord(value)) throw new Error(message);
  return value;
}

function expectNonEmptyString(value: unknown, message: string, maxLength: number): string {
  if (typeof value !== "string") throw new Error(message);
  const trimmed = value.trim();
  if (trimmed.length === 0 || trimmed.length > maxLength) throw new Error(message);
  return trimmed;
}

function expectFiniteNumber(value: unknown, message: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error(message);
  return value;
}

function optionalString(value: unknown, maxLength: number): string {
  return typeof value === "string" ? value.trim().slice(0, maxLength) : "";
}

function toNonNegativeCount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

function toOptionalPositiveNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}

const DEVICE_KINDS: readonly DeviceKind[] = ["iphone", "android", "harmony", "wpd", "unsupported"];
const MEDIA_KINDS: readonly MediaKind[] = ["image", "video", "other"];

function toDeviceKind(value: unknown): DeviceKind {
  return typeof value === "string" && (DEVICE_KINDS as readonly string[]).includes(value)
    ? (value as DeviceKind)
    : "unsupported";
}

function toMediaKind(value: unknown): MediaKind {
  return typeof value === "string" && (MEDIA_KINDS as readonly string[]).includes(value)
    ? (value as MediaKind)
    : "other";
}

function normalizeDevice(raw: unknown): DeviceInfo {
  const record = expectRecord(raw, "设备信息格式不正确。");
  const key = expectNonEmptyString(record.key, "设备信息格式不正确。", MAX_ID_LENGTH);
  const name = optionalString(record.name, 200);
  return {
    key,
    kind: toDeviceKind(record.kind),
    identifier: optionalString(record.identifier, MAX_ID_LENGTH),
    name: name.length > 0 ? name : "未命名设备",
    detail: optionalString(record.detail, 400),
  };
}

function optionalNullableString(value: unknown, maxLength: number): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed.slice(0, maxLength) : null;
}

function normalizeAdbDiagnostics(raw: unknown): AdbDiagnostics | undefined {
  // 旧版 sidecar 没有该字段；字段存在但 adbConflict 不是布尔时整块丢弃，
  // 不用默认值伪造“无冲突”。
  if (!isRecord(raw) || typeof raw.adbConflict !== "boolean") return undefined;
  return {
    adbConflict: raw.adbConflict,
    adbConflictMessage: optionalNullableString(raw.adbConflictMessage, 400),
    adbClientVersion: optionalNullableString(raw.adbClientVersion, 64),
    adbServerVersion: optionalNullableString(raw.adbServerVersion, 64),
    lastProbeMs: toOptionalPositiveNumber(raw.lastProbeMs),
    lastError: optionalNullableString(raw.lastError, 400),
  };
}

function normalizeDevicesSnapshot(raw: unknown): DevicesSnapshot {
  const record = expectRecord(raw, "设备列表返回格式不正确。");
  if (!Array.isArray(record.devices)) throw new Error("设备列表返回格式不正确。");
  const devices = record.devices.slice(0, MAX_DEVICES).map((value) => normalizeDevice(value));
  const activeKey =
    typeof record.activeKey === "string" && record.activeKey.length > 0 && record.activeKey.length <= MAX_ID_LENGTH
      ? record.activeKey
      : null;
  const diagnostics = normalizeAdbDiagnostics(record.diagnostics);
  const snapshot: DevicesSnapshot = { devices, activeKey };
  if (diagnostics) snapshot.diagnostics = diagnostics;
  if (record.mediaChanged === true && devices.some((device) => device.key === activeKey && device.kind === "harmony")) {
    snapshot.mediaChanged = true;
  }
  return snapshot;
}

function normalizeMediaItem(raw: unknown): MediaItemInfo {
  const record = expectRecord(raw, "媒体信息格式不正确。");
  return {
    id: expectNonEmptyString(record.id, "媒体信息格式不正确。", MAX_ID_LENGTH),
    filename: optionalString(record.filename, 512),
    kind: toMediaKind(record.kind),
    createdAt: optionalString(record.createdAt, 64),
    ...(typeof record.sourceModifiedAt === "number" && Number.isFinite(record.sourceModifiedAt)
      ? { sourceModifiedAt: record.sourceModifiedAt } : {}),
    size: toNonNegativeCount(record.size),
    width: toOptionalPositiveNumber(record.width),
    height: toOptionalPositiveNumber(record.height),
    duration: toOptionalPositiveNumber(record.duration),
  };
}

function normalizeMediaSnapshot(raw: unknown): MediaSnapshot {
  const record = expectRecord(raw, "媒体列表返回格式不正确。");
  if (!Array.isArray(record.items)) throw new Error("媒体列表返回格式不正确。");
  const items = record.items.slice(0, MAX_MEDIA_ITEMS).map((value) => normalizeMediaItem(value));
  const deviceKey =
    typeof record.deviceKey === "string" && record.deviceKey.length > 0 && record.deviceKey.length <= MAX_ID_LENGTH
      ? record.deviceKey
      : null;
  const checkedAt = Date.now();
  return { deviceKey, items, refreshedAt: checkedAt, scannedAt: normalizeScannedAt(record.scannedAt, checkedAt) };
}

function normalizeThumbnailPayload(raw: unknown): ThumbnailPayload {
  const record = expectRecord(raw, "缩略图返回格式不正确。");
  const mime = expectNonEmptyString(record.mime, "缩略图返回格式不正确。", 64);
  if (!mime.startsWith("image/")) throw new Error("缩略图返回格式不正确。");
  const base64 = expectNonEmptyString(record.base64, "缩略图返回格式不正确。", MAX_THUMBNAIL_BASE64_CHARS);
  return {
    mime,
    base64,
    width: toNonNegativeCount(record.width),
    height: toNonNegativeCount(record.height),
  };
}

function normalizePreviewResult(raw: unknown): SidecarPreviewResult {
  const record = expectRecord(raw, "预览返回格式不正确。");
  const token = expectNonEmptyString(record.token, "预览返回格式不正确。", 128);
  if (!isPreviewToken(token)) throw new Error("预览令牌不合法，已拒绝。");
  const filePath = expectNonEmptyString(record.path, "预览返回格式不正确。", 4096);
  if (!path.isAbsolute(filePath)) throw new Error("预览文件路径不合法，已拒绝。");
  return {
    token,
    path: filePath,
    mime: expectNonEmptyString(record.mime, "预览返回格式不正确。", 64),
    kind: toMediaKind(record.kind),
    filename: optionalString(record.filename, 512),
    width: toOptionalPositiveNumber(record.width),
    height: toOptionalPositiveNumber(record.height),
  };
}

// ---------- 自动化脚本控制台 ----------

function automationScriptSuffixes(): string[] {
  return [...(AUTOMATION_SUFFIXES_BY_PLATFORM[process.platform] ?? [".py"])];
}

function createIdleAutomationState(): AutomationState {
  return {
    status: "idle",
    device: null,
    scriptPath: null,
    scriptName: null,
    exitCode: null,
    startedAt: null,
    finishedAt: null,
    error: null,
    awaitingNext: false,
  };
}

function isAutomationActive(): boolean {
  return AUTOMATION_ACTIVE_STATUSES.includes(automationState.status);
}

/** 有副作用的投屏 IPC 只接受投屏窗口调用，防止主窗口误触。 */
function assertMirrorWindowSender(event: IpcMainInvokeEvent): void {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed() || event.sender !== window.webContents) {
    throw new Error("投屏窗口尚未打开。");
  }
}

/**
 * 关闭投屏窗口的调用方白名单：投屏窗口自己的关闭按钮，以及首页顶栏的投屏开关。
 * 首页也必须能关，否则顶栏开关只能打开不能关闭（历史上这里只校验投屏窗口）。
 */
function assertMirrorCloseSender(event: IpcMainInvokeEvent): void {
  const mirror = mirrorWindow;
  const mirrorSender =
    mirror !== null && !mirror.isDestroyed() && event.sender === mirror.webContents;
  const main = mainWindow;
  const mainSender = main !== null && !main.isDestroyed() && event.sender === main.webContents;
  if (!mirrorSender && !mainSender) {
    throw new Error("投屏窗口尚未打开。");
  }
}

function assertMainWindowSender(event: IpcMainInvokeEvent): void {
  const main = mainWindow;
  if (main === null || main.isDestroyed() || event.sender !== main.webContents) {
    throw new Error("主窗口尚未就绪。");
  }
}

/**
 * 有副作用的自动化 IPC 接受独立控制台窗口，或共用投屏窗口的脚本面板（同窗模式）。
 */
function assertAutomationConsoleSender(event: IpcMainInvokeEvent): void {
  const consoleWindow = automationWindow;
  const mirror = mirrorWindow;
  const consoleSender =
    consoleWindow !== null && !consoleWindow.isDestroyed() && event.sender === consoleWindow.webContents;
  const mirrorSender = mirror !== null && !mirror.isDestroyed() && event.sender === mirror.webContents;
  if (!consoleSender && !mirrorSender) {
    throw new Error("自动化脚本控制台尚未打开。");
  }
}

/**
 * 受信任的渲染进程：只有本进程创建的三个窗口（主窗口、控制台、投屏）的主框架
 * 可以调用 IPC。webContents 销毁时自动移除，避免 id 复用留下后门。
 */
const trustedRendererIds = new Set<number>();

function trustRendererWindow(window: BrowserWindow): void {
  const contentsId = window.webContents.id;
  trustedRendererIds.add(contentsId);
  window.webContents.once("destroyed", () => {
    trustedRendererIds.delete(contentsId);
  });
}

/** 拒绝来自非本进程窗口、或来自子框架（iframe/webview）的 invoke。 */
function assertTrustedRendererSender(event: IpcMainInvokeEvent): void {
  const contents = event.sender;
  const frame = event.senderFrame;
  if (!trustedRendererIds.has(contents.id) || frame === null || frame !== contents.mainFrame) {
    throw new Error("请求来源不受信任，已拒绝。");
  }
}

/** 统一注册 invoke 处理器：先验证来源，再交给具体实现。 */
function handleIpc(
  channel: string,
  listener: (event: IpcMainInvokeEvent, ...args: any[]) => unknown,
): void {
  ipcMain.handle(channel, (event, ...args) => {
    assertTrustedRendererSender(event);
    return listener(event, ...args);
  });
}

/** 主窗口的 listDevices / selectDevice 结果缓存，供控制台读取当前选中设备。 */
function rememberDevicesSnapshot(snapshot: DevicesSnapshot): DevicesSnapshot {
  lastDevicesSnapshot = snapshot;
  // 设备列表每次刷新后确认后台剪贴板会话的目标设备（异步排队，不阻塞本次请求）。
  scheduleClipboardWatchCheck();
  scheduleIosClipboardCheck();
  return snapshot;
}

function currentSelectedAutomationDevice(): AutomationDevice | null {
  const snapshot = lastDevicesSnapshot;
  if (snapshot === null || snapshot.activeKey === null) return null;
  const device = snapshot.devices.find((item) => item.key === snapshot.activeKey);
  if (device === undefined) return null;
  return {
    name: device.name,
    kind: device.kind,
    supported: device.kind === "iphone" || device.kind === "android",
  };
}

/**
 * 运行中固定为本次运行的设备；空闲与终态都跟随当前选中设备
 * （与 Tk 版 runner.running 判断一致，避免终态一直显示上一轮设备）。
 */
function automationStateForRenderer(): AutomationState {
  if (isAutomationActive()) return automationState;
  return { ...automationState, device: currentSelectedAutomationDevice() };
}

function sendAutomationEventToWindow(window: BrowserWindow | null, event: AutomationEvent): void {
  if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) return;
  try {
    window.webContents.send(IPC.automationEvent, event);
  } catch {
    // 窗口销毁竞态下忽略推送失败。
  }
}

/** 日志/状态同时推给独立控制台和投屏窗口内的脚本面板；关闭确认只发给发起关闭的窗口。 */
function broadcastAutomationEvent(event: AutomationEvent): void {
  sendAutomationEventToWindow(automationWindow, event);
  sendAutomationEventToWindow(mirrorWindow, event);
}

function setAutomationState(next: AutomationState): void {
  automationState = next;
  broadcastAutomationEvent({ type: "state", state: next });
}

function normalizeAutomationDevice(raw: unknown): AutomationDevice | null {
  if (!isRecord(raw)) return null;
  const name = optionalString(raw.name, AUTOMATION_MAX_DEVICE_NAME_LENGTH);
  return {
    name: name.length > 0 ? name : "未命名设备",
    kind: toDeviceKind(raw.kind),
    supported: raw.supported === true,
  };
}

function toOptionalTimestamp(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return null;
  return Math.round(value);
}

function normalizeAutomationState(raw: unknown): AutomationState | null {
  if (!isRecord(raw)) return null;
  const status =
    typeof raw.status === "string" && (AUTOMATION_STATUSES as readonly string[]).includes(raw.status)
      ? (raw.status as AutomationStatus)
      : "idle";
  const scriptPath =
    typeof raw.scriptPath === "string" && raw.scriptPath.length > 0
      ? raw.scriptPath.slice(0, AUTOMATION_MAX_SCRIPT_PATH_LENGTH)
      : null;
  const scriptName = optionalString(raw.scriptName, 512);
  return {
    status,
    device: normalizeAutomationDevice(raw.device),
    scriptPath,
    scriptName: scriptName.length > 0 ? scriptName : null,
    exitCode: typeof raw.exitCode === "number" && Number.isInteger(raw.exitCode) ? raw.exitCode : null,
    startedAt: toOptionalTimestamp(raw.startedAt),
    finishedAt: toOptionalTimestamp(raw.finishedAt),
    error:
      typeof raw.error === "string" && raw.error.trim().length > 0 ? raw.error.trim().slice(0, 300) : null,
    // 旧 sidecar 没有该字段时默认为 false，保持向后兼容。
    awaitingNext: raw.awaitingNext === true,
  };
}

/**
 * 预设脚本目录唯一来源：安装版 app.getAppPath()/examples/automation，开发态仓库根 examples/automation。
 * runtime.json 标明安装包，避免直接运行 .app 内 Electron 二进制时 app.isPackaged 误判为开发态。
 */
function automationScriptDirectory(): string {
  const packaged = RUNTIME_CONFIG.loaded || app.isPackaged;
  return packaged
    ? path.join(app.getAppPath(), "examples", "automation")
    : path.join(REPOSITORY_ROOT, "examples", "automation");
}

/** 主进程侧脚本校验：仅允许预设目录内、平台后缀、非符号链接的普通文件；sidecar 仍会再校验一次。 */
function validateAutomationScriptPath(scriptPathValue: unknown): string {
  return resolveAutomationScriptPath(
    scriptPathValue,
    automationScriptDirectory(),
    automationScriptSuffixes(),
  );
}

function forwardAutomationLogEvent(data: Record<string, unknown>): void {
  const seqRaw = data.seq;
  const seq =
    typeof seqRaw === "number" && Number.isFinite(seqRaw) && seqRaw > 0
      ? Math.floor(seqRaw)
      : (automationFallbackSeq += 1);
  const streamRaw = data.stream;
  const stream = streamRaw === "stderr" || streamRaw === "system" ? streamRaw : "stdout";
  let line = typeof data.line === "string" ? data.line : "";
  // 后端已截断；这里保留一次防御性上限，事件行不超过 4001 字符。
  if (line.length > AUTOMATION_MAX_LINE_CHARS) line = line.slice(0, AUTOMATION_MAX_LINE_CHARS) + "…";
  broadcastAutomationEvent({ type: "log", seq, stream, line });
}

/** 把 sidecar 事件翻译成控制台事件；不回写日志内容或设备 ID。 */
function handleSidecarAutomationEvent(frame: SidecarEventFrame): void {
  if (!isRecord(frame.data)) return;
  if (frame.event === SIDECAR_EVENTS.automationLog) {
    forwardAutomationLogEvent(frame.data);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.automationState) {
    const state = normalizeAutomationState(frame.data);
    if (state !== null) setAutomationState(state);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.automationError) {
    const message =
      typeof frame.data.message === "string" && frame.data.message.trim().length > 0
        ? frame.data.message.trim().slice(0, 300)
        : "自动化脚本执行出错。";
    console.error("自动化脚本事件错误：" + message);
    if (isAutomationActive()) {
      setAutomationState({ ...automationState, status: "failed", error: message, finishedAt: Date.now(), awaitingNext: false });
    }
  }
}

/** APK 安装事件广播：主窗口和（已打开的）自动化控制台都能收到。 */
function broadcastApkEvent(event: ApkInstallEvent): void {
  for (const window of [mainWindow, automationWindow, mirrorWindow]) {
    if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) continue;
    try {
      window.webContents.send(IPC.apkEvent, event);
    } catch {
      // 窗口销毁竞态下忽略推送失败。
    }
  }
}

/** sidecar apk.event -> 渲染层事件；事件只含状态与中文错误，不含路径/设备 ID。 */
/** iOS 应用安装事件广播：只有主窗口有安装对话框；其它窗口收到也无副作用。 */
function broadcastIosAppEvent(event: IosAppInstallEvent): void {
  for (const window of [mainWindow, automationWindow, mirrorWindow]) {
    if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) continue;
    try {
      window.webContents.send(IPC.iosAppEvent, event);
    } catch {
      // 窗口销毁竞态下忽略推送失败。
    }
  }
}

/** sidecar ios.app-event -> 渲染层事件；只接受白名单字段与状态。 */
function handleSidecarIosAppEvent(frame: SidecarEventFrame): void {
  if (iosAppInstallId === null) return;
  if (!isRecord(frame.data)) return;
  const status = frame.data.status;
  if (
    status !== "resolving" &&
    status !== "downloading" &&
    status !== "installing" &&
    status !== "succeeded" &&
    status !== "failed"
  )
    return;
  const rawProgress = frame.data.progress;
  const progress =
    typeof rawProgress === "number" && Number.isFinite(rawProgress)
      ? Math.max(0, Math.min(100, Math.round(rawProgress)))
      : null;
  const appName =
    typeof frame.data.appName === "string" && frame.data.appName.trim().length > 0
      ? frame.data.appName.trim().slice(0, 120)
      : null;
  const version =
    typeof frame.data.version === "string" && frame.data.version.trim().length > 0
      ? frame.data.version.trim().slice(0, 80)
      : null;
  const rawError = typeof frame.data.error === "string" ? frame.data.error.trim() : "";
  const error = rawError.length > 0 ? rawError.slice(0, 300) : null;
  const installId = iosAppInstallId;
  const terminal = status === "succeeded" || status === "failed";
  iosAppInstallActive = !terminal;
  if (terminal) iosAppInstallId = null;
  broadcastIosAppEvent({ installId, status, progress, appName, version, error });
}
function handleSidecarApkEvent(frame: SidecarEventFrame): void {
  if (!isRecord(frame.data)) return;
  const status = frame.data.status;
  if (status !== "installing" && status !== "succeeded" && status !== "failed") return;
  const rawError = typeof frame.data.error === "string" ? frame.data.error.trim() : "";
  const error = rawError.length > 0 ? rawError.slice(0, 300) : null;
  apkInstallActive = status === "installing";
  if (status === "failed") {
    broadcastApkEvent({
      status,
      error: error ?? (apkInstallKind === "harmony" ? "鸿蒙安装包安装失败。" : "APK 安装失败。"),
    });
    return;
  }
  broadcastApkEvent({ status, error: null });
}

/**
 * 投屏输入执行失败：只推给投屏窗口，且必须带完整的会话上下文。
 * 渲染层会按当前 session 过滤，旧会话的失败不会弹到新会话。
 */
function handleSidecarMirrorInputError(frame: SidecarEventFrame): void {
  if (!isRecord(frame.data)) return;
  const record = frame.data;
  if (
    typeof record.deviceKey !== "string" ||
    record.deviceKey.length === 0 ||
    record.deviceKey.length > MAX_ID_LENGTH ||
    typeof record.sessionId !== "string" ||
    record.sessionId.length === 0 ||
    record.sessionId.length > MAX_ID_LENGTH
  ) {
    return;
  }
  const seq = record.seq;
  if (typeof seq !== "number" || !Number.isSafeInteger(seq) || seq <= 0) return;
  const rawMessage = typeof record.message === "string" ? record.message : "";
  const message = rawMessage.replace(/\s+/g, " ").trim().slice(0, 300);
  if (message.length === 0) return;
  const event: MirrorInputErrorEvent = {
    deviceKey: record.deviceKey,
    sessionId: record.sessionId,
    seq,
    message,
  };
  const window = mirrorWindow;
  if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) return;
  try {
    window.webContents.send(IPC.mirrorInputError, event);
  } catch {
    // 窗口销毁竞态下忽略推送失败。
  }
}

/** sidecar 事件总入口；USB 恢复警告由主进程展示，不依赖已经关闭的窗口。 */
function handleSidecarEvent(frame: SidecarEventFrame): void {
  if (frame.event === SIDECAR_EVENTS.apkEvent) {
    handleSidecarApkEvent(frame);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.iosAppEvent) {
    handleSidecarIosAppEvent(frame);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.mirrorInputError) {
    handleSidecarMirrorInputError(frame);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.mirrorWarning) {
    mirrorWarnings.handle(frame.data);
    return;
  }
  handleSidecarAutomationEvent(frame);
}

/** sidecar 子进程意外退出：运行中的脚本不会继续存活，兜底为失败状态。 */
function handleSidecarProcessGone(detail: string): void {
  resetIosClipboardSessionLocal();
  // Python 权限/会话已丢失，不能保留一个看似可用的 MCP 监听。
  void mcpService?.close().catch(() => undefined);
  console.error("设备服务已中断（" + detail + "）。");
  if (isAutomationActive()) {
    setAutomationState({
      ...automationState,
      status: "failed",
      error: "设备服务已中断，正在运行的脚本已结束。",
      finishedAt: Date.now(),
      awaitingNext: false,
    });
  }
  if (apkInstallActive) {
    apkInstallActive = false;
    broadcastApkEvent({
      status: "failed",
      error:
        apkInstallKind === "harmony"
          ? "设备服务已中断，鸿蒙安装包安装已终止。"
          : "设备服务已中断，APK 安装已终止。",
    });
  }
  if (iosAppInstallActive) {
    const installId = iosAppInstallId;
    iosAppInstallActive = false;
    iosAppInstallId = null;
    if (installId !== null) {
      broadcastIosAppEvent({ installId, status: "failed", progress: null, appName: null, version: null, error: "设备服务已中断，iOS 应用安装已终止。" });
    }
  }
}

/**
 * 已有从未运行过脚本的独立控制台时关闭它，把脚本界面合入投屏窗口。
 * 运行中或已结束（succeeded/failed/stopped）的控制台不强制关闭，避免丢失日志与结果；
 * 用户可自行关闭后，下次从主窗口或投屏 Dock 打开脚本入口即使用同窗面板。
 * 返回是否已关闭空闲控制台。
 */
function closeIdleAutomationConsole(): boolean {
  const window = automationWindow;
  if (window === null || window.isDestroyed() || automationState.status !== "idle") return false;
  automationCloseApproved = true;
  window.close();
  automationCloseApproved = false;
  return true;
}

/** 在投屏窗口中展开共窗脚本面板：先更新主进程状态（首次加载时恢复），再发即时事件。 */
function openAutomationPanelInMirror(): void {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) return;
  if (window.isMinimized()) window.restore();
  window.show();
  window.focus();
  const changed = !mirrorChromeState.automationPanelOpen;
  if (changed) {
    mirrorChromeState = { ...mirrorChromeState, automationPanelOpen: true };
    refitMirrorWindow();
  }
  sendMirrorAutomationOpenEvent(window);
}

function sendMirrorAutomationOpenEvent(window: BrowserWindow): void {
  if (window.isDestroyed() || window.webContents.isDestroyed()) return;
  try {
    window.webContents.send(IPC.mirrorAutomationOpen);
  } catch {
    // 窗口销毁竞态下忽略推送失败。
  }
}

async function openAutomationConsole(): Promise<void> {
  // 投屏窗口存在时，脚本控制台与投屏共用一个窗口：展开展示共窗脚本面板。
  const mirror = mirrorWindow;
  if (mirror !== null && !mirror.isDestroyed()) {
    closeIdleAutomationConsole();
    openAutomationPanelInMirror();
    return;
  }
  const existing = automationWindow;
  if (existing !== null && !existing.isDestroyed()) {
    if (existing.isMinimized()) existing.restore();
    existing.show();
    existing.focus();
    return;
  }
  automationCloseApproved = false;
  automationWindow = createAutomationWindow();
}

function createAutomationWindow(): BrowserWindow {
  const isMac = process.platform === "darwin";
  const allowDevTools = IS_SELF_CHECK || !app.isPackaged;
  const window = new BrowserWindow({
    width: 980,
    height: 760,
    minWidth: 760,
    minHeight: 560,
    // 与控制台内容尺寸对齐；Windows 系统边框不应计入 980×760。
    useContentSize: true,
    show: false,
    title: AUTOMATION_WINDOW_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    /* 与主窗口一致：自动化控制台顶栏同为 52px，圆心对齐 25.75。 */
    trafficLightPosition: isMac ? { x: 18, y: 19 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
    },
  });
  installWindowsCtrlQShortcut(window);
  window.once("ready-to-show", () => {
    clampWindowToWorkArea(window);
    if (!window.isDestroyed() && !window.isVisible()) window.show();
  });
  // 页面里的 <title> 不覆盖控制台窗口标题，便于用户/自动化工具区分两个窗口。
  window.on("page-title-updated", (event) => {
    event.preventDefault();
  });
  // 记录“这次关闭已被允许”：窗口在页面加载完成前被并入投屏窗口时，loadFile 会以 ERR_FAILED 拒绝，
  // 那属于预期的正常关闭，不能记成加载失败。
  let closing = false;
  window.on("close", (event) => {
    // 运行中由渲染层弹自定义确认框；用户确认后走 closeAutomationConsole(true)。
    if (quitting || automationCloseApproved || IS_SELF_CHECK) {
      closing = true;
      return;
    }
    if (!isAutomationActive()) {
      closing = true;
      return;
    }
    event.preventDefault();
    sendAutomationEventToWindow(window, { type: "close-request" });
  });
  window.on("closed", () => {
    if (automationWindow === window) automationWindow = null;
    automationCloseApproved = false;
    if (!isAutomationActive()) automationState = createIdleAutomationState();
  });
  installWindowDiagnostics(window, allowDevTools);
  window.webContents.on("did-fail-load", (_event, errorCode, errorDescription, _url, isMainFrame) => {
    if (!isMainFrame || closing || window.isDestroyed()) return;
    console.error("自动化控制台加载失败（" + errorCode + "）：" + errorDescription);
    window.destroy();
  });
  void loadRenderer(window, { panel: "automation" }).catch((error: unknown) => {
    // 空闲控制台在加载完成前被并入投屏窗口时会正常关闭窗口，不应记录为加载失败。
    if (closing || window.isDestroyed()) return;
    console.error("自动化控制台加载失败：" + describeError(error));
    window.destroy();
  });
  trustRendererWindow(window);
  return window;
}

/** 只读列出预设脚本目录中当前平台允许的脚本；不弹原生对话框，不触碰脚本内容。 */
function handleListAutomationScripts(): AutomationScriptOption[] {
  return listAutomationScripts(automationScriptDirectory(), automationScriptSuffixes());
}

async function handleStartAutomation(requestValue: unknown): Promise<AutomationState> {
  const record = expectRecord(requestValue, "自动化参数不正确。");
  const scriptPath = validateAutomationScriptPath(record.scriptPath);
  const deviceKey = expectNonEmptyString(record.deviceKey, "设备参数不正确。", MAX_ID_LENGTH);
  if (isAutomationActive()) throw new Error("已有自动化脚本正在运行，请先停止或等待结束。");
  const goodsValue = record.goodsIds;
  let goodsIds: string | undefined;
  if (goodsValue !== undefined && goodsValue !== null) {
    if (typeof goodsValue !== "string") throw new Error("goodsId 参数不正确。");
    const trimmedGoods = goodsValue.trim();
    if (trimmedGoods.length > AUTOMATION_MAX_GOODS_IDS_LENGTH) {
      throw new Error("goodsId 输入过长，请删减后再运行。");
    }
    if (trimmedGoods.includes("\0")) throw new Error("goodsId 参数包含不支持的控制字符。");
    if (trimmedGoods.length > 0) goodsIds = trimmedGoods;
  }
  const expectedValue = record.expectedText;
  let expectedText: string | undefined;
  if (expectedValue !== undefined && expectedValue !== null) {
    if (typeof expectedValue !== "string") throw new Error("OCR 目标参数不正确。");
    const trimmedExpected = expectedValue.trim();
    if (trimmedExpected.length > AUTOMATION_MAX_EXPECTED_TEXT_LENGTH) {
      throw new Error("OCR 目标输入过长，请删减后再运行。");
    }
    if (trimmedExpected.includes("\0")) throw new Error("OCR 目标参数包含不支持的控制字符。");
    if (trimmedExpected.length > 0) expectedText = trimmedExpected;
  }
  const multilangValue = record.multilangTargets;
  let multilangTargets: string | undefined;
  if (multilangValue !== undefined && multilangValue !== null) {
    if (typeof multilangValue !== "string") throw new Error("目标国家/语言参数不正确。");
    const trimmedMultilang = multilangValue.trim();
    if (trimmedMultilang.length > AUTOMATION_MAX_MULTILANG_TARGETS_LENGTH) {
      throw new Error("目标国家/语言输入过长，请删减后再运行。");
    }
    if (trimmedMultilang.includes("\0")) throw new Error("目标国家/语言参数包含不支持的控制字符。");
    if (trimmedMultilang.length > 0) multilangTargets = trimmedMultilang;
  }
  const runParams: {
    scriptPath: string;
    deviceKey: string;
    goodsIds?: string;
    expectedText?: string;
    multilangTargets?: string;
  } = { scriptPath, deviceKey };
  if (goodsIds !== undefined) runParams.goodsIds = goodsIds;
  if (expectedText !== undefined) runParams.expectedText = expectedText;
  if (multilangTargets !== undefined) runParams.multilangTargets = multilangTargets;
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.automationRun, runParams);
  const state = normalizeAutomationState(raw);
  if (state === null) throw new Error("自动化脚本状态格式不正确。");
  automationFallbackSeq = 0;
  setAutomationState(state);
  return state;
}

async function handleStopAutomation(): Promise<AutomationState> {
  const client = sidecar;
  if (!isAutomationActive() || client === null || !client.isRunning) return automationStateForRenderer();
  const raw = await client.request<unknown>(SIDECAR_METHODS.automationStop);
  const state = normalizeAutomationState(raw);
  if (state === null) return automationStateForRenderer();
  setAutomationState(state);
  return state;
}

/** 通知等待中的脚本继续下一步；失败时由 sidecar 返回中文错误。 */
async function handleSignalAutomationNext(): Promise<AutomationState> {
  const client = sidecar;
  if (!isAutomationActive() || client === null || !client.isRunning) {
    throw new Error("当前没有等待继续的自动化脚本。");
  }
  const raw = await client.request<unknown>(SIDECAR_METHODS.automationNext);
  const state = normalizeAutomationState(raw);
  if (state === null) throw new Error("自动化脚本状态格式不正确。");
  setAutomationState(state);
  return state;
}

/**
 * force=false 时等价于用户点关闭按钮；force=true 表示已确认停止并关闭。
 * 控制台 IPC 可由独立控制台或共窗脚本面板发起，按发起方关闭对应窗口：
 * 独立控制台走原来的关闭确认；投屏窗口在弹窗确认后停止脚本并关闭整个投屏窗口。
 */
async function handleCloseAutomationConsole(forceValue: unknown, sender: WebContents): Promise<void> {
  const force = forceValue === true;
  const mirror = mirrorWindow;
  if (mirror !== null && !mirror.isDestroyed() && sender === mirror.webContents) {
    if (!force) {
      if (isAutomationActive()) {
        sendAutomationEventToWindow(mirror, { type: "close-request" });
        return;
      }
      mirrorWindowCloseApproved = true;
      mirror.close();
      mirrorWindowCloseApproved = false;
      return;
    }
    mirrorWindowCloseApproved = true;
    if (isAutomationActive()) {
      try {
        await handleStopAutomation();
      } catch (error) {
        console.error("停止自动化脚本失败：" + describeError(error));
      }
    }
    if (!mirror.isDestroyed()) mirror.close();
    mirrorWindowCloseApproved = false;
    return;
  }
  const window = automationWindow;
  if (window === null || window.isDestroyed()) return;
  if (!force) {
    if (isAutomationActive()) {
      sendAutomationEventToWindow(window, { type: "close-request" });
      return;
    }
    automationCloseApproved = true;
    window.close();
    return;
  }
  automationCloseApproved = true;
  if (isAutomationActive()) {
    try {
      await handleStopAutomation();
    } catch (error) {
      console.error("停止自动化脚本失败：" + describeError(error));
    }
  }
  if (!window.isDestroyed()) window.close();
  automationCloseApproved = false;
}

/** 读取打开投屏请求里的 hideHome；缺失或非布尔时按 true（隐藏首页）兼容旧调用。 */
function resolveMirrorHideHome(request: unknown): boolean {
  if (!isRecord(request)) return true;
  return typeof request.hideHome === "boolean" ? request.hideHome : true;
}

/**
 * 打开（或聚焦）投屏窗口。
 * hideHome 为 true 时把首页藏起来（默认行为），false 时首页保持可见、投屏窗口单独显示。
 */
async function openMirrorWindow(hideHome = true): Promise<void> {
  const startedAt = Date.now();
  const existing = mirrorWindow;
  // 若独立控制台空闲就并入投屏窗口；运行中保留独立控制台，不丢当前日志。
  const migratedConsole = closeIdleAutomationConsole();
  if (existing !== null && !existing.isDestroyed()) {
    if (existing.isMinimized()) existing.restore();
    existing.show();
    existing.focus();
    if (hideHome) hideMainWindowForMirror();
    if (migratedConsole) openAutomationPanelInMirror();
    logPerformance("mirror-window-open", "ms=" + (Date.now() - startedAt) + " reused=1 migrated=" + (migratedConsole ? 1 : 0));
    return;
  }
  mirrorWindow = createMirrorWindow(hideHome);
  if (migratedConsole) {
    // 新窗口渲染层首次读取窗口状态时据此展开共窗脚本面板。
    mirrorChromeState = { ...mirrorChromeState, automationPanelOpen: true };
  }
  logPerformance("mirror-window-open", "ms=" + (Date.now() - startedAt) + " reused=0 migrated=" + (migratedConsole ? 1 : 0));
}

function createMirrorWindow(hideHome: boolean): BrowserWindow {
  const createdAt = Date.now();
  mirrorWindowStreamKey = null;
  mirrorChromeState = createDefaultMirrorChromeState();
  mirrorWindowCloseApproved = false;
  mirrorStreamSize = null;
  mirrorWindowCloseReason = "user";
  const isMac = process.platform === "darwin";
  const allowDevTools = IS_SELF_CHECK || !app.isPackaged;
  const window = new BrowserWindow({
    width: 560,
    height: 1000,
    minWidth: 360,
    // 横屏画面按宽度反算高度时窗口会明显变矮，不能再用竖屏的 520 下限。
    minHeight: MIRROR_WINDOW_MIN_CONTENT_HEIGHT,
    show: false,
    title: MIRROR_WINDOW_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 18, y: 12 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
      // 投屏音频随画面自动播放：窗口一打开就该出声，不能要求用户先点一下。
      autoplayPolicy: "no-user-gesture-required",
      // 投屏窗口不在前台（被其他窗口遮挡/应用切换）时仍要推进画面：
      // Chromium 默认会节流后台窗口的定时器与渲染，关掉后解码/绘制保持原速。
      backgroundThrottling: false,
    },
  });
  installWindowsCtrlQShortcut(window);
  window.once("ready-to-show", () => {
    if (window.isDestroyed() || window.isVisible()) return;
    window.show();
    // 首页让位给投屏：隐藏而不是销毁，关闭投屏后原样回到前台；关闭设置项时保持首页可见。
    if (hideHome) hideMainWindowForMirror();
    logPerformance("mirror-window-ready", "ms=" + (Date.now() - createdAt));
  });
  // 渲染层的 mirror.render stats 只走 console；发行版没有 DevTools，落盘才能用于诊断。
window.webContents.on("console-message", (details) => {
  const message = (details as unknown as { message?: unknown }).message;
  if (typeof message !== "string" || !message.startsWith("mirror.")) return;
  writeMirrorText("renderer", message);
});
// 投屏窗口标题固定，页面 <title> 不覆盖。
  window.on("page-title-updated", (event) => {
    event.preventDefault();
  });
  window.on("close", (event) => {
    // 共窗脚本运行中时，关闭投屏窗口前由脚本面板弹确认框；确认后走 closeAutomationConsole(true)。
    if (quitting || mirrorWindowCloseApproved || IS_SELF_CHECK) return;
    if (!mirrorChromeState.automationPanelMounted || !isAutomationActive()) return;
    event.preventDefault();
    sendAutomationEventToWindow(window, { type: "close-request" });
  });
  // 自定义顶栏拖动只在按住期间跟随光标；失焦、隐藏、全屏、关闭都要立即停，
  // 不能等渲染层的 pointerup（切到别的窗口/被系统接管时收不到）。
  window.on("blur", () => endMirrorWindowDrag("blur"));
  window.on("hide", () => endMirrorWindowDrag("hide"));
  window.on("enter-full-screen", () => endMirrorWindowDrag("fullscreen"));
  window.on("closed", () => {
    endMirrorWindowDrag("closed");
    // 关闭原因在清空会话前算好：quitting 优先，其余按触发来源记录。
    const closeReason = quitting ? "quit" : mirrorWindowCloseReason;
    const hadSession = activeMirrorContext !== null || mirrorStartedAt !== null;
    // 共窗脚本面板已挂载时，窗口关闭后不能留下无人可见的运行中脚本；正常关闭已在确认框里停止。
    const ownsAutomationPanel = mirrorChromeState.automationPanelMounted;
    if (mirrorWindow === window) mirrorWindow = null;
    mirrorWindowCloseReason = "user";
    mirrorWindowStreamKey = null;
    mirrorChromeState = createDefaultMirrorChromeState();
    mirrorWindowCloseApproved = false;
    mirrorStreamSize = null;
    logPerformance("mirror-window-closed", "reason=" + closeReason + " had_session=" + (hadSession ? 1 : 0));
    // 窗口关闭后立即停止采集并清理所有临时录屏文件，绝不留在后台。
    void stopMirrorSession();
    void releaseAllMirrorRecordings();
    if (!quitting && ownsAutomationPanel && isAutomationActive()) {
      void handleStopAutomation().catch((error) => {
        console.error("关闭投屏窗口时停止自动化脚本失败：" + describeError(error));
      });
    }
    // 通知首页复位顶栏投屏开关；首页未被隐藏时没有 visibilitychange，只能靠这条事件。
    if (!quitting && mainWindow !== null && !mainWindow.isDestroyed() && !mainWindow.webContents.isDestroyed()) {
      mainWindow.webContents.send(IPC.mirrorWindowClosed);
    }
    // 只有这次投屏确实隐藏过首页，才把首页还回来；首页本来可见时不要强行 show/focus 抢焦点。
    const restoreMainWindow = mirrorHidMainWindow;
    mirrorHidMainWindow = false;
    if (!quitting && restoreMainWindow) focusMainWindow();
  });
  installWindowDiagnostics(window, allowDevTools);
  window.webContents.on("did-fail-load", (_event, errorCode, errorDescription, _url, isMainFrame) => {
    if (!isMainFrame || window.isDestroyed()) return;
    console.error("投屏窗口加载失败（" + errorCode + "）：" + errorDescription);
    mirrorWindowCloseReason = "load-failed";
    window.destroy();
  });
  void loadRenderer(window, { panel: "mirror" }).catch((error: unknown) => {
    console.error("投屏窗口加载失败：" + describeError(error));
    if (!window.isDestroyed()) window.destroy();
  });
  trustRendererWindow(window);
  logPerformance("mirror-window-create", "ms=" + (Date.now() - createdAt) + " devtools=" + (allowDevTools ? 1 : 0));
  return window;
}

/** 给当前投屏会话写一行 mirror-summary 并清空；trace 为 null 时是 no-op，天然防重复。 */
function finalizeMirrorTrace(reason: string): void {
  const trace = mirrorTrace;
  if (trace === null) return;
  mirrorTrace = null;
  logPerformance("mirror-summary", formatMirrorSessionSummary(trace, Date.now(), reason));
}

async function stopMirrorSession(): Promise<void> {
  stopMirrorClipboard();
  mirrorTrackpad.stop();
  // 渲染层 unmount 与窗口 closed 可能各调一次 stop；只有确实有会话时才记耗时，
  // 避免关闭窗口时写两行重复的 mirror-stop。
  const hadSession = activeMirrorContext !== null || mirrorStartedAt !== null;
  finalizeMirrorTrace("stop");
  activeMirrorContext = null;
  mirrorStartedAt = null;
  mirrorFirstFrameLogged = false;
  const client = sidecar;
  if (client !== null && client.isRunning) {
    const startedAt = Date.now();
    try {
      await client.request(SIDECAR_METHODS.mirrorStop);
      if (hadSession) logPerformance("mirror-stop", "ms=" + (Date.now() - startedAt) + " ok=1");
    } catch (error) {
      if (hadSession) logPerformance("mirror-stop", "ms=" + (Date.now() - startedAt) + " ok=0");
      console.error("停止投屏失败：" + describeError(error));
    }
  }
  scheduleIosClipboardCheck();
}

function optionalMirrorControlTransport(value: unknown): MirrorControlTransport | undefined {
  return value === "adb" || value === "scrcpy" || value === "bluetooth_hid" || value === "coredevice"
    ? value
    : undefined;
}

function normalizeMirrorSession(raw: unknown): MirrorSessionInfo {
  const record = expectRecord(raw, "投屏会话格式不正确。");
  const sessionId = expectNonEmptyString(record.sessionId, "投屏会话格式不正确。", MAX_ID_LENGTH);
  const url = expectNonEmptyString(record.url, "投屏地址不正确。", 2048);
  if (!MIRROR_STREAM_URL_PATTERN.test(url)) throw new Error("投屏地址不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "投屏设备参数不正确。", MAX_ID_LENGTH);
  const deviceName = expectNonEmptyString(record.deviceName, "投屏设备名称不正确。", 200);
  const deviceKind = record.deviceKind;
  if (deviceKind !== "android" && deviceKind !== "iphone") {
    throw new Error("当前设备不支持投屏。");
  }
  const controlTransport = optionalMirrorControlTransport(record.controlTransport);
  return {
    sessionId,
    url,
    deviceKey,
    deviceName,
    deviceKind,
    width: optionalMirrorDimension(record.width),
    height: optionalMirrorDimension(record.height),
    fps:
      typeof record.fps === "number" && Number.isFinite(record.fps) && record.fps > 0
        ? record.fps
        : null,
    quality: normalizeMirrorQuality(record.quality),
    transport: record.transport === "h264" ? "h264" : "mjpeg",
    ...(controlTransport !== undefined ? { controlTransport } : {}),
    ...normalizeMirrorAudio(record.audioUrl, record.audio),
  };
}

/**
 * 音频是投屏的附加通道：地址或格式不合法时静默按「没有声音」处理，
 * 不能因为它让整段投屏失败。
 */
function normalizeMirrorAudio(
  urlValue: unknown,
  formatValue: unknown,
): { audioUrl?: string; audio?: { codec: "pcm_s16le"; sampleRate: number; channels: number } } {
  if (typeof urlValue !== "string") return {};
  const urlMatch = MIRROR_AUDIO_URL_PATTERN.exec(urlValue);
  if (urlMatch === null) return {};
  // 正则的端口段只限制位数（允许 99999 这类非法值），再按真实端口范围校验。
  const port = Number(urlMatch[1]);
  if (!Number.isInteger(port) || port < 1 || port > 65535) return {};
  const format = formatValue !== null && typeof formatValue === "object" ? (formatValue as Record<string, unknown>) : {};
  const codec = MIRROR_AUDIO_CODECS.find((candidate) => candidate === format.codec);
  const sampleRate = format.sampleRate;
  const channels = format.channels;
  if (
    codec === undefined ||
    typeof sampleRate !== "number" ||
    !Number.isInteger(sampleRate) ||
    sampleRate < 8000 ||
    sampleRate > 192000 ||
    (channels !== 1 && channels !== 2)
  ) {
    return {};
  }
  return { audioUrl: urlValue, audio: { codec, sampleRate, channels } };
}

function optionalMirrorDimension(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return null;
  return Math.round(value);
}

function optionalMirrorText(value: unknown, maxLength: number): string | null {
  if (typeof value !== "string" || value.trim().length === 0) return null;
  return value.slice(0, maxLength);
}

const MIRROR_QUALITIES: readonly MirrorQuality[] = ["native", "1080p", "720p"];

/** 缺省或非法档位都退回 native，保持旧调用兼容。 */
function normalizeMirrorQuality(value: unknown): MirrorQuality {
  return typeof value === "string" && (MIRROR_QUALITIES as readonly string[]).includes(value)
    ? (value as MirrorQuality)
    : "native";
}

const MIRROR_KEYS: readonly MirrorKey[] = [
  "copy",
  "select_all",
  "home",
  "back",
  "recent",
  "power",
  "volume_up",
  "volume_down",
  "enter",
  "delete",
  "wakeup",
  "notification",
  "quick_settings",
];

function expectUnitNumber(value: unknown, message: string): number {
  const number = expectFiniteNumber(value, message);
  if (number < 0 || number > 1) throw new Error(message);
  return number;
}

/**
 * 严格校验投屏窗口发来的输入事件：坐标必须是 0..1 的归一化值，
 * 文本长度有上限，未知类型直接拒绝，避免把任意对象透传给 sidecar。
 */
function normalizeMirrorInputEvent(raw: unknown): MirrorInputEvent {
  const record = expectRecord(raw, "投屏输入格式不正确。");
  switch (record.type) {
    case "touch": {
      const action = record.action;
      if (action !== "down" && action !== "move" && action !== "up" && action !== "cancel") {
        throw new Error("投屏触控动作不正确。");
      }
      if (record.scrollGesture !== undefined && record.scrollGesture !== true) throw new Error("投屏触控标记不正确。");
      const scrollGesture = record.scrollGesture === true;
      if (scrollGesture && action === "down") throw new Error("精确滚动不能单独按下。");
      const scrollMove = scrollGesture && action === "move";
      if (!scrollMove && record.scrollFrom !== undefined) throw new Error("投屏滚动起点不正确。");
      const from = scrollMove ? expectRecord(record.scrollFrom, "投屏滚动起点不正确。") : null;
      return { type: "touch", action,
        x: expectUnitNumber(record.x, "投屏触控坐标不正确。"),
        y: expectUnitNumber(record.y, "投屏触控坐标不正确。"),
        ...(scrollGesture ? { scrollGesture: true } : {}),
        ...(from ? { scrollFrom: {
          x: expectUnitNumber(from.x, "投屏滚动起点不正确。"),
          y: expectUnitNumber(from.y, "投屏滚动起点不正确。"),
        } } : {}) };
    }
    case "tap":
      return {
        type: "tap",
        x: expectUnitNumber(record.x, "投屏点击坐标不正确。"),
        y: expectUnitNumber(record.y, "投屏点击坐标不正确。"),
      };
    case "long_press": {
      const duration = record.durationMs;
      return {
        type: "long_press",
        x: expectUnitNumber(record.x, "投屏长按坐标不正确。"),
        y: expectUnitNumber(record.y, "投屏长按坐标不正确。"),
        durationMs:
          typeof duration === "number" && Number.isFinite(duration)
            ? Math.min(2_000, Math.max(500, Math.round(duration)))
            : 600,
      };
    }
    case "swipe": {
      const duration = record.durationMs;
      return {
        type: "swipe",
        fromX: expectUnitNumber(record.fromX, "投屏滑动坐标不正确。"),
        fromY: expectUnitNumber(record.fromY, "投屏滑动坐标不正确。"),
        toX: expectUnitNumber(record.toX, "投屏滑动坐标不正确。"),
        toY: expectUnitNumber(record.toY, "投屏滑动坐标不正确。"),
        durationMs:
          typeof duration === "number" && Number.isFinite(duration)
            ? Math.min(2_000, Math.max(50, Math.round(duration)))
            : undefined,
      };
    }
    case "scroll": {
      const finish = record.finish;
      if (finish !== undefined && finish !== "end" && finish !== "cancel") throw new Error("投屏滚动收尾不正确。");
      const budget = record.budgetMs;
      if (budget !== undefined && (typeof budget !== "number" || !Number.isFinite(budget) || budget <= 0 || budget > 32 || finish !== undefined)) {
        throw new Error("投屏滚动时效不正确。");
      }
      return {
        type: "scroll",
        deltaX: Math.max(-4_000, Math.min(4_000, expectFiniteNumber(record.deltaX, "投屏滚动参数不正确。"))),
        deltaY: Math.max(-4_000, Math.min(4_000, expectFiniteNumber(record.deltaY, "投屏滚动参数不正确。"))),
        ...(record.x !== undefined || record.y !== undefined ? {
          x: expectUnitNumber(record.x, "投屏滚动起点不正确。"),
          y: expectUnitNumber(record.y, "投屏滚动起点不正确。"),
        } : {}),
        ...(budget !== undefined ? { budgetMs: budget as number } : {}),
        ...(finish !== undefined ? { finish } : {}),
      };
    }
    case "native_scroll": {
      const phase = record.phase;
      if (phase !== "begin" && phase !== "change" && phase !== "end" && phase !== "cancel") {
        throw new Error("投屏原生滚动动作不正确。");
      }
      const momentum = record.momentum;
      if (momentum !== undefined && momentum !== true) throw new Error("投屏原生滚动惯性标记不正确。");
      // 惯性只属于 change；end/cancel 的位移必须为 0，由渲染层保证，后端仍可据此释放手势。
      if (momentum === true && phase !== "change") throw new Error("投屏原生滚动惯性标记不正确。");
      const deltaX = expectFiniteNumber(record.deltaX, "投屏原生滚动参数不正确。");
      const deltaY = expectFiniteNumber(record.deltaY, "投屏原生滚动参数不正确。");
      if (Math.abs(deltaX) > 4_000 || Math.abs(deltaY) > 4_000) {
        throw new Error("投屏原生滚动参数不正确。");
      }
      return {
        type: "native_scroll",
        phase,
        x: expectUnitNumber(record.x, "投屏原生滚动锚点不正确。"),
        y: expectUnitNumber(record.y, "投屏原生滚动锚点不正确。"),
        deltaX,
        deltaY,
        ...(momentum === true ? { momentum: true as const } : {}),
      };
    }
    case "key": {
      const key = record.key;
      if (typeof key !== "string" || !(MIRROR_KEYS as readonly string[]).includes(key)) {
        throw new Error("投屏按键不正确。");
      }
      return { type: "key", key: key as MirrorKey };
    }
    case "text": {
      const text = record.text;
      if (typeof text !== "string" || text.length === 0) {
        throw new Error("投屏文字长度不正确。");
      }
      return { type: "text", text: checkedClipboardText(text) };
    }
    case "rotate":
      return { type: "rotate" };
    default:
      throw new Error("投屏输入类型不支持。");
  }
}

/**
 * 校验投屏输入的完整请求：event 继续走严格的形状校验，
 * deviceKey/sessionId 必须是非空字符串，seq 必须是正整数。
 *
 * 上下文原样转给 sidecar；渲染层用它在会话切换后丢弃旧输入。
 */
function normalizeMirrorInputRequest(raw: unknown): MirrorInputRequest {
  const record = expectRecord(raw, "投屏输入格式不正确。");
  const event = normalizeMirrorInputEvent(record.event);
  const deviceKey = expectNonEmptyString(
    record.deviceKey,
    "投屏输入缺少设备标识。",
    MAX_ID_LENGTH,
  );
  const sessionId = expectNonEmptyString(
    record.sessionId,
    "投屏输入缺少会话标识。",
    MAX_ID_LENGTH,
  );
  const seq = record.seq;
  if (typeof seq !== "number" || !Number.isSafeInteger(seq) || seq <= 0) {
    throw new Error("投屏输入序号不正确。");
  }
  const expiresAtMs = record.expiresAtMs;
  if (expiresAtMs !== undefined &&
      (typeof expiresAtMs !== "number" || !Number.isFinite(expiresAtMs)
        || !(event.type === "scroll" && event.budgetMs !== undefined
          || event.type === "touch" && event.scrollGesture && event.action === "move"))) {
    throw new Error("投屏输入时效不正确。");
  }
  return { event, deviceKey, sessionId, seq, ...(expiresAtMs !== undefined ? { expiresAtMs } : {}) };
}

function normalizeMirrorControlState(raw: unknown): MirrorControlState {
  const record = expectRecord(raw, "投屏控制状态不正确。");
  const phases = ["idle", "starting", "pairing", "connecting", "connected", "error", "stopped", "unsupported"];
  const phase = typeof record.phase === "string" && phases.includes(record.phase)
    ? record.phase as MirrorControlState["phase"] : "error";
  return {
    supported: record.supported === true,
    ready: record.ready === true && phase === "connected",
    phase,
    transport: record.transport === "adb" || record.transport === "scrcpy" || record.transport === "bluetooth_hid" || record.transport === "coredevice" ? record.transport : null,
    message: optionalMirrorText(record.message, 400) ?? "",
    hostName: optionalMirrorText(record.hostName, 200) ?? "",
    supportedKeys: Array.isArray(record.supportedKeys)
      ? record.supportedKeys.filter((key): key is MirrorKey => typeof key === "string" && (MIRROR_KEYS as readonly string[]).includes(key)) : [],
    textInput: record.textInput === true,
    clipboard: record.clipboard === true,
    needsPreparation: record.needsPreparation === true,
    nativeScroll: record.nativeScroll === true,
  };
}

function normalizeMirrorStatus(raw: unknown): MirrorStatus {
  const record = expectRecord(raw, "投屏状态格式不正确。");
  const kind = record.deviceKind;
  const deviceKind = kind === "android" || kind === "iphone" ? kind : null;
  const frames = typeof record.frames === "number" && Number.isFinite(record.frames)
    ? Math.max(0, Math.floor(record.frames))
    : 0;
  const sentFrames =
    typeof record.sentFrames === "number" && Number.isFinite(record.sentFrames)
      ? Math.max(0, Math.floor(record.sentFrames))
      : frames;
  const audio = normalizeMirrorAudio(record.audioUrl, record.audio);
  return {
    active: record.active === true,
    sessionId: optionalMirrorText(record.sessionId, MAX_ID_LENGTH),
    deviceKey: optionalMirrorText(record.deviceKey, MAX_ID_LENGTH),
    deviceName: optionalMirrorText(record.deviceName, 200),
    deviceKind,
    width: optionalMirrorDimension(record.width),
    height: optionalMirrorDimension(record.height),
    frames,
    sentFrames,
    transport: record.transport === "h264" ? "h264" : "mjpeg",
    ...(optionalMirrorControlTransport(record.controlTransport) !== undefined
      ? { controlTransport: optionalMirrorControlTransport(record.controlTransport) }
      : {}),
    sourceFps: typeof record.sourceFps === "number" && Number.isFinite(record.sourceFps) ? record.sourceFps : undefined,
    ...(record.audioUrl === undefined ? {} : { ...audio, audioUrl: audio.audioUrl ?? null }),
    error: optionalMirrorText(record.error, 400),
    control: record.control ? normalizeMirrorControlState(record.control) : undefined,
    recording: normalizeMirrorRecordingStatus(record.recording),
    quality:
      typeof record.quality === "string" && (MIRROR_QUALITIES as readonly string[]).includes(record.quality)
        ? (record.quality as MirrorQuality)
        : null,
  };
}

/**
 * 让投屏窗口贴合手机画面比例。
 *
 * 内容尺寸只有两部分：36px 顶栏 + 画面区域。画面区域宽度 = 内容宽度 - 右侧 Dock 宽度
 * （Dock 收起时为 0），不再额外留白或加边框，避免画面两侧出现黑边。
 * 只在画面尺寸或界面状态变化时调整一次，用户之后手动缩放窗口不会被状态轮询覆盖。
 */
function fitMirrorWindowToStream(width: number | null, height: number | null): void {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) return;
  if (width === null || height === null || width <= 0 || height <= 0) return;
  // 全屏时保持用户选择，不按画面比例改窗口尺寸；退出全屏后状态轮询会重新适配。
  if (window.isFullScreen()) return;
  const startedAt = Date.now();

  mirrorStreamSize = { width, height };
  const dockWidth = mirrorChromeState.dockCollapsed ? 0 : MIRROR_WINDOW_DOCK_WIDTH;
  const panelWidth = mirrorChromeState.automationPanelOpen ? MIRROR_WINDOW_AUTOMATION_PANEL_WIDTH : 0;
  const chromeHeight = MIRROR_WINDOW_TOPBAR_HEIGHT + (mirrorChromeState.controlHeight ?? 0);
  const key =
    width + "x" + height + ":" + dockWidth + ":" + chromeHeight + ":" + panelWidth +
    (mirrorChromeState.settingsOpen ? ":settings" : "");
  if (mirrorWindowStreamKey === key) return;

  const display = screen.getDisplayMatching(window.getBounds());
  const maxContentHeight = Math.max(
    MIRROR_WINDOW_MIN_CONTENT_HEIGHT,
    display.workArea.height - MIRROR_WINDOW_SCREEN_MARGIN * 2,
  );
  const minContentWidth = MIRROR_WINDOW_MIN_CONTENT_WIDTH + panelWidth;
  const maxContentWidth = Math.max(
    minContentWidth,
    display.workArea.width - MIRROR_WINDOW_SCREEN_MARGIN * 2,
  );
  // 竖屏维持窄窗口；横屏优先用更宽的窗口，让画面填满舞台、避免上下大片黑边。
  // 共窗脚本面板额外占一列，不参与手机画面比例计算。
  let contentWidth =
    (width > height
      ? Math.min(
          MIRROR_WINDOW_MAX_CONTENT_WIDTH,
          Math.max(
            MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH,
            display.workArea.width - MIRROR_WINDOW_SCREEN_MARGIN * 4 - panelWidth,
          ),
        )
      : MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH) + panelWidth;
  const imageHeightFor = (candidateWidth: number): number =>
    (Math.max(0, candidateWidth - dockWidth - panelWidth) * height) / width;
  let contentHeight = Math.ceil(imageHeightFor(contentWidth) + chromeHeight);

  if (contentHeight > maxContentHeight) {
    contentHeight = maxContentHeight;
    const maxImageWidth = ((contentHeight - chromeHeight) * width) / height;
    contentWidth = Math.min(
      Math.max(Math.round(maxImageWidth + dockWidth + panelWidth), minContentWidth),
      MIRROR_WINDOW_MAX_CONTENT_WIDTH + panelWidth,
    );
  }

  contentWidth = Math.min(Math.max(contentWidth, minContentWidth), maxContentWidth);
  // 设置页与主窗口同宽（560px 面板 + 遮罩留白）：临时撑到 608px，画面被遮罩盖住不会露黑边。
  if (mirrorChromeState.settingsOpen) {
    contentWidth = Math.min(Math.max(contentWidth, MIRROR_WINDOW_SETTINGS_CONTENT_WIDTH), maxContentWidth);
  }
  contentHeight = Math.min(
    maxContentHeight,
    Math.max(Math.ceil(imageHeightFor(contentWidth) + chromeHeight), MIRROR_WINDOW_MIN_CONTENT_HEIGHT),
  );
  mirrorWindowStreamKey = key;
  window.setContentSize(contentWidth, contentHeight, false);

  // 窗口变高/变宽后可能伸到屏幕外，夹回当前显示器工作区。
  const bounds = window.getBounds();
  const maxX = display.workArea.x + display.workArea.width - bounds.width;
  const maxY = display.workArea.y + display.workArea.height - bounds.height;
  const x = Math.min(Math.max(bounds.x, display.workArea.x), Math.max(display.workArea.x, maxX));
  const y = Math.min(Math.max(bounds.y, display.workArea.y), Math.max(display.workArea.y, maxY));
  if (x !== bounds.x || y !== bounds.y) window.setPosition(x, y);
  // 只在尺寸/界面状态真正变化时记一行，状态轮询不会重复刷日志。
  logPerformance(
    "mirror-fit",
    "ms=" + (Date.now() - startedAt) +
      " size=" + contentWidth + "x" + contentHeight +
      " stream=" + width + "x" + height +
      " dock=" + dockWidth +
      " panel=" + panelWidth +
      " settings=" + (mirrorChromeState.settingsOpen ? 1 : 0),
  );
}

/** 界面状态（Dock 收起、设置页打开）变化后重新贴合窗口，避免画面两侧留下黑边。 */
function refitMirrorWindow(): void {
  const size = mirrorStreamSize;
  if (size === null) return;
  mirrorWindowStreamKey = null;
  fitMirrorWindowToStream(size.width, size.height);
}

/** 渲染层同步投屏窗口的 Dock 收起/设置页状态；主进程据此调整内容宽度。 */
function handleMirrorChrome(value: unknown): void {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  const record = expectRecord(value, "投屏窗口界面参数不正确。");
  if (typeof record.dockCollapsed !== "boolean" || typeof record.settingsOpen !== "boolean") {
    throw new Error("投屏窗口界面参数不正确。");
  }
  const controlHeight = record.controlHeight === undefined ? 0 : record.controlHeight;
  if (typeof controlHeight !== "number" || !Number.isInteger(controlHeight) || controlHeight < 0 || controlHeight > 160) throw new Error("投屏控制条尺寸不正确。");
  // 面板字段缺省时保留主进程当前值：首次加载竞态下渲染层尚未拿到窗口状态，不能覆盖主窗口已打开的请求。
  const automationPanelOpen =
    record.automationPanelOpen === undefined ? mirrorChromeState.automationPanelOpen : record.automationPanelOpen;
  const automationPanelMounted =
    record.automationPanelMounted === undefined ? mirrorChromeState.automationPanelMounted : record.automationPanelMounted;
  if (typeof automationPanelOpen !== "boolean" || typeof automationPanelMounted !== "boolean") {
    throw new Error("投屏窗口界面参数不正确。");
  }
  if (mirrorChromeState.dockCollapsed === record.dockCollapsed && mirrorChromeState.settingsOpen === record.settingsOpen
    && (mirrorChromeState.controlHeight ?? 0) === controlHeight
    && mirrorChromeState.automationPanelOpen === automationPanelOpen
    && mirrorChromeState.automationPanelMounted === automationPanelMounted) return;
  mirrorChromeState = {
    dockCollapsed: record.dockCollapsed,
    settingsOpen: record.settingsOpen,
    controlHeight,
    automationPanelOpen,
    automationPanelMounted,
  };
  refitMirrorWindow();
}

function handleMirrorTrackpad(value: unknown): boolean {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  const record = expectRecord(value, "触控板参数不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH);
  const sessionId = expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH);
  if (typeof record.enabled !== "boolean") throw new Error("触控板参数不正确。");
  const bounds = normalizeTrackpadBounds(record.bounds);
  const context = activeMirrorContext;
  // 旧窗口的清理请求也不能关闭新会话的过滤器。
  if (!context || context.deviceKey !== deviceKey || context.sessionId !== sessionId) throw new Error("投屏会话已变化。");
  // 两种手机都需要物理滚动时间和松手信号，不把系统惯性再次送到手机。
  const enabled = record.enabled && (context.deviceKind === "iphone"
    || isAndroidScrcpySession(context, activeMirrorControl));
  try {
    const active = mirrorTrackpad.configure(enabled, window.getNativeWindowHandle(), bounds, (sample) => {
      if (window.isDestroyed() || window !== mirrorWindow || activeMirrorContext?.sessionId !== sessionId) return;
      window.webContents.send(IPC.mirrorTrackpadSample, { ...sample, sessionId });
    });
    mirrorTrackpadStatsKey = "";
    logPerformance("mirror.trackpad", "native=" + (active ? "enabled" : "disabled"));
    return active;
  } catch {
    logPerformance("mirror.trackpad", "native=unavailable");
    throw new Error("原生触控板增强未加载，请重新构建 macOS 应用；普通控制仍可使用。");
  }
}

/** 弹出原生确认框，允许为当前 iPhone 挂载重启后失效的临时开发者镜像。 */
async function confirmIosDeveloperImagePreparation(scope: "start" | "control"): Promise<void> {
  if (process.platform !== "darwin" && process.platform !== "win32") {
    throw new Error("当前系统平台不支持准备 iPhone 开发者镜像。");
  }
  const win = mirrorWindow;
  if (win === null || win.isDestroyed()) {
    throw new Error("投屏窗口尚未打开。");
  }
  const isWindows = process.platform === "win32";
  const answer = await dialog.showMessageBox(win, {
    type: "question",
    title: isWindows ? "准备 iPhone USB 投屏与控制" : "准备 iPhone USB 控制",
    message: isWindows
      ? "允许为当前 iPhone 准备临时开发者镜像以启用纯 USB 投屏与控制吗？"
      : "允许使用本机 Xcode 开发者镜像准备这台 iPhone 的 USB 控制吗？",
    detail: isWindows
      ? "若本机尚未缓存 Apple 开发者镜像组件，将先通过 HTTPS 下载并缓存至本地应用目录；随后向 Apple 的 HTTPS 授权服务发送设备 ECID、芯片参数和 nonce，挂载重启手机后自动失效的临时开发者镜像。不会安装手机 App、开启开发者模式、替换 Windows USB 驱动（不影响 WPD/AFC 导图）或主动重启手机。请保持 iPhone 解锁。"
      : "会向 Apple 的 HTTPS 授权服务发送设备 ECID、芯片参数和 nonce，并挂载重启后失效的临时开发者镜像。不会安装手机 App、开启开发者模式、替换 USB 驱动或主动重启手机。请保持 iPhone 解锁。",
    buttons: ["取消", "同意并准备"],
    defaultId: 0,
    cancelId: 0,
    noLink: true,
  });
  if (answer.response !== 1) {
    logPerformance("mirror-prepare", "dialog=cancelled scope=" + scope + " platform=" + process.platform);
    throw new Error("已取消开发者镜像准备。");
  }
  logPerformance("mirror-prepare", "dialog=confirmed scope=" + scope + " platform=" + process.platform);
}

async function handleStartMirror(requestValue: unknown): Promise<MirrorSessionInfo> {
  const record = expectRecord(requestValue, "投屏参数不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "投屏设备参数不正确。", MAX_ID_LENGTH);
  const quality = normalizeMirrorQuality(record.quality);
  if (record.prepareImage !== undefined && typeof record.prepareImage !== "boolean") {
    throw new Error("镜像准备参数不正确。");
  }
  const prepareImage = record.prepareImage === true;
  if (record.audio !== undefined && typeof record.audio !== "boolean") {
    throw new Error("声音采集参数不正确。");
  }
  const audio = record.audio === true;
  if (prepareImage) {
    await confirmIosDeveloperImagePreparation("start");
  }
  // 统计耗时从确认弹窗之后开始算，避免人工点确认拉高建连延迟指标。
  const startedAt = Date.now();
  // 投屏会话自带剪贴板同步；未投屏的后台剪贴板会话必须先让位，避免抢设备/控制通道。
  stopClipboardWatch();
  stopIosClipboardSession();
  stopMirrorClipboard();
  mirrorTrackpad.stop();
  // 渲染层重试 start 时，先给上一段会话收尾，避免它的汇总被覆盖而丢失。
  finalizeMirrorTrace("replaced");
  activeMirrorContext = null;
  activeMirrorControl = null;
  mirrorStartedAt = startedAt;
  mirrorFirstFrameLogged = false;
  try {
    const raw = await requireSidecar().request<unknown>(
      SIDECAR_METHODS.mirrorStart,
      { deviceKey, quality, audio, ...(prepareImage ? { prepareImage: true } : {}) },
      prepareImage ? 210_000 : undefined,
    );
    const session = normalizeMirrorSession(raw);
    activeMirrorContext = session;
    mirrorTrace = createMirrorSessionTrace(startedAt, session.transport ?? "mjpeg", session.quality ?? "unknown");
    fitMirrorWindowToStream(session.width, session.height);
    logPerformance(
      "mirror-start",
      "ms=" + (Date.now() - startedAt) +
        " kind=" + session.deviceKind +
        " quality=" + session.quality +
        " transport=" + session.transport +
        " audio=" + (audio ? 1 : 0) +
        " prepare=" + (prepareImage ? 1 : 0) +
        " size=" + (session.width ?? "?") + "x" + (session.height ?? "?") +
        " fps=" + session.fps,
    );
    // Android 控制通道由 mirror.start 一并建好：立即建剪贴板基线，避免等首次状态轮询
    // 期间手机新复制的文案被当成基线丢掉；窗口不可见时 startAuto 会返回 false，由状态轮询重试。
    if (isAndroidScrcpySession(session, activeMirrorControl)) startMirrorClipboardAuto(session);
    return session;
  } catch (error) {
    mirrorStartedAt = null;
    mirrorTrace = null;
    logPerformance("mirror-start", "ms=" + (Date.now() - startedAt) + " audio=" + (audio ? 1 : 0) + " prepare=" + (prepareImage ? 1 : 0) + " failed=1");
    scheduleIosClipboardCheck();
    throw error;
  }
}

async function handleMirrorStatus(): Promise<MirrorStatus> {
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mirrorStatus);
  const status = normalizeMirrorStatus(raw);
  // 首帧只在第一次观测到 frames>0 时记一行；后续轮询不再刷 performance.log。
  if (
    status.active &&
    status.frames > 0 &&
    !mirrorFirstFrameLogged &&
    mirrorStartedAt !== null &&
    activeMirrorContext !== null &&
    status.sessionId === activeMirrorContext.sessionId
  ) {
    mirrorFirstFrameLogged = true;
    const firstFrameMs = Date.now() - mirrorStartedAt;
    if (mirrorTrace !== null) noteMirrorTraceFirstFrame(mirrorTrace, firstFrameMs);
    logPerformance(
      "mirror-first-frame",
      "ms=" + firstFrameMs +
        " frames=" + status.frames +
        " transport=" + status.transport,
    );
  }
  if (mirrorTrace !== null && status.active) {
    noteMirrorTraceStatus(mirrorTrace, status.frames, status.sourceFps ?? null);
  }
  if (!status.active || status.sessionId !== activeMirrorContext?.sessionId || status.deviceKey !== activeMirrorContext?.deviceKey) {
    // 会话在手机侧失活（拔线、编码器退出）时状态轮询先发现，也要留下汇总。
    finalizeMirrorTrace("lost");
    stopMirrorClipboard();
    activeMirrorContext = null;
    activeMirrorControl = null;
    scheduleIosClipboardCheck();
  } else {
    activeMirrorControl = status.control ?? null;
    if (status.deviceKind === "iphone" && !activeMirrorControl?.clipboard) stopMirrorClipboard();
    // Android scrcpy 投屏期间、以及 iPhone CoreDevice 控制就绪（ready+clipboard）期间，
    // 自动把手机新复制的内容映射到电脑；窗口不可见时暂停，可见后自动恢复。
    // startMirrorClipboardAuto 对同一会话幂等，控制重连时先经 stopMirrorClipboard 复位再重新建立基线。
    const iosClipboardReady = status.deviceKind === "iphone"
      && activeMirrorControl?.transport === "coredevice"
      && activeMirrorControl.ready === true
      && activeMirrorControl.clipboard === true;
    if (activeMirrorContext !== null && (isAndroidScrcpySession(status, activeMirrorControl) || iosClipboardReady)) {
      startMirrorClipboardAuto(activeMirrorContext);
    }
  }
  // 手机旋转后 sidecar 会从新帧里读到新的宽高，窗口跟着换方向；同一尺寸只调整一次。
  fitMirrorWindowToStream(status.width, status.height);
  return { ...status, clipboard: mirrorClipboard.state() };
}

async function handleMirrorClipboard(raw: unknown) {
  const record = expectRecord(raw, "剪贴板参数不正确。");
  const context: ClipboardContext = {
    deviceKey: expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH),
    sessionId: expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH),
  };
  const action = record.action;
  if (action !== "enable" && action !== "disable" && action !== "copy" && action !== "paste" && action !== "status") {
    throw new Error("不支持的剪贴板操作。");
  }
  return mirrorClipboard.act(context, action);
}

async function handleMirrorRecordStart(raw: unknown): Promise<MirrorRecordingStatus> {
  const record = expectRecord(raw, "录屏参数不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH);
  const sessionId = expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH);
  const startedAt = Date.now();
  await releaseAllMirrorRecordings();
  const response = await requireSidecar().request<unknown>(SIDECAR_METHODS.mirrorRecordStart, {
    deviceKey,
    sessionId,
  });
  const status = normalizeMirrorRecordingStatus(response);
  if (status === undefined) {
    throw new Error("启动录屏失败，状态返回异常。");
  }
  logPerformance("mirror-record", "op=start ms=" + String(Date.now() - startedAt));
  return status;
}

async function handleMirrorRecordStop(raw: unknown): Promise<MirrorRecordingSummary> {
  const record = expectRecord(raw, "录屏参数不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH);
  const sessionId = expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH);
  const startedAt = Date.now();
  const response = await requireSidecar().request<unknown>(
    SIDECAR_METHODS.mirrorRecordStop,
    { deviceKey, sessionId },
    15_000,
  );
  const summary = registerMirrorRecordingEntry(response);
  logPerformance(
    "mirror-record",
    "op=stop ms=" +
      String(Date.now() - startedAt) +
      " duration_ms=" +
      String(summary.durationMs) +
      " bytes=" +
      String(summary.size),
  );
  return summary;
}

async function handleMirrorRecordCopy(raw: unknown): Promise<CopyResult> {
  const record = expectRecord(raw, "复制录屏参数不正确。");
  const recordingId = typeof record.recordingId === "string" ? record.recordingId : "";
  if (!isPreviewToken(recordingId)) {
    throw new Error("录屏句柄已失效，请重新录制。");
  }
  const entry = mirrorRecordings.get(recordingId);
  if (entry === undefined) {
    throw new Error("录屏文件已释放，请重新录制。");
  }
  if (videoCopyInFlight) {
    throw new Error("正在复制视频，请稍候。");
  }
  videoCopyInFlight = true;
  const startedAt = Date.now();
  try {
    let sourceSize = 0;
    try {
      sourceSize = (await fsPromises.stat(entry.path)).size;
    } catch {
      throw new Error("录屏文件已不可用，请重新录制。");
    }
    if (sourceSize <= 0) {
      throw new Error("录屏文件尚未准备完成。");
    }
    if (sourceSize > MAX_CLIPBOARD_VIDEO_BYTES) {
      throw new Error(
        "录屏大小为 " + formatHumanSize(sourceSize) + "，超过 150 MB 剪贴板限制，请点击「保存」保存到本地。",
      );
    }
    const filename = formatMirrorRecordingFileName(entry.createdAt);
    const clipboardFile = await copyVideoIntoClipboardFiles(entry.path, filename);
    await writeVideoFileToSystemClipboard(clipboardFile);
    logPerformance(
      "mirror-record",
      "op=copy ms=" + String(Date.now() - startedAt) + " bytes=" + String(sourceSize),
    );
    return { ok: true };
  } finally {
    videoCopyInFlight = false;
  }
}

async function handleMirrorRecordSave(raw: unknown): Promise<MirrorRecordSaveResult> {
  const record = expectRecord(raw, "保存录屏参数不正确。");
  const recordingId = typeof record.recordingId === "string" ? record.recordingId : "";
  if (!isPreviewToken(recordingId)) {
    throw new Error("录屏句柄已失效，请重新录制。");
  }
  const entry = mirrorRecordings.get(recordingId);
  if (entry === undefined) {
    throw new Error("录屏文件已释放，请重新录制。");
  }
  if (mirrorRecordingSaveInFlight) {
    throw new Error("正在保存录屏，请稍候。");
  }
  mirrorRecordingSaveInFlight = true;
  const startedAt = Date.now();
  try {
    let sourceSize = 0;
    try {
      sourceSize = (await fsPromises.stat(entry.path)).size;
    } catch {
      throw new Error("录屏文件已不可用，请重新录制。");
    }
    if (sourceSize <= 0) {
      throw new Error("录屏文件尚未准备完成。");
    }
    const filename = formatMirrorRecordingFileName(entry.createdAt);
    let defaultDir = os.homedir();
    try {
      defaultDir = app.getPath("downloads");
    } catch {
      defaultDir = os.homedir();
    }
    const saveOptions = {
      title: "保存投屏录屏",
      buttonLabel: "保存",
      defaultPath: path.join(defaultDir, filename),
      filters: [{ name: "MP4 视频", extensions: ["mp4"] }],
    };
    const win = mirrorWindow !== null && !mirrorWindow.isDestroyed() ? mirrorWindow : null;
    const dialogResult =
      win !== null
        ? await dialog.showSaveDialog(win, saveOptions)
        : await dialog.showSaveDialog(saveOptions);
    if (dialogResult.canceled || !dialogResult.filePath || dialogResult.filePath.trim().length === 0) {
      return { saved: false };
    }
    let destination = dialogResult.filePath.trim();
    if (path.extname(destination).toLowerCase() !== ".mp4") {
      destination += ".mp4";
    }
    await fsPromises.mkdir(path.dirname(destination), { recursive: true });
    await fsPromises.copyFile(entry.path, destination);
    logPerformance(
      "mirror-record",
      "op=save ms=" + String(Date.now() - startedAt) + " bytes=" + String(sourceSize),
    );
    return { saved: true };
  } finally {
    mirrorRecordingSaveInFlight = false;
  }
}

async function handleMirrorRecordDiscard(raw: unknown): Promise<void> {
  const record = expectRecord(raw, "清理录屏参数不正确。");
  const recordingId = typeof record.recordingId === "string" ? record.recordingId : "";
  if (!isPreviewToken(recordingId)) {
    return;
  }
  await releaseMirrorRecordingById(recordingId);
}

async function handleCloseMirrorWindow(): Promise<void> {
  const startedAt = Date.now();
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) return;
  mirrorWindowCloseReason = "ipc";
  window.close();
  logPerformance("mirror-window-close", "ms=" + (Date.now() - startedAt));
}

async function handleSendMirrorInput(requestValue: unknown): Promise<void> {
  const request = normalizeMirrorInputRequest(requestValue);
  if (request.expiresAtMs !== undefined && request.expiresAtMs <= Date.now()) return;
  const deadline = request.expiresAtMs === undefined ? undefined : Math.min(request.expiresAtMs, Date.now() + 32);
  await requireSidecar().request(SIDECAR_METHODS.mirrorInput, {
    event: request.event,
    deviceKey: request.deviceKey,
    sessionId: request.sessionId,
    seq: request.seq,
    ...(deadline !== undefined ? { expiresAtMs: deadline } : {}),
  });
}

function mirrorWindowState(window: BrowserWindow): MirrorWindowState {
  return {
    alwaysOnTop: window.isAlwaysOnTop(),
    fullscreen: window.isFullScreen(),
    automationPanelOpen: mirrorChromeState.automationPanelOpen,
  };
}

function handleSetMirrorAlwaysOnTop(enabled: unknown): MirrorWindowState {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  if (typeof enabled !== "boolean") throw new Error("投屏置顶参数不正确。");
  window.setAlwaysOnTop(enabled, "floating");
  return mirrorWindowState(window);
}

function handleSetMirrorFullscreen(enabled: unknown): MirrorWindowState {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  if (typeof enabled !== "boolean") throw new Error("投屏全屏参数不正确。");
  if (enabled) endMirrorWindowDrag("fullscreen");
  window.setFullScreen(enabled);
  return mirrorWindowState(window);
}

function handleGetMirrorWindowState(): MirrorWindowState {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  return mirrorWindowState(window);
}

function clampMirrorWindowDragCoordinate(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), Math.max(min, max));
}

/** 结束顶栏拖动（幂等）：渲染层抬手、窗口失焦/隐藏/关闭、进入全屏或销毁都走这里。 */
function endMirrorWindowDrag(reason: "renderer" | "blur" | "hide" | "closed" | "fullscreen" | "destroyed"): void {
  const drag = mirrorWindowDrag;
  if (drag === null) return;
  mirrorWindowDrag = null;
  clearInterval(drag.timer);
  logPerformance("mirror-drag", "end=" + reason);
}

/**
 * 开始顶栏拖动：记录起点光标与窗口 bounds，16ms 后用系统光标位移量移动窗口。
 * 横向保留至少 160px 可见、顶部不低于工作区上沿、顶栏不越过工作区底部；全屏或
 * 投屏窗口不存在时返回 false。重复 start 幂等，避免多次指针事件叠加定时器。
 */
function handleStartMirrorWindowDrag(): boolean {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed() || window.isFullScreen()) return false;
  const current = mirrorWindowDrag;
  if (current !== null) return current.window === window;
  const cursor = screen.getCursorScreenPoint();
  const bounds = window.getBounds();
  const timer = setInterval(() => {
    const drag = mirrorWindowDrag;
    if (drag === null) return;
    const target = drag.window;
    if (target.isDestroyed()) {
      endMirrorWindowDrag("destroyed");
      return;
    }
    if (target.isFullScreen()) {
      endMirrorWindowDrag("fullscreen");
      return;
    }
    const pointer = screen.getCursorScreenPoint();
    const area = screen.getDisplayNearestPoint(pointer).workArea;
    const keepX = Math.min(MIRROR_WINDOW_DRAG_KEEP_VISIBLE_WIDTH, drag.width);
    const nextX = Math.round(clampMirrorWindowDragCoordinate(
      drag.startX + pointer.x - drag.startCursorX,
      area.x - drag.width + keepX,
      area.x + area.width - keepX,
    ));
    const nextY = Math.round(clampMirrorWindowDragCoordinate(
      drag.startY + pointer.y - drag.startCursorY,
      area.y,
      area.y + area.height - MIRROR_WINDOW_TOPBAR_HEIGHT,
    ));
    const bounds = target.getBounds();
    if (bounds.x !== nextX || bounds.y !== nextY) target.setPosition(nextX, nextY, false);
  }, MIRROR_WINDOW_DRAG_INTERVAL_MS);
  mirrorWindowDrag = {
    window,
    startCursorX: cursor.x,
    startCursorY: cursor.y,
    startX: bounds.x,
    startY: bounds.y,
    width: bounds.width,
    height: bounds.height,
    timer,
  };
  logPerformance("mirror-drag", "start");
  return true;
}

/** 渲染统计字段上限：任一项越界都整条丢弃，只留下限频 warn。 */
const MIRROR_RENDER_MAX_FPS = 240;
const MIRROR_RENDER_MAX_DIMENSION = 16384;
const MIRROR_RENDER_MAX_DROPS = 1_000_000;
const MIRROR_RENDER_MAX_LATENCY_MS = 60_000;
/** 非法统计的 warn 限频：60 秒最多一行，避免渲染层异常时刷屏。 */
const MIRROR_LOG_WARN_INTERVAL_MS = 60_000;
let lastMirrorLogWarnAt = 0;
let droppedMirrorLogCount = 0;

function warnMirrorRenderStats(reason: string): void {
  droppedMirrorLogCount += 1;
  const now = Date.now();
  if (now - lastMirrorLogWarnAt < MIRROR_LOG_WARN_INTERVAL_MS) return;
  lastMirrorLogWarnAt = now;
  console.warn("mirror.renderer stats dropped reason=" + reason + " count=" + droppedMirrorLogCount);
  droppedMirrorLogCount = 0;
}

/** 延迟字段：null 合法（无采样），undefined 表示非法。 */
function readMirrorRenderLatency(value: unknown): number | null | undefined {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > MIRROR_RENDER_MAX_LATENCY_MS) {
    return undefined;
  }
  return Math.round(value * 10) / 10;
}

/** 校验渲染层上报：只接受有限数字和白名单 transport，越界即丢弃。 */
function normalizeMirrorRenderStats(value: unknown): { stats: MirrorRenderStats } | { reason: string } {
  if (!isRecord(value)) return { reason: "shape" };
  const transport = value.transport;
  if (transport !== "h264" && transport !== "mjpeg") return { reason: "transport" };
  const fps = value.fps;
  if (typeof fps !== "number" || !Number.isFinite(fps) || fps < 0 || fps > MIRROR_RENDER_MAX_FPS) {
    return { reason: "fps" };
  }
  const drops = value.drops;
  if (typeof drops !== "number" || !Number.isInteger(drops) || drops < 0 || drops > MIRROR_RENDER_MAX_DROPS) {
    return { reason: "drops" };
  }
  const width = value.width;
  const height = value.height;
  if (typeof width !== "number" || !Number.isInteger(width) || width < 1 || width > MIRROR_RENDER_MAX_DIMENSION) {
    return { reason: "size" };
  }
  if (typeof height !== "number" || !Number.isInteger(height) || height < 1 || height > MIRROR_RENDER_MAX_DIMENSION) {
    return { reason: "size" };
  }
  const firstFrameMs = readMirrorRenderLatency(value.firstFrameMs);
  const decodeP50Ms = readMirrorRenderLatency(value.decodeP50Ms);
  const decodeP95Ms = readMirrorRenderLatency(value.decodeP95Ms);
  if (firstFrameMs === undefined) return { reason: "first_frame" };
  if (decodeP50Ms === undefined || decodeP95Ms === undefined) return { reason: "decode" };
  // p50 不可能大于 p95：出现即视为字段错位，整条丢弃。
  if (decodeP50Ms !== null && decodeP95Ms !== null && decodeP50Ms > decodeP95Ms) return { reason: "decode_order" };
  return {
    stats: {
      fps: Math.round(fps * 10) / 10,
      firstFrameMs,
      decodeP50Ms,
      decodeP95Ms,
      drops,
      width,
      height,
      transport,
    },
  };
}

/** 渲染层每 5 秒一条，写进 performance.log；非法输入只 warn 不抛错（避免渲染层重试）。 */
function handleMirrorRenderLog(value: unknown): void {
  const normalized = normalizeMirrorRenderStats(value);
  if ("reason" in normalized) {
    warnMirrorRenderStats(normalized.reason);
    return;
  }
  const stats = normalized.stats;
  const trackpad = mirrorTrackpad.stats();
  if (trackpad !== null) {
    const key = trackpad.physicalEvents + ":" + trackpad.momentumForwarded + ":" + trackpad.endedEvents + ":" + trackpad.inputDropped;
    if (key !== mirrorTrackpadStatsKey) {
      mirrorTrackpadStatsKey = key;
      logPerformance("mirror.trackpad", "physical=" + trackpad.physicalEvents + " momentum="
        + trackpad.momentumForwarded + " ended=" + trackpad.endedEvents + " stale_or_full=" + trackpad.inputDropped);
    }
  }
  // 渲染层每 5 秒一条：累计进会话汇总，会话结束时给出最低 fps 与最大解码 p95。
  if (mirrorTrace !== null) {
    noteMirrorTraceRender(mirrorTrace, {
      fps: stats.fps,
      decodeP95Ms: stats.decodeP95Ms,
      drops: stats.drops,
    });
  }
  logPerformance(
    "mirror.renderer",
    "fps=" + stats.fps.toFixed(1) +
      " first_frame_ms=" + (stats.firstFrameMs === null ? "-" : stats.firstFrameMs.toFixed(1)) +
      " decode_p50_ms=" + (stats.decodeP50Ms === null ? "-" : stats.decodeP50Ms.toFixed(1)) +
      " decode_p95_ms=" + (stats.decodeP95Ms === null ? "-" : stats.decodeP95Ms.toFixed(1)) +
      " drops=" + stats.drops +
      " size=" + stats.width + "x" + stats.height +
      " transport=" + stats.transport,
  );
}

/** 应用退出前兜底停止脚本；sidecar 的 shutdown 还会再清理一次。 */
async function stopAutomationBeforeExit(): Promise<void> {
  const client = sidecar;
  if (!isAutomationActive() || client === null || !client.isRunning) return;
  try {
    await client.request(SIDECAR_METHODS.automationStop);
  } catch {
    // shutdown 会再尝试停止，这里不阻塞退出。
  }
}

// ---------- IPC 处理 ----------

async function handleListDevices(probeMedia = false): Promise<DevicesSnapshot> {
  const epoch = deviceSelectionEpoch;
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.devicesRefresh, { probeMedia });
  const snapshot = normalizeDevicesSnapshot(raw);
  // 探测期间可能切换设备。旧响应不能重启上一台手机的剪贴板会话。
  if (epoch !== deviceSelectionEpoch) return lastDevicesSnapshot ?? snapshot;
  return rememberDevicesSnapshot(snapshot);
}

async function handleSelectDevice(deviceKey: unknown): Promise<DevicesSnapshot> {
  const key = expectNonEmptyString(deviceKey, "设备参数不正确。", MAX_ID_LENGTH);
  const epoch = ++deviceSelectionEpoch;
  // 切设备后后台会话必须换到新设备；先停掉旧会话，新会话由设备快照触发重建。
  stopClipboardWatch();
  stopIosClipboardSession();
  // 切设备后旧投屏画面不再有意义，先停止采集；投屏窗口会显示“已停止”。
  if (mirrorWindow !== null && !mirrorWindow.isDestroyed()) {
    await stopMirrorSession();
  }
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.devicesSelect, { key });
  const snapshot = normalizeDevicesSnapshot(raw);
  if (epoch !== deviceSelectionEpoch) return lastDevicesSnapshot ?? snapshot;
  // 同时作废在选择请求发出后、选择确认前开始的轮询。
  deviceSelectionEpoch += 1;
  return rememberDevicesSnapshot(snapshot);
}

async function handleSetIphoneChannel(channel: unknown): Promise<void> {
  if (channel !== "wpd" && channel !== "afc") {
    throw new Error("iPhone 连接通道参数不正确。");
  }
  await requireSidecar().request<unknown>(SIDECAR_METHODS.setIphoneChannel, { channel });
}

// ---------- 传输文字（真实后端 GET/POST） ----------

type FetchResponse = Awaited<ReturnType<typeof net.fetch>>;

interface BoundedBody {
  bytes: Buffer;
  overflowed: boolean;
}

/**
 * 有界读取响应体：超过上限立刻取消流，绝不把整个响应读进内存。
 * 供 256 KB 成功正文与最多 4 KB 的错误响应使用；错误响应只用于释放连接，
 * 调用方不得把它的正文写进异常或日志。
 */
async function readBoundedBody(response: FetchResponse, limitBytes: number): Promise<BoundedBody> {
  const body = response.body;
  if (body === null) return { bytes: Buffer.alloc(0), overflowed: false };
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  let overflowed = false;
  try {
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      const value = chunk.value;
      if (value === undefined) continue;
      if (total + value.byteLength > limitBytes) {
        overflowed = true;
        const remain = limitBytes - total;
        if (remain > 0) chunks.push(value.subarray(0, remain));
        total = limitBytes;
        try {
          await reader.cancel();
        } catch {
          // 流已结束时取消失败可忽略。
        }
        break;
      }
      total += value.byteLength;
      chunks.push(value);
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // 取消后释放锁可能抛错，忽略即可。
    }
  }
  const merged = Buffer.alloc(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { bytes: merged, overflowed };
}

/** 与 app.py 的 _parse_device_message_response 保持一致的响应解析。 */
function parseDeviceTextResponse(bytes: Buffer, mode: "get" | "send"): string {
  const raw = bytes.toString("utf8").trim();
  if (raw.length === 0) {
    if (mode === "get") throw new Error("后端没有返回文案。");
    return "";
  }
  let payload: unknown;
  try {
    payload = JSON.parse(raw);
  } catch {
    return raw;
  }
  if (typeof payload === "string") return payload;
  if (isRecord(payload)) {
    for (const key of ["message", "msg", "text", "data"]) {
      const value = payload[key];
      if (typeof value === "string") return value;
    }
  }
  if (mode === "get") throw new Error("后端 JSON 响应中缺少 message 文案字段。");
  return "";
}

/** 按 deviceKey 从最近一次真实设备快照取设备 ID；缓存没有时刷新一次。 */
async function resolveDeviceTextTarget(deviceKeyValue: unknown): Promise<{ key: string; identifier: string }> {
  const key = expectNonEmptyString(deviceKeyValue, "传输文字参数不正确。", MAX_ID_LENGTH);
  const findDevice = (): DeviceInfo | undefined =>
    lastDevicesSnapshot?.devices.find((device) => device.key === key);
  let device = findDevice();
  if (device === undefined) {
    await handleListDevices();
    device = findDevice();
  }
  if (device === undefined || device.identifier.trim().length === 0) {
    throw new Error("当前手机缺少可用的设备 ID。");
  }
  return { key, identifier: device.identifier };
}

/**
 * 发起一次传输文字请求。设备 ID 只作为 path segment 百分号编码进 URL；
 * 超时/网络/大小错误映射为中文提示，原始底层错误与 URL 不进入错误文案。
 */
async function requestDeviceTextBytes(
  apiOrigin: string,
  identifier: string,
  mode: "GET" | "POST",
  message: string | null,
): Promise<Buffer> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DEVICE_TEXT_TIMEOUT_MS);
  const url = textApiMessageUrl(apiOrigin, identifier);
  try {
    const headers: Record<string, string> = { Accept: "application/json, text/plain" };
    let body: Buffer | undefined;
    if (mode === "POST") {
      headers["Content-Type"] = "application/json; charset=utf-8";
      body = Buffer.from(JSON.stringify({ message: message ?? "" }), "utf8");
    }
    let response: FetchResponse;
    try {
      response = await net.fetch(url, {
        method: mode,
        headers,
        body,
        signal: controller.signal,
      });
    } catch {
      if (controller.signal.aborted) throw new Error("文案后端请求超时（15 秒）。");
      throw new Error("无法连接文案后端，请检查网络后重试。");
    }
    if (!response.ok) {
      // 只把有界正文读掉以释放连接；后端正文可能含任意内容，不得进入
      // 错误文案、日志或 IPC，只保留固定中文与 HTTP 状态码。
      try {
        await readBoundedBody(response, 4096);
      } catch {
        /* 正文读取失败不改变错误结论。 */
      }
      throw new Error(
        "文案后端返回 HTTP " + String(response.status) + "，请稍后重试。",
      );
    }
    const bounded = await readBoundedBody(response, DEVICE_TEXT_MAX_RESPONSE_BYTES);
    if (bounded.overflowed) throw new Error("文案后端响应超过 256 KB，已拒绝处理。");
    return bounded.bytes;
  } catch (error) {
    if (controller.signal.aborted) throw new Error("文案后端请求超时（15 秒）。");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

async function handleGetDeviceText(request: unknown): Promise<DeviceTextResult> {
  const record = expectRecord(request, "传输文字参数不正确。");
  const apiOrigin = normalizeTextApiOrigin(record.apiOrigin);
  return runDeviceTextRequest(async () => {
    const target = await resolveDeviceTextTarget(record.deviceKey);
    const bytes = await requestDeviceTextBytes(apiOrigin, target.identifier, "GET", null);
    const text = parseDeviceTextResponse(bytes, "get");
    let clipboardCopied = true;
    try {
      clipboard.writeText(text);
    } catch {
      clipboardCopied = false;
      console.warn("传输文字：已获取文案，但写入系统剪贴板失败。");
    }
    return { deviceKey: target.key, text, clipboardCopied };
  });
}

async function handleSendDeviceText(request: unknown): Promise<DeviceTextSendResult> {
  const record = expectRecord(request, "传输文字参数不正确。");
  const message = record.message;
  if (typeof message !== "string") throw new Error("传输文字参数不正确。");
  if (message.trim().length === 0) throw new Error("请输入要发送的文案。");
  if (Buffer.byteLength(message, "utf8") > DEVICE_TEXT_MAX_MESSAGE_BYTES) {
    throw new Error("文案超过 64 KB，未发送。");
  }
  const apiOrigin = normalizeTextApiOrigin(record.apiOrigin);
  return runDeviceTextRequest(async () => {
    const target = await resolveDeviceTextTarget(record.deviceKey);
    const bytes = await requestDeviceTextBytes(apiOrigin, target.identifier, "POST", message);
    // 发送成功的响应体与 Tk 版一致：只读取并校验大小，不展示内容。
    parseDeviceTextResponse(bytes, "send");
    return { deviceKey: target.key };
  });
}

async function runDeviceTextRequest<T>(task: () => Promise<T>): Promise<T> {
  if (deviceTextRequestInFlight) throw new Error("文字请求正在进行，请稍候。");
  deviceTextRequestInFlight = true;
  try {
    return await task();
  } finally {
    deviceTextRequestInFlight = false;
  }
}


/** 与 sidecar.py 的连接日志路径规则保持一致；只读取存在的文件。 */
function connectionLogPath(): string {
  const explicit = trimOrDefault(process.env.PMD_CONNECTION_LOG, "");
  if (explicit !== "") return path.resolve(explicit);
  const artifacts = trimOrDefault(process.env.PMD_ARTIFACTS_DIR, "");
  if (artifacts !== "") return path.join(path.resolve(artifacts), "logs", "connection.log");
  if (process.platform === "darwin") {
    return path.join(os.homedir(), "Library", "Logs", "Phone Media", "connection.log");
  }
  if (process.platform === "win32") {
    const localAppData = trimOrDefault(process.env.LOCALAPPDATA, path.join(os.homedir(), "AppData", "Local"));
    return path.join(localAppData, "Phone Media", "Logs", "connection.log");
  }
  const stateHome = trimOrDefault(process.env.XDG_STATE_HOME, path.join(os.homedir(), ".local", "state"));
  return path.join(stateHome, "phone-media", "connection.log");
}

/** 读取一个日志文件；超过 1 MB 时只保留尾部，避免把无界内容读进内存。 */
async function readDiagnosticLog(name: string, filePath: string): Promise<DiagnosticLogFile | null> {
  try {
    const stat = await fsPromises.stat(filePath);
    if (!stat.isFile() || stat.size === 0) return null;
    const file = await fsPromises.readFile(filePath);
    const truncated = file.length > MAX_DIAGNOSTIC_LOG_FILE_BYTES;
    const body = truncated ? file.subarray(file.length - MAX_DIAGNOSTIC_LOG_FILE_BYTES) : file;
    return {
      name,
      text: (truncated ? "[日志仅保留最后 1 MB]\n" : "") + body.toString("utf8"),
    };
  } catch {
    return null;
  }
}

/** 当前设备 ID/名称与媒体文件名不进入上传内容。 */
function collectDiagnosticSecrets(): string[] {
  const secrets: string[] = [];
  for (const device of lastDevicesSnapshot?.devices ?? []) {
    secrets.push(device.key, device.identifier, device.name);
  }
  for (const item of lastMediaSnapshot?.items ?? []) {
    secrets.push(item.filename);
  }
  return secrets;
}

async function handleUploadLogs(request: unknown): Promise<UploadLogsResult> {
  if (logUploadInFlight) throw new Error("日志正在上传，请稍候。");
  const record = expectRecord(request, "上传日志参数不正确。");
  const apiOrigin = normalizeTextApiOrigin(record.apiOrigin);
  logUploadInFlight = true;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LOG_UPLOAD_TIMEOUT_MS);
  try {
    const logs: DiagnosticLogFile[] = [];
    const sidecarLog = await readDiagnosticLog("sidecar.log", path.join(LOGS_DIR, "sidecar.log"));
    if (sidecarLog !== null) logs.push(sidecarLog);
    const performanceLog = await readDiagnosticLog("performance.log", path.join(LOGS_DIR, "performance.log"));
    if (performanceLog !== null) logs.push(performanceLog);
    const connectionLog = await readDiagnosticLog("connection.log", connectionLogPath());
    if (connectionLog !== null) logs.push(connectionLog);
    // 投屏专项日志：只在存在时上传，未开过投屏的会话不会多传一个空文件。
    const mirrorLog = await readDiagnosticLog("mirror.log", path.join(LOGS_DIR, "mirror.log"));
    if (mirrorLog !== null) logs.push(mirrorLog);
    if (logs.length === 0) throw new Error("没有找到可上传的日志。");
    const snapshot = lastDevicesSnapshot;
    const activeDevice = snapshot?.devices.find((device) => device.key === snapshot.activeKey) ?? null;
    const { json, bytes } = buildDiagnosticPayload(
      {
        generatedAt: new Date().toISOString(),
        appVersion: app.getVersion(),
        electronVersion: process.versions.electron ?? "unknown",
        platform: process.platform,
        arch: process.arch,
        protocolVersion: DESKTOP_PROTOCOL_VERSION,
        activeDeviceKind: activeDevice?.kind ?? null,
      },
      logs,
      collectDiagnosticSecrets(),
    );
    if (bytes > MAX_LOG_UPLOAD_BYTES) {
      throw new Error("诊断日志超过 2 MB，请清理日志后重试。");
    }
    let response: Awaited<ReturnType<typeof net.fetch>>;
    try {
      response = await net.fetch(textApiLogsUrl(apiOrigin), {
        method: "POST",
        headers: {
          "Content-Type": "application/json; charset=utf-8",
          Accept: "application/json",
        },
        body: json,
        signal: controller.signal,
      });
    } catch {
      if (controller.signal.aborted) throw new Error("日志上传超时（30 秒）。");
      throw new Error("无法连接日志后端，请检查域名和网络后重试。");
    }
    if (!response.ok) {
      // 后端正文不进入错误文案或日志，只保留 HTTP 状态码。
      try {
        await readBoundedBody(response, 4096);
      } catch {
        /* 正文读取失败不改变错误结论。 */
      }
      throw new Error("日志后端返回 HTTP " + String(response.status) + "，请稍后重试。");
    }
    try {
      await readBoundedBody(response, 4096);
    } catch {
      /* 成功响应正文只需要有界读掉。 */
    }
    console.info("诊断日志上传完成 bytes=" + String(bytes));
    return { bytes, uploadedAt: Date.now() };
  } finally {
    clearTimeout(timer);
    logUploadInFlight = false;
  }
}

/** 读取更新清单；只把平台、架构和当前版本发给更新服务。 */
async function fetchUpdateManifest(apiOrigin: string): Promise<{
  currentVersion: string;
  platform: UpdatePlatform;
  arch: UpdateArch;
  manifest: UpdateManifest;
}> {
  const platform = updatePlatformForNode(process.platform);
  if (platform === null) throw new Error("当前系统暂不支持自动更新。");
  const arch = updateArchForNode(process.arch);
  if (arch === null) throw new Error("当前系统架构暂不支持自动更新。");
  const currentVersion = app.getVersion();
  const url = buildUpdateLatestUrl(apiOrigin, platform, arch, currentVersion);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPDATE_CHECK_TIMEOUT_MS);
  try {
    let response: Awaited<ReturnType<typeof net.fetch>>;
    try {
      response = await net.fetch(url, {
        headers: {
          Accept: "application/json",
          "User-Agent": "PhoneMedia/" + currentVersion,
        },
        signal: controller.signal,
      });
    } catch {
      if (controller.signal.aborted) throw new Error("检查更新超时（10 秒）。");
      throw new Error("无法连接更新服务，请检查网络后重试。");
    }
    if (!response.ok) {
      // 后端正文不进入错误文案或日志，只保留 HTTP 状态码。
      try {
        await readBoundedBody(response, 4096);
      } catch {
        /* 正文读取失败不改变错误结论。 */
      }
      if (response.status === 404) throw new Error("更新服务尚未发布当前平台的版本。");
      throw new Error("更新服务返回 HTTP " + String(response.status) + "，请稍后重试。");
    }
    const bounded = await readBoundedBody(response, UPDATE_MANIFEST_MAX_BYTES);
    if (bounded.overflowed) throw new Error("更新清单超过 64 KB，已拒绝处理。");
    let payload: unknown;
    try {
      payload = JSON.parse(bounded.bytes.toString("utf8"));
    } catch {
      throw new Error("更新服务返回的数据格式不正确。");
    }
    let manifest: UpdateManifest;
    try {
      manifest = parseUpdateManifest(payload, { platform, arch, currentVersion });
    } catch {
      throw new Error("更新服务返回的数据格式不正确。");
    }
    // 清单里的安装包地址必须与本次请求的更新服务同源，避免被指向任意主机。
    if (manifest.asset !== null && new URL(manifest.asset.url).origin !== new URL(apiOrigin).origin) {
      throw new Error("更新清单中的安装包地址与更新服务不一致，已拒绝使用。");
    }
    return { currentVersion, platform, arch, manifest };
  } finally {
    clearTimeout(timer);
  }
}

async function handleCheckUpdate(request: unknown): Promise<UpdateCheckResult> {
  const record = expectRecord(request, "检查更新参数不正确。");
  const apiOrigin = normalizeTextApiOrigin(record.apiOrigin);
  const { currentVersion, manifest } = await fetchUpdateManifest(apiOrigin);
  return {
    currentVersion,
    latestVersion: manifest.latestVersion,
    updateAvailable: manifest.asset !== null && isNewerVersion(manifest.latestVersion, currentVersion),
    publishedAt: manifest.publishedAt,
    releaseNotes: manifest.releaseNotes,
    asset: manifest.asset,
  };
}

/** 从下载地址推导安全的本地文件名，并补齐与 kind 一致的扩展名。 */
function updateDownloadFileName(asset: UpdateAsset): string {
  let candidate = "";
  try {
    const parsed = new URL(asset.url);
    const basename = path.basename(parsed.pathname);
    try {
      candidate = decodeURIComponent(basename);
    } catch {
      candidate = basename;
    }
  } catch {
    candidate = "";
  }
  let name = candidate.replace(/[^A-Za-z0-9._-]/gu, "_").replace(/^\.+/u, "").slice(0, 80);
  if (name.length === 0) name = "Phone-Media-update";
  const suffix = "." + asset.kind;
  if (!name.toLowerCase().endsWith(suffix)) name += suffix;
  return name;
}

/** 流式下载并校验字节数与 SHA-256；失败时由调用方清理 .part 文件。 */
async function downloadUpdateAsset(asset: UpdateAsset, destination: string): Promise<number> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), UPDATE_DOWNLOAD_TIMEOUT_MS);
  let handle: Awaited<ReturnType<typeof fsPromises.open>> | null = null;
  try {
    let response: Awaited<ReturnType<typeof net.fetch>>;
    try {
      response = await net.fetch(asset.url, {
        headers: { Accept: "application/octet-stream", "User-Agent": "PhoneMedia" },
        signal: controller.signal,
      });
    } catch {
      if (controller.signal.aborted) throw new Error("下载更新包超时（15 分钟）。");
      throw new Error("无法下载更新包，请检查网络后重试。");
    }
    if (!response.ok) {
      try {
        await readBoundedBody(response, 4096);
      } catch {
        /* 正文读取失败不改变错误结论。 */
      }
      throw new Error("更新包下载返回 HTTP " + String(response.status) + "。");
    }
    if (response.url.length > 0) {
      const finalUrl = new URL(response.url);
      if (finalUrl.protocol !== "http:" && finalUrl.protocol !== "https:") {
        throw new Error("更新包下载地址不是 HTTP(S)，已拒绝处理。");
      }
    }
    const contentLength = response.headers.get("content-length");
    if (contentLength !== null) {
      const declared = Number(contentLength);
      if (Number.isFinite(declared) && declared > UPDATE_ASSET_MAX_BYTES) {
        throw new Error("更新包超过 1 GiB，已拒绝下载。");
      }
    }
    if (response.body === null) throw new Error("更新包内容为空。");
    handle = await fsPromises.open(destination, "w");
    const reader = response.body.getReader();
    const hash = createHash("sha256");
    let total = 0;
    try {
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        const value = chunk.value;
        if (value === undefined) continue;
        total += value.byteLength;
        if (total > asset.size || total > UPDATE_ASSET_MAX_BYTES) {
          throw new Error("更新包大小与清单不一致。");
        }
        hash.update(value);
        await handle.write(value);
      }
    } finally {
      try {
        reader.releaseLock();
      } catch {
        /* 取消后释放锁可能抛错，忽略即可。 */
      }
    }
    if (total !== asset.size) throw new Error("更新包大小与清单不一致。");
    if (hash.digest("hex") !== asset.sha256) {
      throw new Error("更新包校验失败，已删除下载文件。");
    }
    return total;
  } catch (error) {
    if (controller.signal.aborted) throw new Error("下载更新包超时（15 分钟）。");
    throw error;
  } finally {
    clearTimeout(timer);
    if (handle !== null) {
      try {
        await handle.close();
      } catch {
        /* 关闭失败不影响已完成的校验结论。 */
      }
    }
  }
}

const MAC_APP_BUNDLE_ID = "local.phone-media-desktop.ts";

/** 执行一条更新安装所需的系统命令，捕获有界输出；失败时不把完整路径塞进用户提示。 */
function runUpdateCommand(command: string, args: readonly string[], timeoutMs: number): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    let settled = false;
    const append = (current: string, chunk: Buffer): string => {
      if (current.length >= 64 * 1024) return current;
      return current + chunk.toString("utf8").slice(0, 64 * 1024 - current.length);
    };
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      child.kill("SIGKILL");
      reject(new Error("更新安装命令超时。"));
    }, timeoutMs);
    child.stdout?.on("data", (chunk: Buffer) => {
      stdout = append(stdout, chunk);
    });
    child.stderr?.on("data", (chunk: Buffer) => {
      stderr = append(stderr, chunk);
    });
    child.on("error", (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(error);
    });
    child.on("close", (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (code === 0) {
        resolve(stdout);
      } else {
        reject(new Error(stderr.trim() || "更新安装命令失败。"));
      }
    });
  });
}

async function readMacBundleValue(bundlePath: string, key: string): Promise<string> {
  const output = await runUpdateCommand(
    "/usr/bin/plutil",
    ["-extract", key, "raw", "-o", "-", path.join(bundlePath, "Contents", "Info.plist")],
    10_000,
  );
  return output.trim();
}

/**
 * 安装版判定：直接运行 .app 内的 Electron 二进制时 app.isPackaged 可能为 false，
 * 因此同时认打包产物里的 Resources/app/package.json。
 */
function isPackagedRuntime(): boolean {
  if (app.isPackaged) return true;
  return existsSync(path.join(process.resourcesPath, "app", "package.json"));
}

/** 当前运行中的 .app 路径；开发模式或非标准启动返回 null。 */
function currentMacAppBundlePath(): string | null {
  if (process.platform !== "darwin" || !isPackagedRuntime()) return null;
  const executable = app.getPath("exe");
  if (!executable.includes(".app/Contents/MacOS/")) return null;
  return path.resolve(path.dirname(executable), "..", "..");
}

/**
 * macOS 覆盖安装：把 DMG 内的 .app 复制到当前应用旁边，再启动等待脚本。
 * 复制发生在应用仍运行时，只有完整复制并通过 bundle id / 版本校验后才退出。
 */
async function stageMacUpdate(dmgPath: string, version: string): Promise<boolean> {
  const target = currentMacAppBundlePath();
  if (target === null) return false;
  let staged: string | null = null;
  let installed = false;
  let mounted = false;
  const mountDir = await fsPromises.mkdtemp(path.join(os.tmpdir(), "pmd-update-"));
  try {
    const targetId = await readMacBundleValue(target, "CFBundleIdentifier");
    if (targetId !== MAC_APP_BUNDLE_ID) return false;
    await fsPromises.access(path.dirname(target), fsConstants.W_OK);
    await runUpdateCommand(
      "/usr/bin/hdiutil",
      ["attach", "-nobrowse", "-readonly", "-mountpoint", mountDir, dmgPath],
      60_000,
    );
    mounted = true;
    const entries = await fsPromises.readdir(mountDir);
    const appName = entries.find((name) => name.endsWith(".app") && !name.startsWith("."));
    if (appName === undefined) return false;
    const source = path.join(mountDir, appName);
    if ((await readMacBundleValue(source, "CFBundleIdentifier")) !== targetId) return false;
    if ((await readMacBundleValue(source, "CFBundleShortVersionString")) !== version) return false;
    staged = target + ".new-" + String(process.pid);
    await fsPromises.rm(staged, { recursive: true, force: true });
    await runUpdateCommand("/usr/bin/ditto", [source, staged], 240_000);
    if ((await readMacBundleValue(staged, "CFBundleShortVersionString")) !== version) {
      return false;
    }
    await runUpdateCommand("/usr/bin/xattr", ["-dr", "com.apple.quarantine", staged], 10_000).catch(() => "");
    const logFile = path.join(app.getPath("logs"), "update.log");
    await fsPromises.mkdir(path.dirname(logFile), { recursive: true });
    const scriptPath = path.join(app.getPath("temp"), "pmd-update-" + String(process.pid) + ".sh");
    await fsPromises.writeFile(
      scriptPath,
      buildMacInstallScript({ pid: process.pid, targetApp: target, stagedApp: staged, logFile }),
      { encoding: "utf8", mode: 0o700 },
    );
    const child = spawn("/bin/sh", [scriptPath], { detached: true, stdio: "ignore" });
    await new Promise<void>((resolve, reject) => {
      child.once("spawn", () => resolve());
      child.once("error", reject);
    });
    child.unref();
    installed = true;
    setTimeout(() => app.quit(), 2_000);
    return true;
  } catch (error) {
    console.warn("macOS 自动覆盖安装未启动：" + (error instanceof Error ? error.message : "未知错误"));
    return false;
  } finally {
    if (mounted) {
      await runUpdateCommand("/usr/bin/hdiutil", ["detach", mountDir], 30_000).catch(() => "");
    }
    await fsPromises.rm(mountDir, { recursive: true, force: true }).catch(() => undefined);
    if (!installed && staged !== null) {
      await fsPromises.rm(staged, { recursive: true, force: true }).catch(() => undefined);
    }
  }
}

/**
 * Windows 覆盖安装：写一个纯 ASCII 的 cmd 脚本，经 VBScript 以隐藏窗口启动。
 *
 * 路径不写进脚本，而是通过 PMD_UPDATE_* 环境变量传给子进程：中文用户名或
 * %TEMP% 里的非 ASCII 字符在 cmd 的 OEM 代码页下会乱码。脚本先写 ready 标记，
 * 主进程收到后才写 go 标记并退出；没有 go 标记时脚本自行放弃，不会装两次。
 */
async function stageWindowsUpdate(installerPath: string): Promise<boolean> {
  if (process.platform !== "win32" || !isPackagedRuntime()) return false;
  try {
    const systemRoot = process.env.SystemRoot ?? "C:\\Windows";
    const commandShell = process.env.ComSpec ?? path.join(systemRoot, "System32", "cmd.exe");
    if (!existsSync(commandShell)) return false;
    const wscript = path.join(systemRoot, "System32", "wscript.exe");
    const logFile = path.join(app.getPath("logs"), "update.log");
    await fsPromises.mkdir(path.dirname(logFile), { recursive: true });
    const tempDir = app.getPath("temp");
    const readyFile = path.join(tempDir, "pmd-update-" + String(process.pid) + ".ready");
    const goFile = path.join(tempDir, "pmd-update-" + String(process.pid) + ".go");
    const scriptPath = path.join(tempDir, "pmd-update-" + String(process.pid) + ".cmd");
    const launcherPath = path.join(tempDir, "pmd-update-" + String(process.pid) + ".vbs");
    await fsPromises.rm(readyFile, { force: true });
    await fsPromises.rm(goFile, { force: true });
    // 脚本与启动器都是纯 ASCII，用 ascii 编码写盘可以避开 cmd 的代码页问题。
    await fsPromises.writeFile(scriptPath, buildWindowsInstallCommand(), { encoding: "ascii" });
    await fsPromises.writeFile(launcherPath, buildWindowsLauncherScript(), { encoding: "ascii" });
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      ...buildWindowsUpdateEnvironment({
        pid: process.pid,
        installer: installerPath,
        appExe: process.execPath,
        logFile,
        readyFile,
        goFile,
        commandPath: scriptPath,
      }),
    };
    const child = existsSync(wscript)
      ? spawn(wscript, ["//nologo", launcherPath], {
          detached: true,
          stdio: "ignore",
          windowsHide: true,
          env,
        })
      : spawn(commandShell, ["/d", "/s", "/c", scriptPath], {
          detached: true,
          stdio: "ignore",
          windowsHide: true,
          env,
        });
    await new Promise<void>((resolve, reject) => {
      child.once("spawn", () => resolve());
      child.once("error", reject);
    });
    child.unref();
    // 必须等脚本真正写好就绪标记再退出，否则应用先退出会把尚未开始执行的
    // 子进程一起带走；cmd.exe 正常在毫秒级就绪，20 秒是极慢机器的兜底上限。
    if (!(await waitForUpdateReady(readyFile, 20_000))) {
      console.warn("Windows 覆盖安装脚本未在 20 秒内就绪，改为交给用户手动安装。");
      try {
        child.kill();
      } catch {
        /* 子进程可能已经退出。 */
      }
      await fsPromises.rm(readyFile, { force: true }).catch(() => undefined);
      await fsPromises.rm(goFile, { force: true }).catch(() => undefined);
      return false;
    }
    // 写 go 标记表示「现在就装」；脚本收到后才开始等待本进程退出。
    await fsPromises.writeFile(goFile, "go\n", "utf8");
    setTimeout(() => app.quit(), 300);
    // 退出若被侧车子进程拖住，6 秒后强制结束，避免覆盖安装永远等不到应用退出。
    setTimeout(() => app.exit(0), 6_000);
    return true;
  } catch (error) {
    console.warn("Windows 自动覆盖安装未启动：" + (error instanceof Error ? error.message : "未知错误"));
    return false;
  }
}

/** 轮询等待覆盖安装脚本写出的就绪标记，避免依赖固定等待时间。 */
async function waitForUpdateReady(file: string, timeoutMs: number): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (existsSync(file)) return true;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  return existsSync(file);
}

async function performUpdateDownload(apiOrigin: string): Promise<UpdateDownloadResult> {
  const { currentVersion, manifest } = await fetchUpdateManifest(apiOrigin);
  const asset = manifest.asset;
  if (asset === null || !isNewerVersion(manifest.latestVersion, currentVersion)) {
    throw new Error("当前已是最新版本，无需下载。");
  }
  const directory = path.join(app.getPath("temp"), "phone-media-updates", manifest.latestVersion);
  await fsPromises.mkdir(directory, { recursive: true });
  const target = path.join(directory, updateDownloadFileName(asset));
  const partial = target + ".part";
  try {
    const bytes = await downloadUpdateAsset(asset, partial);
    await fsPromises.rm(target, { force: true });
    await fsPromises.rename(partial, target);
    const staged =
      process.platform === "darwin" && asset.kind === "dmg"
        ? await stageMacUpdate(target, manifest.latestVersion)
        : process.platform === "win32" && asset.kind === "exe"
          ? await stageWindowsUpdate(target)
          : false;
    let installMode: UpdateInstallMode = "none";
    let opened = false;
    if (staged) {
      installMode = "auto";
      opened = true;
    } else {
      const openError = await shell.openPath(target);
      if (openError.length > 0) {
        console.warn("更新包已下载，但系统未能打开安装器。");
      } else {
        installMode = "manual";
        opened = true;
      }
    }
    console.info(
      "更新包已下载 version=" +
        manifest.latestVersion +
        " bytes=" +
        String(bytes) +
        " mode=" +
        installMode,
    );
    return { version: manifest.latestVersion, bytes, opened, installMode };
  } catch (error) {
    try {
      await fsPromises.rm(partial, { force: true });
    } catch {
      /* 清理失败不覆盖原始错误。 */
    }
    throw error;
  }
}

async function handleDownloadUpdate(request: unknown): Promise<UpdateDownloadResult> {
  const record = expectRecord(request, "下载更新参数不正确。");
  const apiOrigin = normalizeTextApiOrigin(record.apiOrigin);
  if (updateDownloadInFlight !== null) throw new Error("更新正在下载，请稍候。");
  const task = performUpdateDownload(apiOrigin);
  updateDownloadInFlight = task;
  try {
    return await task;
  } finally {
    updateDownloadInFlight = null;
  }
}

async function handleListMedia(request?: unknown): Promise<MediaSnapshot> {
  const started = Date.now();
  const params: Record<string, unknown> = {};
  if (request !== undefined) {
    const record = expectRecord(request, "截图筛选参数不正确。");
    const key = expectNonEmptyString(record.iosScreenshotsFor, "截图筛选参数不正确。", MAX_ID_LENGTH);
    const device = lastDevicesSnapshot?.devices.find((entry) => entry.key === key);
    if (lastDevicesSnapshot?.activeKey !== key || !canFilterIosScreenshots(process.platform, device?.kind)) {
      throw new Error("请先选择已连接的 iPhone 或 iPad。");
    }
    params.iosScreenshotsFor = key;
  }
  const raw = await requireSidecar().request(SIDECAR_METHODS.mediaList, params);
  const snapshot = normalizeMediaSnapshot(raw);
  if (request !== undefined) {
    if (params.iosScreenshotsFor !== snapshot.deviceKey || snapshot.deviceKey !== lastDevicesSnapshot?.activeKey) {
      throw new Error("设备已切换，请重新读取截图。");
    }
    const record = expectRecord(raw, "截图列表格式不正确。");
    snapshot.screenshotScan = normalizeScreenshotScan(record.screenshotScan, snapshot.items.length);
  }
  lastMediaSnapshot = snapshot;
  logPerformanceOnce(
    "first-media",
    "items=" + String(snapshot.items.length) + " ms=" + String(Date.now() - started),
  );
  return snapshot;
}


async function handleLoadThumbnail(request: unknown): Promise<ThumbnailPayload> {
  const record = expectRecord(request, "缩略图参数不正确。");
  const id = expectNonEmptyString(record.id, "缩略图参数不正确。", MAX_ID_LENGTH);
  const width = expectFiniteNumber(record.width, "缩略图参数不正确。");
  const height = expectFiniteNumber(record.height, "缩略图参数不正确。");
  const size = clampThumbnailSize(width, height);
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mediaThumbnail, {
    id,
    width: size.width,
    height: size.height,
  });
  return normalizeThumbnailPayload(raw);
}

async function handleOpenPreview(itemIdValue: unknown): Promise<PreviewPayload> {
  const itemId = expectNonEmptyString(itemIdValue, "预览参数不正确。", MAX_ID_LENGTH);
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mediaPreview, { id: itemId });
  const preview = normalizePreviewResult(raw);
  try {
    await previewProtocol.register(preview.token, preview.path, preview.mime, preview.kind);
  } catch (error) {
    // 登记失败时立即通知 sidecar 释放预览句柄，避免占用 MAX_PREVIEWS 名额。
    try {
      await requireSidecar().request(SIDECAR_METHODS.mediaReleasePreview, { token: preview.token });
    } catch {
      // 忽略二次释放错误。
    }
    throw toChineseError(error, "预览文件不可用，请重新打开媒体。");
  }
  return {
    url: PREVIEW_URL_PREFIX + preview.token,
    token: preview.token,
    kind: preview.kind,
    filename: preview.filename,
    width: preview.width,
    height: preview.height,
  };
}

async function handleReleasePreview(tokenValue: unknown): Promise<void> {
  if (!isPreviewToken(tokenValue)) throw new Error("预览参数不正确。");
  previewProtocol.release(tokenValue);
  const client = sidecar;
  if (client === null) return;
  try {
    await client.request(SIDECAR_METHODS.mediaReleasePreview, { token: tokenValue });
  } catch {
    // 主进程表已释放即可，sidecar 释放失败不阻塞界面。
  }
}

async function handleCopyImage(tokenValue: unknown): Promise<CopyResult> {
  if (!isPreviewToken(tokenValue)) throw new Error("预览参数不正确。");
  const entry = previewProtocol.get(tokenValue);
  if (entry === undefined) throw new Error("预览已释放，请重新打开媒体后再复制。");
  if (entry.kind !== "image") throw new Error("当前媒体不是图片，无法复制到剪贴板。");
  let fileSize = 0;
  try {
    const stat = await fsPromises.stat(entry.filePath);
    fileSize = stat.size;
  } catch {
    throw new Error("预览文件已不可用，请重新打开媒体。");
  }
  if (fileSize <= 0) throw new Error("预览文件已不可用，请重新打开媒体。");
  if (fileSize > MAX_COPY_IMAGE_BYTES) throw new Error("图片文件过大，无法复制到剪贴板。");
  const image = nativeImage.createFromPath(entry.filePath);
  if (image.isEmpty()) throw new Error("图片解码失败，无法复制到剪贴板。");
  // Electron 45 的 clipboard 模块使用 W3C 风格 ClipboardItem 写入。
  const pngBytes = image.toPNG();
  if (pngBytes.length === 0) throw new Error("图片编码失败，无法复制到剪贴板。");
  const pngBlob = new Blob([new Uint8Array(pngBytes)], { type: "image/png" });
  await clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
  return { ok: true };
}

/**
 * 把渲染层给的 PNG data URL 写进图片剪贴板。
 * 主进程不信任其内容：先校验前缀与长度，再交给 nativeImage 解码，
 * 解码失败（或为空图）一律按失败处理，避免把半张图写进剪贴板。
 * subject 只用于中文错误文案（标注图片 / 投屏截图）。
 */
async function copyPngDataUrlToClipboard(dataUrl: unknown, subject: string): Promise<CopyResult> {
  if (typeof dataUrl !== "string" || !dataUrl.startsWith(ANNOTATED_IMAGE_DATA_URL_PREFIX)) {
    throw new Error(subject + "格式不正确，请重新复制。");
  }
  if (dataUrl.length > MAX_ANNOTATED_IMAGE_DATA_URL_CHARS) throw new Error(subject + "过大，无法复制到剪贴板。");
  const image = nativeImage.createFromDataURL(dataUrl);
  if (image.isEmpty()) throw new Error(subject + "解码失败，请重新复制。");
  const pngBytes = image.toPNG();
  if (pngBytes.length === 0) throw new Error(subject + "编码失败，无法复制到剪贴板。");
  const pngBlob = new Blob([new Uint8Array(pngBytes)], { type: "image/png" });
  await clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
  return { ok: true };
}

/** 复制预览层合成的标注图。 */
async function handleCopyAnnotatedImage(request: unknown): Promise<CopyResult> {
  if (typeof request !== "object" || request === null) throw new Error("标注图片参数不正确。");
  const { dataUrl } = request as { dataUrl?: unknown };
  return copyPngDataUrlToClipboard(dataUrl, "标注图片");
}

/**
 * 复制 iPhone 投屏窗口当前帧：渲染层把 H.264 画布转成 PNG data URL。
 * 分辨率等于当前投屏画质（原生档即手机分辨率），不是手机侧的原生截图。
 */
async function handleCopyMirrorFrame(request: unknown): Promise<CopyResult> {
  if (typeof request !== "object" || request === null) throw new Error("投屏截图参数不正确。");
  const { dataUrl } = request as { dataUrl?: unknown };
  return copyPngDataUrlToClipboard(dataUrl, "投屏截图");
}

// ---------- 视频复制 / 手机截图 / APK 安装 ----------

interface CliResult {
  stdout: string;
  stderr: string;
}

interface CommandFailure extends Error {
  commandMissing?: boolean;
}

const CLIPBOARD_FILES_DIR = path.join(os.tmpdir(), "iphone-media-desktop", "clipboard-files");
const MAX_CLI_CAPTURE_CHARS = 64 * 1024;
const VIDEO_CLIPBOARD_TIMEOUT_MS = 60_000;
const APK_MAX_PATH_LENGTH = 4096;

/** 与 app.py human_size 一致的体积文案，例如 "153.2 MB"。 */
function formatHumanSize(size: number): string {
  let value = Math.max(0, size);
  for (const unit of ["B", "KB", "MB", "GB", "TB"]) {
    if (value < 1024 || unit === "TB") {
      return unit === "B" ? String(Math.trunc(value)) + " " + unit : value.toFixed(1) + " " + unit;
    }
    value /= 1024;
  }
  return value.toFixed(1) + " TB";
}

/** 运行短生命周期系统命令；输出有界，超时强杀，缺失命令单独标记以支持回退。 */
function runCliCommand(
  command: string,
  args: readonly string[],
  options: { timeoutMs: number; input?: string },
): Promise<CliResult> {
  return new Promise<CliResult>((resolve, reject) => {
    let child: ReturnType<typeof spawn>;
    try {
      child = spawn(command, args, { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    } catch (error) {
      reject(toChineseError(error, "无法启动系统命令。"));
      return;
    }
    let stdout = "";
    let stderr = "";
    let settled = false;
    const finish = (action: () => void): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      action();
    };
    const timer = setTimeout(() => {
      finish(() => {
        try {
          child.kill("SIGKILL");
        } catch {
          // 忽略杀进程失败。
        }
        reject(new Error("系统剪贴板操作超时。"));
      });
    }, options.timeoutMs);
    child.stdout?.setEncoding("utf8");
    child.stderr?.setEncoding("utf8");
    child.stdout?.on("data", (chunk: string) => {
      if (stdout.length < MAX_CLI_CAPTURE_CHARS) stdout += chunk;
    });
    child.stderr?.on("data", (chunk: string) => {
      if (stderr.length < MAX_CLI_CAPTURE_CHARS) stderr += chunk;
    });
        child.on("error", (error: NodeJS.ErrnoException) => {
            finish(() => {
                const missing = error.code === "ENOENT";
                const failure = new Error(missing ? "系统缺少可用的命令行工具。" : "无法启动系统命令。") as CommandFailure;
                failure.commandMissing = missing;
                reject(failure);
            });
        });
        child.on("close", (code) => {
            finish(() => {
                if (code === 0) {
                    resolve({ stdout, stderr });
                    return;
                }
                const detail = (stderr.trim() || stdout.trim()).slice(0, 4096);
                if (detail.length > 0) {
                    reject(toChineseError(new Error(detail), "系统剪贴板操作失败。"));
                    return;
                }
                reject(new Error("系统剪贴板操作失败。"));
            });
        });
        try {
            child.stdin?.end(options.input !== undefined ? options.input : "");
        }
        catch {
            // 忽略 stdin 写入失败，交给 close/error 统一处理。
        }
    });
}
function normalizeVideoCopySource(raw: unknown): SidecarVideoCopySource {
    if (!isRecord(raw))
        throw new Error("视频文件不可用，请重新选择后复制。");
    const token = typeof raw.token === "string" ? raw.token : "";
    if (!isPreviewToken(token))
        throw new Error("视频文件不可用，请重新选择后复制。");
    const filePath = typeof raw.path === "string" && raw.path.length > 0 && path.isAbsolute(raw.path) ? raw.path : "";
    if (filePath.length === 0)
        throw new Error("视频文件不可用，请重新选择后复制。");
    const size = typeof raw.size === "number" && Number.isFinite(raw.size) ? Math.round(raw.size) : 0;
    if (size <= 0)
        throw new Error("视频文件尚未准备完成。");
    const rawFilename = typeof raw.filename === "string" ? raw.filename : "";
    const filename = path.basename(rawFilename) || path.basename(filePath) || "video";
    return { token, path: filePath, filename, size };
}
function normalizeScreenCaptureResult(raw: unknown): SidecarScreenCaptureResult {
    if (!isRecord(raw))
        throw new Error("截图文件不可用，请重试。");
    const token = typeof raw.token === "string" ? raw.token : "";
    if (!isPreviewToken(token))
        throw new Error("截图文件不可用，请重试。");
    const filePath = typeof raw.path === "string" && raw.path.length > 0 && path.isAbsolute(raw.path) ? raw.path : "";
    if (filePath.length === 0)
        throw new Error("截图文件不可用，请重试。");
    const size = typeof raw.size === "number" && Number.isFinite(raw.size) ? Math.round(raw.size) : 0;
    if (size <= 0)
        throw new Error("截图文件不可用，请重试。");
    const width = typeof raw.width === "number" && Number.isFinite(raw.width) ? Math.round(raw.width) : 0;
    const height = typeof raw.height === "number" && Number.isFinite(raw.height) ? Math.round(raw.height) : 0;
    return { token, path: filePath, width, height, size };
}
/** 释放 sidecar 预览令牌；复制/截图结束后必须调用，避免占用预览名额。 */
async function releaseSidecarPreviewToken(token: string): Promise<void> {
    const client = sidecar;
    if (client === null)
        return;
    try {
        await client.request(SIDECAR_METHODS.mediaReleasePreview, { token });
    }
    catch {
        // 主流程已完成，释放失败不影响复制结果。
    }
}
/** 复制类/安装类操作开始前确认当前设备仍是发起请求时的设备。 */
async function ensureActiveDeviceForKey(deviceKey: string, mismatchMessage: string): Promise<DeviceInfo | null> {
    let snapshot = lastDevicesSnapshot;
    if (snapshot === null || snapshot.activeKey !== deviceKey) {
        try {
            snapshot = await handleListDevices();
        }
        catch {
            snapshot = lastDevicesSnapshot;
        }
    }
    if (snapshot === null || snapshot.activeKey !== deviceKey) {
        throw new Error(mismatchMessage);
    }
    return snapshot.devices.find((device) => device.key === deviceKey) ?? null;
}
/** 与 Tk 一致：先清空 clipboard-files 旧文件，再复制原始视频并保留文件名。 */
async function copyVideoIntoClipboardFiles(sourcePath: string, filename: string): Promise<string> {
    const directory = path.resolve(CLIPBOARD_FILES_DIR);
    await fsPromises.mkdir(directory, { recursive: true });
    let existing: string[] = [];
    try {
        existing = await fsPromises.readdir(directory);
    }
    catch {
        existing = [];
    }
    for (const entry of existing) {
        try {
            await fsPromises.rm(path.join(directory, entry), { force: true });
        }
        catch {
            // 单个旧文件删除失败不阻塞本次复制。
        }
    }
    const safeName = path.basename(filename) || path.basename(sourcePath);
    const target = path.resolve(directory, safeName);
    if (!target.startsWith(directory + path.sep) || path.basename(target) !== safeName) {
        throw new Error("视频文件名不可用，无法复制。");
    }
    await fsPromises.copyFile(sourcePath, target);
    return target;
}
/** macOS JXA：写入 public.file-url + 视频类型 + 文件数据，并校验写回长度。 */
const MACOS_VIDEO_CLIPBOARD_SCRIPT = [
    'ObjC.import("AppKit");',
    'ObjC.import("Foundation");',
    "function run(argv) {",
    "  const path = argv[0];",
    "  const videoType = argv[1];",
    "  const url = $.NSURL.fileURLWithPath(path);",
    "  const data = $.NSData.dataWithContentsOfFile(path);",
    '  if (!data) throw new Error("无法读取视频文件。");',
    "  const item = $.NSPasteboardItem.alloc.init;",
    '  item.setStringForType(url.absoluteString, "public.file-url");',
    "  item.setDataForType(data, videoType);",
    "  const board = $.NSPasteboard.generalPasteboard;",
    "  board.clearContents;",
    "  if (!board.writeObjects($([item]))) {",
    '    throw new Error("无法写入 macOS 剪贴板。");',
    "  }",
    "  const copied = board.dataForType(videoType);",
    "  if (!copied || copied.length !== data.length) {",
    '    throw new Error("视频数据写入剪贴板不完整。");',
    "  }",
    "  return String(copied.length);",
    "}",
].join("\n");
/** 把已复制到 clipboard-files 的视频文件写入系统文件剪贴板（原文件不读入内存）。 */
async function writeVideoFileToSystemClipboard(filePath: string): Promise<void> {
    const absolute = path.resolve(filePath);
    let fileSize = 0;
    try {
        fileSize = (await fsPromises.stat(absolute)).size;
    }
    catch {
        throw new Error("视频文件尚未准备完成。");
    }
    if (fileSize <= 0)
        throw new Error("视频文件尚未准备完成。");
    if (process.platform === "darwin") {
        const videoType = path.extname(absolute).toLowerCase() === ".mov" ? "com.apple.quicktime-movie" : "public.mpeg-4";
        let result;
        try {
            result = await runCliCommand("osascript", ["-l", "JavaScript", "-e", MACOS_VIDEO_CLIPBOARD_SCRIPT, absolute, videoType], { timeoutMs: VIDEO_CLIPBOARD_TIMEOUT_MS });
        }
        catch (error) {
            throw toChineseError(error, "macOS 视频文件复制失败。");
        }
        const copiedSize = Number.parseInt(result.stdout.trim(), 10);
        if (!Number.isFinite(copiedSize))
            throw new Error("无法确认 macOS 视频剪贴板内容。");
        if (copiedSize !== fileSize)
            throw new Error("视频数据写入剪贴板不完整。");
        return;
    }
    if (process.platform === "win32") {
        const escaped = absolute.replace(/'/g, "''");
        try {
            await runCliCommand("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", "Set-Clipboard -Path '" + escaped + "'"], { timeoutMs: VIDEO_CLIPBOARD_TIMEOUT_MS });
        }
        catch (error) {
            throw toChineseError(error, "Windows 视频文件复制失败。");
        }
        return;
    }
    const uri = pathToFileURL(absolute).href + "\r\n";
    let lastFailure: CommandFailure | null = null;
    for (const candidate of [
        { command: "wl-copy", args: ["--type", "text/uri-list"] },
        { command: "xclip", args: ["-selection", "clipboard", "-t", "text/uri-list", "-i"] },
    ]) {
        try {
            await runCliCommand(candidate.command, candidate.args, { timeoutMs: 30_000, input: uri });
            return;
        }
        catch (error) {
            lastFailure = error as CommandFailure;
        }
    }
    if (lastFailure?.commandMissing === true) {
        throw new Error("系统缺少 wl-copy 或 xclip，无法复制视频文件。");
    }
    throw new Error("系统视频文件复制失败。");
}
/** 复制当前视频的完整原文件（<=150MB）到系统剪贴板。 */
async function handleCopyVideo(requestValue: unknown): Promise<{ ok: boolean }> {
    const record = expectRecord(requestValue, "复制视频参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "复制视频参数不正确。", MAX_ID_LENGTH);
    const itemId = expectNonEmptyString(record.itemId, "复制视频参数不正确。", MAX_ID_LENGTH);
    if (videoCopyInFlight)
        throw new Error("正在复制视频，请稍候。");
    videoCopyInFlight = true;
    try {
        await ensureActiveDeviceForKey(deviceKey, "设备已切换，请重新复制。");
        const raw = await requireSidecar().request(SIDECAR_METHODS.mediaCopySource, { id: itemId });
        let source;
        try {
            source = normalizeVideoCopySource(raw);
        }
        catch (error) {
            // 结果异常时也要释放 sidecar 预览令牌，避免占用 MAX_PREVIEWS 名额。
            if (isRecord(raw) && isPreviewToken(raw.token))
                await releaseSidecarPreviewToken(raw.token);
            throw error;
        }
        try {
            let sourceSize = 0;
            try {
                sourceSize = (await fsPromises.stat(source.path)).size;
            }
            catch {
                throw new Error("视频文件尚未准备完成。");
            }
            if (sourceSize <= 0)
                throw new Error("视频文件尚未准备完成。");
            if (sourceSize > MAX_CLIPBOARD_VIDEO_BYTES) {
                throw new Error("视频大小为 " + formatHumanSize(sourceSize) + "，超过 150 MB 限制。");
            }
            const clipboardFile = await copyVideoIntoClipboardFiles(source.path, source.filename);
            await writeVideoFileToSystemClipboard(clipboardFile);
        }
        finally {
            await releaseSidecarPreviewToken(source.token);
        }
        return { ok: true };
    }
    finally {
        videoCopyInFlight = false;
    }
}
/** PNG 魔数 + IHDR 宽高：只做有界校验，不解码整张图（省约 25 ms）。 */
function isPngImageBytes(bytes: Buffer): boolean {
    if (bytes.length < 24) return false;
    if (bytes[0] !== 0x89 || bytes[1] !== 0x50 || bytes[2] !== 0x4e || bytes[3] !== 0x47) return false;
    if (bytes[4] !== 0x0d || bytes[5] !== 0x0a || bytes[6] !== 0x1a || bytes[7] !== 0x0a) return false;
    if (bytes.readUInt32BE(8) !== 13) return false;
    if (bytes.toString("latin1", 12, 16) !== "IHDR") return false;
    const width = bytes.readUInt32BE(16);
    const height = bytes.readUInt32BE(20);
    return width > 0 && height > 0 && width <= 20000 && height <= 20000;
}
/** 相册失败原因只接受中文短句；底层 adb 输出可能含标识，不能直接透传。 */
function captureGalleryErrorText(error: unknown): string {
    const message = describeError(error).replace(/^Error:\s*/u, "").trim();
    if (/[\u4e00-\u9fff]/u.test(message))
        return message.slice(0, 200);
    return "保存到手机相册失败，请稍后重试。";
}
/**
 * 剪贴板写入成功后再把同一张截图（预览令牌指向的 PNG）存入 Android 手机相册。
 * 独立于剪贴板流程：任何失败都只返回 gallery 状态，不推翻已成功的剪贴板结果。
 */
async function saveCapturedScreenToGallery(deviceKey: string, kind: DeviceKind | undefined, isIosTarget: boolean, token: string): Promise<CaptureGalleryResult> {
    if (isIosTarget)
        return { saved: false, error: "iPhone 不支持写入手机相册。" };
    if (kind === "harmony")
        return { saved: false, error: "鸿蒙设备暂不支持写入手机相册。" };
    if (kind !== "android")
        return { saved: false, error: "当前设备不支持将截图存入手机相册。" };
    try {
        const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.deviceCaptureScreenSaveGallery, { deviceKey, token, saveToGallery: true }, 40_000);
        if (!isRecord(raw) || raw.saved !== true)
            return { saved: false, error: "手机相册未确认收录截图，请稍后重试。" };
        return { saved: true };
    }
    catch (error) {
        return { saved: false, error: captureGalleryErrorText(error) };
    }
}
/** 复制当前手机屏幕，只有 Android 支持再把同一 PNG 存入手机相册。 */
async function handleCaptureScreen(requestValue: unknown): Promise<CaptureScreenResult> {
    const record = expectRecord(requestValue, "截图参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "截图参数不正确。", MAX_ID_LENGTH);
    if ("saveToGallery" in record && typeof record.saveToGallery !== "boolean")
        throw new Error("截图保存选项不正确。");
    const saveToGallery = record.saveToGallery === true;
    if (screenCaptureInFlight)
        throw new Error("正在获取屏幕截图，请稍候。");
    screenCaptureInFlight = true;
    const selectionEpoch = deviceSelectionEpoch;
    const expiresAtMs = Date.now() + 20_000;
    try {
        const targetDevice = await ensureActiveDeviceForKey(deviceKey, "设备已切换，请重新截图。");
        if (selectionEpoch !== deviceSelectionEpoch || quitting)
            throw new Error("截图已取消。");
        if (targetDevice?.kind === "harmony")
            assertHarmonyDeviceReady(deviceKey, "截图");
        const isIosTarget = targetDevice !== null && (targetDevice.kind === "iphone" || targetDevice.kind === "wpd");
        const raw = isIosTarget
            ? await requireSidecar().request(SIDECAR_METHODS.iosScreenshotCapture, { deviceKey }, 35_000)
            : await requireSidecar().request(SIDECAR_METHODS.deviceCaptureScreen,
                targetDevice?.kind === "harmony" ? { deviceKey, expiresAtMs } : { deviceKey });
        let capture;
        try {
            capture = normalizeScreenCaptureResult(raw);
        }
        catch (error) {
            if (isRecord(raw) && isPreviewToken(raw.token))
                await releaseSidecarPreviewToken(raw.token);
            throw error;
        }
        let gallery: CaptureGalleryResult | undefined;
        try {
            let fileSize = 0;
            try {
                fileSize = (await fsPromises.stat(capture.path)).size;
            }
            catch {
                throw new Error("截图文件不可用，请重试。");
            }
            if (fileSize <= 0)
                throw new Error("截图文件不可用，请重试。");
            if (fileSize > MAX_SCREENSHOT_BYTES)
                throw new Error("截图数据超过 20 MB，已拒绝处理。");
            /*
             * sidecar 交回的就是一张刚生成的 PNG：直接读文件字节写剪贴板，不再
             * nativeImage 解码 + toPNG 重编码（1200×2670 上约多花 60 ms）。
             * 只做 PNG 签名与宽高校验，避免把损坏文件写进剪贴板。
             */
            let fileBytes: Buffer;
            try {
                fileBytes = await fsPromises.readFile(capture.path);
            }
            catch {
                throw new Error("截图文件不可用，请重试。");
            }
            if (!isPngImageBytes(fileBytes))
                throw new Error("截图解码失败，请重试。");
            // 传输和读取期间可能切换设备，写入系统剪贴板前再次核对。
            if (quitting) throw new Error("截图已取消。");
            if (deviceSelectionEpoch !== selectionEpoch || lastDevicesSnapshot?.activeKey !== deviceKey)
                throw new Error("设备已切换，请重新截图。");
            if (targetDevice?.kind === "harmony")
                assertHarmonyDeviceReady(deviceKey, "截图");
            const pngBlob = new Blob([new Uint8Array(fileBytes)], { type: "image/png" });
            await clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
            if (saveToGallery)
                gallery = await saveCapturedScreenToGallery(deviceKey, targetDevice?.kind, isIosTarget, capture.token);
        }
        finally {
            await releaseSidecarPreviewToken(capture.token);
        }
        return gallery === undefined ? { ok: true } : { ok: true, gallery };
    }
    finally {
        screenCaptureInFlight = false;
    }
}
/** 未开启投屏时，把电脑剪贴板纯文本粘贴到当前 Android / iPhone / HarmonyOS 手机。 */
async function handlePasteClipboardToDevice(requestValue: unknown): Promise<void> {
    const record = expectRecord(requestValue, "粘贴参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "粘贴参数不正确。", MAX_ID_LENGTH);
    if (activeMirrorContext !== null || mirrorStartedAt !== null)
        throw new Error("投屏期间请在投屏窗口粘贴文字。");
    const snapshot = lastDevicesSnapshot;
    if (snapshot === null || snapshot.activeKey === null)
        throw new Error("请先连接手机。");
    if (snapshot.activeKey !== deviceKey)
        throw new Error("设备已切换，请重新选择手机。");
    const device = snapshot.devices.find((item) => item.key === deviceKey);
    if (device === undefined)
        throw new Error("该设备已经断开，请刷新设备列表。");
    if (device.kind === "iphone" || device.kind === "wpd") {
        await handlePasteToIosWithoutMirror(deviceKey);
        return;
    }
    if (device.kind === "harmony") {
        await handlePasteToHarmonyWithoutMirror(deviceKey);
        return;
    }
    if (device.kind !== "android") {
        throw new Error("粘贴文字到手机目前仅支持 Android、iPhone 与 HarmonyOS 设备。");
    }
    if (desiredClipboardWatchDevice() !== deviceKey) {
        if (device.detail.includes("未授权") || device.detail.includes("离线"))
            throw new Error("Android 设备未授权或离线，无法粘贴文字。");
        throw new Error("设备暂时不可用，请稍后重试。");
    }
    const sessionId = await ensureClipboardWatchForManualPaste();
    if (sessionId === null || clipboardWatchSessionId !== sessionId || clipboardWatchDeviceKey !== deviceKey)
        throw new Error("Android 剪贴板通道尚未就绪，请稍后重试。");
    if (activeMirrorContext !== null)
        throw new Error("投屏期间请在投屏窗口粘贴文字。");
    if (lastDevicesSnapshot?.activeKey !== deviceKey)
        throw new Error("设备已切换，请重新选择手机。");
    try {
        await watchClipboard.act({ deviceKey, sessionId }, "paste");
    }
    catch (error) {
        const message = describeError(error);
        if (message.includes("投屏会话已变化") || message.includes("投屏窗口前台"))
            throw new Error("手机剪贴板通道已变化，请重试。");
        throw error;
    }
}
/** 主进程侧安装包校验：绝对路径 + .apk/.hap/.app 普通文件 + PK 文件头；sidecar 会再校验一次。 */
function validateApkPath(pathValue: unknown): string {
    const trimmed = expectNonEmptyString(pathValue, "安装包文件路径不正确。", APK_MAX_PATH_LENGTH);
    if (!path.isAbsolute(trimmed))
        throw new Error("安装包文件路径不正确。");
    const kind = getInstallPackageKind(trimmed);
    let isFile = false;
    try {
        isFile = statSync(trimmed).isFile();
    }
    catch {
        isFile = false;
    }
    if (!isFile || kind === null) {
        throw new Error(
            kind === "harmony"
                ? "请选择有效的 .hap 或鸿蒙 .app 安装包。"
                : "请选择有效的 .apk、.hap 或鸿蒙 .app 安装包。",
        );
    }
    const header = Buffer.alloc(2);
    try {
        const descriptor = openSync(trimmed, "r");
        try {
            readSync(descriptor, header, 0, 2, 0);
        }
        finally {
            closeSync(descriptor);
        }
    }
    catch {
        throw new Error(kind === "harmony" ? "无法读取鸿蒙安装包。" : "无法读取 APK 安装包。");
    }
    if (header.length < 2 || header.toString("latin1") !== "PK") {
        throw new Error(
            kind === "harmony" ? "这个文件不是有效的鸿蒙安装包。" : "这个文件不是有效的 APK 安装包。",
        );
    }
    return trimmed;
}
/** 渲染层 ready 后把系统“打开方式”请求转发给主窗口；发送失败时保留以便下次重试。 */
function flushPendingApkOpen(): void {
    if (!rendererReady || pendingApkOpenRequest === null)
        return;
    const window = mainWindow;
    if (window === null || window.isDestroyed() || window.webContents.isDestroyed())
        return;
    const request = pendingApkOpenRequest;
    pendingApkOpenRequest = null;
    try {
        window.webContents.send(IPC.apkOpenRequest, request);
    }
    catch {
        pendingApkOpenRequest = request;
    }
}
/**
 * 处理 macOS open-file / Windows second-instance 传来的文件路径。
 * 支持 .apk（Android）与 .hap / 鸿蒙单文件 .app（HarmonyOS）；忽略 macOS .app 目录包。
 */
function queueApkOpenPath(filePath: string): void {
    if (IS_SELF_CHECK)
        return;
    if (typeof filePath !== "string" || filePath.trim().length === 0)
        return;
    const kind = getInstallPackageKind(filePath);
    if (kind === null)
        return;
    if (process.platform === "darwin" && path.extname(filePath).toLowerCase() === ".app") {
        try {
            if (!statSync(filePath).isFile())
                return;
        }
        catch {
            return;
        }
    }
    let request: ApkOpenRequest;
    try {
        request = { path: validateApkPath(filePath), error: null };
    }
    catch (error) {
        request = { path: "", error: describeError(error) };
    }
    pendingApkOpenRequest = request;
    focusMainWindow();
    flushPendingApkOpen();
}
/** 把 APK 安装到当前 Android，或把 .hap/.app 安装到当前 HarmonyOS 设备；立即返回，结果由 apk.event 推送。 */
async function handleInstallApk(requestValue: unknown): Promise<{ started: boolean }> {
    const record = expectRecord(requestValue, "安装包参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "安装包参数不正确。", MAX_ID_LENGTH);
    const apkPath = validateApkPath(record.path);
    const pkgKind = getInstallPackageKind(apkPath);
    if (pkgKind === null) {
        throw new Error("请选择有效的 .apk、.hap 或鸿蒙 .app 安装包。");
    }
    const device = await ensureActiveDeviceForKey(
        deviceKey,
        pkgKind === "harmony"
            ? "安装时选择的 HarmonyOS 设备已经断开。"
            : "拖入 APK 时选择的 Android 设备已经断开。",
    );
    if (pkgKind === "harmony") {
        if (device === null || device.kind !== "harmony") {
            throw new Error("当前设备不支持安装 HarmonyOS 安装包。");
        }
    }
    else if (device === null || device.kind !== "android") {
        throw new Error("当前设备不支持安装 Android APK。");
    }
    const prevActive = apkInstallActive;
    const prevKind = apkInstallKind;
    if (!prevActive) {
        apkInstallKind = pkgKind;
        apkInstallActive = true;
    }
    try {
        const raw = await requireSidecar().request(SIDECAR_METHODS.apkInstall, {
            deviceKey,
            path: apkPath,
        });
        if (!isRecord(raw) || raw.started !== true) {
            throw new Error(pkgKind === "harmony" ? "启动鸿蒙安装包安装失败。" : "启动 APK 安装失败。");
        }
        return { started: true };
    }
    catch (error) {
        if (!prevActive) {
            apkInstallActive = prevActive;
            apkInstallKind = prevKind;
        }
        throw error;
    }
}
async function handleCancelApkInstall(): Promise<{ cancelled: boolean }> {
    const raw = await requireSidecar().request(SIDECAR_METHODS.apkCancel);
    const cancelled = isRecord(raw) && raw.cancelled === true;
    if (!cancelled)
        apkInstallActive = false;
    return { cancelled };
}
/** 把 Volantis 页面或 .ipa 链接安装到当前 iPhone；立即返回，结果由 ios.app-event 推送。 */
async function handleInstallIosApp(requestValue: unknown): Promise<{ started: boolean; installId: string }> {
  if (iosAppInstallActive || iosAppInstallStarting) throw new Error("已有 iOS 应用正在安装，请稍候。");
  iosAppInstallStarting = true;
  try {
    const record = expectRecord(requestValue, "iOS 应用安装参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "iOS 应用安装参数不正确。", MAX_ID_LENGTH);
    const sourceUrl = expectNonEmptyString(record.sourceUrl, "请粘贴 Volantis 下载页或 .ipa 链接。", 4096).trim();
    if (!/^https?:\/\//iu.test(sourceUrl) && !sourceUrl.startsWith("itms-services://"))
      throw new Error("请粘贴 Volantis 下载页或 .ipa 链接。");
    const device = await ensureActiveDeviceForKey(deviceKey, "安装时选择的 iPhone 已经断开。");
    if (device === null || device.kind !== "iphone")
      throw new Error("只有 iPhone 支持安装 iOS 应用。");
    const installId = randomUUID();
    iosAppInstallActive = true;
    iosAppInstallId = installId;
    try {
      const raw = await requireSidecar().request(SIDECAR_METHODS.iosAppInstall, {
        deviceKey,
        sourceUrl,
      });
      if (!isRecord(raw) || raw.started !== true)
        throw new Error("启动 iOS 应用安装失败。");
      return { started: true, installId };
    } catch (error) {
      if (iosAppInstallId === installId) {
        iosAppInstallActive = false;
        iosAppInstallId = null;
      }
      throw error;
    }
  } finally {
    iosAppInstallStarting = false;
  }
}

async function handleCancelIosAppInstall(): Promise<{ cancelled: boolean }> {
  const raw = await requireSidecar().request(SIDECAR_METHODS.iosAppCancel);
  const cancelled = isRecord(raw) && raw.cancelled === true;
  if (!cancelled) {
    iosAppInstallActive = false;
    iosAppInstallId = null;
  }
  return { cancelled };
}
function markRendererReady() {
    rendererReady = true;
    const resolver = rendererReadyResolver;
    rendererReadyResolver = null;
    if (resolver !== null)
        resolver();
    flushPendingApkOpen();
}
function waitForRendererReady(timeoutMs: number): Promise<void> {
    if (rendererReady)
        return Promise.resolve();
    return new Promise<void>((resolve, reject) => {
        const timer = setTimeout(() => {
            rendererReadyResolver = null;
            reject(new Error("等待界面就绪超时，渲染层没有上报 ready。"));
        }, timeoutMs);
        rendererReadyResolver = () => {
            clearTimeout(timer);
            resolve();
        };
    });
}

// ---------- 小工具：二维码解析 ----------

/**
 * 读取系统剪贴板图片并以 PNG data URL 返回。尺寸/像素/字节数均有上限，超限时
 * 返回 too_large（不编码 PNG）；响应只含图片字节与尺寸，不含本地路径。
 */
async function handleQrReadClipboardImage(): Promise<QrClipboardReadResult> {
  /* Electron 45 的 clipboard 是 W3C ClipboardItem 异步 API（没有 readImage）。先按 MIME
     找到 image 条目，再取 Blob；不经过渲染层 navigator.clipboard。 */
  const items = await clipboard.read();
  if (!Array.isArray(items) || items.length === 0) return { kind: "empty" };

  let payload: Blob | null = null;
  for (const item of items) {
    const type =
      item.types.find((candidate) => candidate === "image/png") ??
      item.types.find((candidate) => candidate.startsWith("image/"));
    if (type === undefined) continue;
    const value = await item.getType(type);
    if (value instanceof Blob) {
      payload = value;
      break;
    }
  }
  if (payload === null) return { kind: "empty" };

  /* 原始图片字节已经超过上限：不再 arrayBuffer()/createFromBuffer()，避免大图分配。 */
  if (payload.size > QR_CLIPBOARD_MAX_BYTES) {
    return { kind: "too_large", width: null, height: null };
  }
  const decoded = nativeImage.createFromBuffer(Buffer.from(await payload.arrayBuffer()));
  if (decoded.isEmpty()) return { kind: "empty" };
  const { width, height } = decoded.getSize();
  if (!Number.isInteger(width) || !Number.isInteger(height) || width <= 0 || height <= 0) {
    return { kind: "empty" };
  }
  if (!isQrClipboardSizeAllowed(width, height)) {
    return { kind: "too_large", width, height };
  }
  const png = decoded.toPNG();
  if (png.byteLength === 0) {
    throw new Error("剪贴板图片无法读取，请重新复制后重试。");
  }
  if (png.byteLength > QR_CLIPBOARD_MAX_BYTES) {
    return { kind: "too_large", width, height };
  }
  return {
    kind: "image",
    image: {
      dataUrl: QR_CLIPBOARD_PNG_PREFIX + png.toString("base64"),
      width,
      height,
      bytes: png.byteLength,
    },
  };
}

/** 渲染层传来的 URL 只是待校验文本：再次确认 http/https、长度与主机名后才交给默认浏览器。 */
function handleQrOpenExternal(rawUrl: unknown): Promise<void> {
  if (typeof rawUrl !== "string") {
    throw new Error("链接格式不正确，只能打开 http 或 https 链接。");
  }
  const url = safeQrExternalUrl(rawUrl);
  if (url === null) {
    throw new Error("只能打开 http 或 https 链接。");
  }
  return shell.openExternal(url).catch(() => {
    throw new Error("无法用默认浏览器打开链接，请检查系统默认浏览器设置。");
  });
}

// ---------- 小工具：Monitor 日志鉴权与最近商详（线上 Web 服务） ----------

/*
 * 与 charles_goods_data 线上 Web 端对齐：请求与线上页面同域的 /charles/monitor-log/**
 * （默认 http://hanshousang-hss.test.net，不请求本机 3000/9090）。部署在其它环境时
 * 可用 PMD_CHARLES_ORIGIN 指定 http(s) origin。请求体只含固定查询条件/分钟数，
 * 不发送手机、媒体或设备信息；响应不写日志，鉴权凭据留在服务端。
 */
const MONITOR_SERVICE_DEFAULT_ORIGINS = [MONITOR_SERVICE_DEFAULT_ORIGIN] as const;
const MONITOR_RESPONSE_MAX_BYTES = 32 * 1024 * 1024;
const MONITOR_AUTH_TIMEOUT_MS = 70_000;
const MONITOR_LOGIN_TIMEOUT_MS = 70_000;
const MONITOR_RECENT_VISITS_TIMEOUT_MS = 200_000;

/** 仅接受 http/https origin；非法覆盖值回退到线上默认域名，避免请求任意路径。 */
function monitorServiceOrigins(): string[] {
  const configured = process.env.PMD_CHARLES_ORIGIN?.trim();
  if (configured) {
    try {
      const url = new URL(configured);
      if (
        (url.protocol === "http:" || url.protocol === "https:")
        && url.username === ""
        && url.password === ""
        && url.pathname === "/"
        && url.search === ""
        && url.hash === ""
      ) {
        return [url.origin];
      }
    } catch {
      /* 非法地址回退默认值。 */
    }
  }
  return [...MONITOR_SERVICE_DEFAULT_ORIGINS];
}

function parseRecentVisitsQueryRequest(raw: unknown): MonitorRecentVisitsQueryRequest {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    throw new Error("最近商详查询参数不正确。");
  }
  const record = raw as Record<string, unknown>;
  const preset = typeof record.preset === "string" ? getMonitorRecentVisitsPreset(record.preset) : null;
  if (preset === null) {
    throw new Error("查询条件仅支持大号或小号。");
  }
  const minutes = record.minutes;
  if (
    typeof minutes !== "number"
    || !Number.isInteger(minutes)
    || minutes < MONITOR_RECENT_VISITS_MIN_MINUTES
    || minutes > MONITOR_RECENT_VISITS_MAX_MINUTES
  ) {
    throw new Error(MONITOR_RECENT_VISITS_MINUTES_ERROR + "。");
  }
  return { preset: preset.key, minutes };
}

/**
 * 发送一次请求并返回有界、无凭据的结果。HTTP 错误与业务错误保留给渲染层按 Web 逻辑
 * 展示；网络错误返回 status=0 的中文说明。
 */
async function requestMonitorEndpoint(
  path: string,
  method: "GET" | "POST",
  body: unknown,
  timeoutMs: number,
): Promise<MonitorHttpOutcome> {
  const origins = monitorServiceOrigins();
  let timedOut = false;
  for (const origin of origins) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      let response: FetchResponse;
      try {
        response = await net.fetch(origin + path, {
          method,
          headers: body === undefined
            ? { Accept: "application/json" }
            : { Accept: "application/json", "Content-Type": "application/json; charset=utf-8" },
          body: body === undefined ? undefined : JSON.stringify(body),
          signal: controller.signal,
        });
      } catch {
        timedOut = controller.signal.aborted;
        continue;
      }
      let bounded: BoundedBody;
      try {
        bounded = await readBoundedBody(response, MONITOR_RESPONSE_MAX_BYTES);
      } catch {
        timedOut = controller.signal.aborted;
        continue;
      }
      if (bounded.overflowed) {
        return {
          status: response.status,
          ok: false,
          success: false,
          errorMsg: "接口响应超过 32 MiB 上限，已停止读取。",
          retryAfterSeconds: null,
          result: null,
        };
      }
      let parsedBody: unknown = null;
      const text = bounded.bytes.toString("utf8").trim();
      if (text.length > 0) {
        try {
          parsedBody = JSON.parse(text);
        } catch {
          parsedBody = null;
        }
      }
      return parseMonitorApiEnvelope(
        response.status,
        response.ok,
        parseRetryAfterSeconds(response.headers.get("retry-after")),
        parsedBody,
      );
    } finally {
      clearTimeout(timer);
    }
  }
  return {
    status: 0,
    ok: false,
    success: false,
    errorMsg: timedOut
      ? "请求 Monitor 服务超时，请检查网络连接后重试。"
      : `无法连接 Monitor 服务（已尝试 ${origins.join("、")}）。请检查网络连接后重试。`,
    retryAfterSeconds: null,
    result: null,
  };
}

async function handleMonitorAuthStatus(): Promise<MonitorHttpOutcome> {
  return requestMonitorEndpoint(MONITOR_TOOL_PATHS.authStatus, "GET", undefined, MONITOR_AUTH_TIMEOUT_MS);
}

async function handleMonitorLoginOpen(): Promise<MonitorHttpOutcome> {
  return requestMonitorEndpoint(MONITOR_TOOL_PATHS.loginOpen, "POST", undefined, MONITOR_LOGIN_TIMEOUT_MS);
}

async function handleMonitorRecentVisits(rawRequest: unknown): Promise<MonitorHttpOutcome> {
  const request = parseRecentVisitsQueryRequest(rawRequest);
  const preset = getMonitorRecentVisitsPreset(request.preset);
  if (preset === null) throw new Error("查询条件仅支持大号或小号。");
  return requestMonitorEndpoint(
    MONITOR_TOOL_PATHS.recentVisits,
    "POST",
    { query: preset.query, minutes: request.minutes },
    MONITOR_RECENT_VISITS_TIMEOUT_MS,
  );
}

function registerIpcHandlers() {
    if (ipcRegistered)
        return;
    ipcRegistered = true;
    handleIpc(IPC.checkIphoneDriver, (event) => {
        if (event.sender !== mainWindow?.webContents && event.sender !== mirrorWindow?.webContents) {
            throw new Error("仅允许从设置页检查驱动。");
        }
        return checkIphoneDriver();
    });
    handleIpc(IPC.environment, () => buildEnvironmentInfo());
    handleIpc(IPC.mcpGetState, (event) => {
      assertMcpSettingsSender(event);
      return mcpService?.state() ?? mcpOffState();
    });
    handleIpc(IPC.mcpSetEnabled, (event, enabled) => {
      assertMcpSettingsSender(event);
      if (typeof enabled !== "boolean") throw new Error("MCP 开关参数不正确。");
      return getMcpService().setEnabled(enabled);
    });
    handleIpc(IPC.mcpCopyConfig, (event) => {
      assertMcpSettingsSender(event);
      return copyMcpConfig();
    });
    handleIpc(IPC.mirrorIosMcpPolicy, (event, request) => {
      assertMirrorWindowSender(event);
      return handleMirrorIosMcpPolicy(request);
    });
    handleIpc(IPC.listDevices, (_event, probeMedia) =>
      invokeWithChineseError("读取设备列表失败，请稍后重试。", () => handleListDevices(probeMedia === true)));
    handleIpc(IPC.selectDevice, (_event, deviceKey) => invokeWithChineseError("切换设备失败，请稍后重试。", () => handleSelectDevice(deviceKey)));
    handleIpc(IPC.setIphoneChannel, (_event, channel) => invokeWithChineseError("切换 iPhone 连接通道失败，请稍后重试。", () => handleSetIphoneChannel(channel)));
    handleIpc(IPC.listMedia, (_event, request) =>
      invokeWithChineseError("读取最近媒体失败，请稍后重试。", () => handleListMedia(request)));
    handleIpc(IPC.loadThumbnail, (_event, request) => invokeWithChineseError("加载缩略图失败，请稍后重试。", () => handleLoadThumbnail(request)));
    handleIpc(IPC.openPreview, (_event, itemId) => invokeWithChineseError("打开预览失败，请稍后重试。", () => handleOpenPreview(itemId)));
    handleIpc(IPC.releasePreview, (_event, token) => invokeWithChineseError("释放预览失败。", () => handleReleasePreview(token)));
    handleIpc(IPC.copyImage, (_event, token) => invokeWithChineseError("复制图片失败，请稍后重试。", () => handleCopyImage(token)));
    handleIpc(IPC.copyAnnotatedImage, (_event, request) =>
        invokeWithChineseError("复制标注图片失败，请稍后重试。", () => handleCopyAnnotatedImage(request)));
    handleIpc(IPC.qrReadClipboardImage, (event) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("读取剪贴板图片失败，请稍后重试。", handleQrReadClipboardImage);
    });
    handleIpc(IPC.qrOpenExternal, (event, url) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("打开链接失败，请稍后重试。", () => handleQrOpenExternal(url));
    });
    handleIpc(IPC.monitorAuthStatus, (event) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("检查鉴权状态失败，请稍后重试。", handleMonitorAuthStatus);
    });
    handleIpc(IPC.monitorLoginOpen, (event) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("发起登录失败，请稍后重试。", handleMonitorLoginOpen);
    });
    handleIpc(IPC.monitorRecentVisits, (event, request) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("查询最近商详失败，请稍后重试。", () => handleMonitorRecentVisits(request));
    });
    handleIpc(IPC.reportReady, (event) => {
        // 只认主窗口的 ready；自动化控制台共用同一份渲染层构建，不能提前触发就绪。
        if (mainWindow !== null && event.sender === mainWindow.webContents)
            markRendererReady();
    });
    handleIpc(IPC.automationOpenConsole, () => invokeWithChineseError("打开自动化脚本控制台失败。", openAutomationConsole));
    handleIpc(IPC.automationGetState, () => automationStateForRenderer());
    handleIpc(IPC.automationListScripts, (event) => invokeWithChineseError("读取脚本列表失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleListAutomationScripts();
    }));
    handleIpc(IPC.automationRun, (event, request) => invokeWithChineseError("启动自动化脚本失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleStartAutomation(request);
    }));
    handleIpc(IPC.automationStop, (event) => invokeWithChineseError("停止自动化脚本失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleStopAutomation();
    }));
    handleIpc(IPC.automationNext, (event) => invokeWithChineseError("发送下一步失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleSignalAutomationNext();
    }));
    handleIpc(IPC.automationCloseConsole, (event, force) => invokeWithChineseError("关闭控制台失败。", async () => {
        assertAutomationConsoleSender(event);
        await handleCloseAutomationConsole(force, event.sender);
    }));
    handleIpc(IPC.textTransferGet, (_event, request) => invokeWithChineseError("获取手机文字失败，请稍后重试。", () => handleGetDeviceText(request)));
    handleIpc(IPC.textTransferSend, (_event, request) => invokeWithChineseError("发送文字失败，请稍后重试。", () => handleSendDeviceText(request)));
    handleIpc(IPC.uploadLogs, (_event, request) => invokeWithChineseError("上传日志失败，请稍后重试。", () => handleUploadLogs(request)));
    handleIpc(IPC.checkUpdate, (_event, request) => invokeWithChineseError("检查更新失败，请稍后重试。", () => handleCheckUpdate(request)));
    handleIpc(IPC.downloadUpdate, (_event, request) => invokeWithChineseError("下载更新失败，请稍后重试。", () => handleDownloadUpdate(request)));
    handleIpc(IPC.copyVideo, (_event, request) => invokeWithChineseError("复制视频失败，请稍后重试。", () => handleCopyVideo(request)));
    handleIpc(IPC.captureScreen, (_event, request) => invokeWithChineseError("获取屏幕截图失败，请稍后重试。", () => handleCaptureScreen(request)));
    handleIpc(IPC.pasteClipboardToDevice, (event, request) => invokeWithChineseError("粘贴文字失败，请稍后重试。", async () => {
        assertMainWindowSender(event);
        await handlePasteClipboardToDevice(request);
    }));
    handleIpc(IPC.copyMirrorFrame, (_event, request) => invokeWithChineseError("复制投屏截图失败，请稍后重试。", () => handleCopyMirrorFrame(request)));
    handleIpc(IPC.installApk, (_event, request) => invokeWithChineseError("安装失败，请稍后重试。", () => handleInstallApk(request)));
    handleIpc(IPC.cancelApkInstall, () => invokeWithChineseError("取消 APK 安装失败。", handleCancelApkInstall));
    handleIpc(IPC.installIosApp, (event, request) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("安装 iOS 应用失败，请稍后重试。", () => handleInstallIosApp(request));
    });
    handleIpc(IPC.cancelIosAppInstall, (event) => {
        assertMainWindowSender(event);
        return invokeWithChineseError("取消 iOS 应用安装失败。", handleCancelIosAppInstall);
    });
    handleIpc(IPC.mirrorOpenWindow, (_event, request) => invokeWithChineseError("打开投屏窗口失败。", () => openMirrorWindow(resolveMirrorHideHome(request))));
    handleIpc(IPC.mirrorStart, (event, request) => invokeWithChineseError("启动投屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleStartMirror(request);
    }));
    handleIpc(IPC.mirrorStop, (event) => invokeWithChineseError("停止投屏失败。", async () => {
        assertMirrorWindowSender(event);
        await stopMirrorSession();
    }));
    handleIpc(IPC.mirrorStatus, (event) => invokeWithChineseError("读取投屏状态失败。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorStatus();
    }));
    handleIpc(IPC.mirrorRecordStart, (event, request) => invokeWithChineseError("开始录屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorRecordStart(request);
    }));
    handleIpc(IPC.mirrorRecordStop, (event, request) => invokeWithChineseError("结束录屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorRecordStop(request);
    }));
    handleIpc(IPC.mirrorRecordCopy, (event, request) => invokeWithChineseError("复制录屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorRecordCopy(request);
    }));
    handleIpc(IPC.mirrorRecordSave, (event, request) => invokeWithChineseError("保存录屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorRecordSave(request);
    }));
    handleIpc(IPC.mirrorRecordDiscard, (event, request) => invokeWithChineseError("清理录屏失败。", async () => {
        assertMirrorWindowSender(event);
        await handleMirrorRecordDiscard(request);
    }));
    handleIpc(IPC.mirrorCloseWindow, (event) => invokeWithChineseError("关闭投屏窗口失败。", async () => {
        assertMirrorCloseSender(event);
        await handleCloseMirrorWindow();
    }));
    handleIpc(IPC.mirrorInput, (event, input) => invokeWithChineseError("投屏控制失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        await handleSendMirrorInput(input);
    }));
    handleIpc(IPC.mirrorClipboard, (event, request) => invokeWithChineseError("剪贴板操作失败，请重试。", async () => {
      assertMirrorWindowSender(event);
      return handleMirrorClipboard(request);
    }));
    for (const [channel, method] of [
      [IPC.mirrorControlStart, SIDECAR_METHODS.mirrorControlStart],
      [IPC.mirrorControlStop, SIDECAR_METHODS.mirrorControlStop],
    ] as const) {
      handleIpc(channel, (event, raw) => invokeWithChineseError("连接投屏控制失败。", async () => {
        assertMirrorWindowSender(event);
        const record = expectRecord(raw, "投屏控制参数不正确。");
        const deviceKey = expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH);
        const sessionId = expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH);
        const transport = record.transport ?? "coredevice";
        if (transport !== "coredevice" && transport !== "bluetooth_hid") throw new Error("控制通道不正确。");
        if (record.prepareImage !== undefined && typeof record.prepareImage !== "boolean") throw new Error("镜像准备参数不正确。");
        const prepareImage = record.prepareImage === true;
        if (prepareImage) {
          if (method !== SIDECAR_METHODS.mirrorControlStart || transport !== "coredevice"
            || (process.platform !== "darwin" && process.platform !== "win32")
            || activeMirrorContext?.deviceKind !== "iphone" || activeMirrorContext.deviceKey !== deviceKey || activeMirrorContext.sessionId !== sessionId) {
            throw new Error("请先连接当前 iPhone 的投屏，再准备 USB 控制。");
          }
          await confirmIosDeveloperImagePreparation("control");
          if (activeMirrorContext?.deviceKey !== deviceKey || activeMirrorContext.sessionId !== sessionId) throw new Error("投屏会话已变化，请重新操作。");
        }
        stopMirrorClipboard();
        activeMirrorControl = null;
        // 只统计 sidecar 建连/断开耗时，不含前面的授权弹窗等待。
        const requestStartedAt = Date.now();
        const controlOp = method === SIDECAR_METHODS.mirrorControlStart ? "start" : "stop";
        let state: MirrorControlState;
        try {
          state = normalizeMirrorControlState(
            await requireSidecar().request(
              method,
              { deviceKey, sessionId, transport, prepareImage },
              prepareImage ? 210_000 : undefined,
            ),
          );
        } catch (error) {
          logPerformance("mirror-control", "op=" + controlOp + " ms=" + (Date.now() - requestStartedAt) + " transport=" + transport + " prepare=" + (prepareImage ? 1 : 0) + " failed=1");
          throw error;
        }
        logPerformance("mirror-control", "op=" + controlOp + " ms=" + (Date.now() - requestStartedAt) + " transport=" + transport + " prepare=" + (prepareImage ? 1 : 0));
        // Ignore a response belonging to a capture that closed during startup.
        if (activeMirrorContext?.deviceKey === deviceKey && activeMirrorContext.sessionId === sessionId) activeMirrorControl = state;
        return state;
      }));
    }
    handleIpc(IPC.mirrorSetAlwaysOnTop, (event, enabled) => invokeWithChineseError("设置投屏置顶失败。", async () => {
        assertMirrorWindowSender(event);
        return handleSetMirrorAlwaysOnTop(enabled);
    }));
    handleIpc(IPC.mirrorSetFullscreen, (event, enabled) => invokeWithChineseError("设置投屏全屏失败。", async () => {
        assertMirrorWindowSender(event);
        return handleSetMirrorFullscreen(enabled);
    }));
    handleIpc(IPC.mirrorWindowState, (event) => invokeWithChineseError("读取投屏窗口状态失败。", async () => {
        assertMirrorWindowSender(event);
        return handleGetMirrorWindowState();
    }));
    handleIpc(IPC.mirrorChrome, (event, state) => invokeWithChineseError("调整投屏窗口失败。", async () => {
        assertMirrorWindowSender(event);
        handleMirrorChrome(state);
    }));
    // macOS 投屏窗顶栏拖动：仅投屏窗口可用；全屏/窗口不存在时 start 返回 false。
    handleIpc(IPC.mirrorDragStart, (event) => invokeWithChineseError("开始拖动投屏窗口失败。", async () => {
        assertMirrorWindowSender(event);
        return handleStartMirrorWindowDrag();
    }));
    handleIpc(IPC.mirrorDragEnd, (event) => invokeWithChineseError("结束拖动投屏窗口失败。", async () => {
        assertMirrorWindowSender(event);
        endMirrorWindowDrag("renderer");
    }));
    handleIpc(IPC.mirrorTrackpad, (event, request) => invokeWithChineseError("设置触控板增强失败。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorTrackpad(request);
    }));
    // 性能统计只用于日志：非法字段在主进程丢弃，不向渲染层抛错。
    handleIpc(IPC.mirrorLog, (event, stats) => invokeWithChineseError("记录投屏性能失败。", async () => {
        assertMirrorWindowSender(event);
        handleMirrorRenderLog(stats);
    }));
}
// ---------- 自检模式 ----------
function buildSelfCheckReport() {
    return {
        ok: false,
        startedAt: new Date(SELF_CHECK_STARTED_AT).toISOString(),
        completedAt: null,
        durationMs: 0,
        appVersion: app.getVersion(),
        electronVersion: process.versions.electron ?? "unknown",
        chromeVersion: process.versions.chrome ?? "unknown",
        nodeVersion: process.versions.node,
        platform: process.platform,
        arch: process.arch,
        python: PYTHON_COMMAND,
        packaged: app.isPackaged,
        installed: RUNTIME_CONFIG.loaded,
        sidecarProtocol: DESKTOP_PROTOCOL_VERSION,
        sidecarRunning: false,
        screenshot: null,
        previewScreenshot: null,
        previewDurationMs: 0,
        checks: null,
        rendererState: null,
        error: null,
    };
}
/** 自检产物不写入 activeKey 原文（可能含设备序列号），只记录是否存在。 */
function sanitizeRendererState(state: RendererState | null): SanitizedRendererState | null {
    if (state === null)
        return null;
    return {
        ready: state.ready,
        devices: state.devices,
        items: state.items,
        thumbnailsLoaded: state.thumbnailsLoaded,
        thumbnailsFailed: state.thumbnailsFailed,
        previewOpen: state.previewOpen,
        activeKeyPresent: state.activeKey !== null,
        lastError: state.lastError === null ? null : state.lastError.replace(/\s+/g, " ").trim().slice(0, 240),
    };
}
function normalizeRendererState(raw: unknown): RendererState | null {
    if (!isRecord(raw))
        return null;
    return {
        ready: raw.ready === true,
        devices: toNonNegativeCount(raw.devices),
        activeKey: typeof raw.activeKey === "string" && raw.activeKey.length > 0 && raw.activeKey.length <= MAX_ID_LENGTH
            ? raw.activeKey
            : null,
        items: toNonNegativeCount(raw.items),
        thumbnailsLoaded: toNonNegativeCount(raw.thumbnailsLoaded),
        thumbnailsFailed: toNonNegativeCount(raw.thumbnailsFailed),
        previewOpen: raw.previewOpen === true,
        lastError: typeof raw.lastError === "string" && raw.lastError.trim().length > 0 ? raw.lastError.trim().slice(0, 300) : null,
    };
}
/**
 * 读取渲染层状态。
 *
 * 页面尚未加载或加载失败时 executeJavaScript 可能永远不返回，因此这里必须加超时：
 * 自检失败路径也要能在有限时间内输出 FAIL 并退出。
 */
async function collectRendererState(window: BrowserWindow): Promise<RendererState | null> {
    if (window.isDestroyed() || window.webContents.isDestroyed())
        return null;
    try {
        const query = window.webContents.executeJavaScript("window.__PMD_STATE__", true);
        const timeout = new Promise<RendererState | null>((resolve) => {
            const timer = setTimeout(() => resolve(null), RENDERER_STATE_QUERY_TIMEOUT_MS);
            timer.unref();
        });
        const raw = await Promise.race([query, timeout]);
        return normalizeRendererState(raw);
    }
    catch {
        return null;
    }
}
/** 等待标准输出把最后一行真正刷出去，再退出进程。 */
function flushStdout(): Promise<void> {
    return new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, 500);
        try {
            process.stdout.write("", () => {
                clearTimeout(timer);
                resolve();
            });
        }
        catch {
            clearTimeout(timer);
            resolve();
        }
    });
}
async function writeSelfCheckReport(): Promise<void> {
    try {
        await fsPromises.writeFile(SELF_CHECK_REPORT_PATH, JSON.stringify(selfCheckReport, null, 2) + "\n", "utf8");
    }
    catch (error) {
        console.error("写入自检报告失败：" + describeError(error));
    }
}
async function settleSelfCheck(exitCode: number): Promise<void> {
    if (selfCheckSettled)
        return;
    selfCheckSettled = true;
    if (selfCheckWatchdog !== null) {
        clearTimeout(selfCheckWatchdog);
        selfCheckWatchdog = null;
    }
    const finishedAt = Date.now();
    selfCheckReport.completedAt = new Date(finishedAt).toISOString();
    selfCheckReport.durationMs = finishedAt - SELF_CHECK_STARTED_AT;
    selfCheckReport.sidecarRunning = sidecar?.isRunning ?? false;
    selfCheckReport.rendererState = sanitizeRendererState(lastRendererState);
    await writeSelfCheckReport();
    const marker = exitCode === 0 ? "DESKTOP_SELF_CHECK_OK " : "DESKTOP_SELF_CHECK_FAIL ";
    try {
        process.stdout.write(marker + JSON.stringify(selfCheckReport) + "\n");
    }
    catch {
        // 忽略标准输出失败。
    }
    await flushStdout();
    try {
        await sidecar?.shutdown();
    }
    catch {
        // 忽略退出清理错误。
    }
    previewProtocol.clear();
    quitting = true;
    app.exit(exitCode);
}
async function reportSelfCheckFailure(error: unknown): Promise<void> {
    if (selfCheckSettled)
        return;
    if (mainWindow !== null && !mainWindow.isDestroyed()) {
        const state = await collectRendererState(mainWindow);
        if (state !== null)
            lastRendererState = state;
    }
    selfCheckReport.ok = false;
    selfCheckReport.error = describeError(error);
    await settleSelfCheck(1);
}
/* ---------- 自检辅助：渲染层探针、协议校验、剪贴板与临时文件 ---------- */
/** 在渲染层执行一段只读脚本并等待结果；页面不可用或超时返回 null。 */
async function evalInRenderer(window: BrowserWindow, expression: string): Promise<unknown> {
    if (window.isDestroyed() || window.webContents.isDestroyed())
        return null;
    try {
        const query = window.webContents.executeJavaScript(expression, true);
        const timeout = new Promise<null>((resolve) => {
            const timer = setTimeout(() => resolve(null), RENDERER_STATE_QUERY_TIMEOUT_MS);
            timer.unref();
        });
        const raw = await Promise.race([query, timeout]);
        return (raw ?? null);
    }
    catch {
        return null;
    }
}
/** 预览层探针：图片是否解码出真实像素，视频是否至少有当前帧数据。 */
const PREVIEW_PROBE_EXPRESSION = `(() => {
  const overlay = document.querySelector(".preview-overlay");
  if (overlay === null) {
    return { overlay: false, kind: null, imageWidth: 0, imageHeight: 0, videoReadyState: 0 };
  }
  const image = overlay.querySelector(".preview-image");
  if (image !== null) {
    return {
      overlay: true,
      kind: "image",
      imageWidth: image.naturalWidth || 0,
      imageHeight: image.naturalHeight || 0,
      videoReadyState: 0,
    };
  }
  const video = overlay.querySelector(".preview-video");
  if (video !== null) {
    return {
      overlay: true,
      kind: "video",
      imageWidth: 0,
      imageHeight: 0,
      videoReadyState: typeof video.readyState === "number" ? video.readyState : 0,
    };
  }
  return { overlay: true, kind: null, imageWidth: 0, imageHeight: 0, videoReadyState: 0 };
})()`;
async function waitForPreviewOverlay(window: BrowserWindow, timeoutMs: number): Promise<SelfCheckPreviewProbe | null> {
    const deadline = Date.now() + timeoutMs;
    let latest: SelfCheckPreviewProbe | null = null;
    while (Date.now() < deadline) {
        latest = (await evalInRenderer(window, PREVIEW_PROBE_EXPRESSION)) as SelfCheckPreviewProbe | null;
        if (latest !== null && latest.overlay) {
            if (latest.kind === "image" && latest.imageWidth > 0 && latest.imageHeight > 0)
                return latest;
            if (latest.kind === "video" && latest.videoReadyState >= 2)
                return latest;
        }
        await delay(SELF_CHECK_POLL_MS);
    }
    return latest;
}
/** 从主进程直接请求 media-preview://，验证整文件 200、Range 206 与未知令牌 404。 */
async function checkPreviewProtocol(url: string): Promise<{ full: boolean; range: boolean; unknown: boolean }> {
    const result = { full: false, range: false, unknown: false };
    const discard = async (response: Response): Promise<void> => {
        try {
            await response?.body?.cancel();
        }
        catch {
            // 忽略取消响应体的错误。
        }
    };
    try {
        const full = await net.fetch(url);
        result.full = full.status === 200 && Number(full.headers.get("content-length") ?? "0") > 0;
        await discard(full);
    }
    catch {
        // 保持 false，由自检报告体现。
    }
    try {
        const ranged = await net.fetch(url, { headers: { Range: "bytes=0-1023" } });
        const contentRange = ranged.headers.get("content-range");
        result.range =
            ranged.status === 206 &&
                contentRange !== null &&
                Number(ranged.headers.get("content-length") ?? "0") === 1024;
        await discard(ranged);
    }
    catch {
        // 保持 false。
    }
    try {
        const missing = await net.fetch(PREVIEW_URL_PREFIX + "A".repeat(22));
        result.unknown = missing.status === 404;
        await discard(missing);
    }
    catch {
        // 保持 false。
    }
    return result;
}
/** 预览临时目录里的文件数量；目录不存在按 0 处理，其他错误返回 null。 */
async function countPreviewTempFiles(): Promise<number | null> {
    try {
        const names = await fsPromises.readdir(PREVIEW_TEMP_DIR);
        return names.length;
    }
    catch (error) {
        return (error as NodeJS.ErrnoException).code === "ENOENT" ? 0 : null;
    }
}
/**
 * 在改动剪贴板前把内容物化。
 *
 * Electron 明确禁止把 clipboard.read() 返回的条目直接 write 回去
 * （会抛 “cannot accept a ClipboardItem returned from clipboard.read()”），
 * 所以这里先把文字和图片取成实际字节，再用新的 ClipboardItem 重建写回。
 * 图片统一转成 PNG，这样无需依赖平台私有剪贴板类型。
 */
async function materializeClipboard(): Promise<{ text: string | null; png: Uint8Array | null } | null> {
    let readable = false;
    let text: string | null = null;
    let png: Uint8Array | null = null;
    try {
        const items = await clipboard.read();
        readable = Array.isArray(items);
        for (const item of items) {
            const type = item.types.find((candidate) => candidate === "image/png") ??
                item.types.find((candidate) => candidate.startsWith("image/"));
            if (type === undefined)
                continue;
            const payload = await item.getType(type);
            if (!(payload instanceof Blob))
                continue;
            const bytes = Buffer.from(await payload.arrayBuffer());
            const image = nativeImage.createFromBuffer(bytes);
            if (image.isEmpty())
                continue;
            png = Uint8Array.from(image.toPNG());
            break;
        }
    }
    catch {
        readable = false;
    }
    try {
        const value = await clipboard.readText();
        text = typeof value === "string" && value.length > 0 ? value : null;
    }
    catch {
        text = null;
    }
    // 读不出既有内容时返回 null：本次不验证复制，避免把用户剪贴板弄丢。
    return readable ? { text, png } : null;
}
/** 把自检前物化的剪贴板内容重建后写回；空剪贴板按清空处理。 */
async function restoreClipboard(snapshot: { text: string | null; png: Uint8Array | null } | null): Promise<boolean | null> {
    if (snapshot === null)
        return null;
    try {
        if (snapshot.text === null && snapshot.png === null) {
            clipboard.clear();
            return true;
        }
        const data: Record<string, string | Blob> = {};
        if (snapshot.text !== null)
            data["text/plain"] = snapshot.text;
        if (snapshot.png !== null)
            data["image/png"] = new Blob([new Uint8Array(snapshot.png)], { type: "image/png" });
        await clipboard.write([new ClipboardItem(data)]);
        return true;
    }
    catch {
        return false;
    }
}
/** 轮询剪贴板，确认出现了 image/* 内容。 */
async function clipboardHasImage(timeoutMs: number): Promise<boolean> {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        try {
            const items = await clipboard.read();
            if (items.some((item) => item.types.some((type) => type.startsWith("image/"))))
                return true;
        }
        catch {
            return false;
        }
        await delay(120);
    }
    return false;
}
/**
 * 阶段三：点击预览层的“复制”，确认真实图片进入系统剪贴板，随后恢复自检前的剪贴板。
 * 首项是视频时不适用，返回 null。
 */
async function checkCopyToClipboard(window: BrowserWindow, probe: SelfCheckPreviewProbe): Promise<{ copied: boolean | null; restored: boolean | null }> {
    if (probe.kind !== "image")
        return { copied: null, restored: null };
    const snapshot = await materializeClipboard();
    let cleared = false;
    if (snapshot !== null) {
        try {
            clipboard.clear();
            cleared = true;
        }
        catch {
            // 清空失败时不敢把旧剪贴板里的图片算作本次复制结果。
        }
    }
    // 标注功能加入后第一个 .button 是「标注」；必须按文案找「复制」，否则自检会误进
    // 标注态，随后 Esc 只退出标注而不关闭预览，产生假失败。
    const clicked = await evalInRenderer(window, `(() => { const buttons = [...document.querySelectorAll(".preview-actions button.button")]; const button = buttons.find((candidate) => (candidate.textContent || "").includes("复制")); if (button === null) return false; button.click(); return true; })()`);
    let copied = null;
    if (clicked !== true) {
        copied = false;
    }
    else if (cleared) {
        copied = await clipboardHasImage(SELF_CHECK_COPY_TIMEOUT_MS);
    }
    const restored = await restoreClipboard(snapshot);
    return { copied, restored };
}
/** 阶段四：等预览层关闭且主进程预览令牌登记表清空。 */
async function waitForPreviewRelease(window: BrowserWindow, timeoutMs: number): Promise<boolean> {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        const overlayPresent = await evalInRenderer(window, `document.querySelector(".preview-overlay") !== null`);
        if (overlayPresent === false && previewProtocol.count() === 0)
            return true;
        await delay(150);
    }
    return false;
}
/**
 * 自检流程（真实设备、真实链路）：
 * 1. 显示窗口 -> 等 reportReady -> 轮询 __PMD_STATE__ 直到 items > 0 且 8 张缩略图；
 * 2. 截取媒体网格 -> artifacts/self-check.png；
 * 3. 双击首项打开预览，确认图片真正解码，校验 media-preview:// 的 200 / 206 / 404；
 * 4. 截取预览层 -> artifacts/self-check-preview.png；
 * 5. 点击“复制”，确认图片进入系统剪贴板，并恢复自检前的剪贴板内容；
 * 6. 发送 Esc，确认预览层关闭、预览令牌释放、预览临时文件不残留；
 * 7. 写报告并输出 DESKTOP_SELF_CHECK_OK / FAIL。
 */
async function runSelfCheck(window: BrowserWindow): Promise<void> {
    const checks: SelfCheckChecks = {
        grid: false,
        previewOpened: false,
        previewImageLoaded: false,
        previewProtocolFull: false,
        previewProtocolRange: false,
        previewProtocolUnknown: false,
        copyToClipboard: null,
        clipboardRestored: null,
        previewReleased: false,
        previewTempFilesCleaned: null,
    };
    selfCheckReport.checks = checks;
    try {
        if (window.isMinimized())
            window.restore();
        window.show();
        window.focus();
        await waitForRendererReady(SELF_CHECK_READY_TIMEOUT_MS);
        const deadline = Date.now() + SELF_CHECK_MEDIA_TIMEOUT_MS;
        let latest = lastRendererState;
        while (Date.now() < deadline) {
            latest = await collectRendererState(window);
            lastRendererState = latest;
            if (latest !== null &&
                latest.items >= SELF_CHECK_MIN_ITEMS &&
                latest.thumbnailsLoaded >= SELF_CHECK_MIN_THUMBNAILS) {
                break;
            }
            await delay(SELF_CHECK_POLL_INTERVAL_MS);
        }
        if (latest === null ||
            latest.items < SELF_CHECK_MIN_ITEMS ||
            latest.thumbnailsLoaded < SELF_CHECK_MIN_THUMBNAILS) {
            throw new Error("自检超时：未在限定时间内读取到最近媒体与至少 8 张缩略图。");
        }
        checks.grid = true;
        // 留出一帧绘制时间，避免截图截到缩略图尚未上屏的中间态。
        await delay(250);
        if (window.isDestroyed())
            throw new Error("自检失败：窗口已关闭，无法截图。");
        const gridImage = await window.webContents.capturePage();
        const gridPng = gridImage.toPNG();
        if (gridPng.length === 0)
            throw new Error("自检失败：窗口截图内容为空。");
        await fsPromises.writeFile(SELF_CHECK_SCREENSHOT_PATH, gridPng);
        selfCheckReport.screenshot = "artifacts/self-check.png";
        // ---------- 阶段二：真实预览 + 预览协议 ----------
        const previewStartedAt = Date.now();
        const tempFilesBefore = await countPreviewTempFiles();
        const opened = await evalInRenderer(window, `(() => { const card = document.querySelector("[data-media-id]"); if (card === null) return false; card.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, cancelable: true, view: window })); return true; })()`);
        if (opened !== true)
            throw new Error("自检失败：媒体网格中没有可双击打开的卡片。");
        const probe = await waitForPreviewOverlay(window, SELF_CHECK_PREVIEW_TIMEOUT_MS);
        checks.previewOpened = probe !== null && probe.overlay;
        checks.previewImageLoaded =
            probe !== null &&
                ((probe.kind === "image" && probe.imageWidth > 0 && probe.imageHeight > 0) ||
                    (probe.kind === "video" && probe.videoReadyState >= 2));
        if (!checks.previewOpened || !checks.previewImageLoaded || probe === null) {
            throw new Error("自检失败：预览层未在限定时间内完成真实媒体加载。");
        }
        const previewUrl = await evalInRenderer(window, `(() => { const image = document.querySelector(".preview-image"); if (image !== null) return image.currentSrc || image.src; const video = document.querySelector(".preview-video"); if (video !== null) return video.currentSrc || video.src; return null; })()`);
        if (typeof previewUrl !== "string" || !previewUrl.startsWith(PREVIEW_URL_PREFIX)) {
            throw new Error("自检失败：预览地址不是 media-preview:// 令牌地址。");
        }
        const protocolCheck = await checkPreviewProtocol(previewUrl);
        checks.previewProtocolFull = protocolCheck.full;
        checks.previewProtocolRange = protocolCheck.range;
        checks.previewProtocolUnknown = protocolCheck.unknown;
        selfCheckReport.previewDurationMs = Date.now() - previewStartedAt;
        // 预览入场动画约 260ms；等动画结束后再截图，避免拍到半透明重影。
        await delay(300);
        const previewImage = await window.webContents.capturePage();
        const previewPng = previewImage.toPNG();
        if (previewPng.length === 0)
            throw new Error("自检失败：预览层截图内容为空。");
        await fsPromises.writeFile(SELF_CHECK_PREVIEW_SCREENSHOT_PATH, previewPng);
        selfCheckReport.previewScreenshot = "artifacts/self-check-preview.png";
        // ---------- 阶段三：复制到系统剪贴板 ----------
        const copyCheck = await checkCopyToClipboard(window, probe);
        checks.copyToClipboard = copyCheck.copied;
        checks.clipboardRestored = copyCheck.restored;
        // ---------- 阶段四：关闭预览并释放资源 ----------
        await delay(200);
        await evalInRenderer(window, `(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); return true; })()`);
        checks.previewReleased = await waitForPreviewRelease(window, SELF_CHECK_RELEASE_TIMEOUT_MS);
        await delay(300);
        const tempFilesAfter = await countPreviewTempFiles();
        checks.previewTempFilesCleaned =
            tempFilesBefore === null || tempFilesAfter === null
                ? null
                : tempFilesAfter <= tempFilesBefore;
        const failures = [];
        if (!checks.previewProtocolFull)
            failures.push("预览协议整文件读取失败");
        if (!checks.previewProtocolRange)
            failures.push("预览协议 Range/206 失败");
        if (!checks.previewProtocolUnknown)
            failures.push("预览协议未知令牌未返回 404");
        if (checks.copyToClipboard === false)
            failures.push("复制图片到系统剪贴板失败");
        if (!checks.previewReleased)
            failures.push("关闭预览后未释放预览令牌");
        if (checks.previewTempFilesCleaned === false)
            failures.push("预览临时文件未清理");
        if (failures.length > 0) {
            throw new Error("自检失败：" + failures.join("；") + "。");
        }
        selfCheckReport.ok = true;
        selfCheckReport.error = null;
        await settleSelfCheck(0);
    }
    catch (error) {
        selfCheckReport.ok = false;
        selfCheckReport.error = describeError(error);
        await settleSelfCheck(1);
    }
}
// ---------- 应用生命周期 ----------
async function shutdownAndExit(exitCode: number): Promise<void> {
    if (quitting)
        return;
    quitting = true;
    if (clipboardWatchTimer !== null) {
      clearInterval(clipboardWatchTimer);
      clipboardWatchTimer = null;
    }
    stopClipboardWatch();
    stopIosClipboardSession();
    try { await mcpService?.close(); }
    catch { console.error("退出前停止 MCP 失败，设备服务退出时会继续清理。"); }
    // 先停止自动化脚本子进程，再关闭 sidecar；sidecar 的 shutdown 还会再兜底一次。
    try {
        await stopAutomationBeforeExit();
    }
    catch (error) {
        console.error("退出前停止自动化脚本失败：" + describeError(error));
    }
    try {
        await stopMirrorSession();
        await releaseAllMirrorRecordings();
    }
    catch (error) {
        console.error("退出前停止投屏失败：" + describeError(error));
    }
    try {
        // 应用退出不弹确认框，直接销毁控制台窗口（闭包回调里也不再拦截 close）。
        automationCloseApproved = true;
        await sidecar?.shutdown();
    }
    catch (error) {
        console.error("关闭设备服务时出错：" + describeError(error));
    }
    previewProtocol.clear();
    await mirrorWarnings.waitForIdle();
    app.exit(exitCode);
}
async function handleStartupFailure(error: unknown): Promise<void> {
    const message = describeError(error);
    console.error("桌面端启动失败：" + message);
    if (IS_SELF_CHECK) {
        await reportSelfCheckFailure(error);
        return;
    }
    try {
        dialog.showErrorBox(APP_TITLE, "无法启动桌面界面。\n" + message);
    }
    catch {
        // 忽略弹窗失败。
    }
    await shutdownAndExit(1);
}
async function startApplication(): Promise<void> {
    if (!IS_SELF_CHECK) startInstalledMux();
    if (appStarted)
        return;
    // macOS 可能在 app ready 前派发 activate（Finder/LaunchServices 首次启动），
    // 而 session.defaultSession 只能在 ready 后访问；先等待 ready 再标记已启动。
    if (!app.isReady())
        await app.whenReady();
    if (appStarted)
        return;
    appStarted = true;
    logPerformance("app-ready");
    if (process.platform === "win32") void sweepOcrTempDirectories();
    try {
        installMenus();
        installSessionHardening();
        previewProtocol.install();
        registerIpcHandlers();
        ensureSidecar();
        if (clipboardWatchTimer === null) {
            // 3 秒确认一次：设备在线且没有投屏会话时保持后台剪贴板会话（Android 双向同步 / iPhone 手动粘贴预热）。
            clipboardWatchTimer = setInterval(() => {
                scheduleClipboardWatchCheck();
                scheduleIosClipboardCheck();
            }, 3_000);
        }
        await restoreMcpService();
        logPerformance("sidecar-spawn");
        const window = createMainWindow();
        mainWindow = window;
        logPerformance("window-created");
        if (IS_SELF_CHECK) {
            // 总看门狗：即使页面/截图卡死，也保证输出 FAIL 标记并以 1 退出。
            selfCheckWatchdog = setTimeout(() => {
                if (selfCheckSettled)
                    return;
                selfCheckReport.ok = false;
                selfCheckReport.error = "自检总超时，窗口或渲染层无响应。";
                void settleSelfCheck(1);
            }, SELF_CHECK_WATCHDOG_MS);
            try {
                await loadRenderer(window);
                logPerformance("renderer-loaded");
            }
            catch (error) {
                await reportSelfCheckFailure(error);
                return;
            }
            await runSelfCheck(window);
            return;
        }
        await loadRenderer(window);
        logPerformance("renderer-loaded");
    }
    catch (error) {
        await handleStartupFailure(error);
    }
}
/** 已有实例在运行：普通启动直接退出，自检模式输出失败标记后退出。 */
function handleSecondInstanceWithoutLock() {
    if (IS_SELF_CHECK) {
        selfCheckReport.ok = false;
        selfCheckReport.error = "已有另一个桌面实例在运行，自检已中止。";
        void settleSelfCheck(1);
        return;
    }
    app.quit();
}
function bootstrap() {
    prepareAppEnvironment();
    registerPreviewScheme();
    if (!app.requestSingleInstanceLock()) {
        handleSecondInstanceWithoutLock();
        return;
    }
    installSecurityGuards();
    // macOS 的“打开方式”会在 ready 前派发 open-file；先缓冲，等渲染层 ready 再投递。
    app.on("open-file", (event, filePath) => {
        event.preventDefault();
        queueApkOpenPath(filePath);
    });
    // Windows 双击 .apk 关联时，新实例把命令行交给已运行实例；冷启动则直接读 process.argv。
    app.on("second-instance", (_event, argv, workingDirectory) => {
        focusMainWindow();
        const apkPath = findApkPathInArgv(argv, workingDirectory.length > 0 ? workingDirectory : process.cwd());
        if (apkPath !== null)
            queueApkOpenPath(apkPath);
    });
    const startupApkPath = findApkPathInArgv(process.argv, process.cwd());
    if (startupApkPath !== null)
        queueApkOpenPath(startupApkPath);
    app.on("window-all-closed", () => {
        if (IS_SELF_CHECK && !selfCheckSettled) {
            selfCheckReport.ok = false;
            selfCheckReport.error = "窗口在自检完成前被关闭。";
            void settleSelfCheck(1);
            return;
        }
        void shutdownAndExit(0);
    });
    app.on("before-quit", (event) => {
        if (quitting)
            return;
        event.preventDefault();
        if (IS_SELF_CHECK && !selfCheckSettled) {
            selfCheckReport.ok = false;
            selfCheckReport.error = "自检在完成前被中止。";
            void settleSelfCheck(1);
            return;
        }
        void shutdownAndExit(0);
    });
    app.on("activate", () => {
        if (mainWindow !== null) {
            focusMainWindow();
            return;
        }
        // ready 前的激活交给 whenReady 启动；这里只处理就绪后的重新激活。
        if (!appStarted && app.isReady())
            void startApplication();
    });
    if (IS_SELF_CHECK) {
        // 回归：Finder/LaunchServices 会在 ready 前派发 activate，必须被安全忽略。
        app.emit("activate");
    }
    app
        .whenReady()
        .then(() => {
        void startApplication();
    })
        .catch((error) => {
        void handleStartupFailure(error);
    });
}
function runBootstrap() {
    try {
        bootstrap();
    }
    catch (error) {
        const message = describeError(error);
        console.error("桌面端初始化失败：" + message);
        selfCheckReport.ok = false;
        selfCheckReport.error = message;
        if (IS_SELF_CHECK) {
            try {
                process.stdout.write("DESKTOP_SELF_CHECK_FAIL " + JSON.stringify(selfCheckReport) + "\n");
            }
            catch {
                // 忽略标准输出失败。
            }
        }
        app.exit(1);
    }
}
process.on("uncaughtException", (error) => {
    console.error("主进程未捕获异常：" + describeError(error));
    if (quitting)
        return;
    if (IS_SELF_CHECK && !selfCheckSettled) {
        selfCheckReport.ok = false;
        selfCheckReport.error = "主进程未捕获异常：" + describeError(error);
        void settleSelfCheck(1);
        return;
    }
    if (!IS_SELF_CHECK)
        void shutdownAndExit(1);
});
process.on("unhandledRejection", (reason) => {
    console.error("主进程未处理的 Promise 拒绝：" + describeError(reason));
});
runBootstrap();
