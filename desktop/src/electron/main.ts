/**
 * Electron 主进程入口。
 *
 * 职责：
 * - 在启动早期把 userData / sessionData 重定向到 desktop/artifacts/app-data，
 *   保证沙箱环境下也能写入；
 * - 单实例锁、窗口创建、导航与 window.open 加固；
 * - IPC 网关：environment / listDevices / selectDevice / listMedia /
 *   loadThumbnail / openPreview / releasePreview / copyImage / reportReady、
 *   自动化脚本控制台（打开/选择脚本/运行/停止/状态/事件推送）、
 *   传输文字（主进程 GET/POST 真实后端、成功后写系统剪贴板）、
 *   视频文件剪贴板、Android 当前屏幕截图，以及 APK 拖放安装（非阻塞事件）；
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
  type IpcMainInvokeEvent,
  type MenuItemConstructorOptions,
  type OpenDialogOptions,
} from "electron";
import { spawn } from "node:child_process";
import {
  closeSync,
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
import {
  AUTOMATION_MAX_LINE_CHARS,
  DESKTOP_PROTOCOL_VERSION,
  DEVICE_TEXT_API_BASE_URL,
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
  type AutomationDevice,
  type AutomationEvent,
  type ApkInstallEvent,
  type AutomationState,
  type AutomationStatus,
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
  type MirrorInputErrorEvent,
  type MirrorControlState,
  type MirrorInputEvent,
  type MirrorInputRequest,
  type MirrorKey,
  type MirrorQuality,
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
} from "../shared/contract";
import { PreviewProtocol, isPreviewToken, registerPreviewScheme } from "./preview-protocol";
import { SidecarClient } from "./sidecar";

const APP_TITLE = "Phone Media";
const SELF_CHECK_ARG = "--self-check";
const IS_SELF_CHECK = process.argv.includes(SELF_CHECK_ARG);
const WINDOW_BACKGROUND = "#ffffff";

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

const MAX_DEVICES = 64;
const MAX_MEDIA_ITEMS = 1_000;
const MAX_THUMBNAIL_BASE64_CHARS = 6 * 1024 * 1024;
const MAX_COPY_IMAGE_BYTES = 64 * 1024 * 1024;
const MAX_ID_LENGTH = 512;
const SELF_CHECK_STARTED_AT = Date.now();

/** 打包安装后允许追加到 PATH 的目录数量上限。 */
const MAX_RUNTIME_PATH_DIRS = 16;

// 自动化脚本控制台：窗口尺寸、脚本后缀与日志事件边界。
const AUTOMATION_WINDOW_TITLE = "自动化脚本 · Phone Media";
const MIRROR_WINDOW_TITLE = "屏幕投屏 · Phone Media";
// 投屏画面只允许来自本机回环地址；端口由 sidecar 随机分配，token 至少 16 字符。
const MIRROR_STREAM_URL_PATTERN = /^http:\/\/127\.0\.0\.1:(\d{2,5})\/stream\/[A-Za-z0-9_-]{16,128}$/;
// 投屏窗口按手机画面比例布局：窗口内容高度 = 顶栏 52 + 底栏 32 + 画面上下留白 32 + 画面本身；
// 画面宽度 = 内容宽度 - 左右留白 32（包含 1px 边框，box-sizing 为 border-box）。
const MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH = 480;
const MIRROR_WINDOW_MIN_CONTENT_WIDTH = 360;
const MIRROR_WINDOW_MAX_CONTENT_WIDTH = 720;
const MIRROR_WINDOW_MIN_CONTENT_HEIGHT = 280;
const MIRROR_WINDOW_STAGE_PADDING_X = 32;
// 右侧 Wormhole 风格 Dock 占 44px 固定宽度，画面区域要扣掉它再按比例计算。
const MIRROR_WINDOW_DOCK_WIDTH = 44;
const MIRROR_WINDOW_CHROME_HEIGHT = 52 + 32 + 32;
const MIRROR_WINDOW_IMAGE_BORDER = 2;
const MIRROR_WINDOW_SCREEN_MARGIN = 24;
const AUTOMATION_MAX_SCRIPT_PATH_LENGTH = 4096;
const AUTOMATION_MAX_DEVICE_NAME_LENGTH = 200;
const AUTOMATION_FILTER_NAME = "自动化脚本";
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
let rendererReady = false;
let rendererReadyResolver: (() => void) | null = null;
let lastRendererState: RendererState | null = null;
let selfCheckSettled = false;
let selfCheckWatchdog: NodeJS.Timeout | null = null;

let automationWindow: BrowserWindow | null = null;
let mirrorWindow: BrowserWindow | null = null;
/** 已按哪组画面尺寸调整过投屏窗口；避免每次状态轮询都跟用户手动缩放打架。 */
let mirrorWindowStreamKey: string | null = null;
let automationState: AutomationState = createIdleAutomationState();
let automationCloseApproved = false;
let automationFallbackSeq = 0;
let lastDevicesSnapshot: DevicesSnapshot | null = null;
/** 传输文字同一时间只处理一个请求，避免连点造成并发写剪贴板或跨设备串台。 */
let deviceTextRequestInFlight = false;
let videoCopyInFlight = false;
let screenCaptureInFlight = false;
/** APK 安装是否处于进行中（由 sidecar 事件驱动，进程中断时兜底为失败）。 */
let apkInstallActive = false;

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

function buildEnvironmentInfo(): EnvironmentInfo {
  return {
    appVersion: app.getVersion(),
    electronVersion: process.versions.electron ?? "unknown",
    platform: process.platform,
    arch: process.arch,
    python: PYTHON_COMMAND,
    sidecarProtocol: DESKTOP_PROTOCOL_VERSION,
    automationSuffixes: automationScriptSuffixes(),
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

function createMainWindow(): BrowserWindow {
  const isMac = process.platform === "darwin";
  // 开发态与自检保留 DevTools；打包后的生产运行禁用。
  const allowDevTools = IS_SELF_CHECK || !app.isPackaged;
  const window = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 980,
    minHeight: 640,
    show: false,
    title: APP_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 18, y: 22 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
    },
  });
  window.once("ready-to-show", () => {
    if (!window.isDestroyed() && !window.isVisible()) window.show();
  });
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

function normalizeDevicesSnapshot(raw: unknown): DevicesSnapshot {
  const record = expectRecord(raw, "设备列表返回格式不正确。");
  if (!Array.isArray(record.devices)) throw new Error("设备列表返回格式不正确。");
  const devices = record.devices.slice(0, MAX_DEVICES).map((value) => normalizeDevice(value));
  const activeKey =
    typeof record.activeKey === "string" && record.activeKey.length > 0 && record.activeKey.length <= MAX_ID_LENGTH
      ? record.activeKey
      : null;
  return { devices, activeKey };
}

function normalizeMediaItem(raw: unknown): MediaItemInfo {
  const record = expectRecord(raw, "媒体信息格式不正确。");
  return {
    id: expectNonEmptyString(record.id, "媒体信息格式不正确。", MAX_ID_LENGTH),
    filename: optionalString(record.filename, 512),
    kind: toMediaKind(record.kind),
    createdAt: optionalString(record.createdAt, 64),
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
  return { deviceKey, items, refreshedAt: Date.now() };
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

function assertAutomationConsoleSender(event: IpcMainInvokeEvent): void {
  const window = automationWindow;
  if (window === null || window.isDestroyed() || event.sender !== window.webContents) {
    throw new Error("自动化脚本控制台尚未打开。");
  }
}

/** 主窗口的 listDevices / selectDevice 结果缓存，供控制台读取当前选中设备。 */
function rememberDevicesSnapshot(snapshot: DevicesSnapshot): DevicesSnapshot {
  lastDevicesSnapshot = snapshot;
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

function broadcastAutomationEvent(event: AutomationEvent): void {
  const window = automationWindow;
  if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) return;
  try {
    window.webContents.send(IPC.automationEvent, event);
  } catch {
    // 窗口销毁竞态下忽略推送失败。
  }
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
  };
}

/** 主进程侧脚本校验：绝对路径 + 平台后缀 + 普通文件；sidecar 会再校验一次。 */
function validateAutomationScriptPath(scriptPathValue: unknown): string {
  const trimmed = expectNonEmptyString(scriptPathValue, "脚本参数不正确。", AUTOMATION_MAX_SCRIPT_PATH_LENGTH);
  const absolute = path.isAbsolute(trimmed) ? trimmed : path.resolve(trimmed);
  const suffix = path.extname(absolute).toLowerCase();
  const suffixes = automationScriptSuffixes();
  if (!suffixes.includes(suffix)) {
    throw new Error(
      "当前系统不支持 " + (suffix.length > 0 ? suffix : "无扩展名") + " 脚本，可用类型：" + suffixes.join("、"),
    );
  }
  try {
    if (!statSync(absolute).isFile()) throw new Error("请选择有效的自动化脚本文件。");
  } catch {
    throw new Error("请选择有效的自动化脚本文件。");
  }
  return absolute;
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
      setAutomationState({ ...automationState, status: "failed", error: message, finishedAt: Date.now() });
    }
  }
}

/** APK 安装事件广播：主窗口和（已打开的）自动化控制台都能收到。 */
function broadcastApkEvent(event: ApkInstallEvent): void {
  for (const window of [mainWindow, automationWindow]) {
    if (window === null || window.isDestroyed() || window.webContents.isDestroyed()) continue;
    try {
      window.webContents.send(IPC.apkEvent, event);
    } catch {
      // 窗口销毁竞态下忽略推送失败。
    }
  }
}

/** sidecar apk.event -> 渲染层事件；事件只含状态与中文错误，不含路径/设备 ID。 */
function handleSidecarApkEvent(frame: SidecarEventFrame): void {
  if (!isRecord(frame.data)) return;
  const status = frame.data.status;
  if (status !== "installing" && status !== "succeeded" && status !== "failed") return;
  const rawError = typeof frame.data.error === "string" ? frame.data.error.trim() : "";
  const error = rawError.length > 0 ? rawError.slice(0, 300) : null;
  apkInstallActive = status === "installing";
  if (status === "failed") {
    broadcastApkEvent({ status, error: error ?? "APK 安装失败。" });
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

/** sidecar 事件总入口：automation.* 交给控制台，apk.event / 输入失败广播给窗口。 */
function handleSidecarEvent(frame: SidecarEventFrame): void {
  if (frame.event === SIDECAR_EVENTS.apkEvent) {
    handleSidecarApkEvent(frame);
    return;
  }
  if (frame.event === SIDECAR_EVENTS.mirrorInputError) {
    handleSidecarMirrorInputError(frame);
    return;
  }
  handleSidecarAutomationEvent(frame);
}

/** sidecar 子进程意外退出：运行中的脚本不会继续存活，兜底为失败状态。 */
function handleSidecarProcessGone(detail: string): void {
  console.error("设备服务已中断（" + detail + "）。");
  if (isAutomationActive()) {
    setAutomationState({
      ...automationState,
      status: "failed",
      error: "设备服务已中断，正在运行的脚本已结束。",
      finishedAt: Date.now(),
    });
  }
  if (apkInstallActive) {
    apkInstallActive = false;
    broadcastApkEvent({ status: "failed", error: "设备服务已中断，APK 安装已终止。" });
  }
}

async function openAutomationConsole(): Promise<void> {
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
    show: false,
    title: AUTOMATION_WINDOW_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 18, y: 22 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
    },
  });
  window.once("ready-to-show", () => {
    if (!window.isDestroyed() && !window.isVisible()) window.show();
  });
  // 页面里的 <title> 不覆盖控制台窗口标题，便于用户/自动化工具区分两个窗口。
  window.on("page-title-updated", (event) => {
    event.preventDefault();
  });
  window.on("close", (event) => {
    // 运行中由渲染层弹自定义确认框；用户确认后走 closeAutomationConsole(true)。
    if (quitting || automationCloseApproved || IS_SELF_CHECK) return;
    if (!isAutomationActive()) return;
    event.preventDefault();
    broadcastAutomationEvent({ type: "close-request" });
  });
  window.on("closed", () => {
    if (automationWindow === window) automationWindow = null;
    automationCloseApproved = false;
    if (!isAutomationActive()) automationState = createIdleAutomationState();
  });
  installWindowDiagnostics(window, allowDevTools);
  window.webContents.on("did-fail-load", (_event, errorCode, errorDescription, _url, isMainFrame) => {
    if (!isMainFrame || window.isDestroyed()) return;
    console.error("自动化控制台加载失败（" + errorCode + "）：" + errorDescription);
    window.destroy();
  });
  void loadRenderer(window, { panel: "automation" }).catch((error: unknown) => {
    console.error("自动化控制台加载失败：" + describeError(error));
    if (!window.isDestroyed()) window.destroy();
  });
  return window;
}

async function handleChooseAutomationScript(): Promise<string | null> {
  const suffixes = automationScriptSuffixes();
  const options: OpenDialogOptions = {
    title: "选择自动化脚本",
    buttonLabel: "选择",
    properties: ["openFile"],
    filters: [
      {
        name: AUTOMATION_FILTER_NAME,
        extensions: suffixes.map((suffix) => suffix.replace(/^\./, "")),
      },
    ],
  };
  const parent =
    automationWindow !== null && !automationWindow.isDestroyed()
      ? automationWindow
      : mainWindow !== null && !mainWindow.isDestroyed()
        ? mainWindow
        : null;
  const result =
    parent === null ? await dialog.showOpenDialog(options) : await dialog.showOpenDialog(parent, options);
  if (result.canceled || result.filePaths.length === 0) return null;
  return validateAutomationScriptPath(result.filePaths[0]);
}

async function handleStartAutomation(requestValue: unknown): Promise<AutomationState> {
  const record = expectRecord(requestValue, "自动化参数不正确。");
  const scriptPath = validateAutomationScriptPath(record.scriptPath);
  const deviceKey = expectNonEmptyString(record.deviceKey, "设备参数不正确。", MAX_ID_LENGTH);
  if (isAutomationActive()) throw new Error("已有自动化脚本正在运行，请先停止或等待结束。");
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.automationRun, { scriptPath, deviceKey });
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

/** force=false 时等价于用户点关闭按钮；force=true 表示已确认停止并关闭。 */
async function handleCloseAutomationConsole(forceValue: unknown): Promise<void> {
  const window = automationWindow;
  const force = forceValue === true;
  if (window === null || window.isDestroyed()) return;
  if (!force) {
    if (isAutomationActive()) {
      broadcastAutomationEvent({ type: "close-request" });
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

async function openMirrorWindow(): Promise<void> {
  const existing = mirrorWindow;
  if (existing !== null && !existing.isDestroyed()) {
    if (existing.isMinimized()) existing.restore();
    existing.show();
    existing.focus();
    return;
  }
  mirrorWindow = createMirrorWindow();
}

function createMirrorWindow(): BrowserWindow {
  mirrorWindowStreamKey = null;
  const isMac = process.platform === "darwin";
  const allowDevTools = IS_SELF_CHECK || !app.isPackaged;
  const window = new BrowserWindow({
    width: 480,
    height: 860,
    minWidth: 360,
    // 横屏画面按宽度反算高度时窗口会明显变矮，不能再用竖屏的 520 下限。
    minHeight: MIRROR_WINDOW_MIN_CONTENT_HEIGHT,
    show: false,
    title: MIRROR_WINDOW_TITLE,
    backgroundColor: WINDOW_BACKGROUND,
    ...windowIconOptions(),
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 18, y: 22 } : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      webviewTag: false,
      spellcheck: false,
      devTools: allowDevTools,
    },
  });
  window.once("ready-to-show", () => {
    if (!window.isDestroyed() && !window.isVisible()) window.show();
  });
  // 投屏窗口标题固定，页面 <title> 不覆盖。
  window.on("page-title-updated", (event) => {
    event.preventDefault();
  });
  window.on("closed", () => {
    if (mirrorWindow === window) mirrorWindow = null;
    mirrorWindowStreamKey = null;
    // 窗口关闭后立即停止采集，绝不让 adb/ffmpeg 留在后台。
    void stopMirrorSession();
  });
  installWindowDiagnostics(window, allowDevTools);
  window.webContents.on("did-fail-load", (_event, errorCode, errorDescription, _url, isMainFrame) => {
    if (!isMainFrame || window.isDestroyed()) return;
    console.error("投屏窗口加载失败（" + errorCode + "）：" + errorDescription);
    window.destroy();
  });
  void loadRenderer(window, { panel: "mirror" }).catch((error: unknown) => {
    console.error("投屏窗口加载失败：" + describeError(error));
    if (!window.isDestroyed()) window.destroy();
  });
  return window;
}

async function stopMirrorSession(): Promise<void> {
  const client = sidecar;
  if (client === null || !client.isRunning) return;
  try {
    await client.request(SIDECAR_METHODS.mirrorStop);
  } catch (error) {
    console.error("停止投屏失败：" + describeError(error));
  }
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
  };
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
      return { type: "touch", action,
        x: expectUnitNumber(record.x, "投屏触控坐标不正确。"),
        y: expectUnitNumber(record.y, "投屏触控坐标不正确。") };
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
    case "scroll":
      return {
        type: "scroll",
        deltaX: Math.max(-4_000, Math.min(4_000, expectFiniteNumber(record.deltaX, "投屏滚动参数不正确。"))),
        deltaY: Math.max(-4_000, Math.min(4_000, expectFiniteNumber(record.deltaY, "投屏滚动参数不正确。"))),
      };
    case "key": {
      const key = record.key;
      if (typeof key !== "string" || !(MIRROR_KEYS as readonly string[]).includes(key)) {
        throw new Error("投屏按键不正确。");
      }
      return { type: "key", key: key as MirrorKey };
    }
    case "text": {
      const text = record.text;
      if (typeof text !== "string" || text.length === 0 || text.length > 512) {
        throw new Error("投屏文字长度不正确。");
      }
      return { type: "text", text };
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
  return { event, deviceKey, sessionId, seq };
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
    transport: record.transport === "adb" || record.transport === "bluetooth_hid" ? record.transport : null,
    message: optionalMirrorText(record.message, 400) ?? "",
    hostName: optionalMirrorText(record.hostName, 200) ?? "",
    supportedKeys: Array.isArray(record.supportedKeys)
      ? record.supportedKeys.filter((key): key is MirrorKey => typeof key === "string" && (MIRROR_KEYS as readonly string[]).includes(key)) : [],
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
    error: optionalMirrorText(record.error, 400),
    control: record.control ? normalizeMirrorControlState(record.control) : undefined,
    quality:
      typeof record.quality === "string" && (MIRROR_QUALITIES as readonly string[]).includes(record.quality)
        ? (record.quality as MirrorQuality)
        : null,
  };
}

/**
 * 让投屏窗口贴合手机画面比例。
 *
 * 窗口内容尺寸由三部分组成：顶栏、底栏、画面区域（含 16px 上下留白）。
 * 画面区域再按手机宽高比计算，保证 <img> 不被裁切，也不留下明显黑边。
 * 只在画面尺寸变化时调整一次，用户之后手动缩放窗口不会被状态轮询覆盖。
 */
function fitMirrorWindowToStream(width: number | null, height: number | null): void {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) return;
  if (width === null || height === null || width <= 0 || height <= 0) return;
  // 全屏时保持用户选择，不按画面比例改窗口尺寸；退出全屏后状态轮询会重新适配。
  if (window.isFullScreen()) return;
  const key = width + "x" + height;
  if (mirrorWindowStreamKey === key) return;

  const display = screen.getDisplayMatching(window.getBounds());
  const maxContentHeight = Math.max(
    MIRROR_WINDOW_MIN_CONTENT_HEIGHT,
    display.workArea.height - MIRROR_WINDOW_SCREEN_MARGIN * 2,
  );
  // 竖屏维持窄窗口；横屏优先用更宽的窗口，让画面填满舞台、避免上下大片黑边。
  let contentWidth =
    width > height
      ? Math.min(
          MIRROR_WINDOW_MAX_CONTENT_WIDTH,
          Math.max(MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH, display.workArea.width - MIRROR_WINDOW_SCREEN_MARGIN * 4),
        )
      : MIRROR_WINDOW_DEFAULT_CONTENT_WIDTH;
  const imageHeightFor = (candidateWidth: number): number =>
    ((candidateWidth - MIRROR_WINDOW_STAGE_PADDING_X - MIRROR_WINDOW_DOCK_WIDTH - MIRROR_WINDOW_IMAGE_BORDER) *
      height) /
      width +
    MIRROR_WINDOW_IMAGE_BORDER;
  let contentHeight = Math.ceil(imageHeightFor(contentWidth) + MIRROR_WINDOW_CHROME_HEIGHT);

  if (contentHeight > maxContentHeight) {
    contentHeight = maxContentHeight;
    const maxImageWidth =
      ((contentHeight - MIRROR_WINDOW_CHROME_HEIGHT - MIRROR_WINDOW_IMAGE_BORDER) * width) / height +
      MIRROR_WINDOW_IMAGE_BORDER;
    contentWidth = Math.min(
      Math.max(
        Math.round(maxImageWidth + MIRROR_WINDOW_STAGE_PADDING_X + MIRROR_WINDOW_DOCK_WIDTH),
        MIRROR_WINDOW_MIN_CONTENT_WIDTH,
      ),
      MIRROR_WINDOW_MAX_CONTENT_WIDTH,
    );
    contentHeight = Math.min(
      maxContentHeight,
      Math.ceil(imageHeightFor(contentWidth) + MIRROR_WINDOW_CHROME_HEIGHT),
    );
  }

  contentHeight = Math.min(
    maxContentHeight,
    Math.max(contentHeight, MIRROR_WINDOW_MIN_CONTENT_HEIGHT),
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
}

async function handleStartMirror(requestValue: unknown): Promise<MirrorSessionInfo> {
  const record = expectRecord(requestValue, "投屏参数不正确。");
  const deviceKey = expectNonEmptyString(record.deviceKey, "投屏设备参数不正确。", MAX_ID_LENGTH);
  const quality = normalizeMirrorQuality(record.quality);
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mirrorStart, { deviceKey, quality });
  const session = normalizeMirrorSession(raw);
  fitMirrorWindowToStream(session.width, session.height);
  return session;
}

async function handleMirrorStatus(): Promise<MirrorStatus> {
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mirrorStatus);
  const status = normalizeMirrorStatus(raw);
  // 手机旋转后 sidecar 会从新帧里读到新的宽高，窗口跟着换方向；同一尺寸只调整一次。
  fitMirrorWindowToStream(status.width, status.height);
  return status;
}

async function handleCloseMirrorWindow(): Promise<void> {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) return;
  window.close();
}

async function handleSendMirrorInput(requestValue: unknown): Promise<void> {
  const request = normalizeMirrorInputRequest(requestValue);
  await requireSidecar().request(SIDECAR_METHODS.mirrorInput, {
    event: request.event,
    deviceKey: request.deviceKey,
    sessionId: request.sessionId,
    seq: request.seq,
  });
}

function mirrorWindowState(window: BrowserWindow): MirrorWindowState {
  return { alwaysOnTop: window.isAlwaysOnTop(), fullscreen: window.isFullScreen() };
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
  window.setFullScreen(enabled);
  return mirrorWindowState(window);
}

function handleGetMirrorWindowState(): MirrorWindowState {
  const window = mirrorWindow;
  if (window === null || window.isDestroyed()) throw new Error("投屏窗口尚未打开。");
  return mirrorWindowState(window);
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

async function handleListDevices(): Promise<DevicesSnapshot> {
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.devicesRefresh);
  return rememberDevicesSnapshot(normalizeDevicesSnapshot(raw));
}

async function handleSelectDevice(deviceKey: unknown): Promise<DevicesSnapshot> {
  const key = expectNonEmptyString(deviceKey, "设备参数不正确。", MAX_ID_LENGTH);
  // 切设备后旧投屏画面不再有意义，先停止采集；投屏窗口会显示“已停止”。
  if (mirrorWindow !== null && !mirrorWindow.isDestroyed()) {
    await stopMirrorSession();
  }
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.devicesSelect, { key });
  return rememberDevicesSnapshot(normalizeDevicesSnapshot(raw));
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
  identifier: string,
  mode: "GET" | "POST",
  message: string | null,
): Promise<Buffer> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DEVICE_TEXT_TIMEOUT_MS);
  const url = DEVICE_TEXT_API_BASE_URL + "/" + encodeURIComponent(identifier);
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
  return runDeviceTextRequest(async () => {
    const target = await resolveDeviceTextTarget(record.deviceKey);
    const bytes = await requestDeviceTextBytes(target.identifier, "GET", null);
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
  return runDeviceTextRequest(async () => {
    const target = await resolveDeviceTextTarget(record.deviceKey);
    const bytes = await requestDeviceTextBytes(target.identifier, "POST", message);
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

async function handleListMedia(): Promise<MediaSnapshot> {
  const raw = await requireSidecar().request<unknown>(SIDECAR_METHODS.mediaList);
  return normalizeMediaSnapshot(raw);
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

// ---------- 视频复制 / Android 截图 / APK 安装 ----------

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
/** 复制当前 Android 屏幕：sidecar 真实截图 -> 主进程写图片剪贴板。 */
async function handleCaptureScreen(requestValue: unknown): Promise<{ ok: boolean }> {
    const record = expectRecord(requestValue, "截图参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "截图参数不正确。", MAX_ID_LENGTH);
    if (screenCaptureInFlight)
        throw new Error("正在获取屏幕截图，请稍候。");
    screenCaptureInFlight = true;
    try {
        await ensureActiveDeviceForKey(deviceKey, "设备已切换，请重新截图。");
        const raw = await requireSidecar().request(SIDECAR_METHODS.deviceCaptureScreen, { deviceKey });
        let capture;
        try {
            capture = normalizeScreenCaptureResult(raw);
        }
        catch (error) {
            if (isRecord(raw) && isPreviewToken(raw.token))
                await releaseSidecarPreviewToken(raw.token);
            throw error;
        }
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
            const image = nativeImage.createFromPath(capture.path);
            if (image.isEmpty())
                throw new Error("截图解码失败，请重试。");
            const pngBytes = image.toPNG();
            if (pngBytes.length === 0)
                throw new Error("截图编码失败，请重试。");
            const pngBlob = new Blob([new Uint8Array(pngBytes)], { type: "image/png" });
            await clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
        }
        finally {
            await releaseSidecarPreviewToken(capture.token);
        }
        return { ok: true };
    }
    finally {
        screenCaptureInFlight = false;
    }
}
/** 主进程侧 APK 校验：绝对路径 + .apk 后缀 + PK 文件头；sidecar 会再校验一次。 */
function validateApkPath(pathValue: unknown): string {
    const trimmed = expectNonEmptyString(pathValue, "APK 文件路径不正确。", APK_MAX_PATH_LENGTH);
    if (!path.isAbsolute(trimmed))
        throw new Error("APK 文件路径不正确。");
    let isFile = false;
    try {
        isFile = statSync(trimmed).isFile();
    }
    catch {
        isFile = false;
    }
    if (!isFile || path.extname(trimmed).toLowerCase() !== ".apk") {
        throw new Error("请选择有效的 .apk 安装包。");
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
        throw new Error("无法读取 APK 安装包。");
    }
    if (header.length < 2 || header.toString("latin1") !== "PK") {
        throw new Error("这个文件不是有效的 APK 安装包。");
    }
    return trimmed;
}
/** 把 APK 安装到当前 Android 设备；立即返回，结果由 apk.event 推送。 */
async function handleInstallApk(requestValue: unknown): Promise<{ started: boolean }> {
    const record = expectRecord(requestValue, "APK 安装参数不正确。");
    const deviceKey = expectNonEmptyString(record.deviceKey, "APK 安装参数不正确。", MAX_ID_LENGTH);
    const apkPath = validateApkPath(record.path);
    const device = await ensureActiveDeviceForKey(deviceKey, "拖入 APK 时选择的 Android 设备已经断开。");
    if (device === null || device.kind !== "android") {
        throw new Error("当前设备不支持安装 Android APK。");
    }
    const raw = await requireSidecar().request(SIDECAR_METHODS.apkInstall, {
        deviceKey,
        path: apkPath,
    });
    if (!isRecord(raw) || raw.started !== true)
        throw new Error("启动 APK 安装失败。");
    apkInstallActive = true;
    return { started: true };
}
async function handleCancelApkInstall(): Promise<{ cancelled: boolean }> {
    const raw = await requireSidecar().request(SIDECAR_METHODS.apkCancel);
    const cancelled = isRecord(raw) && raw.cancelled === true;
    if (!cancelled)
        apkInstallActive = false;
    return { cancelled };
}
function markRendererReady() {
    rendererReady = true;
    const resolver = rendererReadyResolver;
    rendererReadyResolver = null;
    if (resolver !== null)
        resolver();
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
function registerIpcHandlers() {
    if (ipcRegistered)
        return;
    ipcRegistered = true;
    ipcMain.handle(IPC.environment, () => buildEnvironmentInfo());
    ipcMain.handle(IPC.listDevices, () => invokeWithChineseError("读取设备列表失败，请稍后重试。", handleListDevices));
    ipcMain.handle(IPC.selectDevice, (_event, deviceKey) => invokeWithChineseError("切换设备失败，请稍后重试。", () => handleSelectDevice(deviceKey)));
    ipcMain.handle(IPC.listMedia, () => invokeWithChineseError("读取最近媒体失败，请稍后重试。", handleListMedia));
    ipcMain.handle(IPC.loadThumbnail, (_event, request) => invokeWithChineseError("加载缩略图失败，请稍后重试。", () => handleLoadThumbnail(request)));
    ipcMain.handle(IPC.openPreview, (_event, itemId) => invokeWithChineseError("打开预览失败，请稍后重试。", () => handleOpenPreview(itemId)));
    ipcMain.handle(IPC.releasePreview, (_event, token) => invokeWithChineseError("释放预览失败。", () => handleReleasePreview(token)));
    ipcMain.handle(IPC.copyImage, (_event, token) => invokeWithChineseError("复制图片失败，请稍后重试。", () => handleCopyImage(token)));
    ipcMain.handle(IPC.reportReady, (event) => {
        // 只认主窗口的 ready；自动化控制台共用同一份渲染层构建，不能提前触发就绪。
        if (mainWindow !== null && event.sender === mainWindow.webContents)
            markRendererReady();
    });
    ipcMain.handle(IPC.automationOpenConsole, () => invokeWithChineseError("打开自动化脚本控制台失败。", openAutomationConsole));
    ipcMain.handle(IPC.automationGetState, () => automationStateForRenderer());
    ipcMain.handle(IPC.automationSelectScript, (event) => invokeWithChineseError("选择脚本失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleChooseAutomationScript();
    }));
    ipcMain.handle(IPC.automationRun, (event, request) => invokeWithChineseError("启动自动化脚本失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleStartAutomation(request);
    }));
    ipcMain.handle(IPC.automationStop, (event) => invokeWithChineseError("停止自动化脚本失败。", async () => {
        assertAutomationConsoleSender(event);
        return handleStopAutomation();
    }));
    ipcMain.handle(IPC.automationCloseConsole, (event, force) => invokeWithChineseError("关闭控制台失败。", async () => {
        assertAutomationConsoleSender(event);
        await handleCloseAutomationConsole(force);
    }));
    ipcMain.handle(IPC.textTransferGet, (_event, request) => invokeWithChineseError("获取手机文字失败，请稍后重试。", () => handleGetDeviceText(request)));
    ipcMain.handle(IPC.textTransferSend, (_event, request) => invokeWithChineseError("发送文字失败，请稍后重试。", () => handleSendDeviceText(request)));
    ipcMain.handle(IPC.copyVideo, (_event, request) => invokeWithChineseError("复制视频失败，请稍后重试。", () => handleCopyVideo(request)));
    ipcMain.handle(IPC.captureScreen, (_event, request) => invokeWithChineseError("获取屏幕截图失败，请稍后重试。", () => handleCaptureScreen(request)));
    ipcMain.handle(IPC.installApk, (_event, request) => invokeWithChineseError("安装 APK 失败，请稍后重试。", () => handleInstallApk(request)));
    ipcMain.handle(IPC.cancelApkInstall, () => invokeWithChineseError("取消 APK 安装失败。", handleCancelApkInstall));
    ipcMain.handle(IPC.mirrorOpenWindow, () => invokeWithChineseError("打开投屏窗口失败。", openMirrorWindow));
    ipcMain.handle(IPC.mirrorStart, (event, request) => invokeWithChineseError("启动投屏失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        return handleStartMirror(request);
    }));
    ipcMain.handle(IPC.mirrorStop, (event) => invokeWithChineseError("停止投屏失败。", async () => {
        assertMirrorWindowSender(event);
        await stopMirrorSession();
    }));
    ipcMain.handle(IPC.mirrorStatus, (event) => invokeWithChineseError("读取投屏状态失败。", async () => {
        assertMirrorWindowSender(event);
        return handleMirrorStatus();
    }));
    ipcMain.handle(IPC.mirrorCloseWindow, (event) => invokeWithChineseError("关闭投屏窗口失败。", async () => {
        assertMirrorWindowSender(event);
        await handleCloseMirrorWindow();
    }));
    ipcMain.handle(IPC.mirrorInput, (event, input) => invokeWithChineseError("投屏控制失败，请稍后重试。", async () => {
        assertMirrorWindowSender(event);
        await handleSendMirrorInput(input);
    }));
    for (const [channel, method] of [
      [IPC.mirrorControlStart, SIDECAR_METHODS.mirrorControlStart],
      [IPC.mirrorControlStop, SIDECAR_METHODS.mirrorControlStop],
    ] as const) {
      ipcMain.handle(channel, (event, raw) => invokeWithChineseError("连接投屏控制失败。", async () => {
        assertMirrorWindowSender(event);
        const record = expectRecord(raw, "投屏控制参数不正确。");
        const deviceKey = expectNonEmptyString(record.deviceKey, "缺少投屏设备。", MAX_ID_LENGTH);
        const sessionId = expectNonEmptyString(record.sessionId, "缺少投屏会话。", MAX_ID_LENGTH);
        return normalizeMirrorControlState(await requireSidecar().request(method, { deviceKey, sessionId }));
      }));
    }
    ipcMain.handle(IPC.mirrorSetAlwaysOnTop, (event, enabled) => invokeWithChineseError("设置投屏置顶失败。", async () => {
        assertMirrorWindowSender(event);
        return handleSetMirrorAlwaysOnTop(enabled);
    }));
    ipcMain.handle(IPC.mirrorSetFullscreen, (event, enabled) => invokeWithChineseError("设置投屏全屏失败。", async () => {
        assertMirrorWindowSender(event);
        return handleSetMirrorFullscreen(enabled);
    }));
    ipcMain.handle(IPC.mirrorWindowState, (event) => invokeWithChineseError("读取投屏窗口状态失败。", async () => {
        assertMirrorWindowSender(event);
        return handleGetMirrorWindowState();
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
    const clicked = await evalInRenderer(window, `(() => { const button = document.querySelector(".preview-actions button.button"); if (button === null) return false; button.click(); return true; })()`);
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
    // 先停止自动化脚本子进程，再关闭 sidecar；sidecar 的 shutdown 还会再兜底一次。
    try {
        await stopAutomationBeforeExit();
    }
    catch (error) {
        console.error("退出前停止自动化脚本失败：" + describeError(error));
    }
    try {
        await stopMirrorSession();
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
    if (appStarted)
        return;
    // macOS 可能在 app ready 前派发 activate（Finder/LaunchServices 首次启动），
    // 而 session.defaultSession 只能在 ready 后访问；先等待 ready 再标记已启动。
    if (!app.isReady())
        await app.whenReady();
    if (appStarted)
        return;
    appStarted = true;
    try {
        installMenus();
        installSessionHardening();
        previewProtocol.install();
        registerIpcHandlers();
        ensureSidecar();
        const window = createMainWindow();
        mainWindow = window;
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
            }
            catch (error) {
                await reportSelfCheckFailure(error);
                return;
            }
            await runSelfCheck(window);
            return;
        }
        await loadRenderer(window);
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
    app.on("second-instance", () => {
        focusMainWindow();
    });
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
