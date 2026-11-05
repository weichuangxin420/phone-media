/**
 * 独立投屏窗口（?panel=mirror）。
 *
 * 画面是主进程本地 MJPEG 服务提供的 multipart/x-mixed-replace <img>；
 * 渲染层只负责展示与把指针/滚轮/按键换算成 MirrorInputEvent，不直接
 * 执行 adb/scrcpy。iPhone 通过单独连接的蓝牙 HID 通道控制。
 */
import {
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import type {
  KeyboardEvent as ReactKeyboardEvent,
  PointerEvent as ReactPointerEvent,
} from "react";
import {
  MIRROR_QUALITY_LABELS,
  type MirrorInputErrorEvent,
  type MirrorInputEvent,
  type MirrorInputRequest,
  type MirrorKey,
  type MirrorQuality,
  type MirrorSessionInfo,
  type MirrorStatus,
  type MirrorWindowState,
} from "../../shared/contract";
import { MirrorDock } from "./MirrorDock";
import { CastIcon, CloseIcon, RefreshIcon } from "./MirrorIcons";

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
const QUALITY_OPTIONS: readonly MirrorQuality[] = ["native", "1080p", "720p"];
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

export function MirrorWindow() {
  const [phase, setPhase] = useState<Phase>("idle");
  const [session, setSession] = useState<MirrorSessionInfo | null>(null);
  const [status, setStatus] = useState<MirrorStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [deviceName, setDeviceName] = useState<string | null>(null);
  const [quality, setQuality] = useState<MirrorQuality>("native");
  const [startingLabel, setStartingLabel] = useState("正在启动投屏…");
  const [windowState, setWindowState] =
    useState<MirrorWindowState>(EMPTY_WINDOW_STATE);
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const [textValue, setTextValue] = useState("");
  const [textError, setTextError] = useState<string | null>(null);
  const [textSending, setTextSending] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [controlBusy, setControlBusy] = useState(false);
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
  const qualityRef = useRef<MirrorQuality>("native");
  const windowStateRef = useRef<MirrorWindowState>(EMPTY_WINDOW_STATE);
  const keyboardOpenRef = useRef(false);
  const startedRef = useRef(false);
  const closingRef = useRef(false);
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

  const imgRef = useRef<HTMLImageElement | null>(null);
  const gestureRef = useRef<GestureStart | null>(null);
  const iosQueueRef = useRef<MirrorInputRequest[]>([]);
  const iosSendingRef = useRef(false);
  const iosTouchSenderRef = useRef<((action: "down" | "move" | "up" | "cancel", x: number, y: number) => void) | null>(null);
  const longPressTimerRef = useRef<number | null>(null);
  const dragInFlightRef = useRef(false);
  const dragTokenRef = useRef(0);
  const wheelRef = useRef<{ deltaY: number; timer: number | null }>({
    deltaY: 0,
    timer: null,
  });
  const toastTimerRef = useRef<number | null>(null);
  const resizeTimerRef = useRef<number | null>(null);
  const rotateWatchRef = useRef<number | null>(null);
  const windowSyncTimersRef = useRef<number[]>([]);
  const textInputRef = useRef<HTMLInputElement | null>(null);
  const fullscreenExpectationRef = useRef<{
    value: boolean;
    until: number;
  } | null>(null);

  const changePhase = useCallback((next: Phase) => {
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
    clearLongPressTimer();
    const gesture = gestureRef.current;
    gestureRef.current = null;
    if (gesture) {
      if (sessionRef.current?.deviceKind === "iphone") {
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

  const canControl = useCallback(
    () =>
      phaseRef.current === "streaming" &&
      (sessionRef.current?.deviceKind === "android" ||
        (sessionRef.current?.deviceKind === "iphone" && latestStatusRef.current?.control?.ready === true)),
    [],
  );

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
      latestStatusRef.current = next;
      rememberInputSession(
        next.deviceKey ?? current.deviceKey,
        next.sessionId ?? current.sessionId,
      );
      setStatus(next);
    },
    [fail, rememberInputSession],
  );

  const refreshStatus = useCallback(async (): Promise<MirrorStatus | null> => {
    if (closingRef.current || document.hidden || statusInFlightRef.current) {
      return null;
    }
    statusInFlightRef.current = true;
    try {
      const next = await window.desktop.getMirrorStatus();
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
  }, [applyStatus, fail]);

  // 所有 iPhone 输入共用一条有界序列，避免按键越过尚未发送的抬起事件。
  const enqueueIOSRequest = useCallback((request: MirrorInputRequest) => {
    const action = request.event.type === "touch" ? request.event.action : null;
    const queue = iosQueueRef.current;
    const last = queue[queue.length - 1];
    if (action === "move" && last?.event.type === "touch" && last.event.action === "move") {
      queue[queue.length - 1] = request;
    } else {
      if (queue.length >= 8) {
        if (action !== "up" && action !== "cancel") return;
        queue.length = 0;
      }
      queue.push(request);
    }
    if (iosSendingRef.current) return;
    iosSendingRef.current = true;
    void (async () => {
      try {
        while (iosQueueRef.current.length) {
          const next = iosQueueRef.current.shift()!;
          const current = sessionRef.current;
          if (!current || current.sessionId !== next.sessionId || current.deviceKey !== next.deviceKey) continue;
          try {
            await window.desktop.sendMirrorInput(next);
          } catch (failure) {
            iosQueueRef.current = [];
            // 失去应答时也回收原生通道，由 helper 发送 all-up，画面继续保留。
            await window.desktop.stopMirrorControl({ deviceKey: next.deviceKey, sessionId: next.sessionId }).catch(() => undefined);
            if (!isMirrorSessionChangeError(failure)) showToast(errorMessage(failure, "iPhone 输入发送失败。"), "error");
          }
        }
      } finally { iosSendingRef.current = false; }
    })();
  }, [showToast]);

  const sendInput = useCallback(
    async (event: MirrorInputEvent) => {
      const request = buildInputRequest(event);
      if (!request) {
        return;
      }
      if (sessionRef.current?.deviceKind === "iphone") {
        enqueueIOSRequest(request);
        return;
      }
      try {
        await window.desktop.sendMirrorInput(request);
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

  const toggleIOSControl = useCallback(async () => {
    const current = sessionRef.current;
    if (!current || current.deviceKind !== "iphone" || controlBusy) return;
    cancelGesture();
    setControlBusy(true);
    const control = latestStatusRef.current?.control;
    const disconnect = control && ["starting", "pairing", "connecting", "connected"].includes(control.phase);
    try {
      const request = { deviceKey: current.deviceKey, sessionId: current.sessionId };
      if (disconnect) await window.desktop.stopMirrorControl(request);
      else await window.desktop.startMirrorControl(request);
      await refreshStatus();
    } catch (failure) {
      showToast(errorMessage(failure, "连接 iPhone 控制失败。"), "error");
    } finally { setControlBusy(false); }
  }, [cancelGesture, controlBusy, refreshStatus, showToast]);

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
      cancelGesture();
      const previousQuality = qualityRef.current;
      const nextQuality = targetQuality ?? previousQuality;
      const switchingQuality =
        targetQuality !== undefined && targetQuality !== previousQuality;

      qualityRef.current = nextQuality;
      setQuality(nextQuality);
      setStartingLabel(
        switchingQuality
          ? "正在切换画质…"
          : retry
            ? "正在重新连接…"
            : "正在启动投屏…",
      );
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
        setSession(info);
        rememberInputSession(info.deviceKey, info.sessionId);
        setDeviceName(info.deviceName);
        qualityRef.current = info.quality;
        setQuality(info.quality);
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

  const selectQuality = useCallback(
    (next: MirrorQuality) => {
      if (next === qualityRef.current) {
        return;
      }
      if (
        phaseRef.current === "starting" ||
        phaseRef.current === "connecting"
      ) {
        return;
      }
      void start(true, next);
    },
    [start],
  );

  const toggleKeyboard = useCallback(() => {
    if (keyboardOpenRef.current) {
      closeKeyboard();
      return;
    }
    if (!canControl() || sessionRef.current?.deviceKind !== "android") {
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
    const problem = validateText(textValue);
    if (problem) {
      setTextError(problem);
      return;
    }
    setTextSending(true);
    setTextError(null);
    try {
      const request = buildInputRequest({ type: "text", text: textValue });
      if (!request) {
        return;
      }
      await window.desktop.sendMirrorInput(request);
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
  }, [buildInputRequest, canControl, resetInputContext, showToast, textValue]);

  const capture = useCallback(async () => {
    const deviceKey = sessionRef.current?.deviceKey ?? null;
    if (!deviceKey) {
      showToast("请先连接手机。", "error");
      return;
    }
    setCapturing(true);
    try {
      const result = await window.desktop.captureScreen({ deviceKey });
      if (result.ok) {
        showToast("屏幕截图已复制到剪贴板。");
      } else {
        showToast("截图失败，请重试。", "error");
      }
    } catch (captureError) {
      showToast(errorMessage(captureError, "截屏失败。"), "error");
    } finally {
      setCapturing(false);
    }
  }, [showToast]);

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

    const naturalWidth = node.naturalWidth;
    const naturalHeight = node.naturalHeight;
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

  const handlePointerDown = (event: ReactPointerEvent<HTMLImageElement>) => {
    if (!canControl() || !event.isPrimary || event.button !== 0) {
      return;
    }
    const point = normalizePoint(event.clientX, event.clientY, false);
    if (!point) {
      return;
    }
    cancelGesture();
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
    if (sessionRef.current?.deviceKind === "iphone") {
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

  const handlePointerMove = (event: ReactPointerEvent<HTMLImageElement>) => {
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
    if (sessionRef.current?.deviceKind === "iphone") {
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

  const handlePointerUp = (event: ReactPointerEvent<HTMLImageElement>) => {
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
    if (sessionRef.current?.deviceKind === "iphone") {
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
      !event.nativeEvent.isComposing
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
        const stillThere = snapshot.devices.some(
          (device) => device.key === current.deviceKey,
        );
        if (
          snapshot.activeKey !== current.deviceKey ||
          !stillThere
        ) {
          fail(
            "当前设备已切换或断开，投屏已停止。请重新连接。",
            true,
          );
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
  }, [fail]);

  useEffect(() => {
    const node = imgRef.current;
    if (!node || phase !== "streaming" || session?.deviceKind !== "android") {
      return;
    }
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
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
    };
    node.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      node.removeEventListener("wheel", onWheel);
      if (wheelRef.current.timer !== null) {
        window.clearTimeout(wheelRef.current.timer);
        wheelRef.current.timer = null;
      }
      wheelRef.current.deltaY = 0;
    };
  }, [phase, session?.deviceKind, sendInput]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) {
        return;
      }
      event.preventDefault();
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
  }, [closeKeyboard, closeWindow, setFullscreen]);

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
  const controlsEnabled = phase === "streaming" && (session?.deviceKind === "android" ||
    (session?.deviceKind === "iphone" && status?.control?.ready === true));
  const controlsHint =
    session === null
      ? "投屏尚未连接。"
      : session.deviceKind === "iphone"
        ? status?.control?.message ?? "请先连接蓝牙控制。"
        : session.deviceKind === "android"
          ? "画面连接后才能操作手机。"
          : "当前设备暂不支持投屏控制。";
  const deviceLabel =
    session?.deviceName ?? deviceName ?? status?.deviceName ?? "当前设备";
  const dotTone =
    phase === "error"
      ? "error"
      : phase === "streaming"
        ? "ok"
        : busy
          ? "busy"
          : "idle";
  const statusLabel =
    phase === "error"
      ? "连接失败"
      : phase === "streaming"
        ? controlsEnabled
          ? "已连接 · 可控"
          : "已连接 · 只读"
        : phase === "connecting"
          ? "正在接收画面"
          : phase === "starting"
            ? "正在启动"
            : "准备中";
  const overlayLabel =
    phase === "connecting" ? "正在接收画面…" : startingLabel;

  const width = status?.width ?? session?.width ?? null;
  const height = status?.height ?? session?.height ?? null;
  const fps = session?.fps ?? null;
  const metaParts: string[] = [];
  if (width && height) {
    metaParts.push(width + "×" + height);
  }
  if (fps) {
    metaParts.push(fps + " fps");
  }
  if (status) {
    // 底栏展示实际送达的帧数：采集源可能一次吐出很多帧，节流器按 60Hz 发送后
    // 这个数字才接近用户看到的画面节奏；旧 sidecar 没有该字段时回退到源帧数。
    metaParts.push((status.sentFrames > 0 ? status.sentFrames : status.frames) + " 帧");
  }
  const footerMeta = metaParts.length > 0 ? metaParts.join(" · ") : "等待画面";
  const footerHint = controlsEnabled
    ? session?.deviceKind === "iphone" ? "USB 画面 · 蓝牙控制 · 点击、按住拖动或长按" : "拖动或滑动操作手机 · 滚轮滚动 · 右侧按钮发送按键"
    : session?.deviceKind === "iphone" && phase === "streaming"
      ? "USB 画面 · 点击连接控制后，通过蓝牙操作"
      : "USB 有线 · 本机投屏";

  return (
    <div
      className="mirror-shell"
      data-fullscreen={windowState.fullscreen ? "true" : "false"}
    >
      <header className="mirror-topbar">
        <div className="mirror-brand">
          <span className="mirror-brand-mark" aria-hidden="true">
            <CastIcon />
          </span>
          <span className="mirror-brand-title">投屏</span>
        </div>
        <div className="mirror-device" title={deviceLabel}>
          <span
            className="mirror-status-dot"
            data-tone={dotTone}
            aria-hidden="true"
          />
          <span className="mirror-device-name">{deviceLabel}</span>
        </div>
        <span className="mirror-status-text" data-tone={dotTone}>
          {statusLabel}
        </span>
        <span className="mirror-topbar-spacer" />
        <div className="mirror-quality" role="group" aria-label="投屏画质">
          {QUALITY_OPTIONS.map((option) => (
            <button
              key={option}
              type="button"
              className="mirror-quality-option"
              data-active={quality === option ? "true" : "false"}
              aria-pressed={quality === option}
              title={"切换画质到" + MIRROR_QUALITY_LABELS[option]}
              disabled={busy || session === null}
              onClick={() => selectQuality(option)}
            >
              {MIRROR_QUALITY_LABELS[option]}
            </button>
          ))}
        </div>
        <div className="mirror-window-actions">
          <button
            type="button"
            className="mirror-window-button"
            title="重新连接"
            aria-label="重新连接"
            disabled={busy}
            onClick={() => {
              void start(true);
            }}
          >
            <RefreshIcon />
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
        <div className="mirror-control-strip" role="region" aria-label="iPhone 蓝牙控制">
          <button type="button" className="mirror-quality-option"
            disabled={controlBusy || status?.control?.supported !== true}
            onClick={() => { void toggleIOSControl(); }}>
            {controlBusy ? "连接处理中…" : status?.control && ["starting", "pairing", "connecting", "connected"].includes(status.control.phase) ? "断开控制" : "连接控制"}
          </button>
          <span role="status">
            {status?.control?.message ?? "正在读取控制状态…"}
            {status?.control?.hostName && !status.control.ready ? " 本机名称：" + status.control.hostName : ""}
          </span>
        </div>
      ) : null}

      <div className="mirror-body">
        <main className="mirror-stage" aria-label="手机画面">
          {session ? (
            <img
              ref={imgRef}
              className={
                "mirror-image" +
                (controlsEnabled ? " is-interactive" : "")
              }
              src={session.url}
              alt={deviceLabel + " 的投屏画面"}
              draggable={false}
              onLoad={handleImageLoad}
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
                  ASCII · 最多 {TEXT_MAX_LENGTH} 字符 · Enter 发送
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
                  maxLength={TEXT_MAX_LENGTH}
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

        <MirrorDock
          deviceKind={session?.deviceKind ?? status?.deviceKind ?? null}
          controlsEnabled={controlsEnabled}
          controlsHint={controlsHint}
          supportedKeys={session?.deviceKind === "iphone" ? status?.control?.supportedKeys ?? [] : undefined}
          alwaysOnTop={windowState.alwaysOnTop}
          fullscreen={windowState.fullscreen}
          keyboardOpen={keyboardOpen}
          capturing={capturing}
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
          onClose={closeWindow}
        />
      </div>

      <footer className="mirror-footer">
        <span className="mirror-footer-hint">{footerHint}</span>
        <span className="mirror-footer-meta">{footerMeta}</span>
      </footer>

      {toast ? (
        <div
          className="mirror-toast"
          data-tone={toast.tone}
          role={toast.tone === "error" ? "alert" : "status"}
        >
          {toast.message}
        </div>
      ) : null}
    </div>
  );
}
