/**
 * 「小工具 → Monitor 日志鉴权 / 最近商详访问记录」共享纯逻辑与 IPC 类型。
 *
 * 行为对齐 charles_goods_data 前端（About.jsx / CommonTools.jsx / App.jsx）：
 * - 登录：POST /charles/monitor-log/login/open；等待手机确认时每 3 秒检查鉴权状态。
 * - 鉴权状态：GET /charles/monitor-log/auth/status。
 * - 最近商详：POST /charles/monitor-log/recent-visits，固定大号/小号 KQL，时间范围 1-60 分钟。
 *
 * 这里只处理接口元数据、查询结果和复制文案；不接触 Cookie、Token 或登录跳转凭据。
 */

export const MONITOR_TOOL_PATHS = {
  authStatus: "/charles/monitor-log/auth/status",
  loginOpen: "/charles/monitor-log/login/open",
  recentVisits: "/charles/monitor-log/recent-visits",
} as const;

/**
 * 线上 Web 端同域 origin：与 charles_goods_data 线上页面一样请求
 * `http://hanshousang-hss.test.net/charles/monitor-log/**`，默认不请求本机服务。
 */
export const MONITOR_SERVICE_DEFAULT_ORIGIN = "http://hanshousang-hss.test.net";

export const MONITOR_AUTH_POLL_INTERVAL_MS = 3000;
export const MONITOR_RECENT_VISITS_DEFAULT_MINUTES = 10;
export const MONITOR_RECENT_VISITS_MIN_MINUTES = 1;
export const MONITOR_RECENT_VISITS_MAX_MINUTES = 60;
export const MONITOR_RECENT_VISITS_MINUTES_ERROR = "时间范围必须是1-60分钟的整数";

/** 与 charles_goods_data CommonTools.jsx 相同的两套固定查询条件。 */
export const MONITOR_RECENT_VISITS_QUERY_MAIN = '"6046081566" and "renderResponse"';
export const MONITOR_RECENT_VISITS_QUERY_SUB = '"6846484021681" and "renderResponse"';

export type MonitorRecentVisitsPresetKey = "main" | "sub";

export interface MonitorRecentVisitsPreset {
  key: MonitorRecentVisitsPresetKey;
  label: string;
  query: string;
}

export const MONITOR_RECENT_VISITS_PRESETS: readonly MonitorRecentVisitsPreset[] = [
  { key: "main", label: "查询大号", query: MONITOR_RECENT_VISITS_QUERY_MAIN },
  { key: "sub", label: "查询小号", query: MONITOR_RECENT_VISITS_QUERY_SUB },
];

export function getMonitorRecentVisitsPreset(key: string): MonitorRecentVisitsPreset | null {
  return MONITOR_RECENT_VISITS_PRESETS.find((preset) => preset.key === key) ?? null;
}

export interface MonitorRecentVisitsQueryRequest {
  preset: MonitorRecentVisitsPresetKey;
  minutes: number;
}

/** 主进程返回给渲染层的 Charles 接口结果；网络失败时 status=0 且 errorMsg 给出中文说明。 */
export interface MonitorHttpOutcome {
  status: number;
  ok: boolean;
  success: boolean;
  errorMsg: string | null;
  retryAfterSeconds: number | null;
  result: unknown;
}

/** 仅保留鉴权状态元数据；字段与后端 MonitorLogAuthStatus 的 JSON 输出一致。 */
export interface MonitorAuthStatus {
  sessionInitialized?: boolean;
  profileInitialized?: boolean;
  authenticated?: boolean;
  loginPending?: boolean;
  clientAvailable?: boolean | null;
  message?: string;
  authMode?: string;
  loginWindowOpen?: boolean;
  browserRunning?: boolean;
}

export interface MonitorRecentVisit {
  goodsId: string;
  uid: string;
  traceId: string;
  timestamp: string | null;
  responseJson: string | null;
  responseTruncated: boolean;
}

export interface MonitorRecentVisitsResult {
  query: string;
  startTime: string | null;
  endTime: string | null;
  hitCount: number;
  parsedCount: number;
  skippedCount: number;
  storedCount: number;
  insertedCount: number;
  limitReached: boolean;
  latencyMs: number;
  visits: MonitorRecentVisit[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 解析后端统一响应 ApiResponse：{ success, errorCode, errorMsg, result }。 */
export function parseMonitorApiEnvelope(
  status: number,
  ok: boolean,
  retryAfterSeconds: number | null,
  body: unknown,
): MonitorHttpOutcome {
  const record = isRecord(body) ? body : null;
  const rawError = record?.errorMsg;
  const errorMsg =
    typeof rawError === "string" && rawError.trim().length > 0 ? rawError.trim().slice(0, 500) : null;
  const result = record !== null && Object.prototype.hasOwnProperty.call(record, "result")
    ? record.result ?? null
    : null;
  return {
    status,
    ok,
    success: record?.success === true,
    errorMsg,
    retryAfterSeconds,
    result,
  };
}

export function parseRetryAfterSeconds(headerValue: string | null): number | null {
  if (headerValue === null) return null;
  const trimmed = headerValue.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const seconds = Number(trimmed);
  return Number.isSafeInteger(seconds) && seconds > 0 ? seconds : null;
}

export function normalizeMonitorAuthStatus(value: unknown): MonitorAuthStatus | null {
  if (!isRecord(value)) return null;
  const status: MonitorAuthStatus = {};
  if (typeof value.sessionInitialized === "boolean") status.sessionInitialized = value.sessionInitialized;
  if (typeof value.profileInitialized === "boolean") status.profileInitialized = value.profileInitialized;
  if (typeof value.authenticated === "boolean") status.authenticated = value.authenticated;
  if (typeof value.loginPending === "boolean") status.loginPending = value.loginPending;
  if (typeof value.clientAvailable === "boolean") status.clientAvailable = value.clientAvailable;
  else if (value.clientAvailable === null) status.clientAvailable = null;
  if (typeof value.message === "string") status.message = value.message.slice(0, 500);
  if (typeof value.authMode === "string") status.authMode = value.authMode.slice(0, 32);
  if (typeof value.loginWindowOpen === "boolean") status.loginWindowOpen = value.loginWindowOpen;
  if (typeof value.browserRunning === "boolean") status.browserRunning = value.browserRunning;
  return status;
}

function normalizeMonitorRecentVisit(value: unknown): MonitorRecentVisit | null {
  if (!isRecord(value)) return null;
  return {
    goodsId: typeof value.goodsId === "string" ? value.goodsId : "",
    uid: typeof value.uid === "string" ? value.uid : "",
    traceId: typeof value.traceId === "string" ? value.traceId : "",
    timestamp: typeof value.timestamp === "string" && value.timestamp.length > 0 ? value.timestamp : null,
    responseJson: typeof value.responseJson === "string" ? value.responseJson : null,
    responseTruncated: value.responseTruncated === true,
  };
}

function finiteNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function normalizeMonitorRecentVisitsResult(value: unknown): MonitorRecentVisitsResult | null {
  if (!isRecord(value)) return null;
  const visits = Array.isArray(value.visits)
    ? value.visits.map(normalizeMonitorRecentVisit).filter((visit): visit is MonitorRecentVisit => visit !== null)
    : [];
  return {
    query: typeof value.query === "string" ? value.query : "",
    startTime: typeof value.startTime === "string" && value.startTime.length > 0 ? value.startTime : null,
    endTime: typeof value.endTime === "string" && value.endTime.length > 0 ? value.endTime : null,
    hitCount: finiteNumber(value.hitCount),
    parsedCount: finiteNumber(value.parsedCount),
    skippedCount: finiteNumber(value.skippedCount),
    storedCount: finiteNumber(value.storedCount),
    insertedCount: finiteNumber(value.insertedCount),
    limitReached: value.limitReached === true,
    latencyMs: finiteNumber(value.latencyMs),
    visits,
  };
}

export type MonitorAuthLabel = "等待手机确认" | "鉴权有效" | "需要重新登录" | "尚未初始化";

/** 对齐前端 monitor-auth-state.js 的鉴权状态文案；只读取元数据。 */
export function resolveMonitorAuthLabel(status: MonitorAuthStatus | null): MonitorAuthLabel {
  if (status?.loginPending) return "等待手机确认";
  if (status?.authenticated) return "鉴权有效";
  if (status?.sessionInitialized ?? status?.profileInitialized) return "需要重新登录";
  return "尚未初始化";
}

export interface MonitorAuthOutcomeView {
  status: MonitorAuthStatus | null;
  error: string | null;
}

/**
 * 与 Web 一致：检查状态时只要返回了 result 就先采用；
 * 登录失败或检查失败时返回对应的中文错误。
 */
export function interpretMonitorAuthOutcome(
  outcome: MonitorHttpOutcome,
  mode: "check" | "login",
): MonitorAuthOutcomeView {
  const status = normalizeMonitorAuthStatus(outcome.result);
  if (mode === "login") {
    if (!outcome.ok || !outcome.success) {
      return {
        status,
        error: outcome.errorMsg || `发起Monitor登录失败：${outcome.status}`,
      };
    }
    if (status === null) {
      return { status, error: outcome.errorMsg || "登录响应未返回鉴权状态。" };
    }
    return { status, error: null };
  }
  if (!outcome.ok || (!outcome.success && status === null)) {
    return {
      status,
      error: outcome.errorMsg || `检查鉴权状态失败：${outcome.status}`,
    };
  }
  if (status === null) {
    return { status, error: outcome.errorMsg || "检查鉴权状态失败：后端未返回鉴权状态。" };
  }
  return { status, error: null };
}

export interface MonitorRecentVisitsOutcomeView {
  result: MonitorRecentVisitsResult | null;
  error: string | null;
}

/**
 * 与 Web 的 RecentVisitsTool 保持一致：429 时优先展示 Retry-After 秒数；
 * 其它 HTTP/业务错误使用后端 errorMsg，缺省时给出固定中文提示；成功后按时间倒序。
 */
export function interpretMonitorRecentVisitsOutcome(
  outcome: MonitorHttpOutcome,
): MonitorRecentVisitsOutcomeView {
  if (outcome.status === 429) {
    const retryAfter = outcome.retryAfterSeconds;
    return {
      result: null,
      error: Number.isInteger(retryAfter) && retryAfter !== null && retryAfter > 0
        ? `查询过于频繁，请在 ${retryAfter} 秒后重试`
        : "查询过于频繁，请稍后重试",
    };
  }
  if (!outcome.ok) {
    return {
      result: null,
      error: outcome.errorMsg || `查询请求失败（HTTP ${outcome.status}）`,
    };
  }
  if (!outcome.success) {
    return { result: null, error: outcome.errorMsg || "查询失败，后端未返回有效结果" };
  }
  const normalized = normalizeMonitorRecentVisitsResult(outcome.result);
  if (normalized === null) {
    return { result: null, error: outcome.errorMsg || "查询失败，后端未返回有效结果" };
  }
  return {
    result: { ...normalized, visits: sortRecentVisitsNewestFirst(normalized.visits) },
    error: null,
  };
}

export function parseRecentVisitsMinutes(raw: string): number | null {
  const text = String(raw).trim();
  if (!/^\d+$/.test(text)) return null;
  const minutes = Number(text);
  return Number.isInteger(minutes) && minutes >= MONITOR_RECENT_VISITS_MIN_MINUTES && minutes <= MONITOR_RECENT_VISITS_MAX_MINUTES
    ? minutes
    : null;
}

/** 将偏好存储中的最近商详时间范围收敛为 1-60 分钟整数，非法或缺失时回退默认 10 分钟。 */
export function normalizeRecentVisitsMinutes(value: unknown): number {
  return typeof value === "number"
    && Number.isInteger(value)
    && value >= MONITOR_RECENT_VISITS_MIN_MINUTES
    && value <= MONITOR_RECENT_VISITS_MAX_MINUTES
    ? value
    : MONITOR_RECENT_VISITS_DEFAULT_MINUTES;
}

/** Monitor 返回原始日志顺序，页面统一按时间倒序，保证“上一条”含义稳定（无效时间保持原顺序）。 */
export function sortRecentVisitsNewestFirst(visits: MonitorRecentVisit[]): MonitorRecentVisit[] {
  return [...visits].sort((left, right) => {
    const leftTime = Date.parse(left.timestamp ?? "");
    const rightTime = Date.parse(right.timestamp ?? "");
    if (Number.isNaN(leftTime) || Number.isNaN(rightTime) || leftTime === rightTime) return 0;
    return rightTime - leftTime;
  });
}

/** 包含毫秒的本地可读时间，与 Web formatLocalDateTime 一致。 */
export function formatLocalDateTime(date: Date): string {
  const pad = (value: number, length = 2): string => String(value).padStart(length, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + ` ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
    + `.${pad(date.getMilliseconds(), 3)}`;
}

export function formatRecentVisitTime(value: string | null | undefined): string {
  if (!value) return "-";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : formatLocalDateTime(date);
}

/** 复制格式：uid、goodsId、访问时间、trace 同一行；缺少时间时省略该段。 */
export function formatRecentVisitCopyText(visit: MonitorRecentVisit): string {
  const visitTime = visit.timestamp ? formatRecentVisitTime(visit.timestamp) : "";
  return "uid=" + visit.uid
    + " goodsId=" + visit.goodsId
    + (visitTime ? " " + visitTime : "")
    + " trace=" + visit.traceId;
}

function decodeUnicodeEscapes(value: string): string {
  return String(value)
    .replace(/\\u\{([0-9a-fA-F]{1,6})\}/g, (match, codePoint: string) => {
      const codePointNumber = Number.parseInt(codePoint, 16);
      return codePointNumber <= 0x10ffff ? String.fromCodePoint(codePointNumber) : match;
    })
    .replace(/\\u([0-9a-fA-F]{4})/g, (_match, codeUnit: string) =>
      String.fromCharCode(Number.parseInt(codeUnit, 16)));
}

function decodeUnicodeInJsonValue(value: unknown): unknown {
  if (typeof value === "string") return decodeUnicodeEscapes(value);
  if (Array.isArray(value)) return value.map(decodeUnicodeInJsonValue);
  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, childValue]) => [key, decodeUnicodeInJsonValue(childValue)]),
    );
  }
  return value;
}

/** 提取首个 RESP: 后的商详回包并还原嵌套 Unicode 转义，与 Web 的格式化商详回包逻辑一致。 */
export function parseGoodsDetailResponse(value: string): unknown {
  const marker = "RESP:";
  const markerIndex = String(value).indexOf(marker);
  if (markerIndex < 0) throw new Error("未找到 RESP: 标记");
  const responseText = String(value).slice(markerIndex + marker.length).trim();
  if (!responseText) throw new Error("RESP: 后没有可处理的 JSON");
  try {
    const response = decodeUnicodeInJsonValue(JSON.parse(responseText));
    if (!response || typeof response !== "object") {
      throw new Error("商详回包必须是 JSON 对象或数组");
    }
    return response;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    throw new Error(`RESP: 后的内容不是有效 JSON：${message}`);
  }
}

export function formatRecentVisitResponseJson(visit: MonitorRecentVisit): string {
  if (!visit.responseJson) {
    throw new Error(visit.responseTruncated
      ? "该条回包超过体积上限，后端未返回原始 JSON"
      : "该条记录没有原始回包");
  }
  const formatted = JSON.stringify(parseGoodsDetailResponse("RESP:" + visit.responseJson), null, 2);
  return formatted ?? "null";
}

/** 行内“复制JSON”按钮的可用状态说明，便于提示为什么被禁用。 */
export function describeRecentVisitJsonAction(visit: MonitorRecentVisit): string {
  if (visit.responseJson) return "复制经过格式化处理的商详回包 JSON";
  return visit.responseTruncated
    ? "回包超过体积上限，后端未返回原始 JSON"
    : "该条记录没有原始回包";
}
