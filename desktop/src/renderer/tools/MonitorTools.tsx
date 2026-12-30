/**
 * 「小工具」弹窗的 Monitor 模块：日志鉴权与最近商详访问记录。
 *
 * 交互对齐 charles_goods_data 前端：检查鉴权状态、登录（等待手机确认时每 3 秒轮询）、
 * 固定大号/小号 KQL 查询、自动复制上一条访问记录、复制格式化商详 JSON。
 * 所有网络请求都由主进程发起；这里只通过 window.desktop IPC 获取有界结果，
 * 不直接 fetch、不接触 Cookie/Token，也不把查询内容写入日志。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  MONITOR_AUTH_POLL_INTERVAL_MS,
  MONITOR_RECENT_VISITS_DEFAULT_MINUTES,
  MONITOR_RECENT_VISITS_MAX_MINUTES,
  MONITOR_RECENT_VISITS_MIN_MINUTES,
  MONITOR_RECENT_VISITS_MINUTES_ERROR,
  MONITOR_RECENT_VISITS_PRESETS,
  MONITOR_RECENT_VISITS_QUERY_MAIN,
  MONITOR_RECENT_VISITS_QUERY_SUB,
  describeRecentVisitJsonAction,
  formatRecentVisitCopyText,
  formatRecentVisitResponseJson,
  formatRecentVisitTime,
  interpretMonitorAuthOutcome,
  interpretMonitorRecentVisitsOutcome,
  normalizeRecentVisitsMinutes,
  parseRecentVisitsMinutes,
  resolveMonitorAuthLabel,
  type MonitorAuthStatus,
  type MonitorRecentVisit,
  type MonitorRecentVisitsPreset,
  type MonitorRecentVisitsPresetKey,
  type MonitorRecentVisitsResult,
} from "../../shared/tools-monitor";
import { copyTextToClipboard, readableError } from "./tool-utils";

interface CopyFeedback {
  text: string;
  error: boolean;
}

const EMPTY_COPY_FEEDBACK: CopyFeedback = { text: "", error: false };

/** 与 Web 的 auth-meta-grid 对应：登录/检查状态时只展示后端返回的元数据。 */
export function MonitorAuthModule() {
  const [monitorAuth, setMonitorAuth] = useState<MonitorAuthStatus | null>(null);
  const [authAction, setAuthAction] = useState<"" | "status" | "open">("");
  const [authError, setAuthError] = useState("");
  const mountedRef = useRef(true);
  const manualBusyRef = useRef(false);
  const requestSeqRef = useRef(0);

  const runAuthRequest = useCallback(async (mode: "status" | "open") => {
    if (manualBusyRef.current) return;
    manualBusyRef.current = true;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    setAuthAction(mode);
    setAuthError("");
    try {
      const outcome = mode === "open"
        ? await window.desktop.startMonitorLogin()
        : await window.desktop.checkMonitorAuthStatus();
      if (!mountedRef.current || requestSeqRef.current !== seq) return;
      const view = interpretMonitorAuthOutcome(outcome, mode === "open" ? "login" : "check");
      if (view.status !== null) setMonitorAuth(view.status);
      if (view.error !== null) setAuthError(view.error);
    } catch (error) {
      if (!mountedRef.current || requestSeqRef.current !== seq) return;
      setAuthError(readableError(
        error,
        mode === "open" ? "发起登录失败，请稍后重试。" : "检查鉴权状态失败，请稍后重试。",
      ));
    } finally {
      manualBusyRef.current = false;
      if (mountedRef.current && requestSeqRef.current === seq) setAuthAction("");
    }
  }, []);

  /* 打开弹窗即检查一次；卸载时使在飞结果失效。 */
  useEffect(() => {
    mountedRef.current = true;
    void runAuthRequest("status");
    return () => {
      mountedRef.current = false;
      requestSeqRef.current += 1;
      manualBusyRef.current = false;
    };
  }, [runAuthRequest]);

  const loginPending = monitorAuth?.loginPending === true;

  /* 等待手机确认期间每 3 秒检查一次；请求失败或不再等待时停止，与 Web 的 startMonitorAuthPolling 一致。 */
  useEffect(() => {
    if (!loginPending) return;
    let cancelled = false;
    let timer: number | undefined;
    const schedule = (): void => {
      if (cancelled) return;
      timer = window.setTimeout(() => { void poll(); }, MONITOR_AUTH_POLL_INTERVAL_MS);
    };
    const poll = async (): Promise<void> => {
      if (cancelled) return;
      if (manualBusyRef.current) {
        schedule();
        return;
      }
      const seq = requestSeqRef.current + 1;
      requestSeqRef.current = seq;
      try {
        const outcome = await window.desktop.checkMonitorAuthStatus();
        if (cancelled || !mountedRef.current || requestSeqRef.current !== seq) return;
        const view = interpretMonitorAuthOutcome(outcome, "check");
        if (view.status !== null) setMonitorAuth(view.status);
        if (view.error !== null) {
          setAuthError(view.error);
          return;
        }
        setAuthError("");
        if (view.status?.loginPending === true) schedule();
      } catch (error) {
        if (cancelled || !mountedRef.current || requestSeqRef.current !== seq) return;
        setAuthError(readableError(error, "检查鉴权状态失败，请稍后重试。"));
      }
    };
    schedule();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [loginPending]);

  const authLabel = authAction === "status" ? "检查中…" : resolveMonitorAuthLabel(monitorAuth);
  const authActionInFlight = authAction !== "";
  const sessionInitialized = Boolean(monitorAuth?.sessionInitialized ?? monitorAuth?.profileInitialized);
  const clientLabel = monitorAuth?.clientAvailable === true
    ? "已连接"
    : monitorAuth?.clientAvailable === false ? "不可用" : "未检测";
  const authLabelTone = monitorAuth?.loginPending
    ? "waiting"
    : monitorAuth?.authenticated ? "authenticated" : "needs-login";

  return (
    <section
      className="qr-module monitor-module"
      aria-labelledby="qr-module-monitor-auth-title"
      aria-busy={authActionInFlight}
    >
      <header className="qr-module-header">
        <div>
          <span className="qr-module-kicker">Monitor · 鉴权</span>
          <h3 className="qr-module-title" id="qr-module-monitor-auth-title">Monitor 日志鉴权</h3>
        </div>
        <span className="qr-module-badge monitor-auth-badge" data-state={authLabelTone} role="status" aria-live="polite">
          {authLabel}
        </span>
      </header>
      <p className="qr-module-lead">
        通过 HTTP 接口登录并采集日志，无需 Chrome；手机确认仍由服务端准入客户端完成。
      </p>
      <div className="qr-module-body">
        <div className="monitor-auth-meta" aria-label="Monitor 鉴权信息">
          <div>
            <span>HTTP 会话</span>
            <strong>{sessionInitialized ? "已初始化" : "未初始化"}</strong>
          </div>
          <div>
            <span>服务端准入客户端</span>
            <strong>{clientLabel}</strong>
          </div>
          <div>
            <span>Monitor 鉴权</span>
            <strong>{monitorAuth?.authenticated ? "有效" : "无效"}</strong>
          </div>
        </div>
        {monitorAuth?.message ? (
          <p
            className="monitor-notice"
            data-tone={monitorAuth.authenticated ? "success" : "info"}
            role="status"
          >
            {monitorAuth.message}
          </p>
        ) : null}
        {authError ? (
          <p className="monitor-notice" data-tone="error" role="alert">{authError}</p>
        ) : null}
        <div className="monitor-auth-actions">
          <button
            type="button"
            className="qr-btn"
            disabled={authActionInFlight}
            onClick={() => { void runAuthRequest("status"); }}
          >
            {authAction === "status" ? "检查中…" : "检查鉴权状态"}
          </button>
          <button
            type="button"
            className="qr-btn qr-btn-primary"
            disabled={authActionInFlight || loginPending}
            onClick={() => { void runAuthRequest("open"); }}
          >
            {loginPending ? "等待手机确认…" : authAction === "open" ? "正在登录…" : "登录"}
          </button>
        </div>
        <p className="monitor-hint">
          保持服务端准入客户端运行；鉴权失效时点击「登录」，在手机上 Knock 确认登录请求。
          等待期间自动每 3 秒检查一次；完成 CAS 和 Monitor 业务登录后，以真实日志接口成功为准。
        </p>
        <p className="monitor-auth-note">
          登录凭据仅由后端管理并保存在服务端私有会话文件中；页面不接收、展示或导出 Cookie 和 Token，日志也不记录其内容。
        </p>
      </div>
    </section>
  );
}

interface RecentVisitsModuleProps {
  initialMinutes?: number;
  onMinutesChange?: (minutes: number) => void;
}

/** 最近商详访问：固定大号/小号条件，交互与 Web 的 RecentVisitsTool 一致。 */
export function RecentVisitsModule({
  initialMinutes,
  onMinutesChange,
}: RecentVisitsModuleProps = {}) {
  const [minutes, setMinutes] = useState(() => String(normalizeRecentVisitsMinutes(initialMinutes)));
  const [result, setResult] = useState<MonitorRecentVisitsResult | null>(null);
  const [message, setMessage] = useState("");
  const [loadingKey, setLoadingKey] = useState<MonitorRecentVisitsPresetKey | "">("");
  const [copyFeedback, setCopyFeedback] = useState<CopyFeedback>(EMPTY_COPY_FEEDBACK);
  const mountedRef = useRef(true);
  const busyRef = useRef(false);
  const requestSeqRef = useRef(0);
  const prevInitialMinutesRef = useRef<number>(normalizeRecentVisitsMinutes(initialMinutes));

  useEffect(() => {
    const normalized = normalizeRecentVisitsMinutes(initialMinutes);
    if (prevInitialMinutesRef.current !== normalized) {
      prevInitialMinutesRef.current = normalized;
      setMinutes(String(normalized));
    }
  }, [initialMinutes]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestSeqRef.current += 1;
      busyRef.current = false;
    };
  }, []);

  const copyVisit = useCallback(async (visit: MonitorRecentVisit, label: string): Promise<void> => {
    try {
      const text = formatRecentVisitCopyText(visit);
      if (!(await copyTextToClipboard(text))) throw new Error("剪贴板写入失败");
      if (!mountedRef.current) return;
      setCopyFeedback({ text: `已复制${label}：${text}`, error: false });
    } catch (error) {
      if (!mountedRef.current) return;
      setCopyFeedback({ text: `复制失败：${readableError(error, "请检查剪贴板权限。")}`, error: true });
    }
  }, []);

  const copyVisitJson = useCallback(async (visit: MonitorRecentVisit, label: string): Promise<void> => {
    try {
      const jsonText = formatRecentVisitResponseJson(visit);
      if (!(await copyTextToClipboard(jsonText))) throw new Error("剪贴板写入失败");
      if (!mountedRef.current) return;
      setCopyFeedback({ text: `已复制${label}格式化商详 JSON（${jsonText.length} 字符）`, error: false });
    } catch (error) {
      if (!mountedRef.current) return;
      setCopyFeedback({ text: `复制 JSON 失败：${readableError(error, "该条回包无法格式化。")}`, error: true });
    }
  }, []);

  const handleMinutesChange = useCallback((nextValue: string): void => {
    setMinutes(nextValue);
    const parsedMinutes = parseRecentVisitsMinutes(nextValue);
    if (parsedMinutes !== null) {
      prevInitialMinutesRef.current = parsedMinutes;
      onMinutesChange?.(parsedMinutes);
    }
  }, [onMinutesChange]);

  const requestRecentVisits = useCallback(async (preset: MonitorRecentVisitsPreset): Promise<void> => {
    if (busyRef.current) return;
    const parsedMinutes = parseRecentVisitsMinutes(minutes);
    if (parsedMinutes === null) {
      setMessage(MONITOR_RECENT_VISITS_MINUTES_ERROR);
      return;
    }
    busyRef.current = true;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    setLoadingKey(preset.key);
    setMessage("");
    setCopyFeedback(EMPTY_COPY_FEEDBACK);
    try {
      const outcome = await window.desktop.queryMonitorRecentVisits({
        preset: preset.key,
        minutes: parsedMinutes,
      });
      if (!mountedRef.current || requestSeqRef.current !== seq) return;
      const view = interpretMonitorRecentVisitsOutcome(outcome);
      if (view.error !== null || view.result === null) {
        setResult(null);
        setMessage(view.error ?? "查询失败，请检查网络连接");
        return;
      }
      const nextResult = view.result;
      setResult(nextResult);
      /* 与 Web 一致：优先复制时间上紧邻的上一条访问；只有一条时复制该条。 */
      const previousVisit = nextResult.visits.length > 1 ? nextResult.visits[1] : nextResult.visits[0];
      if (previousVisit) {
        await copyVisit(previousVisit, nextResult.visits.length > 1 ? "上一条访问记录" : "最新一条访问记录");
      }
    } catch (error) {
      if (!mountedRef.current || requestSeqRef.current !== seq) return;
      setResult(null);
      setMessage(readableError(error, "查询失败，请检查网络连接"));
    } finally {
      busyRef.current = false;
      if (mountedRef.current && requestSeqRef.current === seq) setLoadingKey("");
    }
  }, [minutes, copyVisit]);

  const loading = loadingKey !== "";
  const visits = result?.visits ?? [];
  const truncatedVisitCount = visits.filter((visit) => visit.responseTruncated).length;

  return (
    <section
      className="qr-module monitor-module"
      aria-labelledby="qr-module-monitor-recent-title"
      aria-busy={loading}
    >
      <header className="qr-module-header">
        <div>
          <span className="qr-module-kicker">Monitor · 商详</span>
          <h3 className="qr-module-title" id="qr-module-monitor-recent-title">最近商详访问记录</h3>
        </div>
        <span className="qr-module-badge">Monitor · 线上服务</span>
      </header>
      <p className="qr-module-lead">
        按大号 / 小号固定条件查询 Monitor 日志，提取 goods_id 并补充到商品库。
      </p>
      <div className="qr-module-body">
        <div className="monitor-controls">
          <label className="monitor-minutes-field">
            <span>时间范围</span>
            <span className="monitor-minutes-input">
              <input
                type="number"
                min={MONITOR_RECENT_VISITS_MIN_MINUTES}
                max={MONITOR_RECENT_VISITS_MAX_MINUTES}
                step={1}
                inputMode="numeric"
                value={minutes}
                onChange={(event) => handleMinutesChange(event.target.value)}
              />
              <span>分钟</span>
            </span>
          </label>
          <div className="monitor-preset-actions">
            {MONITOR_RECENT_VISITS_PRESETS.map((preset) => (
              <button
                key={preset.key}
                type="button"
                className="qr-btn qr-btn-primary monitor-query-button"
                disabled={loading}
                title={preset.query}
                onClick={() => { void requestRecentVisits(preset); }}
              >
                {loadingKey === preset.key ? "查询中…" : preset.label}
              </button>
            ))}
          </div>
        </div>
        <p className="monitor-hint">
          「查询大号」固定按 {MONITOR_RECENT_VISITS_QUERY_MAIN} 查询，「查询小号」固定按 {MONITOR_RECENT_VISITS_QUERY_SUB} 查询，
          时间范围默认最近 {MONITOR_RECENT_VISITS_DEFAULT_MINUTES} 分钟（可改，1-{MONITOR_RECENT_VISITS_MAX_MINUTES} 分钟，自动记住上次设置）；
          同一商品的多次访问都会列出，入库时按商品去重并保留最新快照；
          查询成功后自动复制上一条访问记录的 uid、goodsId、访问时间、trace（只有一条时复制该条），
          也可以点行内“复制”或“复制JSON”单独取用。
        </p>
        {message ? (
          <p className="monitor-notice" data-tone="error" role="alert">{message}</p>
        ) : null}
        {result ? (
          <div className="monitor-result">
            <div className="monitor-window">
              <span>查询窗口</span>
              <code>{formatRecentVisitTime(result.startTime)} ~ {formatRecentVisitTime(result.endTime)}</code>
              <span>条件</span>
              <code title={result.query}>{result.query}</code>
            </div>
            <div className="monitor-stats" aria-label="查询统计">
              <div><span>命中日志</span><strong>{result.hitCount}</strong></div>
              <div><span>解析成功</span><strong>{result.parsedCount}</strong></div>
              <div><span>入库商品</span><strong>{result.storedCount}</strong></div>
              <div><span>新增入库</span><strong>{result.insertedCount}</strong></div>
              <div><span>跳过日志</span><strong>{result.skippedCount}</strong></div>
              <div><span>查询耗时</span><strong>{result.latencyMs} ms</strong></div>
            </div>
            {result.limitReached ? (
              <p className="monitor-notice" data-tone="warning" role="alert">
                已达到 Monitor 单次查询上限，结果可能不完整，请缩短时间范围或缩小查询条件。
              </p>
            ) : null}
            {truncatedVisitCount > 0 ? (
              <p className="monitor-notice" data-tone="warning" role="alert">
                有 {truncatedVisitCount} 条访问回包超过返回体积上限，原始 JSON 未返回，
                这些记录暂时只能复制 uid、goodsId、访问时间、trace。
              </p>
            ) : null}
            {copyFeedback.text ? (
              <p
                className="monitor-notice"
                data-tone={copyFeedback.error ? "error" : "success"}
                role={copyFeedback.error ? "alert" : "status"}
              >
                {copyFeedback.text}
              </p>
            ) : null}
            {visits.length > 0 ? (
              <>
                <div className="monitor-copy-toolbar">
                  <span>查询成功后自动复制上一条访问记录（只有一条时复制该条）；也可以手动复制最新一条。</span>
                  <div className="monitor-copy-actions">
                    <button
                      type="button"
                      className="monitor-copy-button"
                      title="复制时间最新一条访问的 uid、goodsId、访问时间、trace"
                      onClick={() => { void copyVisit(visits[0], "最新一条访问记录"); }}
                    >
                      复制最新一条
                    </button>
                    <button
                      type="button"
                      className="monitor-copy-button"
                      disabled={!visits[0].responseJson}
                      title={describeRecentVisitJsonAction(visits[0])}
                      onClick={() => { void copyVisitJson(visits[0], "最新一条访问记录的"); }}
                    >
                      复制最新一条 JSON
                    </button>
                  </div>
                </div>
                <div className="monitor-table-wrap">
                  <table className="monitor-table" aria-label="最近商详访问记录">
                    <thead>
                      <tr>
                        <th>访问时间</th>
                        <th>商品 ID</th>
                        <th>UID</th>
                        <th>Trace</th>
                        <th>复制</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visits.map((visit, index) => (
                        <tr key={visit.traceId || visit.timestamp || index}>
                          <td>{formatRecentVisitTime(visit.timestamp)}</td>
                          <td className="monitor-id">{visit.goodsId || "-"}</td>
                          <td className="monitor-id">{visit.uid || "-"}</td>
                          <td className="monitor-trace" title={visit.traceId || ""}>{visit.traceId || "-"}</td>
                          <td>
                            <div className="monitor-copy-actions">
                              <button
                                type="button"
                                className="monitor-copy-button"
                                title="复制 uid、goodsId、访问时间、trace"
                                onClick={() => { void copyVisit(visit, "该条访问记录"); }}
                              >
                                复制
                              </button>
                              <button
                                type="button"
                                className="monitor-copy-button"
                                disabled={!visit.responseJson}
                                title={describeRecentVisitJsonAction(visit)}
                                onClick={() => { void copyVisitJson(visit, "该条访问记录的"); }}
                              >
                                复制JSON
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              <div className="monitor-empty">该时间范围内没有匹配的商详访问。</div>
            )}
          </div>
        ) : null}
      </div>
    </section>
  );
}
