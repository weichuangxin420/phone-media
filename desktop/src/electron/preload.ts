/**
 * 预加载脚本：只暴露 window.desktop（DesktopBridge）。
 *
 * 渲染层无法拿到 ipcRenderer、Node API 或任何本地文件路径；
 * 全部能力都是 ipcRenderer.invoke 的薄封装，参数校验与错误转换在主进程完成。
 */
import { contextBridge, ipcRenderer, webUtils } from "electron";
import {
  IPC,
  type ApkCancelResult,
  type ApkInstallEvent,
  type ApkInstallRequest,
  type ApkInstallStartResult,
  type AutomationEvent,
  type AutomationRunRequest,
  type AutomationState,
  type CaptureScreenRequest,
  type CopyResult,
  type DesktopBridge,
  type DeviceTextRequest,
  type DeviceTextResult,
  type DeviceTextSendRequest,
  type DeviceTextSendResult,
  type DevicesSnapshot,
  type EnvironmentInfo,
  type MediaSnapshot,
  type MirrorInputErrorEvent,
  type MirrorControlRequest,
  type MirrorControlState,
  type MirrorInputRequest,
  type MirrorSessionInfo,
  type MirrorStartRequest,
  type MirrorStatus,
  type MirrorWindowState,
  type PreviewPayload,
  type ThumbnailPayload,
  type ThumbnailRequest,
  type VideoCopyRequest,
} from "../shared/contract";

const bridge: DesktopBridge = {
  environment: (): Promise<EnvironmentInfo> =>
    ipcRenderer.invoke(IPC.environment) as Promise<EnvironmentInfo>,
  listDevices: (): Promise<DevicesSnapshot> =>
    ipcRenderer.invoke(IPC.listDevices) as Promise<DevicesSnapshot>,
  selectDevice: (deviceKey: string): Promise<DevicesSnapshot> =>
    ipcRenderer.invoke(IPC.selectDevice, deviceKey) as Promise<DevicesSnapshot>,
  listMedia: (): Promise<MediaSnapshot> => ipcRenderer.invoke(IPC.listMedia) as Promise<MediaSnapshot>,
  loadThumbnail: (request: ThumbnailRequest): Promise<ThumbnailPayload> =>
    ipcRenderer.invoke(IPC.loadThumbnail, request) as Promise<ThumbnailPayload>,
  openPreview: (itemId: string): Promise<PreviewPayload> =>
    ipcRenderer.invoke(IPC.openPreview, itemId) as Promise<PreviewPayload>,
  releasePreview: (token: string): Promise<void> =>
    ipcRenderer.invoke(IPC.releasePreview, token) as Promise<void>,
  copyImage: (token: string): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyImage, token) as Promise<CopyResult>,
  reportReady: (): Promise<void> => ipcRenderer.invoke(IPC.reportReady) as Promise<void>,
  openAutomationConsole: (): Promise<void> =>
    ipcRenderer.invoke(IPC.automationOpenConsole) as Promise<void>,
  chooseAutomationScript: (): Promise<string | null> =>
    ipcRenderer.invoke(IPC.automationSelectScript) as Promise<string | null>,
  getAutomationState: (): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationGetState) as Promise<AutomationState>,
  startAutomation: (request: AutomationRunRequest): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationRun, request) as Promise<AutomationState>,
  stopAutomation: (): Promise<AutomationState> =>
    ipcRenderer.invoke(IPC.automationStop) as Promise<AutomationState>,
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
  copyVideo: (request: VideoCopyRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.copyVideo, request) as Promise<CopyResult>,
  captureScreen: (request: CaptureScreenRequest): Promise<CopyResult> =>
    ipcRenderer.invoke(IPC.captureScreen, request) as Promise<CopyResult>,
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
  openMirrorWindow: (): Promise<void> =>
    ipcRenderer.invoke(IPC.mirrorOpenWindow) as Promise<void>,
  startMirror: (request: MirrorStartRequest): Promise<MirrorSessionInfo> =>
    ipcRenderer.invoke(IPC.mirrorStart, request) as Promise<MirrorSessionInfo>,
  stopMirror: (): Promise<void> => ipcRenderer.invoke(IPC.mirrorStop) as Promise<void>,
  getMirrorStatus: (): Promise<MirrorStatus> => ipcRenderer.invoke(IPC.mirrorStatus) as Promise<MirrorStatus>,
  startMirrorControl: (request: MirrorControlRequest): Promise<MirrorControlState> =>
    ipcRenderer.invoke(IPC.mirrorControlStart, request) as Promise<MirrorControlState>,
  stopMirrorControl: (request: MirrorControlRequest): Promise<MirrorControlState> =>
    ipcRenderer.invoke(IPC.mirrorControlStop, request) as Promise<MirrorControlState>,
  closeMirrorWindow: (): Promise<void> => ipcRenderer.invoke(IPC.mirrorCloseWindow) as Promise<void>,
  // 整个 request 原样转发：event/deviceKey/sessionId/seq 都是主进程校验的一部分。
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
  // webUtils 只能从 preload 使用；渲染层只拿到路径字符串，拿不到文件内容。
  getDroppedFilePath: (file: File): string => webUtils.getPathForFile(file),
};

if (process.contextIsolated) {
  contextBridge.exposeInMainWorld("desktop", bridge);
} else {
  // 正常构建一定开启 contextIsolation；这里仅作为配置被误改时的兜底。
  (globalThis as unknown as { desktop: DesktopBridge }).desktop = bridge;
}
