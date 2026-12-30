/**
 * 预加载脚本：只暴露 window.desktop（DesktopBridge）。
 *
 * 渲染层无法拿到 ipcRenderer、Node API 或任何本地文件路径；
 * 全部能力都是 ipcRenderer.invoke 的薄封装，参数校验与错误转换在主进程完成。
 * 协议 17 的 mirror.warning 仅供主进程显示系统提示，不新增渲染层权限。
 * 协议 18 的媒体快照追加 scannedAt，listMedia 原样传递，不新增 IPC 通道。
 * 协议 19 只新增 MCP 开关/状态/显式复制配置；截图与控制不经渲染层转发。
 * 协议 20 新增无投屏时的 Android 剪贴板同步（clipboard.watch.*，后台只读；2026-12-22 起手动粘贴经 clipboard.watch.set 写入），渲染层不直接调用。
 * 协议 21 的 listMedia 可指定 Windows 当前 Apple 设备（iPhone 或 WPD 枚举的 iPad），仅返回已识别的截图。
 */
import { contextBridge, ipcRenderer, webUtils } from "electron";
import {
  IPC,
  type ApkCancelResult,
  type ApkInstallEvent,
  type ApkInstallRequest,
  type ApkInstallStartResult,
  type ApkOpenRequest,
  type AutomationEvent,
  type AutomationRunRequest,
  type AutomationScriptOption,
  type AutomationState,
  type CaptureScreenRequest,
  type CaptureScreenResult,
  type CopyAnnotatedImageRequest,
  type CopyMirrorFrameRequest,
  type CopyResult,
  type DesktopBridge,
  type DeviceTextRequest,
  type DeviceTextResult,
  type DeviceTextSendRequest,
  type DeviceTextSendResult,
  type DevicesSnapshot,
  type EnvironmentInfo,
  type IphoneChannel,
  type IosAppCancelResult,
  type IosAppInstallEvent,
  type IosAppInstallRequest,
  type IosAppInstallStartResult,
  type MediaListRequest,
  type MediaSnapshot,
  type MirrorInputErrorEvent,
  type MirrorChromeState,
  type MirrorTrackpadRequest,
  type NativeTrackpadSample,
  type MirrorClipboardRequest,
  type MirrorClipboardState,
  type MirrorControlRequest,
  type MirrorControlState,
  type MirrorInputRequest,
  type MirrorIosMcpPolicyRequest,
  type MirrorOpenWindowRequest,
  type MirrorRecordActionRequest,
  type MirrorRecordingStatus,
  type MirrorRecordingSummary,
  type MirrorRecordSaveResult,
  type MirrorRecordSessionRequest,
  type MirrorRenderStats,
  type MirrorSessionInfo,
  type MirrorStartRequest,
  type MirrorStatus,
  type MirrorWindowState,
  type PasteClipboardRequest,
  type PreviewPayload,
  type ThumbnailPayload,
  type ThumbnailRequest,
  type UploadLogsRequest,
  type UploadLogsResult,
  type VideoCopyRequest,
} from "../shared/contract";
import type {
  UpdateCheckRequest,
  UpdateCheckResult,
  UpdateDownloadRequest,
  UpdateDownloadResult,
} from "../shared/update";
import type { McpState } from "../shared/mcp";
import type { QrClipboardReadResult } from "../shared/qr-tool";
import type { MonitorHttpOutcome, MonitorRecentVisitsQueryRequest } from "../shared/tools-monitor";

const bridge: DesktopBridge = {
  getMcpState: (): Promise<McpState> => ipcRenderer.invoke(IPC.mcpGetState) as Promise<McpState>,
  setMcpEnabled: (enabled: boolean): Promise<McpState> => ipcRenderer.invoke(IPC.mcpSetEnabled, enabled) as Promise<McpState>,
  copyMcpConfig: (): Promise<CopyResult> => ipcRenderer.invoke(IPC.mcpCopyConfig) as Promise<CopyResult>,
  setMirrorIosMcpPolicy: (request: MirrorIosMcpPolicyRequest): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorIosMcpPolicy, request) as Promise<void>,
  onMcpState: (listener: (state: McpState) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, state: McpState): void => listener(state);
    ipcRenderer.on(IPC.mcpState, handler);
    return () => { ipcRenderer.removeListener(IPC.mcpState, handler); };
  },
  checkIphoneDriver: (): Promise<string> => ipcRenderer.invoke(IPC.checkIphoneDriver) as Promise<string>,
  environment: (): Promise<EnvironmentInfo> =>
    ipcRenderer.invoke(IPC.environment) as Promise<EnvironmentInfo>,
  listDevices: (probeMedia = false): Promise<DevicesSnapshot> =>
    ipcRenderer.invoke(IPC.listDevices, probeMedia) as Promise<DevicesSnapshot>,
  selectDevice: (deviceKey: string): Promise<DevicesSnapshot> =>
    ipcRenderer.invoke(IPC.selectDevice, deviceKey) as Promise<DevicesSnapshot>,
  setIphoneChannel: (channel: IphoneChannel): Promise<void> =>
    ipcRenderer.invoke(IPC.setIphoneChannel, channel) as Promise<void>,
  listMedia: (request?: MediaListRequest): Promise<MediaSnapshot> =>
    ipcRenderer.invoke(IPC.listMedia, request) as Promise<MediaSnapshot>,
  loadThumbnail: (request: ThumbnailRequest): Promise<ThumbnailPayload> =>
    ipcRenderer.invoke(IPC.loadThumbnail, request) as Promise<ThumbnailPayload>,
  openPreview: (itemId: string): Promise<PreviewPayload> =>
    ipcRenderer.invoke(IPC.openPreview, itemId) as Promise<PreviewPayload>,
  releasePreview: (token: string): Promise<void> =>
    ipcRenderer.invoke(IPC.releasePreview, token) as Promise<void>,
  copyImage: (token: string): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyImage, token) as Promise<CopyResult>,
  copyAnnotatedImage: (request: CopyAnnotatedImageRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyAnnotatedImage, request) as Promise<CopyResult>,
  readQrClipboardImage: (): Promise<QrClipboardReadResult> =>
    ipcRenderer.invoke(IPC.qrReadClipboardImage) as Promise<QrClipboardReadResult>,
  openQrExternalUrl: (url: string): Promise<void> =>
    ipcRenderer.invoke(IPC.qrOpenExternal, url) as Promise<void>,
  checkMonitorAuthStatus: (): Promise<MonitorHttpOutcome> =>
    ipcRenderer.invoke(IPC.monitorAuthStatus) as Promise<MonitorHttpOutcome>,
  startMonitorLogin: (): Promise<MonitorHttpOutcome> =>
    ipcRenderer.invoke(IPC.monitorLoginOpen) as Promise<MonitorHttpOutcome>,
  queryMonitorRecentVisits: (request: MonitorRecentVisitsQueryRequest): Promise<MonitorHttpOutcome> =>
    ipcRenderer.invoke(IPC.monitorRecentVisits, request) as Promise<MonitorHttpOutcome>,
  reportReady: (): Promise<void> => ipcRenderer.invoke(IPC.reportReady) as Promise<void>,
  openAutomationConsole: (): Promise<void> =>
    ipcRenderer.invoke(IPC.automationOpenConsole) as Promise<void>,
  listAutomationScripts: (): Promise<AutomationScriptOption[]> =>
    ipcRenderer.invoke(IPC.automationListScripts) as Promise<AutomationScriptOption[]>,
  getAutomationState: (): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationGetState) as Promise<AutomationState>,
  startAutomation: (request: AutomationRunRequest): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationRun, request) as Promise<AutomationState>,
  stopAutomation: (): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationStop) as Promise<AutomationState>,
  signalAutomationNext: (): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationNext) as Promise<AutomationState>,
  closeAutomationConsole: (force: boolean): Promise<void> =>
    ipcRenderer.invoke(IPC.automationCloseConsole, force) as Promise<void>,
  onAutomationEvent: (listener: (event: AutomationEvent) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, payload: AutomationEvent): void => {
      listener(payload);
    };
    ipcRenderer.on(IPC.automationEvent, handler);
    return () => {
      ipcRenderer.removeListener(IPC.automationEvent, handler);
    };
  },
  getText: (request: DeviceTextRequest): Promise<DeviceTextResult> =>
    ipcRenderer.invoke(IPC.textTransferGet, request) as Promise<DeviceTextResult>,
  sendText: (request: DeviceTextSendRequest): Promise<DeviceTextSendResult> =>
    ipcRenderer.invoke(IPC.textTransferSend, request) as Promise<DeviceTextSendResult>,
  uploadLogs: (request: UploadLogsRequest): Promise<UploadLogsResult> =>
    ipcRenderer.invoke(IPC.uploadLogs, request) as Promise<UploadLogsResult>,
  checkUpdate: (request: UpdateCheckRequest): Promise<UpdateCheckResult> =>
    ipcRenderer.invoke(IPC.checkUpdate, request) as Promise<UpdateCheckResult>,
  downloadUpdate: (request: UpdateDownloadRequest): Promise<UpdateDownloadResult> =>
    ipcRenderer.invoke(IPC.downloadUpdate, request) as Promise<UpdateDownloadResult>,
  copyVideo: (request: VideoCopyRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyVideo, request) as Promise<CopyResult>,
  captureScreen: (request: CaptureScreenRequest): Promise<CaptureScreenResult> =>
    ipcRenderer.invoke(IPC.captureScreen, request) as Promise<CaptureScreenResult>,
  pasteClipboardToDevice: (request: PasteClipboardRequest): Promise<void> =>
    ipcRenderer.invoke(IPC.pasteClipboardToDevice, request) as Promise<void>,
  copyMirrorFrame: (request: CopyMirrorFrameRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyMirrorFrame, request) as Promise<CopyResult>,
  installApk: (request: ApkInstallRequest): Promise<ApkInstallStartResult> =>
    ipcRenderer.invoke(IPC.installApk, request) as Promise<ApkInstallStartResult>,
  cancelApkInstall: (): Promise<ApkCancelResult> =>
    ipcRenderer.invoke(IPC.cancelApkInstall) as Promise<ApkCancelResult>,
  onApkEvent: (listener: (event: ApkInstallEvent) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, payload: ApkInstallEvent): void => {
      listener(payload);
    };
    ipcRenderer.on(IPC.apkEvent, handler);
    return () => {
      ipcRenderer.removeListener(IPC.apkEvent, handler);
    };
  },
  onApkOpenRequest: (listener: (request: ApkOpenRequest) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, payload: ApkOpenRequest): void => {
      listener(payload);
    };
    ipcRenderer.on(IPC.apkOpenRequest, handler);
    return () => {
      ipcRenderer.removeListener(IPC.apkOpenRequest, handler);
    };
  },
  installIosApp: (request: IosAppInstallRequest): Promise<IosAppInstallStartResult> =>
    ipcRenderer.invoke(IPC.installIosApp, request) as Promise<IosAppInstallStartResult>,
  cancelIosAppInstall: (): Promise<IosAppCancelResult> =>
    ipcRenderer.invoke(IPC.cancelIosAppInstall) as Promise<IosAppCancelResult>,
  onIosAppEvent: (listener: (event: IosAppInstallEvent) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, payload: IosAppInstallEvent): void => {
      listener(payload);
    };
    ipcRenderer.on(IPC.iosAppEvent, handler);
    return () => {
      ipcRenderer.removeListener(IPC.iosAppEvent, handler);
    };
  },
  // 整个 request 原样转发（hideHome 缺省时主进程按 true 兼容旧调用）。
  openMirrorWindow: (request?: MirrorOpenWindowRequest): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorOpenWindow, request) as Promise<void>,
  startMirror: (request: MirrorStartRequest): Promise<MirrorSessionInfo> =>
    ipcRenderer.invoke(IPC.mirrorStart, request) as Promise<MirrorSessionInfo>,
  stopMirror: (): Promise<void> => ipcRenderer.invoke(IPC.mirrorStop) as Promise<void>,
  getMirrorStatus: (): Promise<MirrorStatus> => ipcRenderer.invoke(IPC.mirrorStatus) as Promise<MirrorStatus>,
  startMirrorRecording: (request: MirrorRecordSessionRequest): Promise<MirrorRecordingStatus> =>
    ipcRenderer.invoke(IPC.mirrorRecordStart, request) as Promise<MirrorRecordingStatus>,
  stopMirrorRecording: (request: MirrorRecordSessionRequest): Promise<MirrorRecordingSummary> =>
    ipcRenderer.invoke(IPC.mirrorRecordStop, request) as Promise<MirrorRecordingSummary>,
  copyMirrorRecording: (request: MirrorRecordActionRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.mirrorRecordCopy, request) as Promise<CopyResult>,
  saveMirrorRecording: (request: MirrorRecordActionRequest): Promise<MirrorRecordSaveResult> =>
    ipcRenderer.invoke(IPC.mirrorRecordSave, request) as Promise<MirrorRecordSaveResult>,
  discardMirrorRecording: (request: MirrorRecordActionRequest): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorRecordDiscard, request) as Promise<void>,
  mirrorClipboard: (request: MirrorClipboardRequest): Promise<MirrorClipboardState> =>
    ipcRenderer.invoke(IPC.mirrorClipboard, request) as Promise<MirrorClipboardState>,
  startMirrorControl: (request: MirrorControlRequest): Promise<MirrorControlState> =>
    ipcRenderer.invoke(IPC.mirrorControlStart, request) as Promise<MirrorControlState>,
  stopMirrorControl: (request: MirrorControlRequest): Promise<MirrorControlState> =>
    ipcRenderer.invoke(IPC.mirrorControlStop, request) as Promise<MirrorControlState>,
  closeMirrorWindow: (): Promise<void> => ipcRenderer.invoke(IPC.mirrorCloseWindow) as Promise<void>,
  onMirrorWindowClosed: (listener: () => void): (() => void) => {
    const handler = (): void => {
      listener();
    };
    ipcRenderer.on(IPC.mirrorWindowClosed, handler);
    return () => {
      ipcRenderer.removeListener(IPC.mirrorWindowClosed, handler);
    };
  },
  onMirrorAutomationOpen: (listener: () => void): (() => void) => {
    const handler = (): void => {
      listener();
    };
    ipcRenderer.on(IPC.mirrorAutomationOpen, handler);
    return () => {
      ipcRenderer.removeListener(IPC.mirrorAutomationOpen, handler);
    };
  },
  // 整个 request 原样转发（含精确滚动的时效与收尾）；主进程统一校验。
  sendMirrorInput: (request: MirrorInputRequest): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorInput, request) as Promise<void>,
  onMirrorInputError: (listener: (event: MirrorInputErrorEvent) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, payload: MirrorInputErrorEvent): void => {
      listener(payload);
    };
    ipcRenderer.on(IPC.mirrorInputError, handler);
    return () => {
      ipcRenderer.removeListener(IPC.mirrorInputError, handler);
    };
  },
  setMirrorAlwaysOnTop: (enabled: boolean): Promise<MirrorWindowState> =>
    ipcRenderer.invoke(IPC.mirrorSetAlwaysOnTop, enabled) as Promise<MirrorWindowState>,
  setMirrorFullscreen: (enabled: boolean): Promise<MirrorWindowState> =>
    ipcRenderer.invoke(IPC.mirrorSetFullscreen, enabled) as Promise<MirrorWindowState>,
  getMirrorWindowState: (): Promise<MirrorWindowState> =>
    ipcRenderer.invoke(IPC.mirrorWindowState) as Promise<MirrorWindowState>,
  setMirrorChrome: (state: MirrorChromeState): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorChrome, state) as Promise<void>,
  startMirrorWindowDrag: (): Promise<boolean> =>
    ipcRenderer.invoke(IPC.mirrorDragStart) as Promise<boolean>,
  endMirrorWindowDrag: (): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorDragEnd) as Promise<void>,
  setMirrorTrackpad: (request: MirrorTrackpadRequest): Promise<boolean> =>
    ipcRenderer.invoke(IPC.mirrorTrackpad, request) as Promise<boolean>,
  onMirrorTrackpadSample: (listener: (sample: NativeTrackpadSample) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, sample: NativeTrackpadSample): void => listener(sample);
    ipcRenderer.on(IPC.mirrorTrackpadSample, handler);
    return () => { ipcRenderer.removeListener(IPC.mirrorTrackpadSample, handler); };
  },
  // 统计只用于性能日志：主进程会丢弃非法字段，不把它当成控制指令。
  logMirrorRenderStats: (stats: MirrorRenderStats): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorLog, stats) as Promise<void>,
  // webUtils 只能从 preload 使用；渲染层只拿到路径字符串，拿不到文件内容。
  getDroppedFilePath: (file: File): string => webUtils.getPathForFile(file),
};

if (process.contextIsolated) {
  contextBridge.exposeInMainWorld("desktop", bridge);
} else {
  // 正常构建一定开启 contextIsolation；这里仅作为配置被误改时的兜底。
  (globalThis as unknown as { desktop: DesktopBridge }).desktop = bridge;
}
