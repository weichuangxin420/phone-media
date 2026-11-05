/** 自动化控制台的会话状态机：初始快照、事件流、2 秒轮询与全部用户动作。 */
import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AutomationEvent,
  AutomationState,
  EnvironmentInfo,
} from "../../../shared/contract";
import {
  AUTOMATION_UNAVAILABLE_MESSAGE,
  automationBridge,
  hasAutomationApi,
  sanitizeAutomationError,
} from "../bridge";
import { describeStatus, kindLabel, splitScriptPath } from "../format";
import { useLogStream, type LogStream } from "./useLogStream";

const STATE_POLL_MS = 2000;
const STATE_POLL_HIDDEN_MS = 6000;

export type AutomationBusy = "choosing" | "starting" | "stopping" | null;

export interface AutomationSession {
  state: AutomationState | null;
  environment: EnvironmentInfo | null;
  loading: boolean;
  available: boolean;
  scriptPath: string | null;
  scriptName: string | null;
  busy: AutomationBusy;
  error: string | null;
  closeRequested: boolean;
  closeBusy: boolean;
  closeError: string | null;
  logs: LogStream;
  dismissError(): void;
  chooseScript(): Promise<void>;
  runScript(): Promise<void>;
  stopScript(): Promise<void>;
  requestClose(): void;
  cancelClose(): void;
  confirmClose(): Promise<void>;
}

export function useAutomationSession(): AutomationSession {
  const [available] = useState(() => hasAutomationApi());
  const [state, setState] = useState<AutomationState | null>(null);
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [scriptPath, setScriptPath] = useState<string | null>(null);
  const [busy, setBusy] = useState<AutomationBusy>(null);
  const [error, setError] = useState<string | null>(null);
  const [closeRequested, setCloseRequested] = useState(false);
  const [closeBusy, setCloseBusy] = useState(false);
  const [closeError, setCloseError] = useState<string | null>(null);

  const stateRef = useRef<AutomationState | null>(null);
  const busyRef = useRef<AutomationBusy>(null);
  const scriptPathRef = useRef<string | null>(null);
  const logStream = useLogStream();
  const appendLog = logStream.append;

  const changeBusy = useCallback((next: AutomationBusy) => {
    busyRef.current = next;
    setBusy(next);
  }, []);

  /** 与 Tk 控制台一致的每轮运行边界行；真实状态派生，不写脚本输出内容。 */
  const appendRunBoundary = useCallback(
    (state: AutomationState, started: boolean) => {
      if (started) {
        const name = state.scriptName ?? (state.scriptPath === null ? "本地脚本" : splitScriptPath(state.scriptPath).name);
        const device = state.device === null ? "" : " · " + kindLabel(state.device.kind) + " · " + state.device.name;
        appendLog({ seq: 0, stream: "system", line: "──── 运行 " + name + device + " ────" });
        return;
      }
      const view = describeStatus(state, Date.now());
      appendLog({
        seq: 0,
        stream: "system",
        line: "──── " + view.label + (view.detail === null ? "" : " · " + view.detail) + " ────",
      });
    },
    [appendLog],
  );

  const applyState = useCallback(
    (next: AutomationState) => {
      const previous = stateRef.current;
      stateRef.current = next;
      setState(next);
      setLoading(false);
      const nextPath = next.scriptPath;
      if (nextPath !== null && nextPath.length > 0 && nextPath !== scriptPathRef.current) {
        scriptPathRef.current = nextPath;
        setScriptPath(nextPath);
      }
      // 只在状态迁移时补一行运行边界，轮询返回的相同快照不会重复追加。
      const wasActive = previous !== null && (previous.status === "running" || previous.status === "stopping");
      const activeNow = next.status === "running" || next.status === "stopping";
      if (activeNow && !wasActive) {
        appendRunBoundary(next, true);
      } else if (!activeNow && wasActive) {
        appendRunBoundary(next, false);
      }
    },
    [appendRunBoundary],
  );

  /* 事件订阅：日志逐行、状态快照、关闭确认请求。 */
  useEffect(() => {
    let disposed = false;
    const unsubscribe = automationBridge.subscribe((event: AutomationEvent) => {
      if (disposed) return;
      if (event.type === "log") {
        appendLog(event);
      } else if (event.type === "state") {
        applyState(event.state);
      } else {
        setCloseRequested(true);
      }
    });
    return () => {
      disposed = true;
      unsubscribe();
    };
  }, [appendLog, applyState]);

  /* 初始快照：环境信息与当前自动化状态来自主进程真实数据。 */
  useEffect(() => {
    let disposed = false;
    const bootstrap = async () => {
      if (!available) {
        if (!disposed) {
          setLoading(false);
          setError(AUTOMATION_UNAVAILABLE_MESSAGE);
        }
        return;
      }
      void window.desktop
        .environment()
        .then((info) => {
          if (!disposed) setEnvironment(info);
        })
        .catch(() => undefined);
      try {
        // 先做一次只读设备刷新，让主进程记住当前选中设备快照（不切换设备）；
        // 否则从主窗口打开控制台后，getAutomationState 可能还拿不到 device。
        await window.desktop.listDevices().catch(() => undefined);
        const initial = await automationBridge.getState();
        if (!disposed) applyState(initial);
      } catch (caught) {
        if (!disposed) {
          setError(sanitizeAutomationError(caught));
          setLoading(false);
        }
      }
    };
    void bootstrap();
    return () => {
      disposed = true;
    };
  }, [available, applyState]);

  /* 轻量轮询：控制台打开期间同步当前选中设备与运行状态；运行中主进程返回固定设备。 */
  useEffect(() => {
    if (!available) return;
    let disposed = false;
    let timer: number | null = null;
    const poll = async () => {
      try {
        const next = await automationBridge.getState();
        if (!disposed) applyState(next);
      } catch {
        // 轮询失败保持界面可用；用户动作失败会单独显示中文错误。
      }
      if (!disposed) {
        timer = window.setTimeout(poll, document.hidden ? STATE_POLL_HIDDEN_MS : STATE_POLL_MS);
      }
    };
    timer = window.setTimeout(poll, STATE_POLL_MS);
    return () => {
      disposed = true;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [available, applyState]);

  const dismissError = useCallback(() => setError(null), []);

  const chooseScript = useCallback(async () => {
    if (busyRef.current !== null) return;
    const current = stateRef.current;
    if (current !== null && (current.status === "running" || current.status === "stopping")) {
      return;
    }
    changeBusy("choosing");
    setError(null);
    try {
      const selected = await automationBridge.chooseScript();
      if (selected !== null && selected.length > 0) {
        scriptPathRef.current = selected;
        setScriptPath(selected);
      }
    } catch (caught) {
      setError(sanitizeAutomationError(caught));
    } finally {
      changeBusy(null);
    }
  }, [changeBusy]);

  const runScript = useCallback(async () => {
    if (busyRef.current !== null) return;
    const current = stateRef.current;
    if (current !== null && (current.status === "running" || current.status === "stopping")) {
      return;
    }
    const path = scriptPathRef.current;
    if (path === null || path.length === 0) {
      setError("请先选择一个本地脚本。");
      return;
    }
    changeBusy("starting");
    setError(null);
    try {
      const snapshot = await window.desktop.listDevices();
      const deviceKey = snapshot.activeKey;
      if (deviceKey === null || deviceKey.length === 0) {
        throw new Error("请先连接并选中 Android 或 iPhone。");
      }
      const next = await automationBridge.start({ scriptPath: path, deviceKey });
      applyState(next);
    } catch (caught) {
      setError(sanitizeAutomationError(caught));
    } finally {
      changeBusy(null);
    }
  }, [applyState, changeBusy]);

  const stopScript = useCallback(async () => {
    if (busyRef.current !== null) return;
    const current = stateRef.current;
    if (current === null || (current.status !== "running" && current.status !== "stopping")) {
      return;
    }
    changeBusy("stopping");
    setError(null);
    try {
      applyState(await automationBridge.stop());
    } catch (caught) {
      setError(sanitizeAutomationError(caught));
    } finally {
      changeBusy(null);
    }
  }, [applyState, changeBusy]);

  const requestClose = useCallback(() => {
    void automationBridge.close(false).catch((caught) => {
      setError(sanitizeAutomationError(caught));
    });
  }, []);

  const cancelClose = useCallback(() => {
    setCloseRequested(false);
    setCloseError(null);
  }, []);

  const confirmClose = useCallback(async () => {
    setCloseBusy(true);
    setCloseError(null);
    try {
      await automationBridge.close(true);
    } catch (caught) {
      setCloseError(sanitizeAutomationError(caught));
    } finally {
      setCloseBusy(false);
    }
  }, []);

  const derivedScriptName =
    state?.scriptName ?? (scriptPath === null ? null : splitScriptPath(scriptPath).name);

  return {
    state,
    environment,
    loading,
    available,
    scriptPath,
    scriptName: derivedScriptName,
    busy,
    error,
    closeRequested,
    closeBusy,
    closeError,
    logs: logStream,
    dismissError,
    chooseScript,
    runScript,
    stopScript,
    requestClose,
    cancelClose,
    confirmClose,
  };
}
