/**
 * TS 桌面前端与 Electron 主进程、Python sidecar 之间共享的冻结契约。
 *
 * 修改本文件前先同步三处实现：
 * - Electron 主进程（src/electron/main.ts）
 * - 预加载桥（src/electron/preload.ts）
 * - Python sidecar（desktop/python/sidecar.py）
 */

import type {
  UpdateCheckRequest,
  UpdateCheckResult,
  UpdateDownloadRequest,
  UpdateDownloadResult,
} from "./update";
import type { McpState } from "./mcp";
import type { QrClipboardReadResult } from "./qr-tool";
import type { MonitorHttpOutcome, MonitorRecentVisitsQueryRequest } from "./tools-monitor";

export const DESKTOP_PROTOCOL_VERSION = 21;
export const PREVIEW_SCHEME = "media-preview";
export const PREVIEW_URL_PREFIX = PREVIEW_SCHEME + "://preview/";

/** IPC 通道名：invoke/handle 与主进程 -> 渲染层事件推送共用。 */
export const IPC = {
  environment: "pmd:environment",
  checkIphoneDriver: "pmd:check-iphone-driver",
  listDevices: "pmd:list-devices",
  selectDevice: "pmd:select-device",
  /** Windows 上 iPhone 的首选连接通道（wpd / afc）；macOS 忽略。 */
  setIphoneChannel: "pmd:set-iphone-channel",
  listMedia: "pmd:list-media",
  loadThumbnail: "pmd:load-thumbnail",
  openPreview: "pmd:open-preview",
  releasePreview: "pmd:release-preview",
  copyImage: "pmd:copy-image",
  /** 复制带标注的合成图：渲染层用 canvas 合成 PNG data URL，主进程只做校验与写剪贴板。 */
  copyAnnotatedImage: "pmd:copy-annotated-image",
  /** 小工具：主进程读剪贴板图片，返回有界 PNG data URL（带尺寸/字节数，不含路径）。 */
  qrReadClipboardImage: "pmd:qr-read-clipboard-image",
  /** 小工具：默认浏览器打开已校验的 http/https 二维码链接。 */
  qrOpenExternal: "pmd:qr-open-external",
  /** 小工具：检查 Charles Monitor 鉴权状态（GET，仅主进程请求本机 Web/后端）。 */
  monitorAuthStatus: "pmd:monitor-auth-status",
  /** 小工具：发起 Monitor 登录（POST，等待手机 Knock 确认）。 */
  monitorLoginOpen: "pmd:monitor-login-open",
  /** 小工具：按固定大号/小号条件查询最近商详（POST，主进程校验条件与分钟数）。 */
  monitorRecentVisits: "pmd:monitor-recent-visits",
  reportReady: "pmd:report-ready",
  automationOpenConsole: "pmd:automation-open-console",
  /** 列出预设脚本目录中的可选脚本（只读，不弹原生文件选择框）。 */
  automationListScripts: "pmd:automation-list-scripts",
  automationRun: "pmd:automation-run",
  automationStop: "pmd:automation-stop",
  automationNext: "pmd:automation-next",
  automationGetState: "pmd:automation-state",
  automationCloseConsole: "pmd:automation-close-console",
  /** 主进程 -> 渲染层的事件推送通道（ipcRenderer.on，不是 invoke）。 */
  automationEvent: "pmd:automation-event",
  /** 传输文字：获取当前手机绑定的文案（GET，主进程负责写剪贴板）。 */
  textTransferGet: "pmd:text-transfer-get",
  /** 传输文字：把输入框文案发送到当前手机（POST）。 */
  textTransferSend: "pmd:text-transfer-send",
  /** 诊断日志：把本机已脱敏的运行日志上传到设置里的后端域名。 */
  uploadLogs: "pmd:upload-logs",
  /** 桌面端更新：读取更新清单；只发送平台、架构和当前版本。 */
  checkUpdate: "pmd:check-update",
  /** 桌面端更新：下载并校验安装包，然后交给系统打开。 */
  downloadUpdate: "pmd:download-update",
  /** 仅可信主窗口/投屏设置页管理的本机 MCP；默认关闭。 */
  mcpGetState: "pmd:mcp-get-state",
  mcpSetEnabled: "pmd:mcp-set-enabled",
  mcpCopyConfig: "pmd:mcp-copy-config",
  mcpState: "pmd:mcp-state",
  /** iPhone 本地输入开关，只作用于请求所属的投屏会话。 */
  mirrorIosMcpPolicy: "pmd:mirror-ios-mcp-policy",
  /** 复制视频：主进程把完整原文件写入系统文件剪贴板（体积受限，不读入内存）。 */
  copyVideo: "pmd:copy-video",
  /** 复制当前手机屏幕，主进程校验 sidecar 的 PNG 并写图片剪贴板。 */
  captureScreen: "pmd:capture-screen",
  /** 未开启投屏时，把电脑剪贴板纯文本粘贴到当前手机；文字由主进程读取，不经渲染层。 */
  pasteClipboardToDevice: "pmd:paste-clipboard-to-device",
  /** 复制 iPhone 投屏当前帧：渲染层把 H.264 画布转成 PNG data URL，主进程校验后写剪贴板。 */
  copyMirrorFrame: "pmd:copy-mirror-frame",
  /** 把本地 .apk 安装到当前 Android 或把 .hap/鸿蒙 .app 安装到当前 HarmonyOS 设备（非阻塞，结果通过 apkEvent 推送）。 */
  installApk: "pmd:install-apk",
  /** 取消正在进行的 APK 或鸿蒙安装包安装。 */
  cancelApkInstall: "pmd:cancel-apk-install",
  /** 主进程 -> 渲染层的安装包安装事件（ipcRenderer.on，不是 invoke）。 */
  apkEvent: "pmd:apk-event",
  /** 把 Volantis 页面或 .ipa 链接安装到当前选中的 iPhone（非阻塞，结果通过 iosAppEvent 推送）。 */
  installIosApp: "pmd:install-ios-app",
  /** 取消正在进行的 iOS 应用安装。 */
  cancelIosAppInstall: "pmd:cancel-ios-app-install",
  /** 主进程 -> 渲染层的 iOS 应用安装事件（ipcRenderer.on，不是 invoke）。 */
  iosAppEvent: "pmd:ios-app-event",
  /** 主进程 -> 渲染层：用户通过系统“打开方式”交给应用的 .apk / .hap / 鸿蒙 .app；路径已由主进程校验。 */
  apkOpenRequest: "pmd:apk-open-request",
  /** 投屏：打开/聚焦独立的投屏窗口；请求可带 hideHome。 */
  mirrorOpenWindow: "pmd:mirror-open-window",
  /** 投屏：开始当前真实设备的 USB 有线投屏。 */
  mirrorStart: "pmd:mirror-start",
  /** 投屏：停止当前投屏会话。 */
  mirrorStop: "pmd:mirror-stop",
  /** 投屏：读取当前投屏会话状态。 */
  mirrorStatus: "pmd:mirror-status",
  /** 投屏录屏：开始录制当前投屏画面流。 */
  mirrorRecordStart: "pmd:mirror-record-start",
  /** 投屏录屏：结束录制并返回脱敏元数据。 */
  mirrorRecordStop: "pmd:mirror-record-stop",
  /** 投屏录屏：把录屏 MP4 文件写入系统文件剪贴板。 */
  mirrorRecordCopy: "pmd:mirror-record-copy",
  /** 投屏录屏：弹出原生保存对话框保存 MP4 文件。 */
  mirrorRecordSave: "pmd:mirror-record-save",
  /** 投屏录屏：丢弃并清理临时录屏文件。 */
  mirrorRecordDiscard: "pmd:mirror-record-discard",
  mirrorControlStart: "pmd:mirror-control-start",
  mirrorControlStop: "pmd:mirror-control-stop",
  /** 投屏：关闭投屏窗口（渲染层不能直接关窗口）。 */
  mirrorCloseWindow: "pmd:mirror-close-window",
  /** 主进程 -> 首页窗口：投屏窗口已关闭，用于复位顶栏开关（ipcRenderer.on，不是 invoke）。 */
  mirrorWindowClosed: "pmd:mirror-window-closed",
  /** 投屏：向当前会话注入输入，能力由设备及控制连接状态决定。 */
  mirrorInput: "pmd:mirror-input",
  /** 用户显式开启的 USB 纯文本互通、手动复制或粘贴；不经业务后端。 */
  mirrorClipboard: "pmd:mirror-clipboard",
  /** 主进程 -> 投屏窗口：一次已经受理的输入在设备侧执行失败（事件推送）。 */
  mirrorInputError: "pmd:mirror-input-error",
  /** 投屏：设置投屏窗口是否置顶，返回窗口最新状态。 */
  mirrorSetAlwaysOnTop: "pmd:mirror-set-always-on-top",
  /** 投屏：设置投屏窗口是否全屏，返回窗口最新状态。 */
  mirrorSetFullscreen: "pmd:mirror-set-fullscreen",
  /** 投屏：读取投屏窗口的置顶/全屏状态。 */
  mirrorWindowState: "pmd:mirror-window-state",
  mirrorChrome: "pmd:mirror-chrome",
  /** 主进程 -> 投屏窗口：在共窗脚本面板中显示自动化脚本（事件推送，不是 invoke）。 */
  mirrorAutomationOpen: "pmd:mirror-automation-open",
  /** 投屏（macOS）：自定义顶栏开始按住拖动，由主进程按系统光标移动窗口；仅投屏窗口可用。 */
  mirrorDragStart: "pmd:mirror-drag-start",
  /** 投屏（macOS）：结束顶栏拖动并停止跟随光标；仅投屏窗口可用，重复调用无副作用。 */
  mirrorDragEnd: "pmd:mirror-drag-end",
  /** macOS：仅在本应用投屏画面内捕获精确滚动，并区分系统惯性。 */
  mirrorTrackpad: "pmd:mirror-trackpad",
  mirrorTrackpadSample: "pmd:mirror-trackpad-sample",
  /** 投屏：渲染层每 5 秒上报一次窗口性能统计（掉帧、解码耗时、显示帧率）。 */
  mirrorLog: "pmd:mirror-log",
} as const;

/** sidecar JSON Lines 协议的方法名。 */
export const SIDECAR_METHODS = {
  ping: "ping",
  devicesRefresh: "devices.refresh",
  devicesSelect: "devices.select",
  /** Windows 上 iPhone 的首选连接通道；handler 会清空列表缓存。 */
  setIphoneChannel: "settings.set-iphone-channel",
  mediaList: "media.list",
  mediaThumbnail: "media.thumbnail",
  mediaPreview: "media.preview",
  mediaReleasePreview: "media.release-preview",
  /** 取视频原文件路径（带预览令牌）；体积超限时 sidecar 在下载前拒绝。 */
  mediaCopySource: "media.copy-source",
  /** Android / HarmonyOS 截图。鸿蒙由主进程附加 expiresAtMs，返回有界 PNG 和预览令牌。 */
  deviceCaptureScreen: "device.capture-screen",
  /** 把 device.capture-screen 刚生成的同一张 PNG 存入 Android 手机相册；由主进程在写剪贴板后调用。 */
  deviceCaptureScreenSaveGallery: "device.capture-screen.save-gallery",
  /** 非阻塞安装（Android .apk 或鸿蒙 .hap/.app）：立即返回 started，结果通过 apk.event 推送。 */
  apkInstall: "apk.install",
  /** 取消正在进行的 APK 或鸿蒙安装包安装；空闲时返回 cancelled=false。 */
  apkCancel: "apk.cancel",
  /** 非阻塞 iOS 应用安装：立即返回 started，结果通过 ios.app-event 推送。 */
  iosAppInstall: "ios.app.install",
  /** 取消正在进行的 iOS 应用安装；空闲时返回 cancelled=false。 */
  iosAppCancel: "ios.app.cancel",
  automationRun: "automation.run",
  automationStop: "automation.stop",
  /** 通知已打印 @@PMD_NEXT@@ 并等待 stdin 的脚本继续下一步。 */
  automationNext: "automation.next",
  /** 投屏：只启动画面采集与本地 MJPEG 服务，不注入控制。 */
  mirrorStart: "mirror.start",
  mirrorStop: "mirror.stop",
  mirrorStatus: "mirror.status",
  mirrorRecordStart: "mirror.record.start",
  mirrorRecordStop: "mirror.record.stop",
  mirrorRecordRelease: "mirror.record.release",
  mirrorControlStart: "mirror.control.start",
  mirrorControlStop: "mirror.control.stop",
  /** 投屏：Android 经 ADB；iPhone 需显式连接蓝牙 HID。 */
  mirrorInput: "mirror.input",
  mirrorClipboardGet: "mirror.clipboard.get",
  mirrorClipboardSet: "mirror.clipboard.set",
  /** 无投屏时的 Android 剪贴板同步：控制-only scrcpy 会话，纯文本读写；只由主进程调用。 */
  clipboardWatchStart: "clipboard.watch.start",
  clipboardWatchRead: "clipboard.watch.read",
  clipboardWatchSet: "clipboard.watch.set",
  clipboardWatchStop: "clipboard.watch.stop",
  /** 未投屏 iPhone 常驻剪贴板会话（仅手动粘贴写入，不做后台读取）：预热/健康检查、写入并粘贴、释放。 */
  iosClipboardEnsure: "ios.clipboard.ensure",
  iosClipboardPaste: "ios.clipboard.paste",
  iosClipboardStop: "ios.clipboard.stop",
  /** 未投屏 iPhone F3 截图：复用常驻控制会话经 ScreenCaptureService 截屏，以预览令牌交回 PNG。 */
  iosScreenshotCapture: "ios.screenshot.capture",
  /** 未投屏 HarmonyOS 手动粘贴：经 hdc 写入临时文件，首选 testhelper 剪贴板整段秒贴并触发 Ctrl+V，老固件自动回退 uitest uiInput text。 */
  harmonyClipboardPaste: "harmony.clipboard.paste",
  mcpConfigure: "mcp.configure",
  mcpCapture: "mcp.capture",
  mcpInteract: "mcp.interact",
  mcpCancel: "mcp.cancel",
  mcpIosPolicy: "mcp.ios-policy",
  shutdown: "shutdown",
} as const;

/** sidecar 主动推送的事件名（JSON Lines 帧不含 id，使用 {"event": ..., "data": ...}）。 */
export const SIDECAR_EVENTS = {
  automationLog: "automation.log",
  automationState: "automation.state",
  automationError: "automation.error",
  /** APK 安装状态：installing / succeeded / failed；事件不含设备 ID 与 APK 路径。 */
  apkEvent: "apk.event",
  /** iOS 应用安装状态；事件不含设备 ID、IPA 路径或源链接。 */
  iosAppEvent: "ios.app-event",
  /** 投屏输入入队成功但设备侧执行失败；带 deviceKey/sessionId/seq 供窗口过滤。 */
  mirrorInputError: "mirror.input-error",
  /** USB 恢复警告不依赖当前会话/窗口；仅含固定 code 与随机 warningId，由主进程展示。 */
  mirrorWarning: "mirror.warning",
} as const;

export type DeviceKind = "iphone" | "android" | "harmony" | "wpd" | "unsupported";

/** 与 Python app.ConnectedDevice 对应的可展示设备信息。 */
export interface DeviceInfo {
  key: string;
  kind: DeviceKind;
  identifier: string;
  name: string;
  detail: string;
}

/** 仅严格校验过的 ADB 排障字段；stderr 原文留在连接日志，不进入渲染层。 */
export interface AdbDiagnostics {
  adbConflict: boolean;
  adbConflictMessage: string | null;
  adbClientVersion: string | null;
  adbServerVersion: string | null;
  lastProbeMs: number | null;
  lastError: string | null;
}

export interface DevicesSnapshot {
  devices: DeviceInfo[];
  activeKey: string | null;
  /** 当前设备的相册有变化，主窗口可提前执行下一次媒体轮询。 */
  mediaChanged?: boolean;
  /** 旧版 sidecar 不返回该字段。 */
  diagnostics?: AdbDiagnostics;
}

export type MediaKind = "image" | "video" | "other";

/** 与 Python app.MediaItem 对应的媒体摘要，不包含任何文件内容。 */
export interface MediaItemInfo {
  id: string;
  filename: string;
  kind: MediaKind;
  /** ISO 8601 本地时间，例如 2026-10-23T11:52:34。 */
  createdAt: string;
  /** 鸿蒙媒体源文件修改时间（秒，可能含小数），用于同名文件覆盖后的缓存失效。 */
  sourceModifiedAt?: number;
  /** 字节数；未知时为 0。 */
  size: number;
  width: number | null;
  height: number | null;
  /** 视频时长（秒），图片为 null。 */
  duration: number | null;
}

/** 仅筛选 Windows 当前 iPhone 的最近媒体，不接受文件路径或任意媒体 ID。 */
export interface MediaListRequest {
  iosScreenshotsFor: string;
}

export interface MediaSnapshot {
  deviceKey: string | null;
  items: MediaItemInfo[];
  /** 主进程收到检查结果时的 unix 毫秒时间戳，不代表重新扫描。 */
  refreshedAt: number;
  /** 本次设备最近一次成功全量扫描完成时间；磁盘首屏/未扫描时为 null。 */
  scannedAt: number | null;
  /** 仅在筛选 iPhone 截图时返回，避免把正在读取误报成没有截图。 */
  screenshotScan?: { pending: number; skipped: number; total: number };
}

export interface ThumbnailRequest {
  id: string;
  width: number;
  height: number;
}

export interface ThumbnailPayload {
  mime: string;
  base64: string;
  width: number;
  height: number;
}

/** 渲染层可见的预览句柄：只暴露自定义协议 URL，不暴露本地文件路径。 */
export interface PreviewPayload {
  url: string;
  token: string;
  kind: MediaKind;
  filename: string;
  width: number | null;
  height: number | null;
}

export interface EnvironmentInfo {
  appVersion: string;
  electronVersion: string;
  platform: string;
  arch: string;
  python: string;
  sidecarProtocol: number;
  /** 当前宿主平台允许执行的自动化脚本后缀（含点）。 */
  automationSuffixes: string[];
  /**
   * 安装包内置的 Apple USB 驱动包目录（仅 Windows 安装版提供）。
   * 目录里是原始驱动 driver/ 与手动安装脚本；设置页只展示路径，不自动安装。
   * 开发态（electron .）或未打包时为 null。
   */
  appleUsbDriverPath: string | null;
  /** 是否运行在 --self-check 自检模式；自检时不自动弹出更新提示窗。 */
  selfCheck?: boolean;
}

export interface CopyResult {
  ok: boolean;
}

/** 截图存入手机相册的结果；error 为中文原因，不含设备标识或文件名。 */
export interface CaptureGalleryResult {
  saved: boolean;
  error?: string;
}

/** 截图结果：ok 表示图片已写入电脑剪贴板；仅在请求保存相册时带 gallery。 */
export interface CaptureScreenResult extends CopyResult {
  gallery?: CaptureGalleryResult;
}

/** 复制标注图请求：PNG data URL，主进程校验前缀、长度与可解码性。 */
export interface CopyAnnotatedImageRequest {
  dataUrl: string;
}

/** 复制投屏窗口当前帧请求：PNG data URL，主进程校验前缀、长度与可解码性。 */
export interface CopyMirrorFrameRequest {
  dataUrl: string;
}

/**
 * 传输文字 HTTP 接口。默认域名与 app.py 的 DEVICE_MESSAGE_API_BASE_URL 保持一致，
 * 用户可在设置页改成自建后端；当前默认仍为明文 HTTP，后端迁移 HTTPS 前不得宣称传输加密。
 */
export const DEVICE_TEXT_TIMEOUT_MS = 15_000;
/** 单次发送文字（UTF-8 字节数）上限。 */
export const DEVICE_TEXT_MAX_MESSAGE_BYTES = 64 * 1024;
/** 后端响应字节上限，超出直接拒绝，不无界读入内存。 */
export const DEVICE_TEXT_MAX_RESPONSE_BYTES = 256 * 1024;

/** 传输文字请求：deviceKey 固定发起请求时的设备，响应带回同一 key 供渲染层丢弃过期结果。 */
export interface DeviceTextRequest {
  deviceKey: string;
  /** 设置页选择的后端域名（origin）；主进程会再次校验。 */
  apiOrigin: string;
}

export interface DeviceTextResult {
  deviceKey: string;
  text: string;
  /** 成功获取后主进程是否已把文案写入系统剪贴板；失败时文案仍会在 text 中返回。 */
  clipboardCopied: boolean;
}

export interface DeviceTextSendRequest {
  deviceKey: string;
  message: string;
  /** 设置页选择的后端域名（origin）；主进程会再次校验。 */
  apiOrigin: string;
  /** 发送接口的响应内容不展示（与 Tk 版一致），只回传绑定的设备 key。 */
}

export interface DeviceTextSendResult {
  deviceKey: string;
}

/** 上传诊断日志：只允许 http/https 域名；主进程会再次校验。 */
export interface UploadLogsRequest {
  apiOrigin: string;
}

export interface UploadLogsResult {
  /** 实际上传的 JSON 请求体字节数。 */
  bytes: number;
  /** 上传完成时间（epoch milliseconds）。 */
  uploadedAt: number;
}

/** 视频复制上限：与 app.py 的 MAX_CLIPBOARD_VIDEO_SIZE 一致。 */
export const MAX_CLIPBOARD_VIDEO_BYTES = 150 * 1024 * 1024;
/** 手机截图 PNG 上限；超出由 sidecar / 主进程双重拒绝。 */
export const MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024;

/** 复制视频请求：deviceKey 固定发起请求时的设备，itemId 来自当前媒体列表。 */
export interface VideoCopyRequest {
  deviceKey: string;
  itemId: string;
}

/** 复制当前手机屏幕请求。 */
export interface CaptureScreenRequest {
  deviceKey: string;
  /** 是否把同一张截图同时存入手机相册；省略或 false 时保持原行为。 */
  saveToGallery?: boolean;
}

/** 未开启投屏时，将电脑剪贴板纯文本粘贴到当前手机的请求（文字由主进程读取）。 */
export interface PasteClipboardRequest {
  deviceKey: string;
}

/** 安装包请求（Android .apk 或鸿蒙 .hap/.app）：path 是渲染层通过 preload 的 webUtils 取得的本地绝对路径。 */
export interface ApkInstallRequest {
  deviceKey: string;
  path: string;
}

export interface ApkInstallStartResult {
  started: boolean;
}

export interface ApkCancelResult {
  cancelled: boolean;
}

export type ApkInstallStatus = "installing" | "succeeded" | "failed";

/** 主进程 -> 渲染层的安装包安装事件；error 只含中文提示，不含路径或设备 ID/序列号。 */
export interface ApkInstallEvent {
  status: ApkInstallStatus;
  error: string | null;
}

/** 主进程 -> 渲染层：系统“打开方式”请求；error 非空时 path 为空，安装目标按后缀匹配当前选中的 Android 或 HarmonyOS。 */
export interface ApkOpenRequest {
  path: string;
  error: string | null;
}

/** 安装 iOS 应用请求：sourceUrl 是 Volantis 下载页、itms-services 清单或 .ipa 链接。 */
export interface IosAppInstallRequest {
  deviceKey: string;
  sourceUrl: string;
}

export interface IosAppInstallStartResult {
  started: boolean;
  /** 不透明的本次安装标识；事件按它归属，避免把上一次安装的进度显示到新的对话框。 */
  installId: string | null;
}

export interface IosAppCancelResult {
  cancelled: boolean;
}

export type IosAppInstallStatus =
  | "resolving"
  | "downloading"
  | "installing"
  | "succeeded"
  | "failed";

/** 主进程 -> 渲染层的 iOS 应用安装事件；仅含安装标识、应用名/版本/进度/中文错误。 */
export interface IosAppInstallEvent {
  /** 发起安装时主进程生成的不透明标识；渲染层只处理本次安装的事件。 */
  installId: string;
  status: IosAppInstallStatus;
  /** 0–100；无法计算时为 null，界面显示不确定进度。 */
  progress: number | null;
  appName: string | null;
  version: string | null;
  error: string | null;
}

/** sidecar media.copy-source 的内部结果；path 只允许主进程使用。 */
export interface SidecarVideoCopySource {
  token: string;
  path: string;
  filename: string;
  size: number;
}

/** sidecar device.capture-screen 的内部结果；path 只允许主进程使用。 */
export interface SidecarScreenCaptureResult {
  token: string;
  path: string;
  width: number;
  height: number;
  size: number;
}

/** 自动化脚本控制台的运行状态。 */
export type AutomationStatus = "idle" | "running" | "stopping" | "succeeded" | "failed" | "stopped";

/** 自动化脚本可展示的设备快照；不包含设备 ID / 序列号。 */
export interface AutomationDevice {
  name: string;
  kind: DeviceKind;
  /** 只有 iphone / android 支持执行脚本。 */
  supported: boolean;
}

/** 控制台从主进程读取/接收的完整状态。 */
export interface AutomationState {
  status: AutomationStatus;
  /** 运行中固定为本次运行的设备；空闲时为当前选中设备快照。 */
  device: AutomationDevice | null;
  /** 用户选择脚本的绝对路径（仅用于本地展示，不写入日志）。 */
  scriptPath: string | null;
  /** 脚本文件名（不含目录）。 */
  scriptName: string | null;
  exitCode: number | null;
  /** unix 毫秒时间戳。 */
  startedAt: number | null;
  finishedAt: number | null;
  error: string | null;
  /** 脚本已输出 @@PMD_NEXT@@ 并正在等待「下一步」信号。 */
  awaitingNext: boolean;
}

/** 预设脚本目录中的可选脚本（路径仅用于本地展示与启动，不写入日志）。 */
export interface AutomationScriptOption {
  /** 预设目录内脚本的绝对路径（realpath 规范化后）。 */
  path: string;
  /** 脚本文件名（不含目录）。 */
  name: string;
}

/** 开始一次运行：脚本从预设目录列表选择，deviceKey 由渲染层传入当前选中设备。 */
export interface AutomationRunRequest {
  scriptPath: string;
  deviceKey: string;
  /** 可选：控制台输入的商品 goodsId 文本，主进程/侧车校验后经 PDD_GOODS_IDS 传给脚本。 */
  goodsIds?: string;
  /** 可选：控制台输入的 OCR 目标文案，主进程/侧车校验后经 PDD_EXPECTED_TEXT 传给脚本。 */
  expectedText?: string;
  /** 可选：控制台输入的多语言目标国家/语言列表，主进程/侧车校验后经 PDD_MULTILANG_TARGETS 传给脚本。 */
  multilangTargets?: string;
}

export type AutomationStream = "stdout" | "stderr" | "system";

/**
 * 主进程 -> 控制台窗口的事件。日志逐行推送；单行由后端截断为
 * 最多 AUTOMATION_MAX_LINE_CHARS 个字符再加省略号（即最多 4001 字符）。
 */
export type AutomationEvent =
  | { type: "log"; seq: number; stream: AutomationStream; line: string }
  | { type: "state"; state: AutomationState }
  | { type: "close-request" };

/** 自动化脚本单行输出的字符上限；超出时截断为 4000 字符 + 省略号。 */
export const AUTOMATION_MAX_LINE_CHARS = 4000;

/** 自检模式读取的渲染层状态（由渲染层上报，仅用于本地验证）。 */
export interface RendererState {
  ready: boolean;
  devices: number;
  activeKey: string | null;
  items: number;
  thumbnailsLoaded: number;
  thumbnailsFailed: number;
  previewOpen: boolean;
  lastError: string | null;
}


/** Android 原生分辨率或短边 1080/720，采集目标上限 60fps；iPhone 保持原采集档位。 */
export type MirrorQuality = "native" | "1080p" | "720p";

export const MIRROR_QUALITY_LABELS: Record<MirrorQuality, string> = {
  native: "原生画质",
  "1080p": "1080p",
  "720p": "720p",
};

/** 打开（或聚焦）投屏窗口的请求；省略时按隐藏首页兼容旧调用。 */
export interface MirrorOpenWindowRequest {
  /**
   * 打开投屏时是否隐藏首页：默认 true，保持让位给投屏窗口的旧行为；
   * false 时首页保持可见，投屏窗口单独显示。
   */
  hideHome?: boolean;
}

/** 投屏：只接受当前真实选中设备的 key。 */
export interface MirrorStartRequest {
  deviceKey: string;
  /** 省略时按 native 启动，保持旧调用兼容。 */
  quality?: MirrorQuality;
  /** 用户显式确认后挂载重启失效的临时开发者镜像（主进程必须弹出原生确认框）。 */
  prepareImage?: boolean;
  /**
   * 是否采集手机声音；默认 false，关闭时 iPhone 不会请求麦克风权限。
   * 修改后对下一次启动或重新连接的投屏会话生效。
   */
  audio?: boolean;
}

/** 主进程返回给投屏窗口的本地视频会话信息。 */
export interface MirrorSessionInfo {
  sessionId: string;
  /** http://127.0.0.1:<随机端口>/stream/<随机 token>，只在本机可访问。 */
  url: string;
  deviceKey: string;
  deviceName: string;
  deviceKind: DeviceKind;
  width: number | null;
  height: number | null;
  /** 采集目标或上限；实际绘制帧率由渲染层独立统计。 */
  fps: number | null;
  quality: MirrorQuality;
  /** 省略时兼容旧版 MJPEG；H.264 保留设备编码和 PTS，不重新压缩。 */
  transport?: "mjpeg" | "h264";
  /**
   * 画面与控制解耦后的控制通道类型：例如 Android screenrecord H.264 画面走 h264，
   * 控制仍走 adb（不含 scrcpy 剪贴板/音频/持久控制 socket）。省略时按旧逻辑推导。
   */
  controlTransport?: MirrorControlTransport;
  /** 手机声音的原始 PCM 流；Android scrcpy 与 iPhone USB H.264 会话提供，其余省略。 */
  audioUrl?: string;
  /** audioUrl 的格式描述；省略时不要猜测音频参数。 */
  audio?: {
    codec: "pcm_s16le";
    sampleRate: number;
    channels: number;
  };
}

/** 投屏状态；error 为中文，不含设备 ID。 */
export interface MirrorStatus {
  active: boolean;
  sessionId: string | null;
  deviceKey: string | null;
  deviceName: string | null;
  deviceKind: DeviceKind | null;
  width: number | null;
  height: number | null;
  /** 采集到的源帧数。 */
  frames: number;
  /** 已转发视频包数；MJPEG 兼容通道可能包含节流器重复发送。 */
  sentFrames: number;
  error: string | null;
  quality: MirrorQuality | null;
  transport?: "mjpeg" | "h264";
  controlTransport?: MirrorControlTransport;
  sourceFps?: number;
  /** macOS iPhone 音轨可能晚于画面就绪；null 表示明确没有可用音轨。 */
  audioUrl?: string | null;
  audio?: MirrorSessionInfo["audio"];
  control?: MirrorControlState;
  clipboard?: MirrorClipboardState;
  recording?: MirrorRecordingStatus;
}

export type MirrorRecordingAutoStopReason = "size_limit" | "duration_limit" | "rotation";

/** 渲染层可见的已完成录屏摘要：只含随机句柄与统计信息，绝不暴露本地文件路径。 */
export interface MirrorRecordingSummary {
  recordingId: string;
  size: number;
  durationMs: number;
  width: number | null;
  height: number | null;
  /** 体积不超过 150 MB 时可直接复制进系统文件剪贴板；超出时请保存到本地。 */
  canCopy: boolean;
  autoStopReason?: MirrorRecordingAutoStopReason | null;
}

export interface MirrorRecordingStatus {
  active: boolean;
  recordingId: string | null;
  durationMs: number;
  bytes: number;
  completed?: MirrorRecordingSummary | null;
}

export interface MirrorRecordSessionRequest {
  deviceKey: string;
  sessionId: string;
}

export interface MirrorRecordActionRequest {
  recordingId: string;
}

export interface MirrorRecordSaveResult {
  saved: boolean;
}

export interface MirrorControlRequest {
  deviceKey: string;
  sessionId: string;
  /** iPhone 默认 USB 高级控制；蓝牙只作为用户显式选择的后备。 */
  transport?: "coredevice" | "bluetooth_hid";
  /** 主进程仍须弹出原生确认，不能仅信任渲染层传来的布尔值。 */
  prepareImage?: boolean;
}

export type MirrorControlTransport = "adb" | "scrcpy" | "bluetooth_hid" | "coredevice";

export interface MirrorControlState {
  supported: boolean;
  ready: boolean;
  phase: "idle" | "starting" | "pairing" | "connecting" | "connected" | "error" | "stopped" | "unsupported";
  transport: MirrorControlTransport | null;
  message: string;
  hostName: string;
  supportedKeys: MirrorKey[];
  textInput?: boolean;
  clipboard?: boolean;
  needsPreparation?: boolean;
  /** 当前 CoreDevice 控制通道支持原生滚动；只有 true 时才发送 native_scroll。 */
  nativeScroll?: boolean;
}

/**
 * 判断当前 Android 投屏是否具备 scrcpy 持久控制/剪贴板能力。
 *
 * 三级架构下，第 2 级 screenrecord H.264 的画面是 h264 但控制通道为 adb；
 * 显式存在 controlTransport 或 control.transport 时以控制通道为准，
 * 两者均缺省时才回退旧约定（android + h264）。
 */
export function isAndroidScrcpySession(
  session: { deviceKind?: DeviceKind | null; transport?: string | null; controlTransport?: MirrorControlTransport | null } | null | undefined,
  control?: { transport?: MirrorControlTransport | null } | null,
): boolean {
  if (!session || session.deviceKind !== "android") return false;
  if (control?.transport != null) return control.transport === "scrcpy";
  if (session.controlTransport != null) return session.controlTransport === "scrcpy";
  return session.transport === "h264";
}

/** 投屏窗口可注入的 Android 按键。 */
export type MirrorKey =
  | "copy"
  | "select_all"
  | "home"
  | "back"
  | "recent"
  | "power"
  | "volume_up"
  | "volume_down"
  | "enter"
  | "delete"
  | "wakeup"
  | "notification"
  | "quick_settings";

/** 投屏窗口 -> 主进程 -> sidecar 的一次输入。坐标均为相对手机画面的 0..1。 */
export type MirrorInputEvent =
  | { type: "touch"; action: "down" | "move" | "up" | "cancel"; x: number; y: number;
      /** 触控板专用，抬起时只释放手机上已发送的位置，不补失效的 MOVE。 */
      scrollGesture?: true;
      /** 精确滚动 MOVE 同时携带起点；后端可用这一帧完成起手和首段位移。 */
      scrollFrom?: { x: number; y: number } }
  | { type: "tap"; x: number; y: number }
  | {
      type: "long_press";
      x: number;
      y: number;
      /** 按住时长（毫秒），省略时后端用 600ms。 */
      durationMs?: number;
    }
  | {
      type: "swipe";
      fromX: number;
      fromY: number;
      toX: number;
      toY: number;
      /** 手势时长（毫秒），省略时后端用 180ms。 */
      durationMs?: number;
    }
  | { type: "scroll"; deltaX: number; deltaY: number; /** 归一化起手点，必须成对提供。 */ x?: number; y?: number;
      /** 常驻 Android 控制：这帧位移还可等待的毫秒数（不超过 32）。 */
      budgetMs?: number;
      /** 精确手势结束；不是额外滚动量。 */
      finish?: "end" | "cancel" }
  | {
      type: "native_scroll";
      /** begin 起手；change 携带合并后的位移；end 进入惯性等待；cancel 丢弃手势。 */
      phase: "begin" | "change" | "end" | "cancel";
      /** 手机画面内的归一化锚点，0..1。 */
      x: number;
      y: number;
      /** UI 契约的 DOM 滚轮方向位移；正数表示内容向上/向左滚，后端按此方向直接发送。end/cancel 恒为 0。 */
      deltaX: number;
      deltaY: number;
      /** 手指抬起后的系统惯性，只有 change 允许。 */
      momentum?: true;
    }
  | { type: "key"; key: MirrorKey }
  | { type: "text"; text: string }
  | { type: "rotate" };

/**
 * 投屏窗口 -> 主进程 -> sidecar 的一次输入请求。
 *
 * deviceKey/sessionId 锁定输入所属的投屏会话；seq 在同一会话内从 1 开始单调递增。
 * 主进程校验形状后原样转发，避免旧窗口或旧会话的输入落到新会话上。
 */
export interface MirrorInputRequest {
  event: MirrorInputEvent;
  deviceKey: string;
  sessionId: string;
  seq: number;
  /** 只用于精确输入的失效检查，不传给手机。 */
  expiresAtMs?: number;
}

export interface MirrorIosMcpPolicyRequest {
  deviceKey: string;
  sessionId: string;
  allowed: boolean;
}

/** 一次已受理的投屏输入在设备侧执行失败；message 为中文安全提示。 */
export interface MirrorInputErrorEvent {
  deviceKey: string;
  sessionId: string;
  seq: number;
  message: string;
}

/** 投屏窗口的置顶/全屏状态，以及启动时恢复共窗脚本面板是否展开。 */
export interface MirrorWindowState {
  alwaysOnTop: boolean;
  fullscreen: boolean;
  /** 主进程记录的脚本面板展开状态；投屏窗口首次读取时据此恢复（旧主进程缺省为 false）。 */
  automationPanelOpen: boolean;
}

/** 投屏窗口的界面状态：右下角收起 Dock、打开设置页、展开共窗脚本面板都需要主进程调整窗口宽度。 */
export interface MirrorChromeState {
  dockCollapsed: boolean;
  settingsOpen: boolean;
  /** 共窗脚本面板是否可见；缺省表示渲染层尚未完成首次同步，主进程保留当前值。 */
  automationPanelOpen?: boolean;
  /** 共窗脚本面板是否已挂载（打开过）；运行中关闭投屏窗口需据此弹出确认。 */
  automationPanelMounted?: boolean;
  /** iPhone 控制条实测高度，含窄窗换行；主进程限制为 0..160。 */
  controlHeight?: number;
}

export interface MirrorTrackpadBounds { x: number; y: number; width: number; height: number; }
export interface MirrorTrackpadRequest {
  deviceKey: string;
  sessionId: string;
  enabled: boolean;
  /** Chromium client 坐标，只接受当前投屏窗口的画面区域。 */
  bounds: MirrorTrackpadBounds;
}

export interface NativeTrackpadSample {
  sessionId: string;
  phase: "update" | "end" | "cancel";
  /** 原生精确滚动的像素差，符号与 DOM wheel 一致。 */
  deltaX: number;
  deltaY: number;
  timestampMs: number;
  /** 发生时间换算为 wall clock，只供丢弃跨进程传输后已经过时的样本。 */
  capturedAtMs: number;
  x: number;
  y: number;
  /** 手指抬起后由 macOS 生成的系统惯性事件；沿用同一手势，不再叠加速度增益。 */
  momentum?: boolean;
}

/**
 * 投屏窗口每 5 秒上报一次的渲染统计。
 * 解码耗时为 null 表示本窗口没有可用采样（例如探针不可用），主进程日志里显示为 '-'。
 */
export interface MirrorRenderStats {
  /** 实际显示帧率（最近 5 秒窗口）。 */
  fps: number;
  /** 从开始投屏到首帧的耗时；没有首帧时为 null。 */
  firstFrameMs: number | null;
  decodeP50Ms: number | null;
  decodeP95Ms: number | null;
  /** 最近 5 秒丢弃/覆盖的帧数。 */
  drops: number;
  /** 画布实际显示尺寸。 */
  width: number;
  height: number;
  transport: "mjpeg" | "h264";
}

export interface MirrorClipboardRequest extends MirrorControlRequest {
  action: "enable" | "disable" | "copy" | "paste" | "status";
}
export interface MirrorClipboardState {
  enabled: boolean;
  message: string;
}

/** preload 暴露给渲染层的 window.desktop 接口。 */
/** Windows 上 iPhone 的首选连接通道；AFC 与 WPD 互为后备。 */
export type IphoneChannel = "wpd" | "afc";

export interface DesktopBridge {
  environment(): Promise<EnvironmentInfo>;
  checkIphoneDriver(): Promise<string>;
  listDevices(probeMedia?: boolean): Promise<DevicesSnapshot>;
  selectDevice(deviceKey: string): Promise<DevicesSnapshot>;
  /** 设置 Windows 上 iPhone 的首选连接通道；其它平台是 no-op。 */
  setIphoneChannel(channel: IphoneChannel): Promise<void>;
  listMedia(request?: MediaListRequest): Promise<MediaSnapshot>;
  loadThumbnail(request: ThumbnailRequest): Promise<ThumbnailPayload>;
  openPreview(itemId: string): Promise<PreviewPayload>;
  releasePreview(token: string): Promise<void>;
  copyImage(token: string): Promise<CopyResult>;
  /** 复制预览层合成好的标注图（PNG data URL）；失败时 resolve {ok:false} 或 reject 中文错误。 */
  copyAnnotatedImage(request: CopyAnnotatedImageRequest): Promise<CopyResult>;
  /** 小工具：读系统剪贴板图片（有界 PNG data URL，带宽高/字节数；不含本地路径）。 */
  readQrClipboardImage(): Promise<QrClipboardReadResult>;
  /** 小工具：用系统默认浏览器打开已校验的 http/https 二维码链接；主进程再次校验后才打开。 */
  openQrExternalUrl(url: string): Promise<void>;
  /** 小工具：检查 Monitor 鉴权状态；主进程请求线上 Monitor Web 服务并返回有界结果，网络失败放在 errorMsg。 */
  checkMonitorAuthStatus(): Promise<MonitorHttpOutcome>;
  /** 小工具：发起 Monitor 登录；主进程请求线上 Monitor Web 服务，等待手机确认期间由渲染层轮询状态。 */
  startMonitorLogin(): Promise<MonitorHttpOutcome>;
  /** 小工具：查询最近商详访问；主进程只接受大号/小号固定条件与 1-60 分钟。 */
  queryMonitorRecentVisits(request: MonitorRecentVisitsQueryRequest): Promise<MonitorHttpOutcome>;
  reportReady(): Promise<void>;
  /** 打开（或聚焦）自动化脚本控制台窗口。 */
  openAutomationConsole(): Promise<void>;
  /** 列出预设脚本目录（examples/automation）中当前平台允许的脚本；只读，无原生对话框。 */
  listAutomationScripts(): Promise<AutomationScriptOption[]>;
  /** 读取当前自动化状态（控制台挂载时使用）。 */
  getAutomationState(): Promise<AutomationState>;
  /** 开始对当前选中设备运行脚本；失败时 reject 中文错误。 */
  startAutomation(request: AutomationRunRequest): Promise<AutomationState>;
  /** 请求停止正在运行的脚本；立即返回 stopping 状态，最终状态通过事件推送。 */
  stopAutomation(): Promise<AutomationState>;
  /** 通知正在等待下一步的脚本继续；未在等待时 reject 中文错误。 */
  signalAutomationNext(): Promise<AutomationState>;
  /** 关闭控制台窗口；force=true 表示用户已确认停止并关闭。 */
  closeAutomationConsole(force: boolean): Promise<void>;
  /** 订阅自动化事件（日志 / 状态 / 关闭确认）；返回退订函数。 */
  onAutomationEvent(listener: (event: AutomationEvent) => void): () => void;
  /** 获取当前手机绑定的文案；成功后主进程已把完整文案写入系统剪贴板。 */
  getText(request: DeviceTextRequest): Promise<DeviceTextResult>;
  /** 把输入框文案发送到当前手机；失败时 reject 中文错误。 */
  sendText(request: DeviceTextSendRequest): Promise<DeviceTextSendResult>;
  /** 上传已脱敏的诊断日志；失败时 reject 中文错误。 */
  uploadLogs(request: UploadLogsRequest): Promise<UploadLogsResult>;
  /** 检查桌面端更新；没有更新时 updateAvailable=false。 */
  checkUpdate(request: UpdateCheckRequest): Promise<UpdateCheckResult>;
  /** 下载并校验安装包，随后交给系统打开；失败时 reject 中文错误。 */
  downloadUpdate(request: UpdateDownloadRequest): Promise<UpdateDownloadResult>;
  getMcpState(): Promise<McpState>;
  setMcpEnabled(enabled: boolean): Promise<McpState>;
  copyMcpConfig(): Promise<CopyResult>;
  setMirrorIosMcpPolicy(request: MirrorIosMcpPolicyRequest): Promise<void>;
  onMcpState(listener: (state: McpState) => void): () => void;
  /** 复制当前单选/预览视频的完整原文件到系统剪贴板；失败时 reject 中文错误。 */
  copyVideo(request: VideoCopyRequest): Promise<CopyResult>;
  /** 复制当前手机屏幕截图到系统剪贴板；失败时 reject 中文错误。saveToGallery 开启时返回相册结果。 */
  captureScreen(request: CaptureScreenRequest): Promise<CaptureScreenResult>;
  /** 未开启投屏时，将电脑剪贴板纯文本粘贴到当前 Android 手机；文字由主进程读取。 */
  pasteClipboardToDevice(request: PasteClipboardRequest): Promise<void>;
  /** 复制 iPhone 投屏窗口当前帧到系统剪贴板；失败时 reject 中文错误。 */
  copyMirrorFrame(request: CopyMirrorFrameRequest): Promise<CopyResult>;
  /** 把本地 .apk 安装到指定 Android 设备；立即返回，结果通过 onApkEvent 推送。 */
  installApk(request: ApkInstallRequest): Promise<ApkInstallStartResult>;
  /** 取消正在进行的 APK 安装；空闲时返回 cancelled=false。 */
  cancelApkInstall(): Promise<ApkCancelResult>;
  /** 订阅 APK 安装事件；返回退订函数。 */
  onApkEvent(listener: (event: ApkInstallEvent) => void): () => void;
  /** 订阅系统“打开方式”交给应用的 APK；返回退订函数。 */
  onApkOpenRequest(listener: (request: ApkOpenRequest) => void): () => void;
  /** 把 Volantis 页面或 .ipa 链接安装到指定 iPhone；立即返回，结果通过 onIosAppEvent 推送。 */
  installIosApp(request: IosAppInstallRequest): Promise<IosAppInstallStartResult>;
  /** 取消正在进行的 iOS 应用安装；空闲时返回 cancelled=false。 */
  cancelIosAppInstall(): Promise<IosAppCancelResult>;
  /** 订阅 iOS 应用安装事件；返回退订函数。 */
  onIosAppEvent(listener: (event: IosAppInstallEvent) => void): () => void;
  /** 打开（或聚焦）独立投屏窗口；request 省略时按隐藏首页兼容旧调用。 */
  openMirrorWindow(request?: MirrorOpenWindowRequest): Promise<void>;
  /** 开始对当前选中设备投屏；失败时 reject 中文错误。 */
  startMirror(request: MirrorStartRequest): Promise<MirrorSessionInfo>;
  /** 停止投屏会话；空闲时也安全。 */
  stopMirror(): Promise<void>;
  /** 读取投屏状态（帧数、错误、尺寸）。 */
  getMirrorStatus(): Promise<MirrorStatus>;
  /** 开始录制当前投屏视频流；失败时 reject 中文错误。 */
  startMirrorRecording(request: MirrorRecordSessionRequest): Promise<MirrorRecordingStatus>;
  /** 停止当前投屏录制并返回已完成录屏摘要；失败时 reject 中文错误。 */
  stopMirrorRecording(request: MirrorRecordSessionRequest): Promise<MirrorRecordingSummary>;
  /** 将已完成的投屏录屏写入系统文件剪贴板；失败时 reject 中文错误。 */
  copyMirrorRecording(request: MirrorRecordActionRequest): Promise<CopyResult>;
  /** 弹出系统保存对话框保存投屏录屏；取消时返回 {saved:false}。 */
  saveMirrorRecording(request: MirrorRecordActionRequest): Promise<MirrorRecordSaveResult>;
  /** 关闭已完成录屏浮层并释放临时文件。 */
  discardMirrorRecording(request: MirrorRecordActionRequest): Promise<void>;
  startMirrorControl(request: MirrorControlRequest): Promise<MirrorControlState>;
  stopMirrorControl(request: MirrorControlRequest): Promise<MirrorControlState>;
  /** 关闭投屏窗口。 */
  closeMirrorWindow(): Promise<void>;
  /** 订阅投屏窗口关闭事件；首页未隐藏时也能据此复位顶栏开关。 */
  onMirrorWindowClosed(listener: () => void): () => void;
  /** 订阅主进程“在共窗脚本面板中打开自动化脚本”请求（事件推送）。 */
  onMirrorAutomationOpen(listener: () => void): () => void;
  /** 向当前投屏会话注入一次输入；未连接控制时 reject 中文错误。 */
  sendMirrorInput(request: MirrorInputRequest): Promise<void>;
  mirrorClipboard(request: MirrorClipboardRequest): Promise<MirrorClipboardState>;
  /** 订阅投屏输入执行失败事件；返回退订函数。 */
  onMirrorInputError(listener: (event: MirrorInputErrorEvent) => void): () => void;
  /** 设置投屏窗口置顶，返回窗口最新状态。 */
  setMirrorAlwaysOnTop(enabled: boolean): Promise<MirrorWindowState>;
  /** 设置投屏窗口全屏，返回窗口最新状态。 */
  setMirrorFullscreen(enabled: boolean): Promise<MirrorWindowState>;
  /** 读取投屏窗口的置顶/全屏状态。 */
  getMirrorWindowState(): Promise<MirrorWindowState>;
  /** 同步投屏窗口的 Dock 收起、设置页与共窗脚本面板状态，主进程据此调整窗口宽度、避免画面两侧黑边。 */
  setMirrorChrome(state: MirrorChromeState): Promise<void>;
  /** macOS 投屏窗口顶栏：开始由主进程按系统光标移动窗口；全屏或投屏窗口不存在时返回 false。 */
  startMirrorWindowDrag(): Promise<boolean>;
  /** macOS 投屏窗口顶栏：结束主进程光标跟随（幂等）。 */
  endMirrorWindowDrag(): Promise<void>;
  setMirrorTrackpad(request: MirrorTrackpadRequest): Promise<boolean>;
  onMirrorTrackpadSample(listener: (sample: NativeTrackpadSample) => void): () => void;
  /** 上报投屏窗口的渲染统计；主进程只写一行结构化日志，不改变投屏状态。 */
  logMirrorRenderStats(stats: MirrorRenderStats): Promise<void>;
  /**
   * 把拖入的 File 解析为本地绝对路径（preload 内调用 webUtils.getPathForFile）。
   * 渲染层不能用它读取文件内容，只用于把路径交给主进程安装 APK。
   */
  getDroppedFilePath(file: File): string;
}

/** sidecar 主动推送的事件帧（不带 id）。 */
export interface SidecarEventFrame {
  event: string;
  data: unknown;
}

/** sidecar media.preview 的内部结果；path 只允许主进程使用。 */
export interface SidecarPreviewResult {
  token: string;
  path: string;
  mime: string;
  kind: MediaKind;
  filename: string;
  width: number | null;
  height: number | null;
}

/** 缩略图尺寸范围，桌面端与 sidecar 双重收敛。 */
export const THUMBNAIL_MIN_WIDTH = 96;
export const THUMBNAIL_MIN_HEIGHT = 64;
export const THUMBNAIL_MAX_WIDTH = 640;
export const THUMBNAIL_MAX_HEIGHT = 480;

export function clampThumbnailSize(width: number, height: number): { width: number; height: number } {
  const safeWidth = Number.isFinite(width) ? Math.round(width) : THUMBNAIL_MIN_WIDTH;
  const safeHeight = Number.isFinite(height) ? Math.round(height) : THUMBNAIL_MIN_HEIGHT;
  return {
    width: Math.min(THUMBNAIL_MAX_WIDTH, Math.max(THUMBNAIL_MIN_WIDTH, safeWidth)),
    height: Math.min(THUMBNAIL_MAX_HEIGHT, Math.max(THUMBNAIL_MIN_HEIGHT, safeHeight)),
  };
}
