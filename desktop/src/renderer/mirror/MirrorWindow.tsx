/**
 * 独立投屏窗口（?panel=mirror）。
 *
 * Android / macOS iPhone 使用 H.264/WebCodecs；旧路径兼容 MJPEG。
 * 渲染层只负责展示与把指针/滚轮/按键换算成 MirrorInputEvent，不直接
 * 执行 adb/scrcpy。iPhone USB 高级控制与画面独立，保留蓝牙后备。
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
  type MirrorInputErrorEvent,
  type MirrorClipboardRequest,
  type MirrorInputEvent,
  type MirrorInputRequest,
  type MirrorKey,
  type MirrorQuality,
  type MirrorSessionInfo,
  type MirrorStatus,
  type MirrorWindowState,
} from "../../shared/contract";
import type { EnvironmentInfo } from "../../shared/contract";
import { MirrorDock } from "./MirrorDock";
import {
  CastIcon,
  CloseIcon,
  CollapseDockIcon,
  ExpandDockIcon,
} from "./MirrorIcons";
import { playH264 } from "./h264";
import { continuousInput, appendControlRequest, unicodeTextProblem } from "./input";
import { isCompositionKeyEvent } from "../text/composition";
import {
  DEFAULT_PREFERENCES,
  loadPreferences,
  savePreferences,
  type AppPreferences,
} from "../settings/preferences";
import { SettingsPage } from "../settings/SettingsPage";
import { installMirrorPerf, type MirrorPerfSampler } from "./perf";
import { MIRROR_RENDER_WINDOW_MS, MirrorRenderWindow } from "./metrics";
import {
  TrackpadScrollPump,
  wheelDeltaCss,
  type TrackpadViewport,
} from "./trackpad";
import {
  apkDragBanner,
  apkDropDecision,
  DEVICE_LOSS_CLOSE_ROUNDS,
  deviceSessionLost,
  nextDeviceLossRounds,
  isCaptureShortcut,
} from "./mirror-ui";

const STATUS_POLL_MS = 2000;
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
}

interface ToastState {
  message: string;
  tone: "info" | "error";
}

type Phase = "idle" | "starting" | "connecting" | "streaming" | "error";

const EMPTY_WINDOW_STATE: MirrorWindowState = {
  alwaysOnTop: false,
  fullscreen: false,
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
  const [apkDragging, setApkDragging] = useState(false);
  const [apkInstalling, setApkInstalling] = useState(false);
  const [controlBusy, setControlBusy] = useState(false);
  const controlBusyRef = useRef(false);
  const [clipboardBusy, setClipboardBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  // 收起右侧操作栏：只影响本窗口的本次显示，不写偏好；收起后在右边缘留展开把手。
  const [dockCollapsed, setDockCollapsed] = useState(false);
  const controlStripRef = useRef<HTMLDivElement | null>(null);
  const [controlHeight, setControlHeight] = useState(0);
  useLayoutEffect(() => {
    const node = controlStripRef.current;
    if (!node) { setControlHeight(0); return; }
    const measure = () => setControlHeight(Math.min(160, Math.ceil(node.getBoundingClientRect().height)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [session?.deviceKind, phase]);

  /*
   * Dock 收起/设置页打开都会改变窗口内容宽度；iPhone 控制条会改变窗口高度。
   * controlHeight 在主进程侧表示「顶栏以下、画面以外的固定高度」，画面区域
   * 始终按流宽高比填满，不额外留白。
   */
  useEffect(() => {
    const bridge = window.desktop;
    if (typeof bridge.setMirrorChrome !== "function") return;
    const chromeHeight = Math.min(160, Math.max(0, Math.ceil(controlHeight)));
    void bridge.setMirrorChrome({ dockCollapsed, settingsOpen, controlHeight: chromeHeight }).catch(() => undefined);
  }, [dockCollapsed, settingsOpen, controlHeight]);
  const [preferences, setPreferences] = useState<AppPreferences>(() =>
    loadPreferences(),
  );
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);

  const phaseRef = useRef<Phase>("idle");
  const sessionRef = useRef<MirrorSessionInfo | null>(null);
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
  const deviceLostRoundsRef = useRef(0);
  /* 截屏在飞行中：F3 连按不重复触发，快捷键判定与按钮状态保持同一份事实。 */
  const capturingRef = useRef(false);
  const teardownRef = useRef(false);
  const startInFlightRef = useRef(false);
  const statusInFlightRef = useRef(false);
  const deviceInFlightRef = useRef(false);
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
  const toastTimerRef = useRef<number | null>(null);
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
    const hadScroll = trackpadPumpRef.current?.clear();
    if (hadScroll && sessionRef.current?.deviceKind === "android" && sessionRef.current.transport === "h264") {
      iosTouchSenderRef.current?.("cancel", .5, .5);
    }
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

  const updatePreferences = useCallback((patch: Partial<AppPreferences>) => {
    setPreferences((current) => {
      const next = { ...current, ...patch };
      savePreferences(next);
      return next;
    });
  }, []);

  const resetPreferences = useCallback(() => {
    const next = { ...DEFAULT_PREFERENCES };
    savePreferences(next);
    setPreferences(next);
  }, []);

  const canControl = useCallback(
    () =>
      !controlBusyRef.current && phaseRef.current === "streaming" &&
      ((sessionRef.current?.deviceKind === "android" && latestStatusRef.current?.control?.ready !== false) ||
        (sessionRef.current?.deviceKind === "iphone" && latestStatusRef.current?.control?.ready === true)),
    [],
  );
  const canUseClipboard = useCallback(() => {
    if (controlBusyRef.current) return false;
    const current = sessionRef.current;
    const control = latestStatusRef.current?.control;
    return (current?.deviceKind === "android" && current.transport === "h264")
      || (current?.deviceKind === "iphone" && control?.transport === "coredevice" && control.ready && control.clipboard === true);
  }, []);

  /**
   * 为一次输入生成完整请求。会话已经失效、最新状态属于别的会话，
   * 或序号溢出时返回 null，调用方直接丢弃这次输入。
   */
  const buildInputRequest = useCallback(
    (event: MirrorInputEvent): MirrorInputRequest | null => {
      if (!canControl()) {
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
      };
    },
    [canControl],
  );

  const closeWindow = useCallback(() => {
    if (closingRef.current) {
      return;
    }
    closingRef.current = true;
    cancelGesture();
    startedRef.current = false;
    closeKeyboard();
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

  /**
   * 设备已断开或被切换：会话不可能继续，直接关掉投屏窗口让首页回来，
   * 不再停在「请重新连接」的错误页。会话与进程的清理交给窗口关闭流程。
   */
  const closeForDeviceLoss = useCallback(
    (reason: string) => {
      if (closingRef.current) {
        return;
      }
      console.info("mirror.device-lost reason=" + reason);
      closeWindow();
    },
    [closeWindow],
  );

  const fail = useCallback(
    (message: string, stopStream: boolean) => {
      if (closingRef.current) {
        return;
      }
      cancelGesture();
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
          fail(next.error ?? "投屏已停止。请重新连接。", false);
        }
        return;
      }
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
      rememberInputSession(
        next.deviceKey ?? current.deviceKey,
        next.sessionId ?? current.sessionId,
      );
      setStatus(next);
    },
    [fail, rememberInputSession, cancelGesture],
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
    async (event: MirrorInputEvent) => {
      const request = buildInputRequest(event);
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

  const toggleIOSControl = useCallback(async (transport: "coredevice" | "bluetooth_hid" = "coredevice", prepareImage = false) => {
    const current = sessionRef.current;
    if (!current || current.deviceKind !== "iphone" || controlBusyRef.current || clipboardBusy) return;
    cancelGesture();
    controlBusyRef.current = true;
    setControlBusy(true);
    const control = latestStatusRef.current?.control;
    const disconnect = !prepareImage && control?.transport === transport && ["starting", "pairing", "connecting", "connected"].includes(control.phase);
    try {
      await iosDrainRef.current;
      if (sessionRef.current?.sessionId !== current.sessionId) return;
      const request = { deviceKey: current.deviceKey, sessionId: current.sessionId, transport, prepareImage };
      if (disconnect) await window.desktop.stopMirrorControl(request);
      else await window.desktop.startMirrorControl(request);
      await refreshStatus();
    } catch (failure) {
      showToast(errorMessage(failure, "连接 iPhone 控制失败。"), "error");
    } finally { controlBusyRef.current = false; setControlBusy(false); }
  }, [cancelGesture, clipboardBusy, refreshStatus, showToast]);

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
    async (retry = false, targetQuality?: MirrorQuality) => {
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
      setStartingLabel(retry ? "正在重新连接…" : "正在启动投屏…");
      setError(null);
      setStatus(null);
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
    [cancelGesture, changePhase, clearSession, closeKeyboard, rememberInputSession, resetInputContext],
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
    } catch {
      /* 窗口状态读取失败不阻断投屏。 */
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
    const problem = sessionRef.current?.transport === "h264" ? unicodeTextProblem(textValue) : validateText(textValue);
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
    const deviceKey = sessionRef.current?.deviceKey ?? null;
    if (!deviceKey) {
      showToast("请先连接手机。", "error");
      return;
    }
    capturingRef.current = true;
    setCapturing(true);
    try {
      /* 投屏会话可能已对应断开/切换的设备；截屏前用当前 activeKey 复核，避免截到别的手机。 */
      const snapshot = await window.desktop.listDevices();
      if (snapshot.activeKey !== deviceKey) {
        showToast("当前投屏设备已断开或切换，请重新连接后截屏。", "error");
        return;
      }
      const result = await window.desktop.captureScreen({ deviceKey });
      if (result.ok) {
        showToast("屏幕截图已复制到剪贴板。");
      } else {
        showToast("截图失败，请重试。", "error");
      }
    } catch (captureError) {
      showToast(errorMessage(captureError, "截屏失败。"), "error");
    } finally {
      capturingRef.current = false;
      setCapturing(false);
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

  const handleImageError = useCallback(() => {
    if (closingRef.current) {
      return;
    }
    if (
      phaseRef.current === "connecting" ||
      phaseRef.current === "streaming"
    ) {
      fail("无法接收投屏画面，请重新连接。", true);
    }
  }, [fail]);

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
      error: (message) => { if (!closingRef.current) fail(message, true); },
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
    });
  }, [session, handleImageLoad, fail]);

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
    const gesture: GestureStart = {
      pointerId,
      startClientX: event.clientX,
      startClientY: event.clientY,
      fromX: point.x,
      fromY: point.y,
      startedAt: performance.now(),
      lastClientX: event.clientX,
      lastClientY: event.clientY,
      lastX: point.x,
      lastY: point.y,
      lastSentAt: 0,
      dragging: false,
      longPressSent: false,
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
    if (continuousInput(sessionRef.current)) {
      sendIOSTouch("up", point?.x ?? gesture.lastX, point?.y ?? gesture.lastY);
      event.preventDefault();
      return;
    }
    if (!point) {
      return;
    }
    const now = performance.now();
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

  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshStatus();
    }, STATUS_POLL_MS);
    void refreshStatus();
    return () => {
      window.clearInterval(timer);
    };
  }, [refreshStatus]);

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
        const rounds = nextDeviceLossRounds(deviceLostRoundsRef.current, snapshot, current.deviceKey);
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
    if (!node || phase !== "streaming" || session?.deviceKind !== "android") {
      return;
    }
    /* 只适配 macOS Android；iPhone 的 CoreDevice/蓝牙控制保持原有行为。 */
    const platform = environment?.platform ?? document.body.dataset.platform;
    const deviceKind = sessionRef.current?.deviceKind ?? session?.deviceKind;
    const useTrackpad =
      preferences.trackpadScroll && platform === "darwin" && deviceKind === "android";
    let disposed = false;

    const readViewport = (): TrackpadViewport => {
      const rect = node.getBoundingClientRect();
      return { width: rect.width, height: rect.height };
    };

    let scrollAnchor = { x: .5, y: .5 };
    const pump = new TrackpadScrollPump({
      transport: session?.transport,
      now: () => performance.now(), viewport: readViewport,
      canSend: () => !disposed && phaseRef.current === "streaming" && !document.hidden && document.hasFocus() && !settingsOpen && canControl(),
      send: (step) => sendInput({ type: "scroll", ...step, ...scrollAnchor }),
      setTimer: (callback, delay) => window.setTimeout(callback, delay),
      clearTimer: (id) => window.clearTimeout(id),
    });
    trackpadPumpRef.current = pump;

    const nativeEnabled = useTrackpad && session?.transport === "h264" && !settingsOpen;
    const current = sessionRef.current;
    let nativeWarned = false;
    const syncNative = (enabled: boolean) => {
      if (platform !== "darwin" || !current) return;
      const rect = node.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      void window.desktop.setMirrorTrackpad({
        deviceKey: current.deviceKey, sessionId: current.sessionId, enabled,
        bounds: { x: rect.left, y: rect.top, width: rect.width, height: rect.height },
      }).catch((failure) => {
        if (!disposed && enabled && !nativeWarned) {
          nativeWarned = true;
          showToast(errorMessage(failure, "原生触控板增强未加载。"), "error");
        }
      });
    };
    syncNative(nativeEnabled);
    const nativeResize = new ResizeObserver(() => syncNative(nativeEnabled));
    nativeResize.observe(node);

    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey || !document.hasFocus() || settingsOpen || !canControl()) return;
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
      scrollAnchor = point;
      pump.push(
        wheelDeltaCss(event.deltaX, event.deltaMode, viewport.height),
        wheelDeltaCss(event.deltaY, event.deltaMode, viewport.height),
      );
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      disposed = true;
      nativeResize.disconnect();
      syncNative(false);
      node.removeEventListener("wheel", onWheel);
      if (wheelRef.current.timer !== null) {
        window.clearTimeout(wheelRef.current.timer);
        wheelRef.current.timer = null;
      }
      wheelRef.current.deltaY = 0;
      pump.dispose();
      if (trackpadPumpRef.current === pump) trackpadPumpRef.current = null;
    };
  }, [canControl, environment?.platform, phase, preferences.trackpadScroll, sendInput, session?.deviceKind, session?.sessionId, session?.transport, settingsOpen, showToast]);

  useEffect(() => {
    const onClipboardKey = (event: KeyboardEvent) => {
      const current = sessionRef.current;
      if (event.defaultPrevented || !canControl() || !canUseClipboard() || !current
        || event.isComposing || event.keyCode === 229) return;
      if (event.target instanceof HTMLElement && event.target.closest("input, textarea, button, [contenteditable=true]")) return;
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
  }, [actClipboard, canControl, canUseClipboard, sendInput]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }
      /*
       * F3：截取当前 Android 屏幕并复制到剪贴板（默认快捷键）。输入框聚焦、
       * 设置页打开、长按重复与已有截屏在飞行中都不触发，判定集中在
       * mirror-ui 的 isCaptureShortcut。
       */
      if (event.key === "F3") {
        const target = event.target;
        const editableTarget =
          target instanceof HTMLElement &&
          (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
        const deviceKind = sessionRef.current?.deviceKind ?? null;
        if (
          isCaptureShortcut({
            key: event.key,
            repeat: event.repeat,
            dialogOpen: settingsOpen,
            editableTarget,
            deviceKind,
            capturing: capturingRef.current,
          })
        ) {
          event.preventDefault();
          void capture();
        } else if (
          deviceKind !== null &&
          deviceKind !== "android" &&
          !event.repeat &&
          !editableTarget &&
          !settingsOpen
        ) {
          /* 截屏走 adb screencap，iPhone / 鸿蒙没有对应能力：明确说明，避免快捷键像失灵。 */
          showToast("截屏到剪贴板目前仅支持 Android 设备。");
        }
        return;
      }
      if (event.key !== "Escape") {
        return;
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
      const expectation = fullscreenExpectationRef.current;
      const isFullscreen =
        expectation && Date.now() < expectation.until
          ? expectation.value
          : windowStateRef.current.fullscreen;
      if (isFullscreen) {
        void setFullscreen(false);
        return;
      }
      closeWindow();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [capture, closeKeyboard, closeWindow, setFullscreen, settingsOpen, showToast]);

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
  const controlsEnabled = !controlBusy && phase === "streaming" && ((session?.deviceKind === "android" && status?.control?.ready !== false) ||
    (session?.deviceKind === "iphone" && status?.control?.ready === true));
  const controlsHint =
    session === null
      ? "投屏尚未连接。"
      : session.deviceKind === "iphone"
        ? status?.control?.message ?? "请先连接 iPhone 控制。"
        : session.deviceKind === "android"
          ? "画面连接后才能操作手机。"
          : "当前设备暂不支持投屏控制。";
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

  return (
    <div
      className="mirror-shell"
      data-fullscreen={windowState.fullscreen ? "true" : "false"}
      onDragEnter={handleApkDragEnter}
      onDragOver={handleApkDragOver}
      onDragLeave={handleApkDragLeave}
      onDrop={handleApkDrop}
    >
      <header className="mirror-topbar">
        <div className="mirror-brand">
          <span className="mirror-brand-mark" aria-hidden="true">
            <CastIcon />
          </span>
          <span className="mirror-brand-title">投屏</span>
        </div>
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

      {session?.deviceKind === "iphone" && phase === "streaming" ? (
        <div ref={controlStripRef} className="mirror-control-strip" role="region" aria-label="iPhone 控制">
          <button type="button" className="mirror-quality-option"
            disabled={controlBusy || clipboardBusy || status?.control?.supported !== true}
            onClick={() => { void toggleIOSControl(); }}>
            {controlBusy ? "连接处理中…" : status?.control?.transport === "coredevice" && ["starting", "connecting", "connected"].includes(status.control.phase) ? "断开 USB 控制" : "连接 USB 控制"}
          </button>
          {status?.control?.needsPreparation ? <button type="button" className="mirror-quality-option" disabled={controlBusy || clipboardBusy}
            onClick={() => { void toggleIOSControl("coredevice", true); }}>准备 USB 控制</button> : null}
          <button type="button" className="mirror-quality-option" disabled={controlBusy || clipboardBusy || status?.control?.supported !== true}
            onClick={() => { void toggleIOSControl("bluetooth_hid"); }}>
            {status?.control?.transport === "bluetooth_hid" && ["starting", "pairing", "connecting", "connected"].includes(status.control.phase) ? "断开蓝牙控制" : "蓝牙后备"}
          </button>
          <span role="status">
            {status?.control?.message ?? "正在读取控制状态…"}
            {status?.control?.hostName && !status.control.ready ? " 本机名称：" + status.control.hostName : ""}
          </span>
        </div>
      ) : null}

      <div className="mirror-body">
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

          {error ? (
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
                  className="mirror-button is-primary"
                  disabled={busy}
                  onClick={() => {
                    void start(true);
                  }}
                >
                  重新连接
                </button>
              </div>
            </div>
          ) : null}

          {keyboardOpen ? (
            <div
              className="mirror-keyboard"
              role="dialog"
              aria-label="键盘输入"
            >
              <div className="mirror-keyboard-head">
                <span className="mirror-keyboard-title">键盘输入</span>
                <span className="mirror-keyboard-hint">
                  {session?.transport === "h264" ? "中文 / Unicode · ≤64 KB · Enter 发送" : `ASCII · 最多 ${TEXT_MAX_LENGTH} 字符 · Enter 发送`}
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
                  maxLength={session?.transport === "h264" ? 65536 : TEXT_MAX_LENGTH}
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
        </main>

        {dockCollapsed ? null : (
        <MirrorDock
          deviceKind={session?.deviceKind ?? status?.deviceKind ?? null}
          controlsEnabled={controlsEnabled}
          controlsHint={controlsHint}
          supportedKeys={session?.deviceKind === "iphone" ? status?.control?.supportedKeys ?? [] : undefined}
          alwaysOnTop={windowState.alwaysOnTop}
          fullscreen={windowState.fullscreen}
          keyboardOpen={keyboardOpen}
          textInputSupported={session?.deviceKind === "android" || status?.control?.textInput === true}
          capturing={capturing}
          captureDeviceMissing={session === null}
          clipboardSupported={(session?.deviceKind === "android" && session.transport === "h264") || status?.control?.clipboard === true}
          clipboardEnabled={status?.clipboard?.enabled ?? false}
          clipboardBusy={clipboardBusy}
          onClipboard={(action) => { void actClipboard(action); }}
          onTogglePin={() => {
            void togglePin();
          }}
          onToggleFullscreen={() => {
            void toggleFullscreen();
          }}
          onKey={handleKey}
          onRotate={handleRotate}
          onCapture={() => {
            void capture();
          }}
          onToggleKeyboard={toggleKeyboard}
          onReconnect={() => {
            void start(true);
          }}
          reconnectDisabled={busy}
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
