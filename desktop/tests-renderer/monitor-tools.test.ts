/**
 * 「小工具 → Monitor 鉴权 / 最近商详访问记录」纯逻辑与静态接线测试。
 * 覆盖预设条件、分钟校验、ApiResponse/429 归一化、复制文案、RESP 回包格式化，
 * 以及 contract/preload/main/弹窗的关键安全与交互接线。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  MONITOR_AUTH_POLL_INTERVAL_MS,
  MONITOR_RECENT_VISITS_DEFAULT_MINUTES,
  MONITOR_RECENT_VISITS_MAX_MINUTES,
  MONITOR_RECENT_VISITS_MIN_MINUTES,
  MONITOR_RECENT_VISITS_MINUTES_ERROR,
  MONITOR_RECENT_VISITS_PRESETS,
  MONITOR_RECENT_VISITS_QUERY_MAIN,
  MONITOR_RECENT_VISITS_QUERY_SUB,
  MONITOR_SERVICE_DEFAULT_ORIGIN,
  MONITOR_TOOL_PATHS,
  describeRecentVisitJsonAction,
  formatLocalDateTime,
  formatRecentVisitCopyText,
  formatRecentVisitResponseJson,
  formatRecentVisitTime,
  getMonitorRecentVisitsPreset,
  interpretMonitorAuthOutcome,
  interpretMonitorRecentVisitsOutcome,
  normalizeMonitorAuthStatus,
  normalizeMonitorRecentVisitsResult,
  normalizeRecentVisitsMinutes,
  parseGoodsDetailResponse,
  parseMonitorApiEnvelope,
  parseRecentVisitsMinutes,
  parseRetryAfterSeconds,
  resolveMonitorAuthLabel,
  sortRecentVisitsNewestFirst,
  type MonitorHttpOutcome,
  type MonitorRecentVisit,
} from "../src/shared/tools-monitor.ts";

function visit(overrides: Partial<MonitorRecentVisit> = {}): MonitorRecentVisit {
  return {
    goodsId: "goods-1",
    uid: "uid-1",
    traceId: "trace-1",
    timestamp: "2026-12-20T01:02:03.004Z",
    responseJson: "{\"goods_id\":\"goods-1\"}",
    responseTruncated: false,
    ...overrides,
  };
}

function outcome(overrides: Partial<MonitorHttpOutcome> = {}): MonitorHttpOutcome {
  return {
    status: 200,
    ok: true,
    success: true,
    errorMsg: null,
    retryAfterSeconds: null,
    result: null,
    ...overrides,
  };
}

test("固定查询条件、路径、默认分钟与轮询间隔对齐 Web 前端", () => {
  assert.equal(MONITOR_RECENT_VISITS_QUERY_MAIN, "\"6046081566\" and \"renderResponse\"");
  assert.equal(MONITOR_RECENT_VISITS_QUERY_SUB, "\"6846484021681\" and \"renderResponse\"");
  assert.deepEqual(MONITOR_RECENT_VISITS_PRESETS.map((preset) => [preset.key, preset.label]), [
    ["main", "查询大号"],
    ["sub", "查询小号"],
  ]);
  assert.equal(getMonitorRecentVisitsPreset("main")?.query, MONITOR_RECENT_VISITS_QUERY_MAIN);
  assert.equal(getMonitorRecentVisitsPreset("sub")?.query, MONITOR_RECENT_VISITS_QUERY_SUB);
  assert.equal(getMonitorRecentVisitsPreset("other"), null);
  assert.equal(MONITOR_RECENT_VISITS_DEFAULT_MINUTES, 10);
  assert.equal(MONITOR_RECENT_VISITS_MIN_MINUTES, 1);
  assert.equal(MONITOR_RECENT_VISITS_MAX_MINUTES, 60);
  assert.equal(MONITOR_AUTH_POLL_INTERVAL_MS, 3000);
  assert.equal(MONITOR_TOOL_PATHS.authStatus, "/charles/monitor-log/auth/status");
  assert.equal(MONITOR_TOOL_PATHS.loginOpen, "/charles/monitor-log/login/open");
  assert.equal(MONITOR_TOOL_PATHS.recentVisits, "/charles/monitor-log/recent-visits");
  assert.equal(MONITOR_SERVICE_DEFAULT_ORIGIN, "http://hanshousang-hss.test.net");
});

test("最近商详时间范围只接受 1-60 的整数字符串", () => {
  assert.equal(parseRecentVisitsMinutes("10"), 10);
  assert.equal(parseRecentVisitsMinutes("1"), 1);
  assert.equal(parseRecentVisitsMinutes("60"), 60);
  assert.equal(parseRecentVisitsMinutes(" 7 "), 7);
  assert.equal(parseRecentVisitsMinutes(""), null);
  assert.equal(parseRecentVisitsMinutes("0"), null);
  assert.equal(parseRecentVisitsMinutes("61"), null);
  assert.equal(parseRecentVisitsMinutes("-1"), null);
  assert.equal(parseRecentVisitsMinutes("1.5"), null);
  assert.equal(parseRecentVisitsMinutes("1e1"), null);
  assert.equal(parseRecentVisitsMinutes("10分钟"), null);
  assert.equal(MONITOR_RECENT_VISITS_MINUTES_ERROR, "时间范围必须是1-60分钟的整数");
});

test("normalizeRecentVisitsMinutes 只接受 1-60 整数数字，其余回退默认 10 分钟", () => {
  assert.equal(normalizeRecentVisitsMinutes(1), 1);
  assert.equal(normalizeRecentVisitsMinutes(10), 10);
  assert.equal(normalizeRecentVisitsMinutes(60), 60);
  for (const value of [0, 61, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, "30", null, undefined, true, {}, []]) {
    assert.equal(normalizeRecentVisitsMinutes(value), 10);
  }
});

test("ApiResponse 包装解析保留 HTTP 状态、业务错误与 result", () => {
  const success = parseMonitorApiEnvelope(200, true, null, {
    success: true,
    errorCode: "1000000",
    errorMsg: "",
    result: { authenticated: true },
  });
  assert.equal(success.ok, true);
  assert.equal(success.success, true);
  assert.deepEqual(success.result, { authenticated: true });
  assert.equal(success.errorMsg, null);

  const failure = parseMonitorApiEnvelope(400, false, null, {
    success: false,
    errorMsg: "  time range invalid  ",
    result: { authenticated: false },
  });
  assert.equal(failure.ok, false);
  assert.equal(failure.success, false);
  assert.equal(failure.errorMsg, "time range invalid");
  assert.deepEqual(failure.result, { authenticated: false });

  const nonObject = parseMonitorApiEnvelope(502, false, null, "<html>bad gateway</html>");
  assert.equal(nonObject.success, false);
  assert.equal(nonObject.errorMsg, null);
  assert.equal(nonObject.result, null);

  const missingResult = parseMonitorApiEnvelope(200, true, null, { success: false, errorMsg: "x" });
  assert.equal(missingResult.result, null);
});

test("Retry-After 只接受正整数秒；缺失或非法时返回 null", () => {
  assert.equal(parseRetryAfterSeconds("18"), 18);
  assert.equal(parseRetryAfterSeconds(" 30 "), 30);
  assert.equal(parseRetryAfterSeconds("0"), null);
  assert.equal(parseRetryAfterSeconds("-5"), null);
  assert.equal(parseRetryAfterSeconds("1.5"), null);
  assert.equal(parseRetryAfterSeconds("Wed, 21 Oct 2026 07:28:00 GMT"), null);
  assert.equal(parseRetryAfterSeconds(null), null);
  assert.equal(parseRetryAfterSeconds("9007199254740993"), null);
});

test("鉴权状态文案对齐 Web monitor-auth-state.js", () => {
  assert.equal(resolveMonitorAuthLabel(null), "尚未初始化");
  assert.equal(resolveMonitorAuthLabel({ loginPending: true, authenticated: true }), "等待手机确认");
  assert.equal(resolveMonitorAuthLabel({ authenticated: true }), "鉴权有效");
  assert.equal(resolveMonitorAuthLabel({ sessionInitialized: true }), "需要重新登录");
  assert.equal(resolveMonitorAuthLabel({ profileInitialized: true }), "需要重新登录");
  assert.equal(resolveMonitorAuthLabel({ sessionInitialized: false, profileInitialized: false }), "尚未初始化");
});

test("鉴权状态归一化只保留安全元数据并限制长度", () => {
  const status = normalizeMonitorAuthStatus({
    sessionInitialized: true,
    profileInitialized: false,
    authenticated: true,
    loginPending: false,
    clientAvailable: null,
    message: "m".repeat(700),
    authMode: "x".repeat(80),
    loginWindowOpen: false,
    browserRunning: false,
    cookie: "should-not-pass",
    token: "should-not-pass",
  });
  assert.ok(status !== null);
  assert.equal(status?.sessionInitialized, true);
  assert.equal(status?.profileInitialized, false);
  assert.equal(status?.authenticated, true);
  assert.equal(status?.loginPending, false);
  assert.equal(status?.clientAvailable, null);
  assert.equal(status?.message?.length, 500);
  assert.equal(status?.authMode?.length, 32);
  assert.equal(status?.loginWindowOpen, false);
  assert.equal(status?.browserRunning, false);
  assert.equal("cookie" in status!, false);
  assert.equal("token" in status!, false);
  assert.equal(normalizeMonitorAuthStatus("not-an-object"), null);
  assert.equal(normalizeMonitorAuthStatus(null), null);
});

test("鉴权结果解释：检查以 result 为准，登录失败给出中文错误", () => {
  const checkNotLoggedIn = interpretMonitorAuthOutcome(
    outcome({ success: false, status: 200, result: { authenticated: false, loginPending: true, message: "wait" } }),
    "check",
  );
  assert.equal(checkNotLoggedIn.error, null);
  assert.equal(checkNotLoggedIn.status?.loginPending, true);

  const checkHttpError = interpretMonitorAuthOutcome(
    outcome({ status: 500, ok: false, success: false, errorMsg: "后端暂不可用" }),
    "check",
  );
  assert.equal(checkHttpError.status, null);
  assert.equal(checkHttpError.error, "后端暂不可用");

  const checkNoResult = interpretMonitorAuthOutcome(
    outcome({ status: 200, ok: true, success: true, result: null }),
    "check",
  );
  assert.equal(checkNoResult.error, "检查鉴权状态失败：后端未返回鉴权状态。");

  const checkFallback = interpretMonitorAuthOutcome(
    outcome({ status: 502, ok: false, success: false, result: null }),
    "check",
  );
  assert.equal(checkFallback.error, "检查鉴权状态失败：502");

  const loginFailed = interpretMonitorAuthOutcome(
    outcome({ status: 200, ok: true, success: false, errorMsg: "发起Monitor登录失败: 本机准入客户端未连接" }),
    "login",
  );
  assert.equal(loginFailed.error, "发起Monitor登录失败: 本机准入客户端未连接");

  const loginFallback = interpretMonitorAuthOutcome(
    outcome({ status: 500, ok: false, success: false, result: null }),
    "login",
  );
  assert.equal(loginFallback.error, "发起Monitor登录失败：500");

  const loginPending = interpretMonitorAuthOutcome(
    outcome({ result: { loginPending: true, authenticated: false } }),
    "login",
  );
  assert.equal(loginPending.error, null);
  assert.equal(loginPending.status?.loginPending, true);
});

test("最近商详错误分支对齐 Web：429 Retry-After、HTTP 错误、业务错误、空结果", () => {
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ status: 429, ok: false, retryAfterSeconds: 18 })),
    { result: null, error: "查询过于频繁，请在 18 秒后重试" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ status: 429, ok: false, retryAfterSeconds: null })),
    { result: null, error: "查询过于频繁，请稍后重试" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ status: 502, ok: false, errorMsg: "上游超时" })),
    { result: null, error: "上游超时" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ status: 502, ok: false })),
    { result: null, error: "查询请求失败（HTTP 502）" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ success: false, errorMsg: "KQL 语法错误" })),
    { result: null, error: "KQL 语法错误" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ success: false, result: null })),
    { result: null, error: "查询失败，后端未返回有效结果" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ success: true, result: null })),
    { result: null, error: "查询失败，后端未返回有效结果" },
  );
  assert.deepEqual(
    interpretMonitorRecentVisitsOutcome(outcome({ status: 0, ok: false, success: false, errorMsg: "无法连接 Monitor 服务（已尝试 http://hanshousang-hss.test.net）。请检查网络连接后重试。" })),
    { result: null, error: "无法连接 Monitor 服务（已尝试 http://hanshousang-hss.test.net）。请检查网络连接后重试。" },
  );
});

test("最近商详结果归一化补齐缺省值、过滤非法访问并忽略额外字段", () => {
  const normalized = normalizeMonitorRecentVisitsResult({
    query: "q",
    startTime: "2026-12-20T01:00:00Z",
    endTime: "2026-12-20T01:10:00Z",
    hitCount: 3,
    parsedCount: 2,
    skippedCount: 1,
    storedCount: 2,
    insertedCount: 1,
    limitReached: true,
    latencyMs: 123.5,
    extra: "ignored",
    visits: [
      {
        goodsId: "g1",
        uid: "u1",
        traceId: "t1",
        timestamp: "2026-12-20T01:05:00Z",
        responseJson: "REL",
        responseTruncated: true,
        extra: "ignored",
      },
      "bad-entry",
      { goodsId: 1, uid: null, responseJson: { raw: true }, responseTruncated: "yes" },
    ],
  });
  assert.ok(normalized !== null);
  assert.equal(normalized?.query, "q");
  assert.equal(normalized?.hitCount, 3);
  assert.equal(normalized?.limitReached, true);
  assert.equal(normalized?.latencyMs, 123.5);
  assert.equal(normalized?.visits.length, 2);
  assert.deepEqual(normalized?.visits[0], {
    goodsId: "g1",
    uid: "u1",
    traceId: "t1",
    timestamp: "2026-12-20T01:05:00Z",
    responseJson: "REL",
    responseTruncated: true,
  });
  assert.deepEqual(normalized?.visits[1], {
    goodsId: "",
    uid: "",
    traceId: "",
    timestamp: null,
    responseJson: null,
    responseTruncated: false,
  });
  assert.equal(normalized?.visits[0] && "extra" in normalized.visits[0], false);

  const empty = normalizeMonitorRecentVisitsResult({ visits: "bad" });
  assert.deepEqual(empty?.visits, []);
  assert.equal(empty?.hitCount, 0);
  assert.equal(empty?.limitReached, false);
  assert.equal(normalizeMonitorRecentVisitsResult(null), null);
});

test("查询成功后按访问时间倒序且不修改原数组", () => {
  const older = visit({ goodsId: "old", traceId: "t-old", timestamp: "2026-12-20T01:00:00.000Z" });
  const newest = visit({ goodsId: "new", traceId: "t-new", timestamp: "2026-12-20T01:03:00.000Z" });
  const middle = visit({ goodsId: "mid", traceId: "t-mid", timestamp: "2026-12-20T01:02:00.000Z" });
  const original = [older, newest, middle];
  const sorted = sortRecentVisitsNewestFirst(original);
  assert.deepEqual(sorted.map((item) => item.goodsId), ["new", "mid", "old"]);
  assert.deepEqual(original.map((item) => item.goodsId), ["old", "new", "mid"]);

  const interpreted = interpretMonitorRecentVisitsOutcome(outcome({
    result: {
      query: "q",
      hitCount: 3,
      visits: [older, newest, middle],
    },
  }));
  assert.equal(interpreted.error, null);
  assert.deepEqual(interpreted.result?.visits.map((item) => item.goodsId), ["new", "mid", "old"]);
  assert.equal(interpreted.result?.query, "q");
  assert.equal(interpreted.result?.visits[0].goodsId, "new");
});

test("访问时间按本地时区格式化为 YYYY-MM-DD HH:mm:ss.SSS 且复制文案与 Web 一致", () => {
  const date = new Date(2026, 11, 20, 9, 5, 7, 8);
  assert.equal(formatLocalDateTime(date), "2026-12-20 09:05:07.008");
  const timestamp = "2026-12-20T01:02:03.004Z";
  assert.equal(formatRecentVisitTime(timestamp), formatLocalDateTime(new Date(timestamp)));
  assert.equal(formatRecentVisitTime(null), "-");
  assert.equal(formatRecentVisitTime(""), "-");
  assert.equal(formatRecentVisitTime("not-a-date"), "not-a-date");

  const full = visit({ uid: "u1", goodsId: "g1", traceId: "t1", timestamp });
  assert.equal(
    formatRecentVisitCopyText(full),
    `uid=u1 goodsId=g1 ${formatLocalDateTime(new Date(timestamp))} trace=t1`,
  );
  const noTime = visit({ uid: "u1", goodsId: "g1", traceId: "t1", timestamp: null });
  assert.equal(formatRecentVisitCopyText(noTime), "uid=u1 goodsId=g1 trace=t1");
});

test("RESP 商详回包格式化：还原嵌套 Unicode 转义并输出 2 空格 JSON", () => {
  const raw = String.raw`prefix RESP: {"a":"\u4f60\u597d","b":["\\u{1F600}"],"nested":"{\"x\":\"\\u4f60\\u597d\"}","n":{"c":1}}`;
  const parsed = parseGoodsDetailResponse(raw) as { a: string; b: string[]; nested: string; n: { c: number } };
  assert.equal(parsed.a, "你好");
  assert.deepEqual(parsed.b, ["😀"]);
  assert.equal(parsed.nested, '{"x":"你好"}');
  assert.deepEqual(parsed.n, { c: 1 });

  const formatted = formatRecentVisitResponseJson(visit({ responseJson: raw.slice(raw.indexOf("RESP:") + 5) }));
  assert.equal(formatted, JSON.stringify(parsed, null, 2));
  assert.match(formatted, /\n  "a": "你好"/);

  assert.throws(() => parseGoodsDetailResponse("no marker"), /未找到 RESP: 标记/);
  assert.throws(() => parseGoodsDetailResponse("RESP:   "), /RESP: 后没有可处理的 JSON/);
  assert.throws(() => parseGoodsDetailResponse("RESP: {broken"), /RESP: 后的内容不是有效 JSON：/);
  assert.throws(() => parseGoodsDetailResponse("RESP: 123"), /商详回包必须是 JSON 对象或数组/);
  assert.deepEqual(parseGoodsDetailResponse("RESP: [1,2]"), [1, 2]);
  assert.throws(
    () => formatRecentVisitResponseJson(visit({ responseJson: null })),
    /该条记录没有原始回包/,
  );
  assert.throws(
    () => formatRecentVisitResponseJson(visit({ responseJson: null, responseTruncated: true })),
    /该条回包超过体积上限，后端未返回原始 JSON/,
  );
  assert.equal(describeRecentVisitJsonAction(visit()), "复制经过格式化处理的商详回包 JSON");
  assert.match(describeRecentVisitJsonAction(visit({ responseJson: null })), /没有原始回包/);
  assert.match(describeRecentVisitJsonAction(visit({ responseJson: null, responseTruncated: true })), /超过体积上限/);
});

/* ---------- 静态接线与安全边界 ---------- */

const contractSource = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
const preloadSource = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");
const dialogSource = readFileSync(new URL("../src/renderer/tools/QrToolDialog.tsx", import.meta.url), "utf8");
const monitorUiSource = readFileSync(new URL("../src/renderer/tools/MonitorTools.tsx", import.meta.url), "utf8");
const stylesSource = readFileSync(new URL("../src/renderer/styles/qr-tool.css", import.meta.url), "utf8");

test("contract 声明 Monitor IPC 通道与桥方法，preload 只做 invoke 薄封装", () => {
  assert.match(contractSource, /monitorAuthStatus: "pmd:monitor-auth-status"/);
  assert.match(contractSource, /monitorLoginOpen: "pmd:monitor-login-open"/);
  assert.match(contractSource, /monitorRecentVisits: "pmd:monitor-recent-visits"/);
  assert.match(contractSource, /checkMonitorAuthStatus\(\): Promise<MonitorHttpOutcome>;/);
  assert.match(contractSource, /startMonitorLogin\(\): Promise<MonitorHttpOutcome>;/);
  assert.match(contractSource, /queryMonitorRecentVisits\(request: MonitorRecentVisitsQueryRequest\): Promise<MonitorHttpOutcome>;/);

  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.monitorAuthStatus\) as Promise<MonitorHttpOutcome>/);
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.monitorLoginOpen\) as Promise<MonitorHttpOutcome>/);
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.monitorRecentVisits, request\) as Promise<MonitorHttpOutcome>/);
});

test("主进程 Monitor IPC 只接受主窗口 sender，并以统一中文错误包装", () => {
  assert.match(
    mainSource,
    /handleIpc\(IPC\.monitorAuthStatus, \(event\) => \{[\s\S]{0,200}?assertMainWindowSender\(event\);[\s\S]{0,300}?handleMonitorAuthStatus\);/,
  );
  assert.match(
    mainSource,
    /handleIpc\(IPC\.monitorLoginOpen, \(event\) => \{[\s\S]{0,200}?assertMainWindowSender\(event\);[\s\S]{0,300}?handleMonitorLoginOpen\);/,
  );
  assert.match(
    mainSource,
    /handleIpc\(IPC\.monitorRecentVisits, \(event, request\) => \{[\s\S]{0,200}?assertMainWindowSender\(event\);[\s\S]{0,300}?handleMonitorRecentVisits\(request\)\);/,
  );
});

test("主进程只请求线上 Web 同域服务，校验预设与分钟数，网络响应有界且不写日志", () => {
  const monitorSection = mainSource.slice(
    mainSource.indexOf("// ---------- 小工具：Monitor 日志鉴权与最近商详"),
    mainSource.indexOf("function registerIpcHandlers() {"),
  );
  assert.ok(monitorSection.length > 1000, "应能定位 Monitor 主进程代码段");
  assert.match(monitorSection, /const MONITOR_SERVICE_DEFAULT_ORIGINS = \[MONITOR_SERVICE_DEFAULT_ORIGIN\] as const;/);
  assert.match(monitorSection, /process\.env\.PMD_CHARLES_ORIGIN/);
  assert.doesNotMatch(monitorSection, /127\.0\.0\.1:3000|127\.0\.0\.1:9090|localhost/);
  assert.match(monitorSection, /无法连接 Monitor 服务（已尝试/);
  assert.match(monitorSection, /url\.protocol === "http:" \|\| url\.protocol === "https:"/);
  assert.match(monitorSection, /url\.username === ""[\s\S]{0,120}?url\.password === ""/);
  assert.match(monitorSection, /url\.pathname === "\/"/);
  assert.match(monitorSection, /const MONITOR_RESPONSE_MAX_BYTES = 32 \* 1024 \* 1024;/);
  assert.match(monitorSection, /readBoundedBody\(response, MONITOR_RESPONSE_MAX_BYTES\)/);
  assert.match(monitorSection, /if \(bounded\.overflowed\)/);
  assert.match(monitorSection, /requestMonitorEndpoint\(MONITOR_TOOL_PATHS\.authStatus, "GET", undefined, MONITOR_AUTH_TIMEOUT_MS\)/);
  assert.match(monitorSection, /requestMonitorEndpoint\(MONITOR_TOOL_PATHS\.loginOpen, "POST", undefined, MONITOR_LOGIN_TIMEOUT_MS\)/);
  assert.match(monitorSection, /requestMonitorEndpoint\([\s\S]{0,120}?MONITOR_TOOL_PATHS\.recentVisits,[\s\S]{0,80}?"POST",[\s\S]{0,80}?\{ query: preset\.query, minutes: request\.minutes \}/);
  assert.match(monitorSection, /getMonitorRecentVisitsPreset\(record\.preset\)/);
  assert.match(monitorSection, /typeof minutes !== "number"/);
  assert.match(monitorSection, /!Number\.isInteger\(minutes\)/);
  assert.match(monitorSection, /minutes < MONITOR_RECENT_VISITS_MIN_MINUTES/);
  assert.match(monitorSection, /minutes > MONITOR_RECENT_VISITS_MAX_MINUTES/);
  assert.doesNotMatch(monitorSection, /record\.query|rawRequest\.query/);
  assert.match(monitorSection, /parseMonitorApiEnvelope\([\s\S]{0,200}?parseRetryAfterSeconds\(response\.headers\.get\("retry-after"\)\)/);
  assert.match(monitorSection, /net\.fetch\(origin \+ path/);
  assert.doesNotMatch(monitorSection, /console\.|logLine|appendFile|writeFileSync|shell\.openExternal/);
  assert.doesNotMatch(monitorSection, /请求 Charles|Charles 服务/);
});

test("渲染层 Monitor 模块只走 window.desktop IPC，不直接联网或读取本地凭据", () => {
  assert.doesNotMatch(monitorUiSource, /\bfetch\s*\(|XMLHttpRequest|WebSocket|ipcRenderer|document\.cookie|localStorage|sessionStorage/);
  assert.match(monitorUiSource, /window\.desktop\.checkMonitorAuthStatus\(\)/);
  assert.match(monitorUiSource, /window\.desktop\.startMonitorLogin\(\)/);
  assert.match(monitorUiSource, /window\.desktop\.queryMonitorRecentVisits\(\{/);
  assert.doesNotMatch(monitorUiSource, /navigator\.clipboard\.read/);
  assert.doesNotMatch(dialogSource, /navigator\.clipboard\.read/);
});

test("鉴权模块：打开即检查，登录后 pending 期间每 3 秒串行轮询，关闭后忽略返回", () => {
  assert.match(monitorUiSource, /useEffect\(\(\) => \{[\s\S]{0,200}?mountedRef\.current = true;[\s\S]{0,100}?void runAuthRequest\("status"\);[\s\S]{0,300}?\}, \[runAuthRequest\]\);/);
  assert.match(monitorUiSource, /const loginPending = monitorAuth\?\.loginPending === true;/);
  assert.match(monitorUiSource, /if \(!loginPending\) return;/);
  assert.match(monitorUiSource, /window\.setTimeout\(\(\) => \{ void poll\(\); \}, MONITOR_AUTH_POLL_INTERVAL_MS\)/);
  assert.match(monitorUiSource, /if \(manualBusyRef\.current\) \{[\s\S]{0,80}?schedule\(\);[\s\S]{0,40}?return;/);
  assert.match(monitorUiSource, /if \(view\.error !== null\) \{[\s\S]{0,80}?setAuthError\(view\.error\);[\s\S]{0,40}?return;/);
  assert.match(monitorUiSource, /if \(view\.status\?\.loginPending === true\) schedule\(\);/);
  assert.match(monitorUiSource, /return \(\) => \{[\s\S]{0,120}?cancelled = true;[\s\S]{0,160}?window\.clearTimeout\(timer\);/);
  assert.match(monitorUiSource, /\{loginPending \? "等待手机确认…" : authAction === "open" \? "正在登录…" : "登录"\}/);
  assert.match(monitorUiSource, /\{authAction === "status" \? "检查中…" : "检查鉴权状态"\}/);
  assert.match(monitorUiSource, /disabled=\{authActionInFlight \|\| loginPending\}/);
  assert.match(monitorUiSource, /登录凭据仅由后端管理并保存在服务端私有会话文件中；页面不接收、展示或导出 Cookie 和 Token/);
  assert.match(monitorUiSource, /Monitor · 线上服务/);
  assert.doesNotMatch(monitorUiSource, /Monitor · 本机服务|只请求本机/);
  assert.doesNotMatch(dialogSource, /只请求本机 Charles|只请求本机服务/);
});

test("最近商详模块：固定大号/小号按钮、loading 防重、自动复制上一条、手动复制与空态/警告", () => {
  assert.match(monitorUiSource, /时间范围默认最近 \{MONITOR_RECENT_VISITS_DEFAULT_MINUTES\} 分钟/);
  assert.match(monitorUiSource, /\{MONITOR_RECENT_VISITS_PRESETS\.map\(\(preset\) => \(/);
  assert.match(monitorUiSource, /disabled=\{loading\}/);
  assert.match(monitorUiSource, /loadingKey === preset\.key \? "查询中…" : preset\.label/);
  assert.match(monitorUiSource, /const previousVisit = nextResult\.visits\.length > 1 \? nextResult\.visits\[1\] : nextResult\.visits\[0\];/);
  assert.match(monitorUiSource, /nextResult\.visits\.length > 1 \? "上一条访问记录" : "最新一条访问记录"/);
  assert.match(monitorUiSource, /const parsedMinutes = parseRecentVisitsMinutes\(minutes\);/);
  assert.match(monitorUiSource, /setMessage\(MONITOR_RECENT_VISITS_MINUTES_ERROR\);/);
  assert.match(monitorUiSource, /const outcome = await window\.desktop\.queryMonitorRecentVisits\(\{[\s\S]{0,120}?preset: preset\.key,[\s\S]{0,80}?minutes: parsedMinutes,[\s\S]{0,40}?\}\);/);
  for (const text of [
    "该时间范围内没有匹配的商详访问。",
    "已达到 Monitor 单次查询上限，结果可能不完整，请缩短时间范围或缩小查询条件。",
    "复制最新一条",
    "复制最新一条 JSON",
    "复制JSON",
    "查询窗口",
    "命中日志",
    "解析成功",
    "入库商品",
    "新增入库",
    "跳过日志",
    "查询耗时",
    "最新一条访问记录",
    "该条访问记录",
    "该条访问记录的",
  ]) {
    assert.ok(monitorUiSource.includes(text), `缺少文案：${text}`);
  }
  assert.match(monitorUiSource, /role=\{copyFeedback\.error \? "alert" : "status"\}/);
  assert.match(monitorUiSource, /aria-label="查询统计"/);
  assert.match(monitorUiSource, /aria-label="最近商详访问记录"/);
});

test("弹窗按 Web 常用工具页使用页签，默认最近商详；模块保持挂载并仅对可见面板开放焦点", () => {
  assert.match(dialogSource, /type ToolTab = "monitor" \| "qr";/);
  assert.match(dialogSource, /useState<ToolTab>\("monitor"\)/);
  assert.match(dialogSource, /role="tablist"/);
  assert.match(dialogSource, /role="tab"/);
  assert.match(dialogSource, /aria-selected=\{activeTab === "monitor"\}/);
  assert.match(dialogSource, /aria-selected=\{activeTab === "qr"\}/);
  assert.match(dialogSource, /aria-controls="qr-tool-panel-monitor"/);
  assert.match(dialogSource, /aria-controls="qr-tool-panel-qr"/);
  assert.match(dialogSource, /role="tabpanel"/);
  assert.match(dialogSource, /hidden=\{activeTab !== "monitor"\}/);
  assert.match(dialogSource, /hidden=\{activeTab !== "qr"\}/);
  assert.match(monitorUiSource, /useState\(\(\) => String\(normalizeRecentVisitsMinutes\(initialMinutes\)\)\)/);
  assert.match(monitorUiSource, /const prevInitialMinutesRef = useRef<number>\(normalizeRecentVisitsMinutes\(initialMinutes\)\);/);
  assert.match(monitorUiSource, /useEffect\(\(\) => \{\s*const normalized = normalizeRecentVisitsMinutes\(initialMinutes\);\s*if \(prevInitialMinutesRef\.current !== normalized\) \{\s*prevInitialMinutesRef\.current = normalized;\s*setMinutes\(String\(normalized\)\);\s*\}\s*\}, \[initialMinutes\]\);/);
  assert.match(monitorUiSource, /const handleMinutesChange = useCallback\(\(nextValue: string\): void => \{\s*setMinutes\(nextValue\);\s*const parsedMinutes = parseRecentVisitsMinutes\(nextValue\);\s*if \(parsedMinutes !== null\) \{\s*prevInitialMinutesRef\.current = parsedMinutes;\s*onMinutesChange\?\.\(parsedMinutes\);\s*\}\s*\}, \[onMinutesChange\]\);/);
  assert.match(monitorUiSource, /onChange=\{\(event\) => handleMinutesChange\(event\.target\.value\)\}/);
  assert.match(appSource, /const updateMonitorRecentVisitsMinutes = useCallback\(\(minutes: number\) => \{[\s\S]{0,300}?savePreferences\(next\);/);
  assert.match(appSource, /monitorRecentVisitsMinutes=\{preferences\.monitorRecentVisitsMinutes\}/);
  assert.match(appSource, /onMonitorRecentVisitsMinutesChange=\{updateMonitorRecentVisitsMinutes\}/);
  assert.match(dialogSource, /id="qr-tool-panel-monitor"[\s\S]{0,300}?<MonitorAuthModule \/>[\s\S]{0,80}?<RecentVisitsModule\s+initialMinutes=\{monitorRecentVisitsMinutes\}\s+onMinutesChange=\{onMonitorRecentVisitsMinutesChange\}\s*\/>/);
  assert.match(dialogSource, /event\.key !== "ArrowLeft" && event\.key !== "ArrowRight"/);
  assert.match(dialogSource, /if \(activeTabRef\.current !== "qr"\) return;/);
  assert.match(dialogSource, /target\.tagName === "INPUT"/);
  const monitorTab = dialogSource.indexOf("id=\"qr-tool-tab-monitor\"");
  const qrTab = dialogSource.indexOf("id=\"qr-tool-tab-qr\"");
  assert.ok(monitorTab > 0 && qrTab > monitorTab, "页签顺序应为 最近商详 → 二维码解析");
});

test("顶栏使用工具图标且弹窗 Tab/最近商详样式保留隐藏面板与横向滚动", () => {
  assert.match(appSource, /import \{ QrToolDialog, ToolsGlyph \} from "\.\/tools\/QrToolDialog";/);
  assert.match(appSource, /<ToolsGlyph \/>/);
  assert.doesNotMatch(appSource, /QrToolGlyph/);
  assert.match(dialogSource, /export function ToolsGlyph\(\)/);
  assert.doesNotMatch(dialogSource, /export function QrToolGlyph\(\)/);
  assert.match(stylesSource, /\.qr-tool-tabs \{/);
  assert.match(stylesSource, /\.qr-tool-panel-group\[hidden\] \{\s*display: none;/);
  assert.match(stylesSource, /\.monitor-table-wrap \{[\s\S]{0,80}?overflow-x: auto;/);
  assert.match(stylesSource, /\.monitor-table \{[\s\S]{0,100}?min-width: 660px;/);
  assert.match(stylesSource, /@media \(max-width: 620px\)/);
});
