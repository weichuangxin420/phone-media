/**
 * 投屏窗口的纯逻辑：APK 拖放判定、截屏快捷键与会话状态判定。
 *
 * 这里只放不依赖 DOM 的函数，node --test 可直接覆盖；输入框聚焦、按键事件
 * 形状等 DOM 判断由 MirrorWindow 组装后作为布尔值传进来。
 */
import {
  type DeviceKind,
  type DevicesSnapshot,
  type MirrorQuality,
  type MirrorRecordingAutoStopReason,
  type MirrorRecordingSummary,
  type MirrorSessionInfo,
  type MirrorStatus,
} from "../../shared/contract.ts";
import { matchesScreenshotShortcut, type ShortcutKeys } from "../settings/screenshotShortcut.ts";
import { isCompositionKeyEvent } from "../text/composition.ts";

/** iPhone 可以先显示画面再接上声音；忽略上一会话迟到的状态。 */
export function mirrorAudioUrl(
  session: Pick<MirrorSessionInfo, "audioUrl" | "sessionId" | "deviceKey"> | null,
  status: Pick<MirrorStatus, "active" | "audioUrl" | "sessionId" | "deviceKey"> | null,
): string | undefined {
  if (!session) return undefined;
  if (status?.sessionId === session.sessionId && status.deviceKey === session.deviceKey) {
    if (!status.active) return undefined;
    if (status.audioUrl !== undefined) return status.audioUrl ?? undefined;
  }
  return session.audioUrl;
}

/**
 * 是否上报 iPhone 投屏的 MCP 策略：macOS 与 Windows 都支持；Windows 没有
 * CoreDevice 控制时由 sidecar 拒绝，这是预期行为，不应在渲染层按平台隐藏。
 */
export function shouldReportIosMcpPolicy(
  platform: string | null | undefined,
  deviceKind: string | null | undefined,
  transport: string | null | undefined,
): boolean {
  return (platform === "darwin" || platform === "win32")
    && deviceKind === "iphone"
    && transport === "h264";
}

/** Esc 在投屏窗口中的语义：Android 发送系统返回键，iPhone 走左边缘返回手势。 */
export type MirrorEscapeAction = "android-back" | "ios-back" | "close";

export function mirrorEscapeAction(deviceKind: DeviceKind | null): MirrorEscapeAction {
  if (deviceKind === "android") return "android-back";
  if (deviceKind === "iphone") return "ios-back";
  return "close";
}

const MIRROR_QUALITY_RANK: Record<MirrorQuality, number> = {
  native: 3,
  "1080p": 2,
  "720p": 1,
};

const MIRROR_QUALITY_NAMES: Record<MirrorQuality, string> = {
  native: "原生画质",
  "1080p": "1080p",
  "720p": "720p",
};

/**
 * 设备硬件编码器带不动所请求画质时，主进程会返回实际降低后的画质；
 * 仅在实际画质低于请求时提示，避免重连或旧会话迟到状态误报。
 */
export function mirrorQualityFallbackNotice(
  requested: MirrorQuality,
  actual: MirrorQuality,
): string | null {
  if (MIRROR_QUALITY_RANK[actual] >= MIRROR_QUALITY_RANK[requested]) return null;
  return `设备编码器不支持当前画质，已自动降低画质（${MIRROR_QUALITY_NAMES[actual]}）。`;
}

/** 投屏侧边栏脚本入口：与主窗口顶栏一致，受实验功能开关控制并依赖主进程能力。 */
export function shouldShowMirrorScriptEntry(
  automationConsoleAvailable: boolean,
  experimentalFeatures: boolean,
): boolean {
  return automationConsoleAvailable && experimentalFeatures;
}

/** 投屏内嵌脚本面板仅在实验功能开启且存在打开请求时展开/恢复。 */
export function shouldOpenMirrorAutomationPanel(
  experimentalFeatures: boolean,
  requested: boolean,
): boolean {
  return experimentalFeatures && requested;
}

/** 实验功能关闭后，空闲的内嵌脚本面板应卸载；运行中则先收起并保留停止确认能力。 */
export function shouldUnmountMirrorAutomationPanel(
  experimentalFeatures: boolean,
  mounted: boolean,
  running: boolean,
): boolean {
  return !experimentalFeatures && mounted && !running;
}

export type MirrorPhase = "idle" | "starting" | "connecting" | "streaming" | "error";

function positiveInt(value: number | null): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    return null;
  }
  return Math.round(value);
}

/** 只看扩展名：单个 .apk 才接受，大小写不敏感。 */
export function isApkFileName(name: string | null | undefined): boolean {
  if (!name) return false;
  const lower = name.toLowerCase();
  return lower.length > 4 && lower.endsWith(".apk");
}

export interface ApkDropInput {
  /** 当前投屏会话的设备类型；没有会话时为 null。 */
  deviceKind: DeviceKind | null;
  /** 画面已经进入 streaming。 */
  streaming: boolean;
  fileCount: number;
  fileName: string | null;
}

export type ApkDropDecision = { accept: true } | { accept: false; message: string };

/**
 * 拖放结果的完整判定：设备、连接状态、文件数量、扩展名。
 * 传入顺序即提示优先级，保证用户先看到最该解决的问题。
 */
export function apkDropDecision(input: ApkDropInput): ApkDropDecision {
  if (input.deviceKind === null) {
    return { accept: false, message: "请先连接手机后再拖入 APK。" };
  }
  if (input.deviceKind !== "android") {
    return { accept: false, message: "只有 Android 设备支持安装 APK。" };
  }
  if (!input.streaming) {
    return { accept: false, message: "请等待投屏连接完成后再拖入 APK。" };
  }
  if (input.fileCount === 0) {
    return { accept: false, message: "没有读取到文件。" };
  }
  if (input.fileCount > 1) {
    return { accept: false, message: "一次只能安装一个 APK 安装包。" };
  }
  if (!isApkFileName(input.fileName)) {
    return { accept: false, message: "请拖入 .apk 安装包。" };
  }
  return { accept: true };
}

export interface ApkDragBannerInput {
  deviceKind: DeviceKind | null;
  streaming: boolean;
  /** 用于「松开安装 APK 到 …」的设备名。 */
  deviceLabel: string;
}

export interface ApkDragBanner {
  /** true 表示可以松手安装，覆盖层用强调色。 */
  acceptable: boolean;
  title: string;
  hint: string;
}

/** 拖动悬停时也要给出原因：不可安装时提示为什么，而不是什么都不显示。 */
export function apkDragBanner(input: ApkDragBannerInput): ApkDragBanner {
  if (input.deviceKind === "android" && input.streaming) {
    return {
      acceptable: true,
      title: `松开安装 APK 到 ${input.deviceLabel}`,
      hint: "仅支持一个 .apk 安装包",
    };
  }
  if (input.deviceKind === "android") {
    return {
      acceptable: false,
      title: "投屏连接完成后才能安装 APK",
      hint: "请等待画面出现后重试",
    };
  }
  if (input.deviceKind === null) {
    return {
      acceptable: false,
      title: "还没有连接手机",
      hint: "请先连接 Android 手机并开始投屏",
    };
  }
  return {
    acceptable: false,
    title: "当前设备不支持安装 APK",
    hint: "只有 Android 设备可以拖入 APK 安装",
  };
}

export interface CaptureShortcutInput {
  event: ShortcutKeys & Pick<KeyboardEvent, "repeat" | "isComposing" | "keyCode">;
  screenshotShortcut: string | null;
  /** 设置页或画质菜单打开时不抢快捷键。 */
  dialogOpen: boolean;
  /** 焦点在输入框、文本域或 contenteditable 里时不抢快捷键。 */
  editableTarget: boolean;
  deviceKind: DeviceKind | null;
  /** 已有截屏请求在飞行中时忽略重复触发。 */
  capturing: boolean;
}

/** 不支持的设备只在实际按下截屏快捷键时提示，输入法和弹层优先。 */
export function mirrorCaptureShortcut(input: CaptureShortcutInput): "capture" | "unsupported" | null {
  const { event, deviceKind } = input;
  if (input.dialogOpen || input.editableTarget || input.capturing || deviceKind === null) return null;
  if (event.repeat || isCompositionKeyEvent(event.isComposing, event.keyCode)) return null;
  if (!matchesScreenshotShortcut(event, input.screenshotShortcut)) return null;
  return deviceKind === "android" || deviceKind === "iphone" ? "capture" : "unsupported";
}

const EXACT_APPLE_UDID_RE = /^(?:iphone:)?([0-9a-f]{8}-?[0-9a-f]{16}|[0-9a-f]{40})$/i;
const WPD_APPLE_SERIAL_RE =
  /(?:^|[\\#:])VID_05AC&PID_12A8(?:&MI_[0-9A-F]{2})?[\\#]([0-9A-F]{24}|[0-9A-F]{40})(?=[\\#]|$)/i;

/**
 * 从 iPhone 设备 key 或标识中提取真实的 24/40 位 Apple USB 序列号（规则对齐 ios_quicktime_runtime.py）。
 * 容器 GUID、6&... 实例号或非 Apple 设备返回 null，绝不按名称猜测。
 */
export function extractAppleUsbSerial(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (trimmed.length === 0 || trimmed.length > 4096) return null;
  const udid = EXACT_APPLE_UDID_RE.exec(trimmed);
  if (udid !== null) return udid[1]!.replace(/-/g, "").toLowerCase();
  const wpd = WPD_APPLE_SERIAL_RE.exec(trimmed);
  if (wpd !== null) return wpd[1]!.toLowerCase();
  return null;
}

/**
 * 判断设备快照中的候选条目是否与当前投屏会话指向同一台物理手机。
 * Windows 下同一台 iPhone 在 WPD 与 AFC 间切换（或 QuickTime 配置改变 MI_xx 接口号）时，
 * key 前缀变化但物理 USB 序列号不变，不应被误判为「切到了别的手机」。
 */
export function sameMirrorPhysicalDevice(
  sessionDeviceKey: string,
  candidateKey: string | null | undefined,
  candidateIdentifier?: string | null,
): boolean {
  if (!candidateKey) return false;
  if (sessionDeviceKey === candidateKey) return true;
  const sessionSerial = extractAppleUsbSerial(sessionDeviceKey);
  if (sessionSerial === null) return false;
  const candidateSerial =
    extractAppleUsbSerial(candidateKey) ?? extractAppleUsbSerial(candidateIdentifier);
  return candidateSerial === sessionSerial;
}

export interface DeviceSessionLossOptions {
  /**
   * Windows iPhone QuickTime USB 采集会话是否仍处于连接/活动状态。
   * 激活 QuickTime 配置会触发 USB 重枚举，期间 WPD 可能短暂消失或退回空列表；
   * 只要底层 USB 采集流本身仍存活，就不因枚举抖动强关窗口（真拔线会让采集流立即结束）。
   */
  windowsIosSessionActive?: boolean;
}

/**
 * 投屏会话对应的设备是否已经不在了：当前选中设备换成了另一台物理设备，或它从设备列表里消失。
 *
 * 设备断开或被切换后会话不可能恢复，投屏窗口据此直接关闭，不再停在
 * 「请重新连接」的错误页。探测失败（快照为 null）不算断连，避免一次轮询
 * 抖动就把窗口关掉。
 */
export function deviceSessionLost(
  snapshot: DevicesSnapshot | null,
  deviceKey: string,
  options?: DeviceSessionLossOptions,
): boolean {
  if (snapshot === null) return false;
  if (snapshot.activeKey !== null) {
    const activeDevice = snapshot.devices.find((device) => device.key === snapshot.activeKey);
    if (activeDevice !== undefined) {
      // Windows USB 重枚举时只容忍短暂空列表。已选中其他设备就要结束旧会话。
      return !sameMirrorPhysicalDevice(deviceKey, activeDevice.key, activeDevice.identifier);
    }
  }
  if (options?.windowsIosSessionActive === true) return false;
  return true;
}

/** 设备轮询要连续确认几轮断连才关窗，避免 adb/usbmux 抖动把会话关掉。 */
export const DEVICE_LOSS_CLOSE_ROUNDS = 2;

/**
 * 累计连续判定为断连的轮数；快照里设备还在（或探测失败）就清零。
 * 调用方在同一次轮询里用它配合 {@link DEVICE_LOSS_CLOSE_ROUNDS} 决定是否关窗。
 */
export function nextDeviceLossRounds(
  previous: number,
  snapshot: DevicesSnapshot | null,
  deviceKey: string,
  options?: DeviceSessionLossOptions,
): number {
  return deviceSessionLost(snapshot, deviceKey, options) ? Math.max(0, previous) + 1 : 0;
}

/**
 * 投屏中断后怎么处置：已经出过画面的会话直接退出投屏（关掉投屏窗口），
 * 启动阶段就失败则保留错误页与「重新连接」，否则用户看不到失败原因。
 */
export function mirrorLossAction(phase: MirrorPhase): "exit" | "retry" {
  return phase === "streaming" ? "exit" : "retry";
}

/** 会话结束要连续确认几轮才关窗，避免一次状态抖动把投屏窗口关掉。 */
export const SESSION_LOSS_CLOSE_ROUNDS = 2;

/** 累计连续「会话已结束」的轮数；状态恢复 active 就清零。 */
export function nextSessionLossRounds(previous: number, active: boolean): number {
  return active ? 0 : Math.max(0, previous) + 1;
}

/**
 * iPhone 投屏是否接受输入：设置页开关打开且控制通道就绪。
 *
 * USB 控制通道本身在投屏时自动连接，与这个开关无关；开关关掉时通道
 * 仍可以连着，只是画面上的鼠标、键盘与剪贴板操作都不再生效。
 */
export function iosControlInputEnabled(
  enabled: boolean,
  controlReady: boolean | null | undefined,
): boolean {
  return enabled === true && controlReady === true;
}

export interface IosAutoControlInput {
  deviceKind: DeviceKind | null;
  phase: MirrorPhase;
  /** 当前控制通道状态（sidecar 的 control.phase），未连接时为 "idle"。 */
  controlPhase: string | null | undefined;
  /**
   * 设备是否支持 USB 控制：只有 sidecar 明确说支持（true）才自动连接；
   * 状态还没读到（undefined）先等下一次状态轮询，避免 Windows 等不支持
   * 的场景误弹连接失败提示。
   */
  controlSupported: boolean | null | undefined;
  /** 本会话是否已经由自动流程发起过连接（首次判断用；后续重试见 shouldRetryIosAutoControl）。 */
  attempted: boolean;
}

/**
 * iPhone 投屏是否要自动连接 USB 控制通道。
 *
 * 只在画面已经出来（streaming）、设备支持、控制通道尚未建立或刚停止、
 * 且本会话还没自动试过时触发首次连接；失败或中途断开的退避重试由
 * shouldRetryIosAutoControl 判定。蓝牙后备与开发者镜像准备仍需要用户
 * 显式操作，自动流程不碰。
 */
export function shouldAutoConnectIosControl(input: IosAutoControlInput): boolean {
  if (input.deviceKind !== "iphone" || input.phase !== "streaming") return false;
  if (input.controlSupported !== true) return false;
  if (input.attempted) return false;
  const controlPhase = input.controlPhase ?? "idle";
  return controlPhase === "idle" || controlPhase === "stopped";
}

/** 一个投屏会话内自动连接控制通道的最大发起次数（首次 + 重试）。 */
export const IOS_AUTO_CONTROL_MAX_ATTEMPTS = 6;
// 首次立即发起；失败后 1.5 → 3 → 6 → 6 → 6 秒，累计约 22.5 秒。
// 覆盖 CoreDevice 媒体会话被视频采集短暂占用时的约 20 秒释放窗口。
const IOS_AUTO_CONTROL_RETRY_DELAYS_MS = [1500, 3000, 6000, 6000, 6000] as const;

/**
 * 第 {@code attempt} 次自动发起控制连接前要等的毫秒数（从 1 开始计数）。
 *
 * 首次立即发起；失败后的重试按 1.5 / 3 / 6 秒退避（6 秒档持续到第 6 次），
 * 给 USB 重新枚举、控制进程加载和媒体会话释放留出时间，也避免连续启动
 * 多个 helper 进程。
 */
export function iosAutoControlRetryDelayMs(attempt: number): number {
  if (!Number.isFinite(attempt) || attempt <= 1) return 0;
  const index = Math.min(
    Math.floor(attempt) - 2,
    IOS_AUTO_CONTROL_RETRY_DELAYS_MS.length - 1,
  );
  return IOS_AUTO_CONTROL_RETRY_DELAYS_MS[Math.max(0, index)];
}

export interface IosAutoControlRetryInput {
  deviceKind: DeviceKind | null;
  phase: MirrorPhase;
  controlPhase: string | null | undefined;
  controlSupported: boolean | null | undefined;
  /** 本会话内已经自动发起过几次控制连接。 */
  attempts: number;
  /** 失败原因是需要用户先准备开发者镜像；自动重试没有意义。 */
  controlNeedsPreparation?: boolean | null;
  /** 侧车给的失败文案，用来识别开发者模式/信任/系统版本这类确定性错误。 */
  controlMessage?: string | null;
  /** 本会话曾经连上过控制通道；用于识别 helper 中途退出后的 idle。 */
  everConnected?: boolean;
}

/** 这些失败必须先由用户操作，自动重启 helper 不会恢复。 */
const IOS_AUTO_CONTROL_TERMINAL_MARKERS = [
  "Apple 移动设备服务",
  "开发者模式",
  "信任此电脑",
  "需要 iOS 27",
  "未发现 iPhone 开发控制服务",
] as const;

export function isIosAutoControlTerminalError(
  input: Pick<IosAutoControlRetryInput, "controlNeedsPreparation" | "controlMessage">,
): boolean {
  if (input.controlNeedsPreparation === true) return true;
  const message = input.controlMessage ?? "";
  return IOS_AUTO_CONTROL_TERMINAL_MARKERS.some((marker) => message.includes(marker));
}

export interface IosPrepareRecoveryInput {
  deviceKind: DeviceKind | null;
  phase: MirrorPhase;
  controlNeedsPreparation?: boolean | null;
  sessionId?: string | null;
  /** 用户点过「稍后」的投屏会话；同一会话内不再自动显示恢复卡片。 */
  dismissedSessionId?: string | null;
}

/**
 * 缺开发者镜像导致控制失败时，是否在投屏窗口显示恢复卡片。
 *
 * 只在画面已经出来后显示；按钮必须经主进程确认框同意后才会准备镜像。
 * 用户点「稍后」只隐藏当前会话的卡片，不影响右侧 Dock 的准备入口。
 */
export function shouldShowIosPrepareRecovery(input: IosPrepareRecoveryInput): boolean {
  return (
    input.deviceKind === "iphone" &&
    input.phase === "streaming" &&
    input.controlNeedsPreparation === true &&
    typeof input.sessionId === "string" &&
    input.sessionId.length > 0 &&
    input.dismissedSessionId !== input.sessionId
  );
}

/**
 * 自动控制连接失败后的 toast。
 *
 * 缺镜像时不能把无效的「重新连接」当成主要建议；开发者模式/信任/系统版本等
 * 确定性错误直接展示真正原因；其他失败在原因后补充手动重连入口。
 */
export function iosAutoControlFailureToast(
  needsPreparation: boolean,
  controlMessage?: string | null,
  terminal = false,
): string {
  if (needsPreparation) {
    return "iPhone 控制需要先准备开发者镜像。请点击「准备并连接控制」；仅点「重新连接」不会生效。";
  }
  const message = controlMessage?.trim() ?? "";
  if (message) {
    return terminal ? message : message + " 可在右侧 Dock 点「重新连接」重试。";
  }
  return "USB 控制自动连接未成功，可在右侧 Dock 点「重新连接」或「准备 USB 控制（开发者镜像）」重试。";
}

/** 准备开发者镜像并连上控制后的提示，说明镜像的临时性。 */
export const IOS_PREPARE_SUCCESS_TOAST =
  "开发者镜像已准备并连接控制；临时镜像在手机重启后失效。";

/**
 * 自动连接失败或连接中途断开后，是否要在投屏会话仍存活时自动重试。
 *
 * 只处理 {@code error}：idle / stopped 表示用户主动停止或还没开始，自动
 * 流程不能把控制权抢回来。达到 {@link IOS_AUTO_CONTROL_MAX_ATTEMPTS} 后停止，
 * 避免设备确实不可用时无限启动 helper 进程。
 */
export function shouldRetryIosAutoControl(input: IosAutoControlRetryInput): boolean {
  if (input.deviceKind !== "iphone" || input.phase !== "streaming") return false;
  if (input.controlSupported !== true) return false;
  const recoverable =
    input.controlPhase === "error" ||
    (input.controlPhase === "idle" && input.everConnected === true);
  if (!recoverable) return false;
  if (input.controlPhase === "error" && isIosAutoControlTerminalError(input)) return false;
  return input.attempts < IOS_AUTO_CONTROL_MAX_ATTEMPTS;
}

export interface MirrorControlsHintInput {
  hasSession: boolean;
  deviceKind: DeviceKind | null;
  platform?: string | null;
  iphoneControlEnabled: boolean;
  controlSupported?: boolean | null;
  controlPhase?: string | null;
  controlMessage?: string | null;
}

/** 与投屏画面分开指示 Windows iPhone 的输入状态。 */
export function windowsIphoneControlLabel(
  enabled: boolean,
  control: Pick<NonNullable<MirrorStatus["control"]>, "supported" | "ready" | "phase"> | undefined,
): string {
  if (!enabled || control?.supported === false || control?.phase === "unsupported") return "仅查看";
  if (control?.ready) return "USB 可控制";
  if (control?.phase === "error" || control?.phase === "stopped") return "控制未连接";
  return "正在连接控制…";
}

/**
 * 右侧 Dock 控制按钮禁用时的原因提示。
 * Windows 与 macOS 均支持 CoreDevice USB 控制；当回退到不支持控制的通道
 * （如 Windows QuickTime 原型）或其它宿主平台时，明确提示当前不支持控制。
 */
export function mirrorControlsHint(input: MirrorControlsHintInput): string {
  if (!input.hasSession) return "投屏尚未连接。";
  if (input.deviceKind === "iphone") {
    const unsupportedPlatform =
      Boolean(input.platform) &&
      input.platform !== "darwin" &&
      input.platform !== "win32";
    if (
      unsupportedPlatform ||
      input.controlSupported === false ||
      input.controlPhase === "unsupported"
    ) {
      return input.controlMessage?.trim() || "当前平台不支持 iPhone 控制。";
    }
    if (!input.iphoneControlEnabled) {
      return "iPhone 投屏控制已在设置中关闭，当前只能查看画面。";
    }
    return input.controlMessage?.trim() || "正在连接 iPhone USB 控制…";
  }
  if (input.deviceKind === "android") return "画面连接后才能操作手机。";
  return "当前设备暂不支持投屏控制。";
}

/**
 * Windows / macOS 连接 iPhone 投屏在启动阶段缺少开发者镜像服务时，
 * 是否在错误卡片上直接展示「准备 USB 投屏与控制」恢复入口。
 */
export function canPrepareIosMirrorOnError(
  error: string | null,
  platform: string | null | undefined,
): boolean {
  if (platform !== "win32" && platform !== "darwin") return false;
  if (typeof error !== "string" || error.trim().length === 0) return false;
  return (
    error.includes("未发现 iPhone 开发") ||
    error.includes("准备 USB") ||
    error.includes("下载 Apple 开发者镜像") ||
    error.includes("还没有准备好开发者镜像") ||
    error.includes("Xcode 开发者镜像")
  );
}

/** 将录屏毫秒数格式化为 MM:SS（满 1 小时显示 H:MM:SS）。 */
export function formatMirrorRecordingDuration(durationMs: number): string {
  const totalSeconds =
    typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs > 0
      ? Math.floor(durationMs / 1000)
      : 0;
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** 将录屏文件字节数格式化为可读体积文案（如 "4.2 MB"）。 */
export function formatMirrorRecordingSize(bytes: number): string {
  let value = typeof bytes === "number" && Number.isFinite(bytes) && bytes > 0 ? bytes : 0;
  for (const unit of ["B", "KB", "MB", "GB"] as const) {
    if (value < 1024 || unit === "GB") {
      return unit === "B" ? `${Math.trunc(value)} B` : `${value.toFixed(1)} ${unit}`;
    }
    value /= 1024;
  }
  return `${value.toFixed(1)} GB`;
}

/** 拼装「录屏已完成」浮层的摘要行：时长 · 大小 · 分辨率。 */
export function mirrorRecordingSummaryMeta(
  summary: Pick<MirrorRecordingSummary, "durationMs" | "size" | "width" | "height">,
): string {
  const duration = formatMirrorRecordingDuration(Math.max(1000, summary.durationMs));
  const size = formatMirrorRecordingSize(summary.size);
  const width = positiveInt(summary.width);
  const height = positiveInt(summary.height);
  const parts = [duration, size];
  if (width !== null && height !== null) {
    parts.push(`${width}×${height}`);
  }
  return parts.join(" · ");
}

/** 自动停止原因对应的中文说明；用户手动点击停止时返回 null。 */
export function mirrorRecordingAutoStopMessage(
  reason: MirrorRecordingAutoStopReason | null | undefined,
): string | null {
  if (reason === "rotation") {
    return "屏幕方向已变化，已自动完成当前录屏。";
  }
  if (reason === "size_limit") {
    return "已达单次录屏 500 MB 上限，已自动完成。";
  }
  if (reason === "duration_limit") {
    return "已达单次录屏 30 分钟上限，已自动完成。";
  }
  return null;
}

export interface MirrorWindowDragInput {
  platform: string | null | undefined;
  fullscreen: boolean;
  button: number;
  isPrimary: boolean;
  interactive: boolean;
}

/**
 * macOS 投屏窗顶栏拖动入口条件：仅 darwin、非全屏、左键主指针，且不落在可交互控件上。
 * 按钮/链接/输入框必须保持可点，不能被顶栏拖动吞掉 pointerdown；全屏按设计不允许拖动。
 */
export function canStartMirrorWindowDrag(input: MirrorWindowDragInput): boolean {
  return input.platform === "darwin"
    && !input.fullscreen
    && input.button === 0
    && input.isPrimary
    && !input.interactive;
}
