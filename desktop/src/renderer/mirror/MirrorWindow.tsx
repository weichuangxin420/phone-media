/**
 * 独立投屏窗口（?panel=mirror）。
 *
 * Android / macOS iPhone 使用 H.264/WebCodecs；旧路径兼容 MJPEG。
 * 渲染层只负责展示与把指针/滚轮/按键换算成 MirrorInputEvent，不直接
 * 执行 adb/scrcpy。iPhone USB 高级控制与画面独立，控制通道在投屏时自动连接。
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type {
  DragEvent as ReactDragEvent,
  KeyboardEvent as ReactKeyboardEvent,
  PointerEvent as ReactPointerEvent,
} from "react";
import {
  isAndroidScrcpySession,
  type MirrorInputErrorEvent,
  type MirrorClipboardRequest,
  type MirrorInputEvent,
  type MirrorInputRequest,
  type MirrorKey,
  type MirrorQuality,
  type MirrorRecordingSummary,
  type MirrorSessionInfo,
  type MirrorStatus,
  type MirrorWindowState,
} from "../../shared/contract";
import type { EnvironmentInfo } from "../../shared/contract";
import { isClipboardAttentionMessage } from "../../shared/clipboard-messages";
import { MirrorDock } from "./MirrorDock";
import {
  CastIcon,
  CloseIcon,
  CollapseDockIcon,
  ExitFullscreenIcon,
  ExpandDockIcon,
  FullscreenIcon,
} from "./MirrorIcons";
import { playPcmAudio, type PcmAudioHandle } from "./audio";
import { playH264 } from "./h264";
import { continuousInput, appendControlRequest, unicodeTextProblem } from "./input";
import { androidEdgeBackStart, androidEdgeBackTriggered, type AndroidEdgeBackStart } from "./edge-back";
import { isCompositionKeyEvent } from "../text/composition";
import { canLaunchAutomationConsole } from "../automation/bridge";
import { AutomationPanel } from "../automation/AutomationPanel";
import {
  DEFAULT_PREFERENCES,
  loadPreferences,
  preferencesStorageKey,
  savePreferences,
  type AppPreferences,
} from "../settings/preferences";
import { SettingsPage } from "../settings/SettingsPage";
import { formatScreenshotShortcut, matchesScreenshotShortcut } from "../settings/screenshotShortcut";
import { isEditableShortcutTarget } from "../deviceShortcuts";
import {
  CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE,
  captureGalleryUnsupported,
  captureScreenFeedback,
} from "../captureFeedback";
import { installMirrorPerf, type MirrorPerfSampler } from "./perf";
import { MIRROR_RENDER_WINDOW_MS, MirrorRenderWindow } from "./metrics";
import {
  TrackpadScrollPump,
  TRACKPAD_LIVE_MAX_AGE_MS,
  TRACKPAD_MOMENTUM_MAX_MS,
  momentumScrollScale,
  preciseScrollSpeedFactor,
  wheelDeltaCss,
  type TrackpadViewport,
} from "./trackpad";
import { IOSScrollDrag } from "./ios-scroll";
import { NativeIOSScroll, nativeIOSScrollSupported } from "./native-ios-scroll";
import {
  apkDragBanner,
  apkDropDecision,
  canPrepareIosMirrorOnError,
  DEVICE_LOSS_CLOSE_ROUNDS,
  IOS_PREPARE_SUCCESS_TOAST,
  iosAutoControlFailureToast,
  shouldShowIosPrepareRecovery,
  formatMirrorRecordingDuration,
  mirrorRecordingAutoStopMessage,
  mirrorRecordingSummaryMeta,
  SESSION_LOSS_CLOSE_ROUNDS,
  deviceSessionLost,
  iosControlInputEnabled,
  shouldReportIosMcpPolicy,
  mirrorAudioUrl,
  mirrorQualityFallbackNotice,
  shouldShowMirrorScriptEntry,
  shouldOpenMirrorAutomationPanel,
  shouldUnmountMirrorAutomationPanel,
  mirrorControlsHint,
  windowsIphoneControlLabel,
  mirrorLossAction,
  nextDeviceLossRounds,
  nextSessionLossRounds,
  shouldAutoConnectIosControl,
  shouldRetryIosAutoControl,
  iosAutoControlRetryDelayMs,
  IOS_AUTO_CONTROL_MAX_ATTEMPTS,
  mirrorCaptureShortcut,
  mirrorEscapeAction,
  canStartMirrorWindowDrag,
} from "./mirror-ui";

const STATUS_POLL_MS = 2000;
const IOS_CONTROL_START_POLL_MS = 250;
const DEVICE_POLL_MS = 2500;
const WHEEL_FLUSH_MS = 80;
const WHEEL_STEP_PX = 100;
const TAP_THRESHOLD_PX = 8;
const LONG_PRESS_MS = 500;
const LONG_PRESS_MIN_DURATION_MS = 600;
const LONG_PRESS_MAX_MS = 2000;
const DRAG_THROTTLE_MS = 70;
const DRAG_MIN_DURATION_MS = 60;
const DRAG_MAX_DURATION_MS = 100;
const TOAST_MS = 2800;
// 设备侧连续失败（例如快速滑动时 adb 忙）只保留一条提示，避免刷屏。
const INPUT_ERROR_DEDUPE_MS = 2000;
const TEXT_MAX_LENGTH = 256;
const SPECIAL_TEXT_CHARS = new Set([
  "'",
  '"',
  ";",
  "$",
  "&",
  "|",
  "<",
  ">",
  "(",
  ")",
  "*",
  "?",
  "[",
  "]",
  "{",
  "}",
  "~",
  String.fromCharCode(92),
]);

interface NormalizedPoint {
  x: number;
  y: number;
}

interface GestureStart {
  pointerId: number;
  startClientX: number;
  startClientY: number;
  fromX: number;
  fromY: number;
  startedAt: number;
  lastClientX: number;
  lastClientY: number;
  lastX: number;
  lastY: number;
  lastSentAt: number;
  dragging: boolean;
  longPressSent: boolean;
  edgeBack: AndroidEdgeBackStart | null;
}

interface ToastState {
  message: string;
  tone: "info" | "error";
}

type Phase = "idle" | "starting" | "connecting" | "streaming" | "error";

const EMPTY_WINDOW_STATE: MirrorWindowState = {
  alwaysOnTop: false,
  fullscreen: false,
  automationPanelOpen: false,
};

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function stripIpcPrefix(message: string): string {
  let text = message.trim();
  if (text.startsWith("Error: ")) {
    text = text.slice(7);
  }
  const marker = "Error invoking remote method '";
  if (text.startsWith(marker)) {
    const split = text.indexOf("': ");
    if (split >= 0) {
      text = text.slice(split + 3).trim();
      if (text.startsWith("Error: ")) {
        text = text.slice(7);
      }
    }
  }
  return text.trim();
}

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error) {
    const message = stripIpcPrefix(error.message);
    if (message.length > 0) {
      return message;
    }
  }
  if (typeof error === "string") {
    const message = stripIpcPrefix(error);
    if (message.length > 0) {
      return message;
    }
  }
  return fallback;
}

// 会话被替换/结束时，正在途中的输入可能收到这些错误。它们只代表旧上下文
// 已经失效，不应再向用户弹错误；新的状态轮询会负责更新界面。
const SESSION_CHANGE_ERROR_MARKERS = [
  "投屏尚未启动",
  "投屏会话已变化",
  "当前设备已切换",
  "该设备已经断开",
  "设备已切换",
  "请重新连接",
] as const;

function isMirrorSessionChangeError(error: unknown): boolean {
  const message = errorMessage(error, "");
  return SESSION_CHANGE_ERROR_MARKERS.some((marker) => message.includes(marker));
}

function validateText(text: string): string | null {
  if (text.length === 0) {
    return "请输入要发送的文字。";
  }
  if (text.length > TEXT_MAX_LENGTH) {
    return "文字长度不能超过 " + TEXT_MAX_LENGTH + " 个字符。";
  }
  for (const character of text) {
    const code = character.codePointAt(0) ?? 0;
    if (code < 0x20 || code > 0x7e) {
      return "暂不支持中文输入（可先配置 ADBKeyboard）。";
    }
    if (SPECIAL_TEXT_CHARS.has(character)) {
      return "文字包含暂不支持的特殊字符。";
    }
  }
  return null;
}

/**
 * 可回退的解码耗时探针：临时包裹 window.VideoDecoder，按 PTS 记录 decode() 到 output() 的耗时。
 * WebCodecs 不暴露单帧解码耗时，这里量到的是含解码队列等待的端到端延迟。
 * 任何安装失败都静默回退（返回 null），不影响投屏本身。
 */
function installDecodeLatencyProbe(
  onSample: (ms: number) => void,
): (() => void) | null {
  const host = window as unknown as { VideoDecoder?: typeof VideoDecoder };
  const Original = host.VideoDecoder;
  if (
    typeof Original !== "function" ||
    typeof Original.isConfigSupported !== "function"
  ) {
    return null;
  }
  const pending = new Map<number, number>();
  const Wrapped = function (init: VideoDecoderInit): VideoDecoder {
    const decoder = new Original({
      output: (frame) => {
        const startedAt = pending.get(frame.timestamp);
        if (startedAt !== undefined) {
          pending.delete(frame.timestamp);
          onSample(performance.now() - startedAt);
        }
        init.output(frame);
      },
      error: (error) => {
        init.error(error);
      },
    });
    try {
      const decode = decoder.decode.bind(decoder);
      decoder.decode = (chunk: EncodedVideoChunk): void => {
        // 有界：异常流里时间戳对不上时最多留 120 个待匹配项。
        if (pending.size >= 120) {
          pending.clear();
        }
        if (!pending.has(chunk.timestamp)) {
          pending.set(chunk.timestamp, performance.now());
        }
        decode(chunk);
      };
    } catch {
      // 改写实例方法失败时照常解码，只是拿不到这一帧的耗时样本。
    }
    return decoder;
  } as unknown as typeof VideoDecoder;
  try {
    Object.setPrototypeOf(Wrapped, Original);
    Wrapped.prototype = Original.prototype;
    if (typeof Wrapped.isConfigSupported !== "function") {
      return null;
    }
    host.VideoDecoder = Wrapped;
  } catch {
    return null;
  }
  return () => {
    if (host.VideoDecoder === Wrapped) {
      host.VideoDecoder = Original;
    }
    pending.clear();
  };
}

export function MirrorWindow() {
  const [phase, setPhase] = useState<Phase>("idle");
  const [session, setSession] = useState<MirrorSessionInfo | null>(null);
  const [status, setStatus] = useState<MirrorStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [deviceName, setDeviceName] = useState<string | null>(null);
  const [startingLabel, setStartingLabel] = useState("正在启动投屏…");
  const [windowState, setWindowState] =
    useState<MirrorWindowState>(EMPTY_WINDOW_STATE);
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const [textValue, setTextValue] = useState("");
  const [textError, setTextError] = useState<string | null>(null);
  const [textSending, setTextSending] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [recordingActive, setRecordingActive] = useState(false);
  const [recordingBusy, setRecordingBusy] = useState(false);
  const [recordingStartedAt, setRecordingStartedAt] = useState<number | null>(null);
  const [recordingElapsedMs, setRecordingElapsedMs] = useState(0);
  const [completedRecording, setCompletedRecording] =
    useState<MirrorRecordingSummary | null>(null);
  const [recordingActionBusy, setRecordingActionBusy] =
    useState<"copy" | "save" | null>(null);
  const [apkDragging, setApkDragging] = useState(false);
  const [apkInstalling, setApkInstalling] = useState(false);
  const [controlBusy, setControlBusy] = useState(false);
  const controlBusyRef = useRef(false);
  const [iosPrepareInProgress, setIosPrepareInProgress] = useState(false);
  const [iosPrepareDismissedSession, setIosPrepareDismissedSession] = useState<string | null>(null);
  const iosPrepareTrackerRef = useRef<{
    pending: boolean;
    armed: boolean;
    baselineMessage: string;
  }>({ pending: false, armed: false, baselineMessage: "" });
  const [clipboardBusy, setClipboardBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  /* 自动化脚本入口：仅在主进程接入且实验功能开启时显示（与主窗口顶栏一致）。 */
  const [automationEntryVisible] = useState(() => canLaunchAutomationConsole());
  // 收起右侧操作栏：只影响本窗口的本次显示，不写偏好；收起后在右边缘留展开把手。
  const [dockCollapsed, setDockCollapsed] = useState(false);
  // 自动化脚本面板与投屏共用本窗口：收起面板不停止脚本，日志留在面板内。
  const [automationPanelOpen, setAutomationPanelOpen] = useState(false);
  const [automationPanelMounted, setAutomationPanelMounted] = useState(false);
  // 首次读取主进程窗口状态并完成面板状态回填后，才允许把面板状态写回主进程，
  // 避免挂载时默认 false 覆盖主进程已记录（例如刚从独立控制台迁移）的展开状态。
  const [mirrorChromeHydrated, setMirrorChromeHydrated] = useState(false);
  const [automationRunning, setAutomationRunning] = useState(false);
  // 手机声音默认打开；静音状态只记在本机，避免每次投屏都重新选。
  const [audioMuted, setAudioMuted] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("pmd.mirror.audioMuted") === "true";
    } catch {
      return false;
    }
  });
  /*
   * Dock 收起/设置页打开都会改变窗口内容宽度，主进程据此按流宽高比重新
   * 计算窗口尺寸，画面区域始终填满，不额外留白。
   */
  useEffect(() => {
    const bridge = window.desktop;
    if (typeof bridge.setMirrorChrome !== "function") return;
    if (!mirrorChromeHydrated) {
      void bridge.setMirrorChrome({ dockCollapsed, settingsOpen }).catch(() => undefined);
      return;
    }
    void bridge
      .setMirrorChrome({
        dockCollapsed,
        settingsOpen,
        automationPanelOpen,
        automationPanelMounted,
      })
      .catch(() => undefined);
  }, [automationPanelMounted, automationPanelOpen, dockCollapsed, mirrorChromeHydrated, settingsOpen]);
  const [preferences, setPreferences] = useState<AppPreferences>(() =>
    loadPreferences(),
  );
  /*
   * iPhone 投屏控制开关：鼠标/键盘回调是稳定闭包，直接读这个 ref 拿最新值，
   * 避免设置页切换后仍按旧值放行输入。
   */
  const iphoneControlEnabledRef = useRef(preferences.iphoneMirrorControl);
  useEffect(() => {
    iphoneControlEnabledRef.current = preferences.iphoneMirrorControl;
  }, [preferences.iphoneMirrorControl]);
  const experimentalFeaturesRef = useRef(preferences.experimentalFeatures);
  useEffect(() => {
    experimentalFeaturesRef.current = preferences.experimentalFeatures;
  }, [preferences.experimentalFeatures]);
  /*
   * 偏好存在 localStorage，主窗口与投屏窗口各持一份副本。监听 storage
   * （另一个窗口写入时触发）与窗口重新聚焦，及时同步开关状态，避免一边
   * 关闭后另一边仍按旧值放行输入。
   */
  useEffect(() => {
    const sync = () => setPreferences(loadPreferences());
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === preferencesStorageKey()) sync();
    };
    window.addEventListener("storage", onStorage);
    window.addEventListener("focus", sync);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("focus", sync);
    };
  }, []);
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);

  useEffect(() => {
    const platform = environment?.platform ?? document.body.dataset.platform;
    if (!session || !shouldReportIosMcpPolicy(platform, session.deviceKind, session.transport)) return;
    void window.desktop.setMirrorIosMcpPolicy({
      sessionId: session.sessionId, deviceKey: session.deviceKey,
      allowed: phase === "streaming" && preferences.iphoneMirrorControl,
    }).catch(() => undefined);
  }, [environment?.platform, session, phase, preferences.iphoneMirrorControl]);

  const phaseRef = useRef<Phase>("idle");
  const sessionRef = useRef<MirrorSessionInfo | null>(null);
  const audioRef = useRef<PcmAudioHandle | null>(null);
  const audioMutedRef = useRef(audioMuted);
  // 最近一次成功应用的投屏状态；发送输入前用它确认会话仍是最新会话。
  const latestStatusRef = useRef<MirrorStatus | null>(null);
  // 输入总是带上当前会话上下文；seq 在同一会话内从 1 单调递增。
  const inputSessionRef = useRef<{
    deviceKey: string;
    sessionId: string;
  } | null>(null);
  const inputSeqRef = useRef(0);
  const windowStateRef = useRef<MirrorWindowState>(EMPTY_WINDOW_STATE);
  const keyboardOpenRef = useRef(false);
  const startedRef = useRef(false);
  const closingRef = useRef(false);
  /** 面板挂载过即保留该事实：主进程据此决定关闭窗口时是否弹停止脚本确认。 */
  const automationPanelMountedRef = useRef(false);
  const chromeHydratedRef = useRef(false);
  /** 共窗面板的关闭确认框打开时，投屏快捷键（含 Windows Esc 关窗）必须让路。 */
  const automationDialogOpenRef = useRef(false);
  const deviceLostRoundsRef = useRef(0);
  /** 连续「会话已结束」的轮数：出过画面后中断要确认两轮才自动退出投屏。 */
  const sessionLostRoundsRef = useRef(0);
  /* 截屏在飞行中：连按不重复触发，快捷键判定与按钮状态保持同一份事实。 */
  const capturingRef = useRef(false);
  const recordingActiveRef = useRef(false);
  const recordingBusyRef = useRef(false);
  const completedRecordingRef = useRef<MirrorRecordingSummary | null>(null);
  const recordingActionBusyRef = useRef<"copy" | "save" | null>(null);
  const handledAutoCompletedIdRef = useRef<string | null>(null);
  const teardownRef = useRef(false);
  const startInFlightRef = useRef(false);
  const statusInFlightRef = useRef(false);
  const deviceInFlightRef = useRef(false);
  /* Windows 在投屏设置里切换 WPD/AFC 时记录在途 IPC，确保紧随其后的重连先等通道落地。 */
  const channelSyncRef = useRef<Promise<void>>(Promise.resolve());
  const lastInputErrorRef = useRef<string | null>(null);
  const lastInputErrorEventRef = useRef<{
    sessionId: string;
    message: string;
    at: number;
  } | null>(null);

  const imgRef = useRef<HTMLImageElement | HTMLCanvasElement | null>(null);
  const gestureRef = useRef<GestureStart | null>(null);
  const iosQueueRef = useRef<MirrorInputRequest[]>([]);
  const iosSendingRef = useRef(false);
  const iosTouchSenderRef = useRef<((action: "down" | "move" | "up" | "cancel", x: number, y: number) => void) | null>(null);
  const longPressTimerRef = useRef<number | null>(null);
  const dragInFlightRef = useRef(false);
  const dragTokenRef = useRef(0);
  const apkDragDepthRef = useRef(0);
  const wheelRef = useRef<{ deltaY: number; timer: number | null }>({
    deltaY: 0,
    timer: null,
  });
  const trackpadPumpRef = useRef<TrackpadScrollPump | null>(null);
  const cancelTrackpadRef = useRef<(() => void) | null>(null);
  const iosScrollRef = useRef<IOSScrollDrag | NativeIOSScroll | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const lastClipboardMessageRef = useRef<string | null>(null);
  /** macOS 顶栏拖动：按住的是顶栏（非按钮），由主进程按系统光标移窗。 */
  const mirrorTopbarRef = useRef<HTMLElement | null>(null);
  const mirrorTopbarDragRef = useRef<{ pointerId: number } | null>(null);
  const resizeTimerRef = useRef<number | null>(null);
  const rotateWatchRef = useRef<number | null>(null);
  const windowSyncTimersRef = useRef<number[]>([]);
  const textInputRef = useRef<HTMLInputElement | null>(null);
  const perfRef = useRef<MirrorPerfSampler | null>(null);
  const lastDisplayedRef = useRef(0);
  // 每 5 秒上报的窗口累加器；只在渲染层改数字，不触发 React 状态更新。
  const renderWindowRef = useRef<MirrorRenderWindow | null>(null);
  const lastDroppedRef = useRef(0);
  const streamStartedAtRef = useRef(0);
  const firstFrameMsRef = useRef<number | null>(null);
  const fullscreenExpectationRef = useRef<{
    value: boolean;
    until: number;
  } | null>(null);

  const changePhase = useCallback((next: Phase) => {
    // 首帧前的建连/等待时间不计入 fps 窗口，否则第一条统计会被明显摊薄。
    if (next === "streaming" && phaseRef.current !== "streaming") {
      renderWindowRef.current?.reset(performance.now());
    }
    phaseRef.current = next;
    setPhase(next);
  }, []);

  const resetInputContext = useCallback(() => {
    iosQueueRef.current = [];
    inputSessionRef.current = null;
    inputSeqRef.current = 0;
  }, []);

  const clearSession = useCallback(() => {
    sessionRef.current = null;
    latestStatusRef.current = null;
    resetInputContext();
    setSession(null);
  }, [resetInputContext]);

  /**
   * 记录当前可发送输入的会话；sessionId 或 deviceKey 变化时把 seq 归零，
   * 保证新会话的第一条输入总是从 1 开始。
   */
  const rememberInputSession = useCallback(
    (deviceKey: string | null, sessionId: string | null) => {
      if (!deviceKey || !sessionId) {
        resetInputContext();
        return;
      }
      const current = inputSessionRef.current;
      if (
        !current ||
        current.deviceKey !== deviceKey ||
        current.sessionId !== sessionId
      ) {
        inputSessionRef.current = { deviceKey, sessionId };
        inputSeqRef.current = 0;
      }
    },
    [resetInputContext],
  );

  const clearLongPressTimer = useCallback(() => {
    if (longPressTimerRef.current !== null) {
      window.clearTimeout(longPressTimerRef.current);
      longPressTimerRef.current = null;
    }
  }, []);

  const cancelGesture = useCallback(() => {
    /* iPhone 的触控板滚动是真实触摸拖动：指针接管、失焦或相位变化时先抬手，避免触点留在屏幕上。 */
    iosScrollRef.current?.clear(true);
    cancelTrackpadRef.current?.();
    clearLongPressTimer();
    const gesture = gestureRef.current;
    gestureRef.current = null;
    if (gesture) {
      if (continuousInput(sessionRef.current)) {
        iosTouchSenderRef.current?.("cancel", gesture.lastX, gesture.lastY);
      }
      try {
        imgRef.current?.releasePointerCapture(gesture.pointerId);
      } catch {
        /* 指针可能已经释放。 */
      }
    }
    dragTokenRef.current += 1;
    dragInFlightRef.current = false;
  }, [clearLongPressTimer]);

  const applyWindowState = useCallback((next: MirrorWindowState) => {
    windowStateRef.current = next;
    setWindowState(next);
  }, []);

  const showToast = useCallback(
    (message: string, tone: "info" | "error" = "info") => {
      setToast({ message, tone });
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
      toastTimerRef.current = window.setTimeout(() => {
        toastTimerRef.current = null;
        setToast(null);
      }, TOAST_MS);
    },
    [],
  );

  /* 展开本窗口内的脚本面板；面板由投屏窗口承载，不再另开独立控制台。 */
  const openAutomationPanel = useCallback(() => {
    if (!shouldOpenMirrorAutomationPanel(experimentalFeaturesRef.current, true)) {
      return;
    }
    automationPanelMountedRef.current = true;
    setAutomationPanelMounted(true);
    setAutomationPanelOpen(true);
    // 从主窗口入口展开时若设置页正开着，先收起设置页，避免面板被遮住。
    setSettingsOpen(false);
  }, []);

  const closeAutomationPanel = useCallback(() => {
    setAutomationPanelOpen(false);
  }, []);

  /* 投屏侧边栏脚本入口：展开/收起同窗脚本面板。 */
  const toggleAutomationScripts = useCallback(() => {
    if (!experimentalFeaturesRef.current) {
      setAutomationPanelOpen(false);
      return;
    }
    if (automationPanelOpen) {
      setAutomationPanelOpen(false);
      return;
    }
    openAutomationPanel();
  }, [automationPanelOpen, openAutomationPanel]);

  /* 关闭实验功能时：收起投屏内嵌脚本面板；若当前无运行中脚本则同步卸载并回收宽度。 */
  useEffect(() => {
    if (preferences.experimentalFeatures) return;
    if (automationPanelOpen) {
      setAutomationPanelOpen(false);
    }
    if (
      shouldUnmountMirrorAutomationPanel(
        preferences.experimentalFeatures,
        automationPanelMounted,
        automationRunning,
      )
    ) {
      automationPanelMountedRef.current = false;
      setAutomationPanelMounted(false);
    }
  }, [
    automationPanelMounted,
    automationPanelOpen,
    automationRunning,
    preferences.experimentalFeatures,
  ]);

  const handleAutomationDialogOpenChange = useCallback((open: boolean) => {
    automationDialogOpenRef.current = open;
  }, []);

  /* 主窗口顶栏或新建投屏请求展开脚本控制台时，由主进程通知本窗口展开面板。 */
  useEffect(() => {
    const subscribe = window.desktop.onMirrorAutomationOpen;
    if (typeof subscribe !== "function") return;
    return subscribe(() => {
      openAutomationPanel();
    });
  }, [openAutomationPanel]);

  const closeKeyboard = useCallback(() => {
    keyboardOpenRef.current = false;
    setKeyboardOpen(false);
    setTextError(null);
  }, []);

  /*
   * 设置页与主窗口共用同一个 SettingsPage。打开时重新读偏好（另一窗口可能
   * 刚改过）；改动立即写回 localStorage，投屏画质在下次重连时生效。
   */
  const openSettings = useCallback(() => {
    setPreferences(loadPreferences());
    setSettingsOpen(true);
    void window.desktop
      .environment()
      .then(setEnvironment)
      .catch(() => {
        /* 环境信息只用于版本行，读取失败时留空即可。 */
      });
  }, []);

  const closeSettings = useCallback(() => {
    setSettingsOpen(false);
  }, []);

  const updatePreferences = useCallback(
    (patch: Partial<AppPreferences>) => {
      setPreferences((current) => {
        const next = { ...current, ...patch };
        savePreferences(next);
        const platform = environment?.platform ?? document.body.dataset.platform;
        if (
          platform === "win32" &&
          next.iphoneChannel !== current.iphoneChannel &&
          typeof window.desktop.setIphoneChannel === "function"
        ) {
          channelSyncRef.current = window.desktop
            .setIphoneChannel(next.iphoneChannel)
            .catch((channelError: unknown) => {
              showToast(errorMessage(channelError, "切换 iPhone 连接通道失败。"), "error");
            });
        }
        return next;
      });
    },
    [environment?.platform, showToast],
  );

  const resetPreferences = useCallback(() => {
    const next = { ...DEFAULT_PREFERENCES };
    setPreferences((current) => {
      savePreferences(next);
      const platform = environment?.platform ?? document.body.dataset.platform;
      if (
        platform === "win32" &&
        next.iphoneChannel !== current.iphoneChannel &&
        typeof window.desktop.setIphoneChannel === "function"
      ) {
        channelSyncRef.current = window.desktop
          .setIphoneChannel(next.iphoneChannel)
          .catch((channelError: unknown) => {
            showToast(errorMessage(channelError, "切换 iPhone 连接通道失败。"), "error");
          });
      }
      return next;
    });
  }, [environment?.platform, showToast]);

  const canControl = useCallback(
    () =>
      !controlBusyRef.current && phaseRef.current === "streaming" &&
      ((sessionRef.current?.deviceKind === "android" && latestStatusRef.current?.control?.ready !== false) ||
        (sessionRef.current?.deviceKind === "iphone" &&
          iosControlInputEnabled(
            iphoneControlEnabledRef.current,
            latestStatusRef.current?.control?.ready,
          ))),
    [],
  );
  const canUseClipboard = useCallback(() => {
    if (controlBusyRef.current) return false;
    const current = sessionRef.current;
    const control = latestStatusRef.current?.control;
    return isAndroidScrcpySession(current, control)
      || (current?.deviceKind === "iphone" && iphoneControlEnabledRef.current &&
        control?.transport === "coredevice" && control.ready && control.clipboard === true);
  }, []);

  /**
   * 为一次输入生成完整请求。会话已经失效、最新状态属于别的会话，
   * 或序号溢出时返回 null，调用方直接丢弃这次输入。
   */
  const buildInputRequest = useCallback(
    (event: MirrorInputEvent, expiresAtMs?: number): MirrorInputRequest | null => {
      const trackpadRelease = event.type === "scroll" && event.finish !== undefined ||
        event.type === "touch" && event.scrollGesture && (event.action === "up" || event.action === "cancel") ||
        event.type === "native_scroll" && (event.phase === "end" || event.phase === "cancel");
      if (!trackpadRelease && !canControl()) {
        return null;
      }
      const current = sessionRef.current;
      const inputSession = inputSessionRef.current;
      if (
        !current ||
        !inputSession ||
        inputSession.deviceKey !== current.deviceKey ||
        inputSession.sessionId !== current.sessionId
      ) {
        return null;
      }
      const latest = latestStatusRef.current;
      if (
        latest !== null &&
        (!latest.active ||
          latest.deviceKey !== current.deviceKey ||
          latest.sessionId !== current.sessionId)
      ) {
        return null;
      }
      const nextSeq = inputSeqRef.current + 1;
      if (!Number.isSafeInteger(nextSeq)) {
        return null;
      }
      inputSeqRef.current = nextSeq;
      return {
        event,
        deviceKey: current.deviceKey,
        sessionId: current.sessionId,
        seq: nextSeq,
        ...(expiresAtMs !== undefined ? { expiresAtMs } : {}),
      };
    },
    [canControl],
  );

  const closeWindow = useCallback(() => {
    if (closingRef.current) {
      return;
    }
    cancelGesture();
    closeKeyboard();
    if (automationPanelMountedRef.current) {
      /*
       * 脚本面板已挂载：关闭窗口交给主进程判定。脚本空闲时直接关窗并停止投屏；
       * 运行中由主进程发 close-request，面板弹确认框。取消时窗口和投屏必须原样保留，
       * 所以这里不能提前置 closingRef 或停止投屏。
       */
      try {
        void window.desktop.closeMirrorWindow().catch(() => undefined);
      } catch {
        /* 忽略关闭竞态。 */
      }
      return;
    }
    closingRef.current = true;
    startedRef.current = false;
    try {
      void window.desktop.stopMirror().catch(() => undefined);
    } catch {
      /* 忽略关闭竞态。 */
    }
    try {
      void window.desktop.closeMirrorWindow().catch(() => undefined);
    } catch {
      /* 忽略关闭竞态。 */
    }
  }, [cancelGesture, closeKeyboard]);

  useEffect(() => {
    if (!recordingActive || recordingStartedAt === null) {
      return;
    }
    const updateElapsed = () => {
      setRecordingElapsedMs(Math.max(0, Date.now() - recordingStartedAt));
    };
    updateElapsed();
    const timer = window.setInterval(updateElapsed, 250);
    return () => {
      window.clearInterval(timer);
    };
  }, [recordingActive, recordingStartedAt]);

  /**
   * 设备已断开或被切换：会话不可能继续，直接关掉投屏窗口让首页回来，
   * 不再停在「请重新连接」的错误页。会话与进程的清理交给窗口关闭流程。
   * 例外：若用户刚完成一段录屏尚未关闭/保存，保留窗口避免误丢录制成果。
   */
  const fail = useCallback(
    (message: string, stopStream: boolean) => {
      if (closingRef.current) {
        return;
      }
      cancelGesture();
      recordingActiveRef.current = false;
      setRecordingActive(false);
      setRecordingStartedAt(null);
      sessionRef.current = null;
      latestStatusRef.current = null;
      resetInputContext();
      setSession(null);
      setStatus(null);
      setError(message);
      changePhase("error");
      closeKeyboard();
      if (stopStream) {
        startedRef.current = false;
        try {
          void window.desktop.stopMirror().catch(() => undefined);
        } catch {
          /* 旧会话可能已经结束。 */
        }
      }
    },
    [cancelGesture, changePhase, closeKeyboard, resetInputContext],
  );

  const closeForDeviceLoss = useCallback(
    (reason: string) => {
      if (closingRef.current) {
        return;
      }
      if (completedRecordingRef.current !== null || recordingActionBusyRef.current !== null) {
        if (phaseRef.current !== "error") {
          fail("手机已断开连接；刚完成的录屏仍可复制或保存。", true);
        }
        return;
      }
      console.info("mirror.device-lost reason=" + reason);
      closeWindow();
    },
    [closeWindow, fail],
  );

  const applyStatus = useCallback(
    (next: MirrorStatus) => {
      if (closingRef.current) {
        return;
      }
      const current = sessionRef.current;
      if (!current) {
        return;
      }
      if (!next.active) {
        if (
          phaseRef.current === "connecting" ||
          phaseRef.current === "streaming"
        ) {
          if (mirrorLossAction(phaseRef.current) === "exit") {
            // 画面已经出来过：视频通道结束/设备断开后直接退出投屏，不再停在
            // 「请重新连接」的错误页。连续两轮确认，避免一次状态抖动误关窗。
            const rounds = nextSessionLossRounds(sessionLostRoundsRef.current, false);
            sessionLostRoundsRef.current = rounds;
            if (rounds >= SESSION_LOSS_CLOSE_ROUNDS) {
              closeForDeviceLoss("session-ended");
            }
            return;
          }
          fail(next.error ?? "投屏已停止。请重新连接。", false);
        }
        return;
      }
      sessionLostRoundsRef.current = 0;
      if (next.sessionId && next.sessionId !== current.sessionId) {
        if (phaseRef.current === "streaming") {
          fail("投屏会话已变化，请重新连接。", true);
        }
        return;
      }
      if (next.deviceKey && next.deviceKey !== current.deviceKey) {
        if (phaseRef.current === "streaming") {
          fail("当前设备已切换，投屏已停止。请重新连接。", true);
        }
        return;
      }
      const previous = latestStatusRef.current;
      if (previous?.width && previous?.height && (previous.width !== next.width || previous.height !== next.height)) cancelGesture();
      latestStatusRef.current = next;
      if (next.recording) {
        const autoCompleted = next.recording.completed ?? null;
        if (
          autoCompleted !== null &&
          autoCompleted.recordingId !== handledAutoCompletedIdRef.current
        ) {
          handledAutoCompletedIdRef.current = autoCompleted.recordingId;
          recordingActiveRef.current = false;
          setRecordingActive(false);
          setRecordingStartedAt(null);
          completedRecordingRef.current = autoCompleted;
          setCompletedRecording(autoCompleted);
          const autoMsg = mirrorRecordingAutoStopMessage(autoCompleted.autoStopReason);
          if (autoMsg) {
            showToast(autoMsg);
          }
        } else if (
          !next.recording.active &&
          recordingActiveRef.current &&
          !recordingBusyRef.current
        ) {
          recordingActiveRef.current = false;
          setRecordingActive(false);
          setRecordingStartedAt(null);
        }
      }
      rememberInputSession(
        next.deviceKey ?? current.deviceKey,
        next.sessionId ?? current.sessionId,
      );
      setStatus(next);
    },
    [fail, rememberInputSession, cancelGesture, showToast],
  );

  const refreshStatus = useCallback(async (): Promise<MirrorStatus | null> => {
    if (closingRef.current || document.hidden || statusInFlightRef.current) {
      return null;
    }
    statusInFlightRef.current = true;
    try {
      const next = await window.desktop.getMirrorStatus();
      if (closingRef.current) {
        return next;
      }
      const current = sessionRef.current;
      if (!next.active && current !== null) {
        // 会话在设备侧结束：设备真的断开或被切换时直接关窗，其余（编码器退出等）
        // 仍按原来的错误页处理，用户还能点重新连接。
        const snapshot = await window.desktop.listDevices().catch(() => null);
        if (!closingRef.current && deviceSessionLost(snapshot, current.deviceKey)) {
          closeForDeviceLoss("status");
          return next;
        }
      }
      if (!closingRef.current) {
        applyStatus(next);
      }
      return next;
    } catch (statusError) {
      if (
        !closingRef.current &&
        phaseRef.current === "streaming"
      ) {
        fail(errorMessage(statusError, "读取投屏状态失败。"), false);
      }
      return null;
    } finally {
      statusInFlightRef.current = false;
    }
  }, [applyStatus, closeForDeviceLoss, fail]);

  // 输入往返计时：把 IPC + 设备响应一起算进渲染层分位；采样器未就绪时静默跳过。
  const sendMirrorInputTimed = async (request: MirrorInputRequest): Promise<void> => {
    const startedAt = performance.now();
    try {
      await window.desktop.sendMirrorInput(request);
    } finally {
      perfRef.current?.noteInput(performance.now() - startedAt);
    }
  };

  // iPhone HID 与 Android 常驻通道共用有界序列，按键不能越过抬起事件。
  const iosDrainRef = useRef<Promise<void>>(Promise.resolve());
  const enqueueIOSRequest = useCallback((request: MirrorInputRequest) => {
    const queue = iosQueueRef.current;
    if (!appendControlRequest(queue, request)) return Promise.resolve();
    if (iosSendingRef.current) return iosDrainRef.current;
    iosSendingRef.current = true;
    iosDrainRef.current = (async () => {
      try {
        while (iosQueueRef.current.length) {
          const next = iosQueueRef.current.shift()!;
          const current = sessionRef.current;
          if (!current || current.sessionId !== next.sessionId || current.deviceKey !== next.deviceKey) continue;
          if (next.expiresAtMs !== undefined && Date.now() >= next.expiresAtMs) continue;
          try {
            await sendMirrorInputTimed(next);
          } catch (failure) {
            if (sessionRef.current?.sessionId !== next.sessionId) continue;
            iosQueueRef.current = [];
            // 失去应答时也回收原生通道，由 helper 发送 all-up，画面继续保留。
            await window.desktop.stopMirrorControl({ deviceKey: next.deviceKey, sessionId: next.sessionId }).catch(() => undefined);
            if (!isMirrorSessionChangeError(failure)) showToast(errorMessage(failure, "持续控制输入失败。"), "error");
          }
        }
      } finally { iosSendingRef.current = false; }
    })();
    return iosDrainRef.current;
  }, [showToast]);

  const sendInput = useCallback(
    async (event: MirrorInputEvent, remainingMs?: number) => {
      const request = buildInputRequest(event, remainingMs === undefined ? undefined : Date.now() + remainingMs);
      if (!request) {
        return;
      }
      if (continuousInput(sessionRef.current)) {
        return enqueueIOSRequest(request);
      }
      try {
        await sendMirrorInputTimed(request);
        lastInputErrorRef.current = null;
      } catch (inputError) {
        if (isMirrorSessionChangeError(inputError)) {
          resetInputContext();
          return;
        }
        const message = errorMessage(inputError, "输入发送失败。");
        if (lastInputErrorRef.current !== message) {
          lastInputErrorRef.current = message;
          showToast(message, "error");
        }
      }
    },
    [buildInputRequest, enqueueIOSRequest, resetInputContext, showToast],
  );

  // HID 按下/移动/抬起必须有序；最多保留 8 条，连续移动只保留最新位置。
  const sendIOSTouch = useCallback((action: "down" | "move" | "up" | "cancel", x: number, y: number) => {
    const request = buildInputRequest({ type: "touch", action, x, y });
    if (request) enqueueIOSRequest(request);
  }, [buildInputRequest, enqueueIOSRequest]);
  iosTouchSenderRef.current = sendIOSTouch;

  const autoControlStateRef = useRef<{
    sessionId: string | null;
    attempts: number;
    everConnected: boolean;
    userStopped: boolean;
    timer: number | null;
    noticeShown: boolean;
  }>({ sessionId: null, attempts: 0, everConnected: false, userStopped: false, timer: null, noticeShown: false });

  const clearAutoControlTimer = useCallback(() => {
    const state = autoControlStateRef.current;
    if (state.timer !== null) {
      window.clearTimeout(state.timer);
      state.timer = null;
    }
  }, []);
  useEffect(() => clearAutoControlTimer, [clearAutoControlTimer]);

  const clearIosPrepareTracking = useCallback(() => {
    iosPrepareTrackerRef.current = { pending: false, armed: false, baselineMessage: "" };
    setIosPrepareInProgress(false);
  }, []);

  useEffect(() => {
    // 投屏会话切换或重新连接时，上一次的准备进度/错误基线不再适用。
    clearIosPrepareTracking();
  }, [clearIosPrepareTracking, session?.sessionId]);

  const toggleIOSControl = useCallback(async (transport: "coredevice" | "bluetooth_hid" = "coredevice", prepareImage = false, silent = false) => {
    const current = sessionRef.current;
    if (!current || current.deviceKind !== "iphone" || controlBusyRef.current || clipboardBusy) return;
    cancelGesture();
    controlBusyRef.current = true;
    setControlBusy(true);
    const control = latestStatusRef.current?.control;
    const disconnect = !prepareImage && control?.transport === transport && ["starting", "pairing", "connecting", "connected"].includes(control.phase);
    if (prepareImage) {
      // 准备期间状态会从 error 进入 starting（needsPreparation 暂时为 false），
      // 恢复条必须继续显示进度；结果由下面的 outcome effect 在 ready/error 时收尾。
      iosPrepareTrackerRef.current = {
        pending: true,
        armed: false,
        baselineMessage: control?.message ?? "",
      };
      setIosPrepareInProgress(true);
    }
    if (transport === "coredevice") {
      // 用户主动断开后自动重连不能把控制权抢回；手动点连接会清掉这个标记。
      autoControlStateRef.current.userStopped = disconnect;
      if (disconnect) clearAutoControlTimer();
    }
    try {
      await iosDrainRef.current;
      if (sessionRef.current?.sessionId !== current.sessionId) {
        if (prepareImage) clearIosPrepareTracking();
        return;
      }
      const request = { deviceKey: current.deviceKey, sessionId: current.sessionId, transport, prepareImage };
      if (disconnect) {
        await window.desktop.stopMirrorControl(request);
      } else {
        const state = await window.desktop.startMirrorControl(request);
        if (prepareImage && iosPrepareTrackerRef.current.pending) {
          if (state.ready === true && state.phase === "connected") {
            clearIosPrepareTracking();
            showToast(IOS_PREPARE_SUCCESS_TOAST);
          } else if (state.phase === "error") {
            clearIosPrepareTracking();
            showToast(
              state.message?.trim() || "准备开发者镜像失败；请保持 iPhone 解锁并联网后重试。",
              "error",
            );
          }
        }
      }
      const nextStatus = await refreshStatus();
      if (
        prepareImage &&
        iosPrepareTrackerRef.current.pending &&
        nextStatus?.control?.phase === "error"
      ) {
        // 确认后侧车若在首次状态刷新时就已经失败，不依赖后续轮询再收尾。
        clearIosPrepareTracking();
        showToast(
          nextStatus.control.message?.trim() || "准备开发者镜像失败；请保持 iPhone 解锁并联网后重试。",
          "error",
        );
      }
    } catch (failure) {
      if (prepareImage) clearIosPrepareTracking();
      // 自动连接失败不打扰只想看画面的用户；手动点按钮时才提示。
      if (!silent) showToast(errorMessage(failure, "连接 iPhone 控制失败。"), "error");
      // start 请求本身失败时侧车状态可能还停在 idle；刷新后重试 effect 才能
      // 看到 error 并继续退避重试。
      try {
        await refreshStatus();
      } catch {
        // 状态刷新失败会由下一轮轮询恢复，不在本次失败路径上再抛。
      }
    } finally { controlBusyRef.current = false; setControlBusy(false); }
  }, [cancelGesture, clearAutoControlTimer, clearIosPrepareTracking, clipboardBusy, refreshStatus, showToast]);

  /*
   * iPhone 投屏默认自动连接 USB 控制通道，并让控制连接和画面连接保持同步：
   * 画面连上后自动发起；自动连接失败或连接中途断开（error）时按 1.5/3/6
   * 秒退避重试，最多 6 次（约 22.5 秒，覆盖媒体会话短暂占用）；用户主动断开
   * （idle/stopped）后不再抢回控制权。
   * 设置页的「iPhone 投屏控制」开关只决定是否接受输入，不影响这条通道；
   * 蓝牙后备与开发者镜像准备仍需显式操作。
   */
  useEffect(() => {
    if (session === null || session.deviceKind !== "iphone") return;
    let auto = autoControlStateRef.current;
    if (auto.sessionId !== session.sessionId) {
      clearAutoControlTimer();
      auto = {
        sessionId: session.sessionId,
        attempts: 0,
        everConnected: false,
        userStopped: false,
        timer: null,
        noticeShown: false,
      };
      autoControlStateRef.current = auto;
    }
    const controlPhase = status?.control?.phase;
    const controlReady = status?.control?.ready === true;
    if (controlReady && controlPhase === "connected") {
      auto.everConnected = true;
      clearAutoControlTimer();
      return;
    }
    if (auto.userStopped) {
      clearAutoControlTimer();
      return;
    }
    if (auto.timer !== null) return;
    // 有别的控制/剪贴板请求在飞时先不发起，避免和手动操作抢同一条通道。
    if (controlBusy || clipboardBusy) return;
    const controlSupported = status?.control?.supported;
    let nextAttempt = 0;
    if (
      auto.attempts === 0 &&
      !auto.everConnected &&
      shouldAutoConnectIosControl({
        deviceKind: session.deviceKind,
        phase,
        controlPhase,
        controlSupported,
        attempted: false,
      })
    ) {
      nextAttempt = 1;
    } else if (
      shouldRetryIosAutoControl({
        deviceKind: session.deviceKind,
        phase,
        controlPhase,
        controlSupported,
        attempts: auto.attempts,
        controlNeedsPreparation: status?.control?.needsPreparation,
        controlMessage: status?.control?.message,
        everConnected: auto.everConnected,
      })
    ) {
      nextAttempt = auto.attempts + 1;
    }
    if (nextAttempt === 0) {
      const terminalError =
        controlPhase === "error" &&
        !shouldRetryIosAutoControl({
          deviceKind: session.deviceKind,
          phase,
          controlPhase,
          controlSupported,
          attempts: auto.attempts,
          controlNeedsPreparation: status?.control?.needsPreparation,
          controlMessage: status?.control?.message,
          everConnected: auto.everConnected,
        });
      const autoFailed =
        controlPhase === "error" || (controlPhase === "idle" && auto.everConnected);
      if (
        autoFailed &&
        !auto.noticeShown &&
        (auto.attempts >= IOS_AUTO_CONTROL_MAX_ATTEMPTS || terminalError)
      ) {
        auto.noticeShown = true;
        showToast(
          iosAutoControlFailureToast(
            status?.control?.needsPreparation === true,
            status?.control?.message,
            terminalError,
          ),
          "error",
        );
      }
      return;
    }
    auto.attempts = nextAttempt;
    const delay = iosAutoControlRetryDelayMs(nextAttempt);
    if (delay <= 0) {
      void toggleIOSControl("coredevice", false, true);
      return;
    }
    auto.timer = window.setTimeout(() => {
      autoControlStateRef.current.timer = null;
      void toggleIOSControl("coredevice", false, true);
    }, delay);
  }, [
    clipboardBusy,
    clearAutoControlTimer,
    controlBusy,
    phase,
    session,
    showToast,
    status?.control?.phase,
    status?.control?.ready,
    status?.control?.message,
    status?.control?.needsPreparation,
    status?.control?.supported,
    toggleIOSControl,
  ]);

  /*
   * 用户确认准备开发者镜像后，startMirrorControl 会先返回 starting，真正的
   * 成功/失败要等后续状态轮询。这里负责收尾：成功后提示镜像的临时性，失败后
   * 把侧车给出的原因展示出来；请求前的旧 error 状态不能误报成准备失败。
   */
  useEffect(() => {
    const tracker = iosPrepareTrackerRef.current;
    if (!tracker.pending) return;
    const control = status?.control;
    if (!control) return;
    if (control.ready === true && control.phase === "connected") {
      clearIosPrepareTracking();
      showToast(IOS_PREPARE_SUCCESS_TOAST);
      return;
    }
    if (control.phase === "error") {
      const message = control.message?.trim() ?? "";
      if (tracker.armed || (message && message !== tracker.baselineMessage)) {
        clearIosPrepareTracking();
        showToast(message || "准备开发者镜像失败；请保持 iPhone 解锁并联网后重试。", "error");
      }
      return;
    }
    if (control.phase === "starting" || control.phase === "pairing" || control.phase === "connecting") {
      tracker.armed = true;
    }
  }, [
    clearIosPrepareTracking,
    showToast,
    status?.control?.message,
    status?.control?.phase,
    status?.control?.ready,
  ]);

  /*
   * 开关关闭时撤销已经开启的「剪贴板互通」（电脑文字自动到手机）：它会持续
   * 把电脑剪贴板写进手机，属于控制输入，不能因为开关关闭后 Dock 按钮禁用就
   * 留在后台继续跑。只停止互通，不打断 USB 画面本身。
   */
  useEffect(() => {
    if (preferences.iphoneMirrorControl) return;
    if (status?.clipboard?.enabled !== true) return;
    const current = sessionRef.current;
    if (!current || current.deviceKind !== "iphone") return;
    void window.desktop
      .mirrorClipboard({
        deviceKey: current.deviceKey,
        sessionId: current.sessionId,
        action: "disable",
      })
      .then((next) => {
        if (sessionRef.current?.sessionId !== current.sessionId) return;
        setStatus((previous) => (previous ? { ...previous, clipboard: next } : previous));
      })
      .catch(() => undefined);
  }, [preferences.iphoneMirrorControl, status?.clipboard?.enabled]);

  // 关闭控制后不再保留键盘面板：它只是输入入口，开关关闭时没有意义。
  useEffect(() => {
    if (preferences.iphoneMirrorControl) return;
    keyboardOpenRef.current = false;
    setKeyboardOpen(false);
  }, [preferences.iphoneMirrorControl]);

  const sendDragSegment = useCallback(
    (
      fromX: number,
      fromY: number,
      toX: number,
      toY: number,
      durationMs: number,
    ) => {
      dragInFlightRef.current = true;
      const token = dragTokenRef.current + 1;
      dragTokenRef.current = token;
      void sendInput({
        type: "swipe",
        fromX,
        fromY,
        toX,
        toY,
        durationMs,
      }).finally(() => {
        // 新一段拖动可能已经覆盖了旧 token，只有最后一段能清除在飞标记。
        if (dragTokenRef.current === token) {
          dragInFlightRef.current = false;
        }
      });
    },
    [sendInput],
  );

  const start = useCallback(
    async (retry = false, targetQuality?: MirrorQuality, prepareImage = false) => {
      if (closingRef.current || startInFlightRef.current) {
        return;
      }
      startInFlightRef.current = true;
      lastInputErrorRef.current = null;
      // 首帧耗时从点下启动开始算，包含 IPC 与设备侧建连。
      streamStartedAtRef.current = performance.now();
      firstFrameMsRef.current = null;
      cancelGesture();
      // 画质来自设置页偏好；每次启动/重连都重新读，改完设置无需重启应用。
      const nextQuality = targetQuality ?? loadPreferences().mirrorQuality;
      const nextAudio = loadPreferences().mirrorAudio;
      setStartingLabel(
        prepareImage
          ? "正在准备开发者镜像并启动投屏（请保持手机解锁）…"
          : retry
            ? "正在重新连接…"
            : "正在启动投屏…",
      );
      setError(null);
      setStatus(null);
      recordingActiveRef.current = false;
      setRecordingActive(false);
      setRecordingStartedAt(null);
      clearSession();
      closeKeyboard();
      startedRef.current = true;
      changePhase("starting");

      try {
        if (retry) {
          try {
            await window.desktop.stopMirror();
          } catch {
            /* 旧会话可能已经结束。 */
          }
        }
        await channelSyncRef.current;
        const snapshot = await window.desktop.listDevices();
        if (closingRef.current) {
          return;
        }
        const activeKey = snapshot.activeKey;
        const activeDevice = activeKey
          ? snapshot.devices.find((device) => device.key === activeKey) ?? null
          : null;
        if (!activeKey || !activeDevice) {
          throw new Error("没有检测到已连接的手机，请连接后重试。");
        }
        setDeviceName(activeDevice.name);
        const info = await window.desktop.startMirror({
          deviceKey: activeKey,
          quality: nextQuality,
          audio: nextAudio,
          ...(prepareImage ? { prepareImage: true } : {}),
        });
        if (closingRef.current) {
          try {
            void window.desktop.stopMirror().catch(() => undefined);
          } catch {
            /* 忽略关闭竞态。 */
          }
          return;
        }
        sessionRef.current = info;
        deviceLostRoundsRef.current = 0;
        setSession(info);
        rememberInputSession(info.deviceKey, info.sessionId);
        setDeviceName(info.deviceName);
        changePhase("connecting");
        const qualityNotice = mirrorQualityFallbackNotice(nextQuality, info.quality);
        if (qualityNotice) showToast(qualityNotice);
      } catch (startError) {
        if (closingRef.current) {
          return;
        }
        sessionRef.current = null;
        latestStatusRef.current = null;
        resetInputContext();
        setSession(null);
        setStatus(null);
        setError(errorMessage(startError, "无法启动投屏。"));
        changePhase("error");
        try {
          void window.desktop.stopMirror().catch(() => undefined);
        } catch {
          /* 启动失败时尽力回收半开会话。 */
        }
      } finally {
        startInFlightRef.current = false;
      }
    },
    [cancelGesture, changePhase, clearSession, closeKeyboard, rememberInputSession, resetInputContext, showToast],
  );

  const readWindowState = useCallback(async () => {
    try {
      const next = await window.desktop.getMirrorWindowState();
      if (teardownRef.current) {
        return;
      }
      const expectation = fullscreenExpectationRef.current;
      if (expectation) {
        if (
          Date.now() < expectation.until &&
          next.fullscreen !== expectation.value
        ) {
          return;
        }
        fullscreenExpectationRef.current = null;
      }
      applyWindowState(next);
      if (!chromeHydratedRef.current) {
        chromeHydratedRef.current = true;
        if (
          shouldOpenMirrorAutomationPanel(
            experimentalFeaturesRef.current,
            next.automationPanelOpen === true,
          )
        ) {
          automationPanelMountedRef.current = true;
          setAutomationPanelMounted(true);
          setAutomationPanelOpen(true);
        }
        setMirrorChromeHydrated(true);
      }
    } catch {
      /* 窗口状态读取失败不阻断投屏；首次失败也要允许后续把面板状态同步给主进程。 */
      if (!chromeHydratedRef.current) {
        chromeHydratedRef.current = true;
        setMirrorChromeHydrated(true);
      }
    }
  }, [applyWindowState]);

  const scheduleWindowRefresh = useCallback(() => {
    if (teardownRef.current) {
      return;
    }
    for (const timer of windowSyncTimersRef.current) {
      window.clearTimeout(timer);
    }
    windowSyncTimersRef.current = [];
    for (const delay of [300, 900, 1600, 2600]) {
      const timer = window.setTimeout(() => {
        void readWindowState();
      }, delay);
      windowSyncTimersRef.current.push(timer);
    }
  }, [readWindowState]);

  const setFullscreen = useCallback(
    async (enabled: boolean) => {
      if (
        windowStateRef.current.fullscreen === enabled &&
        fullscreenExpectationRef.current === null
      ) {
        return;
      }
      fullscreenExpectationRef.current = {
        value: enabled,
        until: Date.now() + 2500,
      };
      applyWindowState({ ...windowStateRef.current, fullscreen: enabled });
      try {
        const state = await window.desktop.setMirrorFullscreen(enabled);
        if (teardownRef.current) {
          return;
        }
        const expectation = fullscreenExpectationRef.current;
        if (
          !expectation ||
          expectation.value !== enabled ||
          Date.now() >= expectation.until
        ) {
          applyWindowState(state);
        }
      } catch (fullscreenError) {
        fullscreenExpectationRef.current = null;
        showToast(
          errorMessage(fullscreenError, "无法切换投屏窗口全屏。"),
          "error",
        );
        void readWindowState();
      } finally {
        scheduleWindowRefresh();
      }
    },
    [applyWindowState, readWindowState, scheduleWindowRefresh, showToast],
  );

  const toggleFullscreen = useCallback(() => {
    void setFullscreen(!windowStateRef.current.fullscreen);
  }, [setFullscreen]);

  const togglePin = useCallback(async () => {
    const next = !windowStateRef.current.alwaysOnTop;
    applyWindowState({ ...windowStateRef.current, alwaysOnTop: next });
    try {
      const state = await window.desktop.setMirrorAlwaysOnTop(next);
      if (!teardownRef.current) {
        applyWindowState(state);
      }
    } catch (pinError) {
      showToast(errorMessage(pinError, "无法切换投屏窗口置顶。"), "error");
      void readWindowState();
    }
  }, [applyWindowState, readWindowState, showToast]);

  const toggleKeyboard = useCallback(() => {
    if (keyboardOpenRef.current) {
      closeKeyboard();
      return;
    }
    if (!canControl() || (sessionRef.current?.deviceKind !== "android" && latestStatusRef.current?.control?.textInput !== true)) {
      return;
    }
    keyboardOpenRef.current = true;
    setKeyboardOpen(true);
    setTextError(null);
  }, [canControl, closeKeyboard]);

  const submitText = useCallback(async () => {
    if (!canControl()) {
      return;
    }
    const unicodeSupported = isAndroidScrcpySession(sessionRef.current, latestStatusRef.current?.control)
      || (sessionRef.current?.deviceKind === "iphone" && latestStatusRef.current?.control?.textInput === true);
    const problem = unicodeSupported ? unicodeTextProblem(textValue) : validateText(textValue);
    if (problem) {
      setTextError(problem);
      return;
    }
    cancelGesture();
    setTextSending(true);
    setTextError(null);
    try {
      // Flush the serialized release before a direct text RPC takes a new seq.
      // Otherwise text could overtake cancel and leave a finger pressed.
      await iosDrainRef.current;
      const request = buildInputRequest({ type: "text", text: textValue });
      if (!request) {
        return;
      }
      await sendMirrorInputTimed(request);
      setTextValue("");
      showToast("文字已发送。");
    } catch (textFailure) {
      if (isMirrorSessionChangeError(textFailure)) {
        resetInputContext();
        return;
      }
      setTextError(errorMessage(textFailure, "文字发送失败。"));
    } finally {
      setTextSending(false);
    }
  }, [buildInputRequest, canControl, resetInputContext, showToast, textValue, cancelGesture]);

  const actClipboard = useCallback(async (action: MirrorClipboardRequest["action"]) => {
    const current = sessionRef.current;
    if (!current || !canUseClipboard() || clipboardBusy) return;
    cancelGesture();
    setClipboardBusy(true);
    try {
      await iosDrainRef.current;
      if (sessionRef.current?.sessionId !== current.sessionId) return;
      const next = await window.desktop.mirrorClipboard({ deviceKey: current.deviceKey, sessionId: current.sessionId, action });
      if (sessionRef.current?.sessionId !== current.sessionId) return;
      setStatus((previous) => previous ? { ...previous, clipboard: next } : previous);
      showToast(action === "copy" ? "手机文字已复制到电脑。" : action === "paste" ? "电脑文字已粘贴到手机。" : next.message);
    } catch (failure) {
      if (sessionRef.current?.sessionId === current.sessionId) showToast(errorMessage(failure, "剪贴板操作失败。"), "error");
    } finally { setClipboardBusy(false); }
  }, [clipboardBusy, cancelGesture, showToast, canUseClipboard]);

  const capture = useCallback(async () => {
    const current = sessionRef.current;
    const deviceKey = current?.deviceKey ?? null;
    if (!deviceKey) {
      showToast("请先连接手机。", "error");
      return;
    }
    capturingRef.current = true;
    setCapturing(true);
    try {
      /*
       * 不再截屏前拉一次设备列表：主进程会用缓存快照复核设备，sidecar 也会拒绝
       * 与当前 activeKey 不一致的截图请求；省掉一次 IPC 往返。
       */
      if (current?.deviceKind === "iphone") {
        /* iPhone 没有 adb：直接复制投屏画布的当前帧，分辨率等于当前投屏画质。 */
        const canvas = imgRef.current;
        if (!(canvas instanceof HTMLCanvasElement) || canvas.width === 0 || canvas.height === 0) {
          showToast("画面还没有准备好，请稍后再截屏。", "error");
          return;
        }
        let dataUrl: string;
        try {
          dataUrl = canvas.toDataURL("image/png");
        } catch {
          showToast("截屏失败，请重试。", "error");
          return;
        }
        const result = await window.desktop.copyMirrorFrame({ dataUrl });
        /* 投屏窗口的 iPhone 截图取自画布帧；iPhone 不能写相册，开启设置时明确提示而不伪造成功。 */
        const feedback = captureScreenFeedback(
          result.ok && preferences.screenshotToGallery
            ? captureGalleryUnsupported(CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE)
            : result,
        );
        showToast(feedback.message, feedback.tone === "error" ? "error" : "info");
        return;
      }
      const result = await window.desktop.captureScreen({
        deviceKey,
        saveToGallery: preferences.screenshotToGallery,
      });
      const feedback = captureScreenFeedback(result);
      showToast(feedback.message, feedback.tone === "error" ? "error" : "info");
    } catch (captureError) {
      showToast(errorMessage(captureError, "截屏失败。"), "error");
    } finally {
      capturingRef.current = false;
      setCapturing(false);
    }
  }, [preferences.screenshotToGallery, showToast]);

  const dismissCompletedRecording = useCallback(() => {
    if (recordingActionBusyRef.current !== null) {
      return;
    }
    const existing = completedRecordingRef.current;
    completedRecordingRef.current = null;
    setCompletedRecording(null);
    if (existing) {
      void window.desktop
        .discardMirrorRecording({ recordingId: existing.recordingId })
        .catch(() => undefined);
    }
  }, []);

  const toggleRecording = useCallback(async () => {
    if (recordingBusyRef.current) {
      return;
    }
    const current = sessionRef.current;
    if (!current) {
      showToast("请先连接手机并开启投屏。", "error");
      return;
    }
    if (recordingActiveRef.current) {
      recordingBusyRef.current = true;
      setRecordingBusy(true);
      try {
        const summary = await window.desktop.stopMirrorRecording({
          deviceKey: current.deviceKey,
          sessionId: current.sessionId,
        });
        handledAutoCompletedIdRef.current = summary.recordingId;
        recordingActiveRef.current = false;
        setRecordingActive(false);
        setRecordingStartedAt(null);
        completedRecordingRef.current = summary;
        setCompletedRecording(summary);
      } catch (stopError) {
        recordingActiveRef.current = false;
        setRecordingActive(false);
        setRecordingStartedAt(null);
        showToast(errorMessage(stopError, "结束录屏失败。"), "error");
      } finally {
        recordingBusyRef.current = false;
        setRecordingBusy(false);
      }
      return;
    }
    if (phaseRef.current !== "streaming") {
      showToast("请等待投屏画面就绪后再开始录屏。", "error");
      return;
    }
    recordingBusyRef.current = true;
    setRecordingBusy(true);
    completedRecordingRef.current = null;
    setCompletedRecording(null);
    try {
      const started = await window.desktop.startMirrorRecording({
        deviceKey: current.deviceKey,
        sessionId: current.sessionId,
      });
      const initialDuration = Math.max(0, started.durationMs);
      recordingActiveRef.current = true;
      setRecordingElapsedMs(initialDuration);
      setRecordingStartedAt(Date.now() - initialDuration);
      setRecordingActive(true);
      showToast("已开始录屏。");
    } catch (startRecError) {
      showToast(errorMessage(startRecError, "开始录屏失败。"), "error");
    } finally {
      recordingBusyRef.current = false;
      setRecordingBusy(false);
    }
  }, [showToast]);

  const copyCompletedRecording = useCallback(async () => {
    const target = completedRecordingRef.current;
    if (!target || recordingActionBusyRef.current !== null) {
      return;
    }
    recordingActionBusyRef.current = "copy";
    setRecordingActionBusy("copy");
    try {
      const result = await window.desktop.copyMirrorRecording({
        recordingId: target.recordingId,
      });
      if (result.ok) {
        showToast("录屏视频已复制到剪贴板。");
      } else {
        showToast("复制录屏失败，请重试。", "error");
      }
    } catch (copyError) {
      showToast(errorMessage(copyError, "复制录屏失败。"), "error");
    } finally {
      recordingActionBusyRef.current = null;
      setRecordingActionBusy(null);
    }
  }, [showToast]);

  const saveCompletedRecording = useCallback(async () => {
    const target = completedRecordingRef.current;
    if (!target || recordingActionBusyRef.current !== null) {
      return;
    }
    recordingActionBusyRef.current = "save";
    setRecordingActionBusy("save");
    try {
      const result = await window.desktop.saveMirrorRecording({
        recordingId: target.recordingId,
      });
      if (result.saved) {
        showToast("录屏文件已保存。");
      }
    } catch (saveError) {
      showToast(errorMessage(saveError, "保存录屏失败。"), "error");
    } finally {
      recordingActionBusyRef.current = null;
      setRecordingActionBusy(null);
    }
  }, [showToast]);

  const canAcceptApk = useCallback(
    () => sessionRef.current?.deviceKind === "android" && phaseRef.current === "streaming",
    [],
  );

  const handleApkDragEnter = useCallback(
    (event: ReactDragEvent<HTMLDivElement>) => {
      if (!event.dataTransfer?.types.includes("Files")) {
        return;
      }
      event.preventDefault();
      apkDragDepthRef.current += 1;
      /* 不能安装时也显示覆盖层：用中文文案说明原因，比拖进来毫无反馈更好理解。 */
      setApkDragging(true);
    },
    [],
  );

  const handleApkDragOver = useCallback(
    (event: ReactDragEvent<HTMLDivElement>) => {
      if (!event.dataTransfer?.types.includes("Files")) {
        return;
      }
      event.preventDefault();
      event.dataTransfer.dropEffect = canAcceptApk() ? "copy" : "none";
    },
    [canAcceptApk],
  );

  const handleApkDragLeave = useCallback((event: ReactDragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer?.types.includes("Files")) {
      return;
    }
    apkDragDepthRef.current = Math.max(0, apkDragDepthRef.current - 1);
    if (apkDragDepthRef.current === 0) {
      setApkDragging(false);
    }
  }, []);

  /* 拖入 APK 安装：目标在 drop 时固定为当前投屏设备，安装结果由主进程 apk 事件回填。 */
  const handleApkDrop = useCallback(
    (event: ReactDragEvent<HTMLDivElement>) => {
      event.preventDefault();
      apkDragDepthRef.current = 0;
      setApkDragging(false);
      const current = sessionRef.current;
      const files = Array.from(event.dataTransfer?.files ?? []);
      /* 设备、连接状态、文件数量与扩展名的判定集中在 mirror-ui，拖入提示与松手提示保持一致。 */
      const decision = apkDropDecision({
        deviceKind: current?.deviceKind ?? null,
        streaming: phaseRef.current === "streaming",
        fileCount: files.length,
        fileName: files.length === 1 ? files[0].name : null,
      });
      if (!decision.accept) {
        showToast(decision.message, "error");
        return;
      }
      if (!current) {
        return;
      }
      const file = files[0];
      const path = window.desktop.getDroppedFilePath(file);
      if (!path) {
        showToast("无法读取拖入的 APK 文件路径。", "error");
        return;
      }
      setApkInstalling(true);
      void window.desktop
        .installApk({ deviceKey: current.deviceKey, path })
        .then((result) => {
          if (!result.started) {
            setApkInstalling(false);
            showToast("已有 APK 正在安装，请稍候。", "error");
          }
        })
        .catch((apkError: unknown) => {
          setApkInstalling(false);
          showToast(errorMessage(apkError, "安装 APK 失败，请重试。"), "error");
        });
    },
    [showToast],
  );

  useEffect(
    () =>
      window.desktop.onApkEvent((event) => {
        if (event.status === "installing") {
          setApkInstalling(true);
          return;
        }
        setApkInstalling(false);
        if (event.status === "succeeded") {
          showToast("APK 已安装。");
        } else {
          showToast(event.error ?? "APK 安装失败。", "error");
        }
      }),
    [showToast],
  );

  const handleKey = useCallback(
    (key: MirrorKey) => {
      void sendInput({ type: "key", key });
    },
    [sendInput],
  );

  const handleRotate = useCallback(() => {
    void sendInput({ type: "rotate" });
    // 旋转后 sidecar 会重建采集，画面尺寸随后才变化。2 秒的常规轮询
    // 会让窗口短暂停留在旧方向；这里在旋转后短时间内加速取状态，
    // 主进程一收到新的宽高就会重算窗口尺寸。
    if (rotateWatchRef.current !== null) {
      window.clearInterval(rotateWatchRef.current);
    }
    const deadline = performance.now() + 8000;
    rotateWatchRef.current = window.setInterval(() => {
      if (rotateWatchRef.current === null) {
        return;
      }
      if (performance.now() >= deadline) {
        window.clearInterval(rotateWatchRef.current);
        rotateWatchRef.current = null;
        return;
      }
      void refreshStatus();
    }, 400);
  }, [refreshStatus, sendInput]);

  const handleImageLoad = useCallback(() => {
    // 首帧只在第一次真正绘制时记录；H.264 与 MJPEG 两个通道都走这里。
    if (firstFrameMsRef.current === null && streamStartedAtRef.current > 0) {
      firstFrameMsRef.current = performance.now() - streamStartedAtRef.current;
    }
    if (
      phaseRef.current === "connecting" ||
      phaseRef.current === "starting"
    ) {
      setError(null);
      changePhase("streaming");
    }
  }, [changePhase]);

  /**
   * 画面通道中断（MJPEG <img> 与 H.264 canvas 共用）：已经出过画面就直接退出投屏，
   * 不再停在「请重新连接」的错误页；连接阶段仍保留错误页让用户重试。
   */
  const handleStreamFailure = useCallback(
    (message: string, reason: string) => {
      if (closingRef.current) {
        return;
      }
      if (phaseRef.current === "streaming") {
        // 已经出过画面后画面流中断：按用户要求直接退出投屏，不留在错误页。
        closeForDeviceLoss(reason);
        return;
      }
      if (phaseRef.current === "connecting") {
        fail(message, true);
      }
    },
    [closeForDeviceLoss, fail],
  );

  const handleImageError = useCallback(() => {
    handleStreamFailure("无法接收投屏画面，请重新连接。", "image-error");
  }, [handleStreamFailure]);

  // 探针必须早于 playH264 安装：playH264 在首个 await 之前同步创建解码器。
  useLayoutEffect(() => {
    if (session?.transport !== "h264") return;
    const uninstall = installDecodeLatencyProbe((ms) => {
      renderWindowRef.current?.noteDecode(ms);
    });
    return () => {
      uninstall?.();
    };
  }, [session]);

  useEffect(() => {
    const canvas = imgRef.current;
    if (session?.transport !== "h264" || !(canvas instanceof HTMLCanvasElement)) return;
    return playH264(canvas, session.url, {
      ready: handleImageLoad,
      error: (message) => handleStreamFailure(message, "stream-ended"),
      stats: (next) => {
        perfRef.current?.feedVideoStats(next);
        const previous = lastDisplayedRef.current;
        lastDisplayedRef.current = next.displayed;
        // H.264 每帧 stats 只在 displayed 增长时回调，这里按增量补齐渲染帧数。
        perfRef.current?.noteFrame(Math.max(0, next.displayed - previous));
        renderWindowRef.current?.noteFrame(Math.max(0, next.displayed - previous));
        const previousDropped = lastDroppedRef.current;
        lastDroppedRef.current = next.dropped;
        renderWindowRef.current?.noteDrop(Math.max(0, next.dropped - previousDropped));
      },
    }, session.quality);
  }, [session, handleImageLoad, handleStreamFailure]);

  // iPhone 音轨晚到时单独连接，不改视频会话也不重建画布。
  const audioUrl = mirrorAudioUrl(session, status);
  useEffect(() => {
    if (!audioUrl) return;
    const handle = playPcmAudio(audioUrl, {
      muted: audioMutedRef.current,
      onError: () => {
        showToast("手机声音播放失败，画面不受影响；重新打开投屏可恢复声音。", "error");
      },
      onEnded: () => {
        showToast("手机声音已断开，画面不受影响；重新打开投屏可恢复声音。", "error");
      },
    });
    audioRef.current = handle;
    return () => {
      handle.stop();
      if (audioRef.current === handle) audioRef.current = null;
    };
  }, [audioUrl, showToast]);

  // 静音只调增益、不打断音频流；状态写回 localStorage 供下次投屏沿用。
  useEffect(() => {
    audioMutedRef.current = audioMuted;
    audioRef.current?.setMuted(audioMuted);
    try {
      window.localStorage.setItem("pmd.mirror.audioMuted", audioMuted ? "true" : "false");
    } catch {
      // 存储失败只影响下次是否沿用静音，不影响本次播放。
    }
  }, [audioMuted]);

  // 渲染层性能采样：会话/画质切换时重启窗口，窗口结束冲掉最后一行。
  useEffect(() => {
    if (!session) return;
    const transport = session.transport ?? "mjpeg";
    const sampler = installMirrorPerf();
    perfRef.current = sampler;
    lastDisplayedRef.current = 0;
    lastDroppedRef.current = 0;
    // 未声明 transport 的会话走 MJPEG <img> 路径，按 mjpeg 统计。
    sampler.start(transport);

    // 每 5 秒聚合一次实际显示帧率、掉帧与解码耗时；只在投屏中且有画面时上报。
    const renderWindow = new MirrorRenderWindow(transport, performance.now());
    renderWindowRef.current = renderWindow;
    const report = (): void => {
      if (phaseRef.current !== "streaming") {
        // 连接/错误阶段丢弃本窗口并重置起点，恢复后的 fps 不会被停顿时长摊薄。
        renderWindow.flush(performance.now(), { width: 0, height: 0 });
        return;
      }
      const node = imgRef.current;
      let width = 0;
      let height = 0;
      if (node instanceof HTMLCanvasElement) {
        width = node.width;
        height = node.height;
      } else if (node instanceof HTMLImageElement) {
        width = node.naturalWidth;
        height = node.naturalHeight;
      }
      if (width <= 0 || height <= 0) {
        width = session.width ?? 0;
        height = session.height ?? 0;
      }
      const stats = renderWindow.flush(performance.now(), {
        firstFrameMs: firstFrameMsRef.current,
        width,
        height,
      });
      if (stats) {
        void window.desktop.logMirrorRenderStats(stats).catch(() => undefined);
      }
    };
    const reportTimer = window.setInterval(report, MIRROR_RENDER_WINDOW_MS);
    return () => {
      window.clearInterval(reportTimer);
      sampler.stop();
      if (renderWindowRef.current === renderWindow) renderWindowRef.current = null;
      if (perfRef.current === sampler) perfRef.current = null;
    };
  }, [session]);

  const normalizePoint = (
    clientX: number,
    clientY: number,
    clampToEdge: boolean,
  ): NormalizedPoint | null => {
    const node = imgRef.current;
    if (!node) {
      return null;
    }
    const rect = node.getBoundingClientRect();
    const contentWidth = node.clientWidth;
    const contentHeight = node.clientHeight;
    if (contentWidth <= 0 || contentHeight <= 0) {
      return null;
    }
    const borderX = Math.max(0, (rect.width - contentWidth) / 2);
    const borderY = Math.max(0, (rect.height - contentHeight) / 2);
    const contentLeft = rect.left + borderX;
    const contentTop = rect.top + borderY;
    let x = (clientX - contentLeft) / contentWidth;
    let y = (clientY - contentTop) / contentHeight;

    const naturalWidth = node instanceof HTMLCanvasElement ? node.width : node.naturalWidth;
    const naturalHeight = node instanceof HTMLCanvasElement ? node.height : node.naturalHeight;
    if (naturalWidth > 0 && naturalHeight > 0) {
      const mediaRatio = naturalWidth / naturalHeight;
      const boxRatio = contentWidth / contentHeight;
      if (mediaRatio > boxRatio) {
        const renderedHeight = contentWidth / mediaRatio;
        const offsetY = (contentHeight - renderedHeight) / 2;
        y = (clientY - contentTop - offsetY) / renderedHeight;
      } else if (mediaRatio < boxRatio) {
        const renderedWidth = contentHeight * mediaRatio;
        const offsetX = (contentWidth - renderedWidth) / 2;
        x = (clientX - contentLeft - offsetX) / renderedWidth;
      }
    }

    if (!clampToEdge && (x < 0 || x > 1 || y < 0 || y > 1)) {
      return null;
    }
    return { x: clamp(x, 0, 1), y: clamp(y, 0, 1) };
  };

  const handlePointerDown = (event: ReactPointerEvent<HTMLImageElement | HTMLCanvasElement>) => {
    if (!canControl() || !event.isPrimary || event.button !== 0) {
      return;
    }
    const point = normalizePoint(event.clientX, event.clientY, false);
    if (!point) {
      return;
    }
    cancelGesture();
    event.currentTarget.focus();
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* 指针可能已经释放。 */
    }
    const pointerId = event.pointerId;
    const startedAt = performance.now();
    const edgeBack = sessionRef.current?.deviceKind === "android"
      ? androidEdgeBackStart(point.x, point.y, startedAt)
      : null;
    const gesture: GestureStart = {
      pointerId,
      startClientX: event.clientX,
      startClientY: event.clientY,
      fromX: point.x,
      fromY: point.y,
      startedAt,
      lastClientX: event.clientX,
      lastClientY: event.clientY,
      lastX: point.x,
      lastY: point.y,
      lastSentAt: 0,
      dragging: false,
      longPressSent: false,
      edgeBack,
    };
    gestureRef.current = gesture;
    if (continuousInput(sessionRef.current)) {
      sendIOSTouch("down", point.x, point.y);
      event.preventDefault();
      return;
    }
    longPressTimerRef.current = window.setTimeout(() => {
      longPressTimerRef.current = null;
      const current = gestureRef.current;
      if (
        !current ||
        current.pointerId !== pointerId ||
        current.dragging ||
        current.longPressSent ||
        !canControl()
      ) {
        return;
      }
      const elapsed = performance.now() - current.startedAt;
      if (elapsed < LONG_PRESS_MS) {
        return;
      }
      const distance = Math.hypot(
        current.lastClientX - current.startClientX,
        current.lastClientY - current.startClientY,
      );
      if (distance >= TAP_THRESHOLD_PX) {
        return;
      }
      current.longPressSent = true;
      void sendInput({
        type: "long_press",
        x: current.fromX,
        y: current.fromY,
        // Android 的长按判定约 500ms；命令按住时长至少 600ms，避免卡在边界。
        durationMs: Math.round(
          clamp(
            Math.max(elapsed, LONG_PRESS_MIN_DURATION_MS),
            LONG_PRESS_MS,
            LONG_PRESS_MAX_MS,
          ),
        ),
      });
    }, LONG_PRESS_MS);
    event.preventDefault();
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLImageElement | HTMLCanvasElement>) => {
    const gesture = gestureRef.current;
    if (
      !gesture ||
      gesture.pointerId !== event.pointerId ||
      gesture.longPressSent
    ) {
      return;
    }
    gesture.lastClientX = event.clientX;
    gesture.lastClientY = event.clientY;
    if (!canControl()) {
      cancelGesture();
      return;
    }
    if (continuousInput(sessionRef.current)) {
      const point = normalizePoint(event.clientX, event.clientY, true);
      if (!point) return;
      gesture.lastX = point.x;
      gesture.lastY = point.y;
      if (performance.now() - gesture.lastSentAt >= 16) {
        gesture.lastSentAt = performance.now();
        sendIOSTouch("move", point.x, point.y);
      }
      event.preventDefault();
      return;
    }
    if (!gesture.dragging) {
      const distance = Math.hypot(
        event.clientX - gesture.startClientX,
        event.clientY - gesture.startClientY,
      );
      if (distance < TAP_THRESHOLD_PX) {
        return;
      }
      gesture.dragging = true;
      clearLongPressTimer();
      gesture.lastX = gesture.fromX;
      gesture.lastY = gesture.fromY;
      gesture.lastSentAt = 0;
    }
    const point = normalizePoint(event.clientX, event.clientY, true);
    if (!point) {
      return;
    }
    event.preventDefault();
    const now = performance.now();
    const isFirstSegment = gesture.lastSentAt === 0;
    if (
      !isFirstSegment &&
      now - gesture.lastSentAt < DRAG_THROTTLE_MS
    ) {
      return;
    }
    if (dragInFlightRef.current) {
      return;
    }
    if (
      Math.abs(point.x - gesture.lastX) + Math.abs(point.y - gesture.lastY) <
      0.0005
    ) {
      return;
    }
    const durationMs = isFirstSegment
      ? DRAG_MIN_DURATION_MS
      : Math.round(
          clamp(
            now - gesture.lastSentAt,
            DRAG_MIN_DURATION_MS,
            DRAG_MAX_DURATION_MS,
          ),
        );
    const fromX = gesture.lastX;
    const fromY = gesture.lastY;
    gesture.lastX = point.x;
    gesture.lastY = point.y;
    gesture.lastSentAt = now;
    sendDragSegment(fromX, fromY, point.x, point.y, durationMs);
  };

  const handlePointerUp = (event: ReactPointerEvent<HTMLImageElement | HTMLCanvasElement>) => {
    const gesture = gestureRef.current;
    if (!gesture || gesture.pointerId !== event.pointerId) {
      return;
    }
    gestureRef.current = null;
    clearLongPressTimer();
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      /* 指针可能已经释放。 */
    }
    if (!canControl()) {
      dragTokenRef.current += 1;
      dragInFlightRef.current = false;
      return;
    }
    const point = normalizePoint(event.clientX, event.clientY, true);
    const now = performance.now();
    if (
      point &&
      gesture.edgeBack &&
      !gesture.longPressSent &&
      androidEdgeBackTriggered(gesture.edgeBack, point.x, point.y, now)
    ) {
      if (continuousInput(sessionRef.current)) {
        void sendInput({ type: "touch", action: "cancel", x: point.x, y: point.y });
      }
      void sendInput({ type: "key", key: "back" });
      event.preventDefault();
      return;
    }
    if (continuousInput(sessionRef.current)) {
      sendIOSTouch("up", point?.x ?? gesture.lastX, point?.y ?? gesture.lastY);
      event.preventDefault();
      return;
    }
    if (!point) {
      return;
    }
    if (gesture.longPressSent) {
      event.preventDefault();
      return;
    }
    if (gesture.dragging) {
      if (
        Math.abs(point.x - gesture.lastX) + Math.abs(point.y - gesture.lastY) >=
        0.0005
      ) {
        const durationMs =
          gesture.lastSentAt === 0
            ? DRAG_MIN_DURATION_MS
            : Math.round(
                clamp(
                  now - gesture.lastSentAt,
                  DRAG_MIN_DURATION_MS,
                  DRAG_MAX_DURATION_MS,
                ),
              );
        sendDragSegment(
          gesture.lastX,
          gesture.lastY,
          point.x,
          point.y,
          durationMs,
        );
      }
      event.preventDefault();
      return;
    }
    const distance = Math.hypot(
      event.clientX - gesture.startClientX,
      event.clientY - gesture.startClientY,
    );
    if (distance < TAP_THRESHOLD_PX) {
      const elapsed = now - gesture.startedAt;
      if (elapsed >= LONG_PRESS_MS) {
        void sendInput({
          type: "long_press",
          x: gesture.fromX,
          y: gesture.fromY,
          durationMs: Math.round(
            clamp(
              Math.max(elapsed, LONG_PRESS_MIN_DURATION_MS),
              LONG_PRESS_MS,
              LONG_PRESS_MAX_MS,
            ),
          ),
        });
      } else {
        void sendInput({ type: "tap", x: point.x, y: point.y });
      }
    } else {
      const durationMs = Math.round(
        clamp(now - gesture.startedAt, 40, 2000),
      );
      void sendInput({
        type: "swipe",
        fromX: gesture.fromX,
        fromY: gesture.fromY,
        toX: point.x,
        toY: point.y,
        durationMs,
      });
    }
    event.preventDefault();
  };

  const handlePointerCancel = () => {
    cancelGesture();
  };

  const handleTextKeyDown = (
    event: ReactKeyboardEvent<HTMLInputElement>,
  ) => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !isCompositionKeyEvent(event.nativeEvent.isComposing, event.nativeEvent.keyCode)
    ) {
      event.preventDefault();
      if (textValue.length > 0 && !textSending) {
        void submitText();
      }
    }
  };

  useEffect(() => {
    document.body.dataset.panel = "mirror";
    return () => {
      document.body.dataset.panel = "";
    };
  }, []);

  // macOS 的 hiddenInset 红绿灯需要顶栏留白；平台信息与主窗口一致，
  // 由 environment() 异步取回后写到 body，避免投屏窗口标题与红绿灯重叠。
  useEffect(() => {
    let cancelled = false;
    void window.desktop
      .environment()
      .then((info) => {
        if (!cancelled) {
          document.body.dataset.platform = info.platform;
          setEnvironment(info);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    void start(false);
  }, [start]);

  useEffect(() => {
    void readWindowState();
  }, [readWindowState]);

  useEffect(() => {
    const onResize = () => {
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
      }
      resizeTimerRef.current = window.setTimeout(() => {
        resizeTimerRef.current = null;
        void readWindowState();
      }, 300);
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
        resizeTimerRef.current = null;
      }
    };
  }, [readWindowState]);

  useEffect(() => {
    if (keyboardOpen) {
      textInputRef.current?.focus();
    }
  }, [keyboardOpen]);

  useEffect(() => () => {
    if (rotateWatchRef.current !== null) {
      window.clearInterval(rotateWatchRef.current);
      rotateWatchRef.current = null;
    }
  }, []);

  useEffect(() => {
    // 入队成功后的 adb 失败只能由 sidecar 事件回报；只认当前会话，
    // 并对同一会话内两秒内重复的文案去重。
    const unsubscribe = window.desktop.onMirrorInputError(
      (event: MirrorInputErrorEvent) => {
        const current = sessionRef.current;
        if (
          current === null ||
          event.deviceKey !== current.deviceKey ||
          event.sessionId !== current.sessionId ||
          phaseRef.current !== "streaming"
        ) {
          return;
        }
        const now = Date.now();
        const last = lastInputErrorEventRef.current;
        if (
          last !== null &&
          last.sessionId === event.sessionId &&
          last.message === event.message &&
          now - last.at < INPUT_ERROR_DEDUPE_MS
        ) {
          return;
        }
        lastInputErrorEventRef.current = {
          sessionId: event.sessionId,
          message: event.message,
          at: now,
        };
        showToast(event.message, "error");
      },
    );
    return unsubscribe;
  }, [showToast]);

  const sessionControlPhase = status?.sessionId === session?.sessionId ? status?.control?.phase : undefined;
  const waitingForIosControl = environment?.platform === "darwin" && session?.deviceKind === "iphone" &&
    (sessionControlPhase === undefined || sessionControlPhase === "starting" || sessionControlPhase === "connecting");
  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshStatus();
    }, waitingForIosControl ? IOS_CONTROL_START_POLL_MS : STATUS_POLL_MS);
    void refreshStatus();
    return () => {
      window.clearInterval(timer);
    };
  }, [refreshStatus, waitingForIosControl]);

  // 剪贴板阻断（电脑剪贴板是图片/文件、超过 64 KB，或手机文字超过 64 KB）只在状态说明变化时
  // 提示一次：状态轮询每 2 秒拿到同一文案时不再重复弹；正常同步文案不打扰。
  const clipboardMessage = status?.clipboard?.message;
  useEffect(() => {
    if (typeof clipboardMessage !== "string" || clipboardMessage === lastClipboardMessageRef.current) return;
    lastClipboardMessageRef.current = clipboardMessage;
    if (isClipboardAttentionMessage(clipboardMessage)) showToast(clipboardMessage);
  }, [clipboardMessage, showToast]);

  const finishMirrorTopbarDrag = useCallback((pointerId?: number) => {
    const drag = mirrorTopbarDragRef.current;
    if (drag === null) return;
    if (pointerId !== undefined && pointerId !== drag.pointerId) return;
    mirrorTopbarDragRef.current = null;
    try {
      const bar = mirrorTopbarRef.current;
      if (bar !== null && bar.hasPointerCapture(drag.pointerId)) bar.releasePointerCapture(drag.pointerId);
    } catch {
      // 窗口失焦/关闭时指针捕获已由系统释放，无需再处理。
    }
    void window.desktop.endMirrorWindowDrag().catch(() => undefined);
  }, []);

  // 指针可能在窗口外抬起（系统把 mouseUp 发给按下的窗口）：window 级捕获监听 + 顶栏
  // setPointerCapture 双保险，确保抬笔、取消、失焦都立即结束拖动，不会拖尾。
  useEffect(() => {
    const onPointerEnd = (event: PointerEvent): void => finishMirrorTopbarDrag(event.pointerId);
    const onBlur = (): void => finishMirrorTopbarDrag();
    window.addEventListener("pointerup", onPointerEnd, true);
    window.addEventListener("pointercancel", onPointerEnd, true);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("pointerup", onPointerEnd, true);
      window.removeEventListener("pointercancel", onPointerEnd, true);
      window.removeEventListener("blur", onBlur);
      finishMirrorTopbarDrag();
    };
  }, [finishMirrorTopbarDrag]);

  const handleMirrorTopbarPointerDown = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    if (mirrorTopbarDragRef.current !== null) return;
    const platform = environment?.platform ?? document.body.dataset.platform;
    const target = event.target instanceof Element ? event.target : null;
    const interactive = target !== null
      && target.closest("button, a, input, select, textarea, [role='button'], [contenteditable]") !== null;
    if (!canStartMirrorWindowDrag({
      platform,
      fullscreen: windowStateRef.current.fullscreen,
      button: event.button,
      isPrimary: event.isPrimary,
      interactive,
    })) return;
    event.preventDefault();
    mirrorTopbarDragRef.current = { pointerId: event.pointerId };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      // 捕获失败仍由 window 级监听收尾，拖动本身不受影响。
    }
    void window.desktop.startMirrorWindowDrag()
      .then((started) => { if (!started) finishMirrorTopbarDrag(event.pointerId); })
      .catch(() => finishMirrorTopbarDrag(event.pointerId));
  }, [environment?.platform, finishMirrorTopbarDrag]);

  useEffect(() => {
    let disposed = false;
    const tick = async () => {
      if (
        disposed ||
        closingRef.current ||
        document.hidden ||
        deviceInFlightRef.current
      ) {
        return;
      }
      deviceInFlightRef.current = true;
      try {
        const snapshot = await window.desktop.listDevices();
        if (disposed || closingRef.current) {
          return;
        }
        const current = sessionRef.current;
        if (!current) {
          return;
        }
        const platform = environment?.platform ?? document.body.dataset.platform;
        const windowsIosSessionActive =
          platform === "win32" &&
          current.deviceKind === "iphone" &&
          (phaseRef.current === "connecting" ||
            (phaseRef.current === "streaming" && latestStatusRef.current?.active !== false));
        const rounds = nextDeviceLossRounds(
          deviceLostRoundsRef.current,
          snapshot,
          current.deviceKey,
          { windowsIosSessionActive },
        );
        deviceLostRoundsRef.current = rounds;
        if (rounds >= DEVICE_LOSS_CLOSE_ROUNDS) {
          closeForDeviceLoss("devices");
        }
      } catch {
        /* 设备轮询失败时保留现有画面，由状态轮询兜底。 */
      } finally {
        deviceInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, DEVICE_POLL_MS);
    void tick();
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [closeForDeviceLoss]);

  useEffect(() => {
    /* 与 canvas 共用 ref 的联合类型会让 addEventListener 退化成 EventListener；收窄到 HTMLElement 以保留 wheel 事件类型。 */
    const node: HTMLElement | null = imgRef.current;
    const deviceKind = sessionRef.current?.deviceKind ?? session?.deviceKind ?? null;
    if (!node || phase !== "streaming" || (deviceKind !== "android" && deviceKind !== "iphone")) {
      return;
    }
    /* macOS 适配触控板；Windows 连接 iPhone 时同样用连续触摸拖动承接鼠标滚轮滚动。 */
    const platform = environment?.platform ?? document.body.dataset.platform;
    const useTrackpad = preferences.trackpadScroll && platform === "darwin";
    const androidTrackpad = useTrackpad && deviceKind === "android";
    const iosTrackpad = useTrackpad && deviceKind === "iphone";
    const iosWheelScroll = deviceKind === "iphone" && (iosTrackpad || platform === "win32");
    const current = sessionRef.current;
    let disposed = false;

    const readViewport = (): TrackpadViewport => readPicture() ?? { width: 0, height: 0 };

    let scrollAnchor = { x: .5, y: .5 };
    const canDispatchWheel = () => !disposed && phaseRef.current === "streaming" &&
      !document.hidden && document.hasFocus() && !settingsOpen && !gestureRef.current && canControl();
    const androidScrcpy = isAndroidScrcpySession(session, status?.control);
    const pump = androidTrackpad
      ? new TrackpadScrollPump({
          transport: androidScrcpy ? "h264" : "mjpeg",
          now: () => performance.now(), viewport: readViewport,
          canSend: canDispatchWheel,
          send: (step, budgetMs) => sendInput({
            type: "scroll", ...step, ...scrollAnchor, ...(budgetMs === undefined ? {} : { budgetMs }),
          }, budgetMs),
          setTimer: (callback, delay) => window.setTimeout(callback, delay),
          clearTimer: (id) => window.clearTimeout(id),
        })
      : null;
    if (pump) trackpadPumpRef.current = pump;

    /** 画面在窗口里的实际显示区域（object-fit: contain 去掉留边）。 */
    const readPicture = (): { left: number; top: number; width: number; height: number } | null => {
      const rect = node.getBoundingClientRect();
      const contentWidth = node.clientWidth;
      const contentHeight = node.clientHeight;
      if (contentWidth <= 0 || contentHeight <= 0 || rect.width <= 0 || rect.height <= 0) return null;
      const borderX = Math.max(0, (rect.width - contentWidth) / 2);
      const borderY = Math.max(0, (rect.height - contentHeight) / 2);
      let left = rect.left + borderX;
      let top = rect.top + borderY;
      let width = contentWidth;
      let height = contentHeight;
      const naturalWidth = node instanceof HTMLCanvasElement
        ? node.width
        : node instanceof HTMLImageElement ? node.naturalWidth : 0;
      const naturalHeight = node instanceof HTMLCanvasElement
        ? node.height
        : node instanceof HTMLImageElement ? node.naturalHeight : 0;
      if (naturalWidth > 0 && naturalHeight > 0) {
        const mediaRatio = naturalWidth / naturalHeight;
        const boxRatio = contentWidth / contentHeight;
        if (mediaRatio > boxRatio) {
          height = contentWidth / mediaRatio;
          top += (contentHeight - height) / 2;
        } else if (mediaRatio < boxRatio) {
          width = contentHeight * mediaRatio;
          left += (contentWidth - width) / 2;
        }
      }
      return { left, top, width, height };
    };

    // 原生滚动：只有后端明确上报 CoreDevice nativeScroll 能力时才把原始 AppKit 位移
    // 交给设备；否则继续把触控板位移换算成合成触摸（旧行为）。
    const nativeIOSScrollActive = iosTrackpad && nativeIOSScrollSupported(deviceKind, status?.control);
    const iosScroll = iosWheelScroll
      ? new IOSScrollDrag({
          now: () => performance.now(),
          canSend: canDispatchWheel,
          send: (action, point) => {
            iosTouchSenderRef.current?.(action, point.x, point.y);
          },
          setTimer: (callback, delay) => window.setTimeout(callback, delay),
          clearTimer: (id) => window.clearTimeout(id),
        })
      : null;
    const iosTrackpadScroll: IOSScrollDrag | NativeIOSScroll | null = iosTrackpad
      ? nativeIOSScrollActive
        ? new NativeIOSScroll({
            now: () => performance.now(),
            canSend: canDispatchWheel,
            send: (nativeEvent) => {
              if (current?.sessionId === sessionRef.current?.sessionId) {
                // 原生滚动走普通输入队列，不经过 HID 触摸合成器。
                void sendInput(nativeEvent);
              }
            },
            setTimer: (callback, delay) => window.setTimeout(callback, delay),
            clearTimer: (id) => window.clearTimeout(id),
          })
        : new IOSScrollDrag({
            live: true,
            now: () => performance.now(),
            canSend: canDispatchWheel,
            send: (action, { x, y }, remainingMs, scrollFrom) => {
              if (current?.sessionId === sessionRef.current?.sessionId) {
                void sendInput({ type: "touch", action, x, y, scrollGesture: true, ...(scrollFrom ? { scrollFrom } : {}) }, remainingMs);
              }
            },
            setTimer: (callback, delay) => window.setTimeout(callback, delay),
            clearTimer: (id) => window.clearTimeout(id),
          })
      : null;
    const selectIOSScroll = (next: IOSScrollDrag | NativeIOSScroll | null) => {
      if (iosScrollRef.current === next) return;
      iosScrollRef.current?.clear(true);
      iosScrollRef.current = next;
    };

    const nativeEnabled = !settingsOpen && useTrackpad &&
      (androidScrcpy ||
        (deviceKind === "iphone" &&
          iosControlInputEnabled(preferences.iphoneMirrorControl, status?.control?.ready)));
    let nativeAndroidActive = false;
    let lastNativeIosSample = -Infinity;
    let momentumStartedAt = -Infinity;
    let momentumCutoff = false;
    const finishAndroidScroll = (finish: "end" | "cancel") => {
      const active = pump?.clear();
      const shouldRelease = active || nativeAndroidActive;
      nativeAndroidActive = false;
      if (shouldRelease && isAndroidScrcpySession(current, latestStatusRef.current?.control) && current?.sessionId === sessionRef.current?.sessionId) {
        void sendInput({ type: "scroll", deltaX: 0, deltaY: 0, finish });
      }
    };
    const cancelTrackpad = () => finishAndroidScroll("cancel");
    if (pump) cancelTrackpadRef.current = cancelTrackpad;
    let nativeWarned = false;
    let lastBounds: { x: number; y: number; width: number; height: number } | null = null;
    const syncNative = (enabled: boolean) => {
      if (platform !== "darwin" || !current) return;
      const rect = readPicture();
      if (rect) lastBounds = { x: rect.left, y: rect.top, width: rect.width, height: rect.height };
      if (!lastBounds) return;
      void window.desktop.setMirrorTrackpad({
        deviceKey: current.deviceKey, sessionId: current.sessionId, enabled,
        bounds: lastBounds,
      }).catch((failure) => {
        if (!disposed && enabled && !nativeWarned) {
          nativeWarned = true;
          showToast(errorMessage(failure, "原生触控板增强未加载。"), "error");
        }
      });
    };
    const unsubscribeNative = nativeEnabled ? window.desktop.onMirrorTrackpadSample((sample) => {
      if (disposed || !current || sample.sessionId !== current.sessionId ||
        current.sessionId !== sessionRef.current?.sessionId) return;
      if (sample.phase !== "update") {
        momentumStartedAt = -Infinity;
        momentumCutoff = false;
        if (nativeAndroidActive) finishAndroidScroll(sample.phase);
        lastNativeIosSample = -Infinity;
        iosTrackpadScroll?.finish(sample.phase === "cancel");
        return;
      }
      if (!canDispatchWheel()) return;
      const ageMs = Math.max(0, Date.now() - sample.capturedAtMs);
      if (ageMs >= TRACKPAD_LIVE_MAX_AGE_MS) return;
      const anchor = { x: sample.x, y: sample.y };
      const momentum = sample.momentum === true;
      if (iosTrackpadScroll instanceof NativeIOSScroll) {
        // DOM 滚轮方向位移不换算、不限幅：设备端自己完成滚动与惯性。
        selectIOSScroll(iosTrackpadScroll);
        iosTrackpadScroll.push(sample.deltaX, sample.deltaY, anchor, momentum);
        return;
      }
      let deltaX = sample.deltaX;
      let deltaY = sample.deltaY;
      if (momentum) {
        if (momentumCutoff) return;
        if (momentumStartedAt === -Infinity || sample.timestampMs < momentumStartedAt) {
          momentumStartedAt = sample.timestampMs;
        }
        const elapsed = Math.max(0, sample.timestampMs - momentumStartedAt);
        if (elapsed >= TRACKPAD_MOMENTUM_MAX_MS) {
          momentumCutoff = true;
          if (nativeAndroidActive) finishAndroidScroll("end");
          if (iosTrackpadScroll instanceof IOSScrollDrag) iosTrackpadScroll.finish(false);
          return;
        }
        const scale = momentumScrollScale(elapsed);
        deltaX *= scale;
        deltaY *= scale;
      } else {
        momentumStartedAt = -Infinity;
        momentumCutoff = false;
      }
      if (pump) {
        nativeAndroidActive = true;
        scrollAnchor = anchor;
        pump.push(deltaX, deltaY, { timestampMs: sample.timestampMs, ageMs, momentum });
      } else if (iosTrackpadScroll instanceof IOSScrollDrag) {
        const picture = lastBounds;
        if (!picture) return;
        selectIOSScroll(iosTrackpadScroll);
        const gain = momentum ? 1 : preciseScrollSpeedFactor(deltaX, deltaY, sample.timestampMs - lastNativeIosSample);
        lastNativeIosSample = sample.timestampMs;
        iosTrackpadScroll.push(gain * deltaX / picture.width, gain * deltaY / picture.height, anchor, ageMs);
      }
    }) : undefined;
    syncNative(nativeEnabled);
    const nativeResize = new ResizeObserver(() => syncNative(nativeEnabled));
    nativeResize.observe(node);

    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey || !canDispatchWheel()) return;
      if (deviceKind === "iphone") {
        /* iPhone 没有 scroll 注入：把滚轮折算成画面比例，累计成一次连续触摸拖动。 */
        if (!iosWheelScroll) return;
        const picture = readPicture();
        if (!picture || event.clientX < picture.left || event.clientX >= picture.left + picture.width ||
          event.clientY < picture.top || event.clientY >= picture.top + picture.height) return;
        event.preventDefault();
        const pixelX = wheelDeltaCss(event.deltaX, event.deltaMode, picture.height);
        const pixelY = wheelDeltaCss(event.deltaY, event.deltaMode, picture.height);
        selectIOSScroll(iosScroll);
        iosScroll?.push(
          pixelX / picture.width,
          pixelY / picture.height,
          {
            x: clamp((event.clientX - picture.left) / picture.width, 0, 1),
            y: clamp((event.clientY - picture.top) / picture.height, 0, 1),
          },
        );
        return;
      }
      event.preventDefault();
      if (!useTrackpad) {
        if (event.deltaY === 0) {
          return;
        }
        const state = wheelRef.current;
        state.deltaY = clamp(
          state.deltaY + event.deltaY / WHEEL_STEP_PX,
          -4,
          4,
        );
        if (state.timer !== null) {
          return;
        }
        state.timer = window.setTimeout(() => {
          state.timer = null;
          const deltaY = state.deltaY;
          state.deltaY = 0;
          if (phaseRef.current !== "streaming") {
            return;
          }
          void sendInput({
            type: "scroll",
            deltaX: 0,
            deltaY: Math.round(clamp(deltaY, -1, 1) * 1000) / 1000,
          });
        }, WHEEL_FLUSH_MS);
        return;
      }
      const viewport = readViewport();
      if (viewport.width <= 0 || viewport.height <= 0) {
        return;
      }
      const point = normalizePoint(event.clientX, event.clientY, false);
      if (!point) return;
      if (nativeAndroidActive) finishAndroidScroll("cancel");
      scrollAnchor = point;
      pump?.push(
        wheelDeltaCss(event.deltaX, event.deltaMode, viewport.height),
        wheelDeltaCss(event.deltaY, event.deltaMode, viewport.height),
      );
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      disposed = true;
      nativeResize.disconnect();
      unsubscribeNative?.();
      syncNative(false);
      node.removeEventListener("wheel", onWheel);
      if (wheelRef.current.timer !== null) {
        window.clearTimeout(wheelRef.current.timer);
        wheelRef.current.timer = null;
      }
      wheelRef.current.deltaY = 0;
      cancelTrackpad();
      if (cancelTrackpadRef.current === cancelTrackpad) cancelTrackpadRef.current = null;
      pump?.dispose();
      if (pump && trackpadPumpRef.current === pump) trackpadPumpRef.current = null;
      iosScroll?.dispose();
      iosTrackpadScroll?.dispose();
      if (iosScrollRef.current === iosScroll || iosScrollRef.current === iosTrackpadScroll) iosScrollRef.current = null;
    };
  }, [canControl, environment?.platform, phase, preferences.iphoneMirrorControl, preferences.trackpadScroll, sendInput, session?.controlTransport, session?.deviceKind, session?.sessionId, session?.transport, settingsOpen, showToast, status?.control?.ready, status?.control?.nativeScroll, status?.control?.transport, status?.width, status?.height]);

  useEffect(() => {
    const onClipboardKey = (event: KeyboardEvent) => {
      const current = sessionRef.current;
      if (
        event.defaultPrevented ||
        settingsOpen ||
        automationDialogOpenRef.current ||
        matchesScreenshotShortcut(event, preferences.screenshotShortcut) ||
        !canControl() ||
        !canUseClipboard() ||
        !current ||
        event.isComposing ||
        event.keyCode === 229
      ) return;
      if (
        event.target instanceof HTMLElement &&
        event.target.closest(
          "input, textarea, button, [contenteditable=true], .mirror-automation-panel, .console-dialog-scrim",
        )
      ) return;
      if (event.ctrlKey || event.metaKey) {
        const key = event.key.toLowerCase();
        if (key === "v" || key === "c") {
          event.preventDefault();
          void actClipboard(key === "v" ? "paste" : "copy");
        } else if (key === "a") {
          event.preventDefault();
          void sendInput({ type: "key", key: "select_all" });
        }
      } else if (event.key === "Backspace" || event.key === "Enter") {
        event.preventDefault();
        void sendInput({ type: "key", key: event.key === "Enter" ? "enter" : "delete" });
      }
    };
    window.addEventListener("keydown", onClipboardKey);
    return () => window.removeEventListener("keydown", onClipboardKey);
  }, [actClipboard, canControl, canUseClipboard, preferences.screenshotShortcut, sendInput, settingsOpen]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }
      if (event.key !== "Escape") {
        const action = mirrorCaptureShortcut({
          event,
          screenshotShortcut: preferences.screenshotShortcut,
          dialogOpen: settingsOpen || automationDialogOpenRef.current,
          editableTarget: isEditableShortcutTarget(event.target),
          deviceKind: sessionRef.current?.deviceKind ?? null,
          capturing: capturingRef.current,
        });
        if (action === "capture") {
          event.preventDefault();
          void capture();
        } else if (action === "unsupported") {
          /* 鸿蒙与 WPD 没有对应能力：明确说明，避免快捷键像失灵。 */
          showToast("截屏到剪贴板目前仅支持 Android 与 iPhone 设备。");
        }
        return;
      }
      // 共窗面板的关闭确认框自行处理 Esc（取消确认）；不能让投屏同时执行返回/退出全屏。
      if (automationDialogOpenRef.current) {
        return;
      }
      // 焦点在面板内且未打开设置页时，由面板自己用 Esc 收起（不触发 Android 返回）；
      // 焦点在关闭确认框内时由对话框自己用 Esc 取消确认。
      if (!settingsOpen && event.target instanceof HTMLElement) {
        const inAutomationPanel = event.target.closest(".mirror-automation-panel") !== null;
        const inConfirmDialog = event.target.closest(".console-dialog-scrim") !== null;
        if (inAutomationPanel || inConfirmDialog) return;
      }
      event.preventDefault();
      if (settingsOpen) {
        setSettingsOpen(false);
        return;
      }
      if (keyboardOpenRef.current) {
        closeKeyboard();
        return;
      }
      if (completedRecordingRef.current !== null) {
        dismissCompletedRecording();
        return;
      }
      const expectation = fullscreenExpectationRef.current;
      const isFullscreen =
        expectation && Date.now() < expectation.until
          ? expectation.value
          : windowStateRef.current.fullscreen;
      if (isFullscreen) {
        void setFullscreen(false);
        return;
      }
      const escapeAction = mirrorEscapeAction(sessionRef.current?.deviceKind ?? null);
      if (escapeAction === "close") {
        closeWindow();
        return;
      }
      if (!canControl()) {
        showToast("投屏控制尚未连接，暂时无法返回。");
        return;
      }
      if (escapeAction === "android-back") {
        void sendInput({ type: "key", key: "back" });
      } else {
        // iPhone 没有全局返回键，用系统支持的左边缘返回手势。
        void sendInput({
          type: "swipe",
          fromX: 0.01,
          fromY: 0.5,
          toX: 0.38,
          toY: 0.5,
          durationMs: 220,
        });
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [canControl, capture, closeKeyboard, closeWindow, dismissCompletedRecording, preferences.screenshotShortcut, sendInput, setFullscreen, settingsOpen, showToast]);

  useEffect(() => {
    const onWindowBlur = () => {
      cancelGesture();
    };
    const onVisibilityChange = () => {
      if (document.hidden) {
        cancelGesture();
      }
    };
    window.addEventListener("blur", onWindowBlur);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.removeEventListener("blur", onWindowBlur);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [cancelGesture]);

  useEffect(() => {
    return () => {
      teardownRef.current = true;
      closingRef.current = true;
      startedRef.current = false;
      cancelGesture();
      if (wheelRef.current.timer !== null) {
        window.clearTimeout(wheelRef.current.timer);
        wheelRef.current.timer = null;
      }
      trackpadPumpRef.current?.dispose();
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = null;
      }
      if (resizeTimerRef.current !== null) {
        window.clearTimeout(resizeTimerRef.current);
        resizeTimerRef.current = null;
      }
      for (const timer of windowSyncTimersRef.current) {
        window.clearTimeout(timer);
      }
      windowSyncTimersRef.current = [];
      try {
        void window.desktop.stopMirror().catch(() => undefined);
      } catch {
        /* 窗口销毁阶段忽略。 */
      }
    };
  }, [cancelGesture]);

  const busy = phase === "starting" || phase === "connecting";
  const controlsEnabled = !controlBusy && phase === "streaming" &&
    ((session?.deviceKind === "android" && status?.control?.ready !== false) ||
      (session?.deviceKind === "iphone" &&
        iosControlInputEnabled(preferences.iphoneMirrorControl, status?.control?.ready)));
  const controlsHint = mirrorControlsHint({
    hasSession: session !== null,
    deviceKind: session?.deviceKind ?? null,
    platform: environment?.platform ?? (typeof document !== "undefined" ? document.body.dataset.platform : null),
    iphoneControlEnabled: preferences.iphoneMirrorControl,
    controlSupported: status?.control?.supported,
    controlPhase: status?.control?.phase,
    controlMessage: status?.control?.message,
  });
  const deviceLabel =
    session?.deviceName ?? deviceName ?? status?.deviceName ?? "当前设备";
  const overlayLabel =
    phase === "connecting" ? "正在接收画面…" : startingLabel;
  /* 拖入覆盖层文案与可安装状态：不可安装时也说明原因。 */
  const apkBanner = apkDragBanner({
    deviceKind: session?.deviceKind ?? null,
    streaming: phase === "streaming",
    deviceLabel,
  });
  const recordingDurationText = formatMirrorRecordingDuration(recordingElapsedMs);
  const completedAutoStopNote = completedRecording
    ? mirrorRecordingAutoStopMessage(completedRecording.autoStopReason)
    : null;
  const iosPrepareNeeded =
    session?.deviceKind === "iphone" && phase === "streaming" && status?.control?.needsPreparation === true;
  const iosPrepareDismissed =
    session?.sessionId !== undefined && iosPrepareDismissedSession === session.sessionId;
  const iosPrepareRecovery = shouldShowIosPrepareRecovery({
    deviceKind: session?.deviceKind ?? null,
    phase,
    controlNeedsPreparation: status?.control?.needsPreparation,
    sessionId: session?.sessionId ?? null,
    dismissedSessionId: iosPrepareDismissedSession,
  });
  const showIosPrepareBanner =
    session !== null && !iosPrepareDismissed && (iosPrepareInProgress || iosPrepareRecovery);
  const iosPrepareStage =
    iosPrepareInProgress && status?.control?.phase !== "error"
      ? (status?.control?.message?.trim() ?? "")
      : "";

  return (
    <div
      className="mirror-shell"
      data-fullscreen={windowState.fullscreen ? "true" : "false"}
      data-automation-open={automationPanelOpen ? "true" : "false"}
      onDragEnter={handleApkDragEnter}
      onDragOver={handleApkDragOver}
      onDragLeave={handleApkDragLeave}
      onDrop={handleApkDrop}
    >
      <header
        className="mirror-topbar"
        ref={mirrorTopbarRef}
        onPointerDown={handleMirrorTopbarPointerDown}
        onLostPointerCapture={() => finishMirrorTopbarDrag()}
      >
        <div className="mirror-brand">
          <span className="mirror-brand-mark" aria-hidden="true">
            <CastIcon />
          </span>
          <span className="mirror-brand-title">投屏</span>
        </div>
        {environment?.platform === "win32" && session?.deviceKind === "iphone" && phase === "streaming" ? (
          <span className="mirror-ios-control" role="status" title={controlsHint}>
            {windowsIphoneControlLabel(preferences.iphoneMirrorControl, status?.control ?? undefined)}
          </span>
        ) : null}
        {recordingActive ? (
          <button
            type="button"
            className="mirror-rec-pill"
            disabled={recordingBusy}
            title="正在录屏，点击停止"
            aria-label={`正在录屏 ${recordingDurationText}，点击停止`}
            onClick={() => {
              void toggleRecording();
            }}
          >
            <span className="mirror-rec-dot" aria-hidden="true" />
            <span className="mirror-rec-time">{recordingDurationText}</span>
          </button>
        ) : null}
        <span className="mirror-topbar-spacer" />
        <div className="mirror-window-actions">
          <button
            type="button"
            className="mirror-window-button"
            title={dockCollapsed ? "展开操作栏" : "收起操作栏"}
            aria-label={dockCollapsed ? "展开操作栏" : "收起操作栏"}
            aria-pressed={dockCollapsed}
            onClick={() => setDockCollapsed((current) => !current)}
          >
            {dockCollapsed ? <ExpandDockIcon /> : <CollapseDockIcon />}
          </button>
          {/* 全屏属于窗口操作：与关闭同放右上角，不再占 Dock 的按钮位。 */}
          <button
            type="button"
            className="mirror-window-button"
            title={windowState.fullscreen ? "退出全屏" : "全屏"}
            aria-label={windowState.fullscreen ? "退出全屏" : "全屏"}
            aria-pressed={windowState.fullscreen}
            onClick={() => {
              void toggleFullscreen();
            }}
          >
            {windowState.fullscreen ? <ExitFullscreenIcon /> : <FullscreenIcon />}
          </button>
          <button
            type="button"
            className="mirror-window-button"
            title="关闭投屏"
            aria-label="关闭投屏"
            onClick={closeWindow}
          >
            <CloseIcon />
          </button>
        </div>
      </header>

      {showIosPrepareBanner ? (
        <section
          className="mirror-prepare-banner"
          role="region"
          aria-label="iPhone 控制需要开发者镜像"
        >
          <div className="mirror-prepare-copy">
            <p className="mirror-prepare-title">
              {iosPrepareInProgress ? "正在准备开发者镜像…" : "画面正常，操作手机还需要开发者镜像"}
            </p>
            <p className="mirror-prepare-text">
              {iosPrepareInProgress
                ? (iosPrepareStage ? iosPrepareStage + " " : "") +
                  "请保持 iPhone 解锁并联网；临时镜像在手机重启后失效。"
                : (status?.control?.message?.trim() ||
                  "USB 控制暂时不可用。点击后请在确认框同意，并保持手机解锁、联网；临时镜像在手机重启后失效。")}
            </p>
          </div>
          <div className="mirror-prepare-actions">
            <button
              type="button"
              className="mirror-button is-primary"
              disabled={controlBusy || iosPrepareInProgress}
              onClick={() => {
                void toggleIOSControl("coredevice", true);
              }}
            >
              {iosPrepareInProgress ? "正在准备…" : "准备并连接控制"}
            </button>
            <button
              type="button"
              className="mirror-button"
              onClick={() => setIosPrepareDismissedSession(session?.sessionId ?? null)}
            >
              稍后
            </button>
          </div>
        </section>
      ) : null}

      <div
        className="mirror-body"
        data-dock-collapsed={dockCollapsed ? "true" : "false"}
      >
        <main className="mirror-stage" aria-label="手机画面">
          {session?.transport === "h264" ? (
            <canvas
              ref={(node) => { imgRef.current = node; }}
              className={"mirror-image" + (controlsEnabled ? " is-interactive" : "")}
              role="img"
              tabIndex={0}
              aria-label={deviceLabel + " 的投屏画面"}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerCancel={handlePointerCancel}
            />
          ) : session ? (
            <img
              ref={(node) => { imgRef.current = node; }}
              className={
                "mirror-image" +
                (controlsEnabled ? " is-interactive" : "")
              }
              src={session.url}
              alt={deviceLabel + " 的投屏画面"}
              draggable={false}
              onLoad={() => {
                handleImageLoad();
                perfRef.current?.noteFrame();
                renderWindowRef.current?.noteFrame();
              }}
              onError={handleImageError}
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerCancel={handlePointerCancel}
            />
          ) : null}

          {!session && !busy && !error ? (
            <div className="mirror-placeholder">
              <span className="mirror-placeholder-mark">▣</span>
              <p className="mirror-placeholder-title">正在准备投屏</p>
              <p className="mirror-placeholder-text">
                请稍候，正在读取当前选中的手机。
              </p>
            </div>
          ) : null}

          {busy ? (
            <div className="mirror-overlay" role="status">
              <span className="mirror-spinner" aria-hidden="true" />
              <span>{overlayLabel}</span>
            </div>
          ) : null}

          {error ? (() => {
            const currentPlatform =
              environment?.platform ??
              (typeof document !== "undefined" ? document.body.dataset.platform : null);
            const showPrepareIos = canPrepareIosMirrorOnError(error, currentPlatform);
            return (
            <div className="mirror-error" role="alert">
              <p className="mirror-error-title">投屏连接失败</p>
              <p className="mirror-error-text">{error}</p>
              <div className="mirror-error-actions">
                <button
                  type="button"
                  className="mirror-button"
                  onClick={closeWindow}
                >
                  关闭
                </button>
                <button
                  type="button"
                  className={"mirror-button" + (showPrepareIos ? "" : " is-primary")}
                  disabled={busy}
                  onClick={() => {
                    void start(true);
                  }}
                >
                  重新连接
                </button>
                {showPrepareIos ? (
                  <button
                    type="button"
                    className="mirror-button is-primary"
                    disabled={busy}
                    onClick={() => {
                      void start(true, undefined, true);
                    }}
                  >
                    准备 USB 投屏与控制
                  </button>
                ) : null}
              </div>
            </div>
            );
          })() : null}

          {keyboardOpen ? (
            <div
              className="mirror-keyboard"
              role="dialog"
              aria-label="键盘输入"
            >
              <div className="mirror-keyboard-head">
                <span className="mirror-keyboard-title">键盘输入</span>
                <span className="mirror-keyboard-hint">
                  {isAndroidScrcpySession(session, status?.control) || (session?.deviceKind === "iphone" && status?.control?.textInput === true)
                    ? "中文 / Unicode · ≤64 KB · Enter 发送"
                    : `ASCII · 最多 ${TEXT_MAX_LENGTH} 字符 · Enter 发送`}
                </span>
                <button
                  type="button"
                  className="mirror-keyboard-close"
                  aria-label="关闭键盘输入"
                  title="关闭键盘输入"
                  onClick={closeKeyboard}
                >
                  <CloseIcon />
                </button>
              </div>
              <div className="mirror-keyboard-row">
                <input
                  ref={textInputRef}
                  className="mirror-keyboard-input"
                  type="text"
                  value={textValue}
                  maxLength={isAndroidScrcpySession(session, status?.control) || (session?.deviceKind === "iphone" && status?.control?.textInput === true) ? 65536 : TEXT_MAX_LENGTH}
                  placeholder="输入文字后按 Enter 发送"
                  aria-label="要发送到手机的文字"
                  autoComplete="off"
                  spellCheck={false}
                  onChange={(event) => {
                    setTextValue(event.target.value);
                    if (textError) {
                      setTextError(null);
                    }
                  }}
                  onKeyDown={handleTextKeyDown}
                />
                <button
                  type="button"
                  className="mirror-keyboard-send"
                  disabled={textSending || textValue.length === 0}
                  onClick={() => {
                    void submitText();
                  }}
                >
                  {textSending ? "发送中…" : "发送"}
                </button>
              </div>
              {textError ? (
                <p className="mirror-keyboard-error">{textError}</p>
              ) : null}
            </div>
          ) : null}

          {completedRecording ? (
            <div
              className={"mirror-recording-card" + (keyboardOpen ? " is-above-keyboard" : "")}
              role="region"
              aria-label="录屏已完成"
            >
              <div className="mirror-recording-head">
                <span className="mirror-recording-title">录屏已完成</span>
                <span className="mirror-recording-meta">
                  {mirrorRecordingSummaryMeta(completedRecording)}
                </span>
                <button
                  type="button"
                  className="mirror-keyboard-close"
                  aria-label="关闭录屏结果"
                  title="关闭"
                  disabled={recordingActionBusy !== null}
                  onClick={dismissCompletedRecording}
                >
                  <CloseIcon />
                </button>
              </div>
              {completedAutoStopNote ? (
                <p className="mirror-recording-note">{completedAutoStopNote}</p>
              ) : null}
              <div className="mirror-recording-actions">
                <button
                  type="button"
                  className="mirror-button"
                  disabled={recordingActionBusy !== null}
                  onClick={() => {
                    void saveCompletedRecording();
                  }}
                >
                  {recordingActionBusy === "save" ? "保存中…" : "保存…"}
                </button>
                <button
                  type="button"
                  className="mirror-button is-primary"
                  disabled={!completedRecording.canCopy || recordingActionBusy !== null}
                  title={
                    completedRecording.canCopy
                      ? "复制 MP4 视频文件到系统剪贴板"
                      : "录屏超过 150 MB 剪贴板限制，请点击「保存…」保存到本地"
                  }
                  onClick={() => {
                    void copyCompletedRecording();
                  }}
                >
                  {recordingActionBusy === "copy" ? "复制中…" : "复制视频"}
                </button>
              </div>
            </div>
          ) : null}
        </main>

        {automationPanelMounted ? (
          <AutomationPanel
            visible={automationPanelOpen}
            shortcutsEnabled={!settingsOpen && preferences.experimentalFeatures}
            onClose={closeAutomationPanel}
            onRunningChange={setAutomationRunning}
            onDialogOpenChange={handleAutomationDialogOpenChange}
          />
        ) : null}

        {dockCollapsed ? null : (
        <MirrorDock
          deviceKind={session?.deviceKind ?? status?.deviceKind ?? null}
          controlsEnabled={controlsEnabled}
          controlsHint={controlsHint}
          supportedKeys={session?.deviceKind === "iphone" ? status?.control?.supportedKeys ?? [] : undefined}
          alwaysOnTop={windowState.alwaysOnTop}
          keyboardOpen={keyboardOpen}
          textInputSupported={session?.deviceKind === "android" || status?.control?.textInput === true}
          capturing={capturing}
          screenshotShortcutLabel={preferences.screenshotShortcut === null
            ? null
            : formatScreenshotShortcut(preferences.screenshotShortcut, environment?.platform === "darwin")}
          captureDeviceMissing={session === null}
          recordingActive={recordingActive}
          recordingBusy={recordingBusy}
          recordingStreamReady={phase === "streaming"}
          onToggleRecord={() => {
            void toggleRecording();
          }}
          iosPrepareNeeded={iosPrepareNeeded}
          iosPrepareBusy={controlBusy || iosPrepareInProgress}
          onIosPrepare={() => { void toggleIOSControl("coredevice", true); }}
          clipboardSupported={isAndroidScrcpySession(session, status?.control) || status?.control?.clipboard === true}
          clipboardEnabled={status?.clipboard?.enabled ?? false}
          clipboardBusy={clipboardBusy}
          clipboardMessage={clipboardMessage}
          onClipboard={(action) => { void actClipboard(action); }}
          onTogglePin={() => {
            void togglePin();
          }}
          onKey={handleKey}
          onRotate={handleRotate}
          onCapture={() => {
            void capture();
          }}
          onToggleKeyboard={toggleKeyboard}
          audioSupported={Boolean(audioUrl)}
          audioMuted={audioMuted}
          onToggleAudio={() => setAudioMuted((current) => !current)}
          onReconnect={() => {
            void start(true);
          }}
          reconnectDisabled={busy}
          scriptEntryVisible={shouldShowMirrorScriptEntry(
            automationEntryVisible,
            preferences.experimentalFeatures,
          )}
          scriptPanelOpen={automationPanelOpen}
          scriptRunning={automationRunning}
          onOpenScripts={toggleAutomationScripts}
          settingsOpen={settingsOpen}
          onOpenSettings={openSettings}
        />
        )}
      </div>

      {apkDragging ? (
        <div
          className="apk-drop-overlay"
          data-acceptable={apkBanner.acceptable ? "true" : "false"}
          aria-hidden="true"
        >
          <div className="apk-drop-card">
            <span className="apk-drop-icon">{apkBanner.acceptable ? "▣" : "✕"}</span>
            <span className="apk-drop-title">{apkBanner.title}</span>
            <span className="apk-drop-hint">{apkBanner.hint}</span>
          </div>
        </div>
      ) : null}

      {apkInstalling ? (
        <div className="apk-install-banner" role="status" aria-live="polite">
          <span className="apk-install-spinner" aria-hidden="true" />
          <span className="apk-install-text">正在安装 APK 到 {deviceLabel}…</span>
        </div>
      ) : null}

      {toast ? (
        <div
          className="mirror-toast"
          data-tone={toast.tone}
          role={toast.tone === "error" ? "alert" : "status"}
        >
          {toast.message}
        </div>
      ) : null}

      {settingsOpen ? (
        <SettingsPage
          preferences={preferences}
          environment={environment}
          onChange={updatePreferences}
          onReset={resetPreferences}
          onClose={closeSettings}
        />
      ) : null}
    </div>
  );
}
