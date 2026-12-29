/** 自动化控制台的会话状态机：初始快照、事件流、2 秒轮询与全部用户动作。 */
import { useCallback, useEffect, useRef, useState } from "react";
import type {
  AutomationEvent,
  AutomationRunRequest,
  AutomationScriptOption,
  AutomationState,
  EnvironmentInfo,
} from "../../../shared/contract";
import {
  AUTOMATION_UNAVAILABLE_MESSAGE,
  automationBridge,
  hasAutomationApi,
  sanitizeAutomationError,
} from "../bridge";
import {
  describeStatus,
  EXPECTED_TEXT_MAX_LENGTH,
  GOODS_IDS_MAX_LENGTH,
  kindLabel,
  MULTILANG_TARGETS_MAX_LENGTH,
  scriptDisplayName,
  scriptSupportsExpectedTextInput,
  scriptSupportsGoodsInput,
  scriptSupportsMultilangTargetsInput,
} from "../format";
import { useLogStream, type LogStream } from "./useLogStream";

const STATE_POLL_MS = 2000;
const STATE_POLL_HIDDEN_MS = 6000;

export type AutomationBusy = "starting" | "stopping" | "next" | null;

export interface AutomationSession {
  state: AutomationState | null;
  environment: EnvironmentInfo | null;
  loading: boolean;
  available: boolean;
  scriptPath: string | null;
  scriptName: string | null;
  goodsIds: string;
  expectedText: string;
  multilangTargets: string;
  scripts: AutomationScriptOption[];
  scriptsLoading: boolean;
  scriptsError: string | null;
  busy: AutomationBusy;
  error: string | null;
  closeRequested: boolean;
  closeBusy: boolean;
  closeError: string | null;
  logs: LogStream;
  dismissError(): void;
  selectScript(path: string): void;
  setGoodsIds(value: string): void;
  setExpectedText(value: string): void;
  setMultilangTargets(value: string): void;
  reloadScripts(): Promise<void>;
  runScript(): Promise<void>;
  stopScript(): Promise<void>;
  signalNext(): Promise<void>;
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
  const [goodsIds, setGoodsIdsState] = useState("");
  const [expectedText, setExpectedTextState] = useState("");
  const [multilangTargets, setMultilangTargetsState] = useState("");
  const [scripts, setScripts] = useState<AutomationScriptOption[]>([]);
  const [scriptsLoading, setScriptsLoading] = useState(available);
  const [scriptsError, setScriptsError] = useState<string | null>(null);
  const [busy, setBusy] = useState<AutomationBusy>(null);
  const [error, setError] = useState<string | null>(null);
  const [closeRequested, setCloseRequested] = useState(false);
  const [closeBusy, setCloseBusy] = useState(false);
  const [closeError, setCloseError] = useState<string | null>(null);

  const stateRef = useRef<AutomationState | null>(null);
  const stateEventVersionRef = useRef(0);
  const busyRef = useRef<AutomationBusy>(null);
  const scriptPathRef = useRef<string | null>(null);
  const goodsIdsRef = useRef("");
  const expectedTextRef = useRef("");
  const multilangTargetsRef = useRef("");
  const scriptsRef = useRef<AutomationScriptOption[]>([]);
  const scriptsRequestRef = useRef(0);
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
        const rawName =
          state.scriptName !== null && state.scriptName.length > 0
            ? state.scriptName
            : state.scriptPath;
        const displayName = rawName === null ? "" : scriptDisplayName(rawName);
        const name = displayName.length > 0 ? displayName : "本地脚本";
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
      // 运行中以主进程状态为准；空闲时只在尚未选择时采用上次脚本，
      // 避免把用户在列表里刚选中的脚本在下一轮轮询时改回旧值。
      const nextPath = next.scriptPath;
      const activeNow = next.status === "running" || next.status === "stopping";
      if (nextPath !== null && nextPath.length > 0 && (activeNow || scriptPathRef.current === null)) {
        scriptPathRef.current = nextPath;
        setScriptPath(nextPath);
      }
      // 只在状态迁移时补一行运行边界，轮询返回的相同快照不会重复追加。
      const wasActive = previous !== null && (previous.status === "running" || previous.status === "stopping");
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
        stateEventVersionRef.current += 1;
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

  /** 挂载时读取预设脚本列表；失败保留可重试的错误状态，不阻塞已有脚本路径的展示。 */
  const reloadScripts = useCallback(async () => {
    if (!available) {
      setScriptsLoading(false);
      return;
    }
    const request = scriptsRequestRef.current + 1;
    scriptsRequestRef.current = request;
    setScriptsLoading(true);
    setScriptsError(null);
    try {
      const options = await automationBridge.listScripts();
      if (scriptsRequestRef.current !== request) return;
      const nextScripts = options.filter(
        (option) =>
          option !== null &&
          typeof option === "object" &&
          typeof option.path === "string" &&
          option.path.length > 0 &&
          typeof option.name === "string" &&
          option.name.length > 0,
      );
      scriptsRef.current = nextScripts;
      setScripts(nextScripts);
      // 预设目录里已不存在的旧选择在空闲时清掉；运行中保留以展示正在执行的脚本。
      const current = scriptPathRef.current;
      const currentState = stateRef.current;
      const activeNow =
        currentState !== null &&
        (currentState.status === "running" || currentState.status === "stopping");
      if (current !== null && !activeNow && !nextScripts.some((option) => option.path === current)) {
        scriptPathRef.current = null;
        setScriptPath(null);
      }
    } catch (caught) {
      if (scriptsRequestRef.current !== request) return;
      scriptsRef.current = [];
      setScripts([]);
      setScriptsError(sanitizeAutomationError(caught));
    } finally {
      if (scriptsRequestRef.current === request) setScriptsLoading(false);
    }
  }, [available]);

  useEffect(() => {
    if (!available) {
      setScriptsLoading(false);
      return;
    }
    void reloadScripts();
    return () => {
      // 卸载/失效后丢弃旧请求结果，避免异步返回更新已关闭窗口。
      scriptsRequestRef.current += 1;
    };
  }, [available, reloadScripts]);

  const setGoodsIds = useCallback((value: string) => {
    const next = value.slice(0, GOODS_IDS_MAX_LENGTH);
    goodsIdsRef.current = next;
    setGoodsIdsState(next);
  }, []);

  const setExpectedText = useCallback((value: string) => {
    const next = value.slice(0, EXPECTED_TEXT_MAX_LENGTH);
    expectedTextRef.current = next;
    setExpectedTextState(next);
  }, []);

  const setMultilangTargets = useCallback((value: string) => {
    const next = value.slice(0, MULTILANG_TARGETS_MAX_LENGTH);
    multilangTargetsRef.current = next;
    setMultilangTargetsState(next);
  }, []);

  const selectScript = useCallback((path: string) => {
    if (busyRef.current !== null) return;
    const current = stateRef.current;
    if (current !== null && (current.status === "running" || current.status === "stopping")) {
      return;
    }
    const next = path.trim();
    if (next.length === 0) {
      scriptPathRef.current = null;
      setScriptPath(null);
      return;
    }
    if (!scriptsRef.current.some((option) => option.path === next)) {
      setError("请从脚本列表中选择脚本。");
      return;
    }
    scriptPathRef.current = next;
    setScriptPath(next);
    setError(null);
  }, []);

  const runScript = useCallback(async () => {
    if (busyRef.current !== null) return;
    const current = stateRef.current;
    if (current !== null && (current.status === "running" || current.status === "stopping")) {
      return;
    }
    const path = scriptPathRef.current;
    if (path === null || path.length === 0) {
      setError("请先从脚本列表中选择一个脚本。");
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
      const request: AutomationRunRequest = { scriptPath: path, deviceKey };
      if (scriptSupportsGoodsInput(path)) {
        const trimmedGoods = goodsIdsRef.current.trim();
        if (trimmedGoods.length > 0) request.goodsIds = trimmedGoods;
      }
      if (scriptSupportsExpectedTextInput(path)) {
        const trimmedExpected = expectedTextRef.current.trim();
        if (trimmedExpected.length > 0) request.expectedText = trimmedExpected;
      }
      if (scriptSupportsMultilangTargetsInput(path)) {
        const trimmedTargets = multilangTargetsRef.current.trim();
        if (trimmedTargets.length > 0) request.multilangTargets = trimmedTargets;
      }
      const next = await automationBridge.start(request);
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

  /** 仅当脚本已打印下一步标记并在等待、且当前没有其它操作时发送继续信号。 */
  const signalNext = useCallback(async () => {
    const current = stateRef.current;
    if (
      busyRef.current !== null ||
      current === null ||
      current.status !== "running" ||
      current.awaitingNext !== true
    ) {
      return;
    }
    const eventVersionBefore = stateEventVersionRef.current;
    changeBusy("next");
    setError(null);
    try {
      const next = await automationBridge.signalNext();
      const currentNow = stateRef.current;
      const hasNewerEvent = stateEventVersionRef.current !== eventVersionBefore;
      // 脚本可能在收到 next 后立刻打印下一个 marker 或退出；若事件已把状态
      // 推进到新的等待周期/终态，不能用这次请求返回的旧快照把它覆盖回去。
      const newerWaiting =
        currentNow !== null &&
        currentNow.status === "running" &&
        currentNow.awaitingNext === true &&
        next.status === "running" &&
        next.awaitingNext === false;
      const newerTerminal =
        currentNow !== null &&
        (currentNow.status === "succeeded" ||
          currentNow.status === "failed" ||
          currentNow.status === "stopped") &&
        (next.status === "running" || next.status === "stopping");
      if (!(hasNewerEvent && (newerWaiting || newerTerminal))) {
        applyState(next);
      }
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

  const activeForName = state?.status === "running" || state?.status === "stopping";
  const rawScriptName =
    activeForName && typeof state?.scriptName === "string" && state.scriptName.length > 0
      ? state.scriptName
      : scriptPath;
  const displayScriptName =
    rawScriptName === null || rawScriptName.length === 0 ? "" : scriptDisplayName(rawScriptName);
  const derivedScriptName = displayScriptName.length > 0 ? displayScriptName : null;

  return {
    state,
    environment,
    loading,
    available,
    scriptPath,
    scriptName: derivedScriptName,
    goodsIds,
    expectedText,
    multilangTargets,
    scripts,
    scriptsLoading,
    scriptsError,
    busy,
    error,
    closeRequested,
    closeBusy,
    closeError,
    logs: logStream,
    dismissError,
    selectScript,
    setGoodsIds,
    setExpectedText,
    setMultilangTargets,
    reloadScripts,
    runScript,
    stopScript,
    signalNext,
    requestClose,
    cancelClose,
    confirmClose,
  };
}
