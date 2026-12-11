/** 本机真实 HTTP + 官方 SDK 协议回归。后端是明确的测试替身，不代表真机验收。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const { promises: fs } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createServer, request: httpRequest } = require("node:http");
const { Client, StreamableHTTPClientTransport } = require("@modelcontextprotocol/client");
const { PhoneMcpService, McpUserError } = require("../dist-electron/electron/mcp-server.js");

const CAPTURE = { captureId: "a".repeat(24), width: 120, height: 267, rotation: 0,
  capturedAt: "2026-11-18T00:00:00.000Z", expiresInMs: 60000, data: "dGVzdC1vbmx5" };
const OCR = {
  captureId: CAPTURE.captureId, width: CAPTURE.width, height: CAPTURE.height, rotation: CAPTURE.rotation,
  capturedAt: CAPTURE.capturedAt, expiresInMs: CAPTURE.expiresInMs,
  items: [{ text: "设置", confidence: 0.98, box: { x: 10, y: 20, w: 30, h: 12 },
    normalized: { x: 10 / 120, y: 20 / 267, w: 30 / 120, h: 12 / 267 } }],
  elapsedMs: 42,
};

async function fixture(t, options = {}) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "pmd-mcp-test-"));
  const settingsPath = path.join(dir, "mcp.json");
  const calls = [];
  const backend = {
    configure: async (grant) => { calls.push(["configure", grant]); },
    screenshot: async () => ({ ...CAPTURE }),
    ocr: async (_grant, _id, mode) => {
      calls.push(["ocr", mode]);
      return { ...OCR, items: OCR.items.map((item) => ({ ...item })) };
    },
    interact: async (_grant, _id, event) => {
      calls.push(["interact", event]);
      return { completed: true, captureId: event.captureId, action: event.action, verification: "请重新截图确认。" };
    },
    cancel: async (...args) => { calls.push(["cancel", ...args]); },
    ...options.backend,
  };
  const service = new PhoneMcpService({ platform: "darwin", version: "0.1.21", settingsPath,
    backend, port: 0, ...options, backend });
  t.after(async () => { await service.close(); await fs.rm(dir, { recursive: true, force: true }); });
  return { service, settingsPath, calls, backend };
}

async function rpc(service, method, params = {}, extraHeaders = {}) {
  const state = service.connectionConfig();
  const response = await fetch(state.url, { method: "POST", headers: {
    Authorization: "Bearer " + state.token,
    "Content-Type": "application/json", Accept: "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25", ...extraHeaders,
  }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }) });
  // 2025 客户端的兼容入口允许 SSE；这是测试解包器，不改变产品协议。
  if (response.headers.get("content-type")?.includes("text/event-stream")) {
    response.json = async () => {
      const data = (await response.text()).split("\n").filter((line) => line.startsWith("data: "));
      assert.ok(data.length);
      return JSON.parse(data.at(-1).slice(6));
    };
  }
  return response;
}

test("官方 2.4 SDK 客户端可以连接、列工具、截图与发送手势", async (t) => {
  const { service } = await fixture(t);
  await service.setEnabled(true);
  const state = service.connectionConfig();
  const client = new Client({ name: "phone-media-regression", version: "1" });
  const transport = new StreamableHTTPClientTransport(new URL(state.url), { requestInit: { headers: { Authorization: "Bearer " + state.token } } });
  t.after(() => client.close());
  await client.connect(transport);
  assert.equal((await client.listTools()).tools.length, 3);
  const screenshot = await client.callTool({ name: "phone_screenshot", arguments: {} });
  assert.equal(screenshot.content[0].type, "image");
  const result = await client.callTool({ name: "phone_interact", arguments: { captureId: CAPTURE.captureId, action: "tap", x: 2, y: 3 } });
  assert.equal(result.structuredContent.completed, true);
});

test("默认关闭，不监听、不发放 token、不调用手机；显式开启后只绑定 loopback", async (t) => {
  const { service, calls } = await fixture(t);
  assert.deepEqual(await service.restore(), { supported: true, enabled: false, phase: "off", busy: false, url: null, error: null });
  assert.equal(service.connectionConfig(), null);
  assert.equal(calls.length, 0);
  const state = await service.setEnabled(true);
  assert.equal(state.phase, "on");
  assert.match(state.url, /^http:\/\/127\.0\.0\.1:\d+\/mcp$/);
  assert.equal(Object.hasOwn(state, "token"), false);
  assert.match(service.connectionConfig().token, /^[A-Za-z0-9_-]{43}$/);
});

test("标准初始化与 tools/list：截图、OCR 和交互三个工具", async (t) => {
  const { service } = await fixture(t);
  await service.setEnabled(true);
  const init = await (await rpc(service, "initialize", { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "pmd-test", version: "1" } })).json();
  assert.equal(init.result.serverInfo.name, "phone-media-mcp-server");
  const response = await rpc(service, "tools/list");
  assert.equal(response.status, 200);
  const { result } = await response.json();
  assert.deepEqual(result.tools.map((tool) => tool.name).sort(), ["phone_interact", "phone_ocr", "phone_screenshot"]);
  assert.equal(result.tools.find((tool) => tool.name === "phone_interact").annotations.destructiveHint, true);
  assert.equal(result.tools.find((tool) => tool.name === "phone_ocr").annotations.readOnlyHint, true);
});

test("截图用原生 image 内容块，structuredContent 不重复图片或暴露路径", async (t) => {
  const { service } = await fixture(t);
  await service.setEnabled(true);
  const { result } = await (await rpc(service, "tools/call", { name: "phone_screenshot", arguments: {} })).json();
  assert.equal(result.isError, undefined);
  assert.equal(result.content[0].type, "image");
  assert.equal(result.content[0].mimeType, "image/png");
  assert.equal(result.content[0].data, CAPTURE.data);
  assert.equal(result.structuredContent.width, 120);
  assert.equal(result.structuredContent.data, undefined);
  assert.equal(result.structuredContent.path, undefined);
});

test("phone_ocr 返回文字与截图元数据，不返回图片，也不消费 captureId", async (t) => {
  const { service, calls } = await fixture(t);
  await service.setEnabled(true);
  const { result } = await (await rpc(service, "tools/call", { name: "phone_ocr", arguments: {} })).json();
  assert.equal(result.isError, undefined);
  assert.equal(result.content.length, 1);
  assert.equal(result.content[0].type, "text");
  assert.doesNotMatch(JSON.stringify(result), /dGVzdC1vbmx5|"type":"image"|"data":/);
  assert.equal(result.structuredContent.captureId, CAPTURE.captureId);
  assert.equal(result.structuredContent.width, 120);
  assert.equal(result.structuredContent.items[0].text, "设置");
  assert.equal(result.structuredContent.items[0].box.w, 30);
  assert.equal(result.structuredContent.items[0].normalized.w, 0.25);
  assert.equal(result.structuredContent.elapsedMs, 42);
  assert.deepEqual(calls.filter((call) => call[0] === "ocr"), [["ocr", "accurate"]]);
  assert.equal(calls.some((call) => call[0] === "interact"), false);
  const interaction = await (await rpc(service, "tools/call", {
    name: "phone_interact", arguments: { captureId: CAPTURE.captureId, action: "tap", x: 2, y: 3 },
  })).json();
  assert.equal(interaction.result.structuredContent.completed, true);
  assert.equal(calls.filter((call) => call[0] === "interact").length, 1);
});

test("phone_ocr fast 模式透传；非法 mode 不调用后端", async (t) => {
  const { service, calls } = await fixture(t);
  await service.setEnabled(true);
  const { result } = await (await rpc(service, "tools/call", { name: "phone_ocr", arguments: { mode: "fast" } })).json();
  assert.equal(result.isError, undefined);
  assert.deepEqual(calls.filter((call) => call[0] === "ocr"), [["ocr", "fast"]]);
  const before = calls.filter((call) => call[0] === "ocr").length;
  const invalid = await (await rpc(service, "tools/call", { name: "phone_ocr", arguments: { mode: "balanced" } })).json();
  assert.ok(invalid.error || invalid.result?.isError, JSON.stringify(invalid));
  assert.equal(calls.filter((call) => call[0] === "ocr").length, before);
});

test("phone_ocr 固定错误码和超限结果返回中文安全提示", async (t) => {
  const unavailable = await fixture(t, { backend: { ocr: async () => { throw new McpUserError("ocr_unavailable"); } } });
  await unavailable.service.setEnabled(true);
  const { result } = await (await rpc(unavailable.service, "tools/call", { name: "phone_ocr", arguments: {} })).json();
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /OCR 组件不可用/);
  assert.doesNotMatch(JSON.stringify(result), /secret|\/private|token/);
  assert.match(new McpUserError("ocr_language_missing").message, /语言包/);

  const tooMany = await fixture(t, { backend: { ocr: async () => ({
    ...OCR, items: Array.from({ length: 201 }, () => OCR.items[0]),
  }) } });
  await tooMany.service.setEnabled(true);
  const limited = await (await rpc(tooMany.service, "tools/call", { name: "phone_ocr", arguments: {} })).json();
  assert.equal(limited.result.isError, true);
  assert.match(limited.result.content[0].text, /OCR 上限/);
});

test("交互回执和严格 schema：未知字段、越界值、滑动缺终点不发给后端", async (t) => {
  const { service, calls } = await fixture(t);
  await service.setEnabled(true);
  for (const event of [{ action: "shell", x: 1, y: 1 }, { action: "tap", x: -1, y: 1 },
    { action: "swipe", x: 1, y: 1 }, { action: "long_press", x: 1, y: 1, durationMs: 100 },
    { action: "tap", x: 1, y: 1, command: "no" }]) {
    const response = await rpc(service, "tools/call", { name: "phone_interact", arguments: { captureId: CAPTURE.captureId, ...event } });
    const result = await response.json();
    assert.ok(result.error || result.result?.isError, JSON.stringify(result));
  }
  assert.equal(calls.filter((call) => call[0] === "interact").length, 0);
  const event = { captureId: CAPTURE.captureId, action: "swipe", x: 1, y: 200, endX: 1, endY: 10, durationMs: 300 };
  const { result } = await (await rpc(service, "tools/call", { name: "phone_interact", arguments: event })).json();
  assert.equal(result.structuredContent.completed, true);
  assert.deepEqual(calls.find((call) => call[0] === "interact")[1], event);
});

test("无令牌、错误令牌、浏览器 Origin 与 DNS rebinding Host 均被拒绝", async (t) => {
  const { service } = await fixture(t);
  await service.setEnabled(true);
  for (const [headers, status] of [[{ Authorization: "" }, 401], [{ Authorization: "Bearer wrong" }, 401],
    [{ Origin: "https://example.com" }, 403], [{ Origin: "null" }, 403]]) {
    assert.equal((await rpc(service, "tools/list", {}, headers)).status, status, JSON.stringify(headers));
  }
  // undici/fetch 会重写 Host，使用 Node HTTP 验证真实的 rebinding 报文。
  const state = service.connectionConfig();
  const status = await new Promise((resolve, reject) => {
    const req = httpRequest(state.url, { method: "POST", headers: { Host: "attacker.example", Authorization: "Bearer " + state.token } }, (res) => {
      res.resume(); resolve(res.statusCode);
    });
    req.on("error", reject); req.end("{}");
  });
  assert.equal(status, 403);
});

test("请求体有界，路径和 HTTP 方法白名单，无开放 GET/SSE", async (t) => {
  const { service } = await fixture(t);
  await service.setEnabled(true);
  const { url, token } = service.connectionConfig();
  const headers = { Authorization: "Bearer " + token, "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
  assert.equal((await fetch(url, { headers })).status, 405);
  assert.equal((await fetch(url + "/other", { method: "POST", headers, body: "{}" })).status, 404);
  assert.equal((await fetch(url, { method: "POST", headers, body: "x".repeat(33 * 1024) })).status, 413);
});

test("后端错误只返回固定安全提示，不泄露设备、路径、令牌", async (t) => {
  const { service } = await fixture(t, { backend: { screenshot: async () => { throw new Error("secret-device /private/media/name.png token=hidden"); } } });
  await service.setEnabled(true);
  const { result } = await (await rpc(service, "tools/call", { name: "phone_screenshot", arguments: {} })).json();
  assert.equal(result.isError, true);
  assert.doesNotMatch(JSON.stringify(result), /secret-device|name.png|hidden/);
});

test("固定错误码为可恢复中文提示", async (t) => {
  const { service } = await fixture(t, { backend: { screenshot: async () => { throw new McpUserError("mirror_unavailable"); } } });
  await service.setEnabled(true);
  const { result } = await (await rpc(service, "tools/call", { name: "phone_screenshot", arguments: {} })).json();
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /打开高清 USB 投屏/);
});

test("关闭开关中止在飞请求，撤销后端权限且端口不可再访问", async (t) => {
  let entered;
  const started = new Promise((resolve) => { entered = resolve; });
  const { service, calls } = await fixture(t, { backend: { screenshot: async (_grant, _id, signal) => {
    entered();
    await new Promise((resolve) => signal.addEventListener("abort", resolve, { once: true }));
    throw new McpUserError("cancelled");
  } } });
  await service.setEnabled(true);
  const url = service.state().url;
  const request = rpc(service, "tools/call", { name: "phone_screenshot", arguments: {} }).catch(() => null);
  await started;
  assert.equal(service.state().busy, true);
  const off = await service.setEnabled(false);
  assert.equal(off.enabled, false);
  assert.equal(service.connectionConfig(), null);
  await request;
  await assert.rejects(fetch(url));
  assert.ok(calls.some((call) => call[0] === "configure" && call[1] === null));
  assert.ok(calls.some((call) => call[0] === "cancel"));
});

test("客户端断开会发送取消，后续请求不积压", async (t) => {
  let entered;
  const started = new Promise((resolve) => { entered = resolve; });
  const { service, calls } = await fixture(t, { backend: { screenshot: async (_grant, _id, signal) => {
    entered();
    await new Promise((resolve) => signal.addEventListener("abort", resolve, { once: true }));
    throw new McpUserError("cancelled");
  } } });
  await service.setEnabled(true);
  const controller = new AbortController();
  const state = service.connectionConfig();
  const pending = fetch(state.url, { method: "POST", signal: controller.signal, headers: {
    Authorization: "Bearer " + state.token, "Content-Type": "application/json", Accept: "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
  }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "phone_screenshot", arguments: {} } }) }).catch(() => null);
  await started;
  const { result } = await (await rpc(service, "tools/call", { name: "phone_screenshot", arguments: {} })).json();
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /另一个 MCP/);
  controller.abort();
  await pending;
  for (let i = 0; i < 50 && service.state().busy; i++) await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(service.state().busy, false);
  assert.ok(calls.some((call) => call[0] === "cancel"));
});

test("配置权限为 0600，重启恢复令牌/开关，但后端权限代次更新", async (t) => {
  const { service, settingsPath, backend, calls } = await fixture(t);
  await service.setEnabled(true);
  const first = service.connectionConfig();
  const firstGrant = calls[0][1];
  assert.equal((await fs.stat(settingsPath)).mode & 0o777, 0o600);
  await service.close();
  const second = new PhoneMcpService({ platform: "darwin", version: "unit", settingsPath, backend, port: 0 });
  t.after(() => second.close());
  const restored = await second.restore();
  assert.equal(restored.enabled, true);
  assert.equal(second.connectionConfig().token, first.token);
  assert.notEqual(calls.filter((call) => call[0] === "configure" && call[1] !== null).at(-1)[1], firstGrant);
});

test("升级不会用旧 Android 授权恢复 iPhone MCP，手动开启后换令牌", async (t) => {
  const { service, settingsPath, calls } = await fixture(t);
  const legacyToken = "l".repeat(43);
  await fs.writeFile(settingsPath, JSON.stringify({ enabled: true, token: legacyToken }), { mode: 0o600 });
  assert.equal((await service.restore()).enabled, false);
  assert.deepEqual(calls, []);
  assert.equal((await service.setEnabled(true)).enabled, true);
  assert.notEqual(service.connectionConfig().token, legacyToken);
  const settings = JSON.parse(await fs.readFile(settingsPath, "utf8"));
  assert.equal(settings.scope, "android-and-iphone");
});

test("损坏配置回退关闭；Windows 可启用，Linux 拒绝", async (t) => {
  const { service, settingsPath, calls } = await fixture(t);
  await fs.writeFile(settingsPath, '{"scope":"android-and-iphone","enabled":true,"token":"bad"}', { mode: 0o600 });
  assert.equal((await service.restore()).enabled, false);
  assert.equal(calls.length, 0);
  const { service: windows } = await fixture(t, { platform: "win32" });
  assert.equal(windows.state().supported, true);
  assert.equal((await windows.setEnabled(true)).enabled, true);
  const { service: linux } = await fixture(t, { platform: "linux" });
  await assert.rejects(linux.setEnabled(true), /仅支持 macOS 与 Windows/);
  assert.equal(linux.state().supported, false);
});

test("Windows OCR helper 候选路径与 PowerShell 参数", () => {
  const { isMcpPlatformSupported, ocrHelperCandidates, windowsOcrHelperArgs } =
    require("../dist-electron/electron/desktop-platform.js");
  assert.equal(isMcpPlatformSupported("darwin"), true);
  assert.equal(isMcpPlatformSupported("win32"), true);
  assert.equal(isMcpPlatformSupported("linux"), false);
  assert.deepEqual(ocrHelperCandidates("darwin", "/app"), [
    path.join("/app", "native", "pmd-ocr"), path.join("/app", "build", "native", "pmd-ocr"),
  ]);
  const windowsRoot = "C:\\app";
  assert.deepEqual(ocrHelperCandidates("win32", windowsRoot), [
    path.join(windowsRoot, "native", "pmd_ocr.ps1"),
    path.join(windowsRoot, "native", "windows", "pmd_ocr.ps1"),
    path.join(windowsRoot, "build", "native", "pmd_ocr.ps1"),
  ]);
  const helper = path.join(windowsRoot, "native", "pmd_ocr.ps1");
  const image = path.join("C:\\temp", "capture.png");
  assert.deepEqual(windowsOcrHelperArgs(helper, image, "fast"), [
    "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", helper,
    "-ImagePath", image, "-Mode", "fast",
  ]);
});

test("Windows OCR helper 静态包含中文引擎选择、WinRT OCR、边界框、JSON 与固定错误码", async () => {
  const file = path.join(__dirname, "..", "native", "windows", "pmd_ocr.ps1");
  const raw = await fs.readFile(file);
  assert.deepEqual([...raw.subarray(0, 3)], [0xef, 0xbb, 0xbf]); // Windows PowerShell 5.1 需要 BOM
  const source = raw.toString("utf8");
  for (const marker of [
    "[Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]",
    "[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage",
    "[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages",
    "[Windows.Globalization.Language]::new($chineseTag)",
    "zh-Hans", "zh-CN", "zh-SG", "RecognizerLanguage", "BoundingRect", '"items":[', "[Console]::Error.WriteLine",
    "4 \"ocr_language_missing\"", "ocr_language_missing", "ocr_unavailable", "invalid_argument", "image_too_large",
    "recognize_failed", "output_too_large",
  ]) assert.ok(source.includes(marker), "缺少：" + marker);
  const explicitEngine = source.indexOf("[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage");
  const profileFallback = source.indexOf("[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages");
  assert.ok(explicitEngine >= 0, "缺少显式 TryCreateFromLanguage");
  assert.ok(profileFallback > explicitEngine, "必须先显式创建中文引擎，再考虑 profile 回退");
  assert.ok(source.includes('$engineSource = "profile"'), "profile 回退应带来源标记");
});

test("拒绝恢复其他系统用户可读的配置", async (t) => {
  const { service, settingsPath, calls } = await fixture(t);
  await fs.writeFile(settingsPath, JSON.stringify({ scope: "android-and-iphone", enabled: true, token: "x".repeat(43) }));
  await fs.chmod(settingsPath, 0o644);
  assert.equal((await service.restore()).enabled, false);
  assert.deepEqual(calls, []);
});

test("手机取消通道失效时仍关停监听并持久化关闭", async (t) => {
  let revokeFails = false;
  const { service, settingsPath } = await fixture(t, { backend: { configure: async (grant) => {
    if (grant === null && revokeFails) throw new Error("sidecar disconnected");
  } } });
  await service.setEnabled(true);
  const url = service.state().url;
  revokeFails = true;
  try {
    const off = await service.setEnabled(false);
    assert.equal(off.enabled, false);
    assert.equal(off.phase, "error");
    assert.equal(JSON.parse(await fs.readFile(settingsPath, "utf8")).enabled, false);
    await assert.rejects(fetch(url));
  } finally { revokeFails = false; }
});

test("端口冲突失败会撤销后端权限，不影响应用其他功能", async (t) => {
  const blocker = createServer();
  await new Promise((resolve) => blocker.listen(0, "127.0.0.1", resolve));
  t.after(() => new Promise((resolve) => blocker.close(resolve)));
  const { service, calls } = await fixture(t, { port: blocker.address().port });
  const state = await service.setEnabled(true);
  assert.equal(state.enabled, false);
  assert.equal(state.phase, "error");
  assert.match(state.error, /端口/);
  assert.equal(calls.at(-1)[1], null);
});

test("Windows 文件权限门禁放行 libuv 的 0o100666，POSIX 保持 0o077 检查", () => {
  const { isPrivateFileMode } = require("../dist-electron/electron/desktop-platform.js");
  assert.equal(isPrivateFileMode(0o100666, "win32"), true);
  assert.equal(isPrivateFileMode(0o100666, "darwin"), false);
  assert.equal(isPrivateFileMode(0o100666, "linux"), false);
  assert.equal(isPrivateFileMode(0o100600, "darwin"), true);
  assert.equal(isPrivateFileMode(0o100600, "linux"), true);
  assert.equal(isPrivateFileMode(0o100600, "win32"), true);
  assert.equal(isPrivateFileMode(0o100644, "darwin"), false);
  assert.equal(isPrivateFileMode(0o100640, "linux"), false);
});

test("Windows 下 0o666 的 mcp.json 可以恢复启用状态与令牌", async (t) => {
  const { service, settingsPath } = await fixture(t, { platform: "win32" });
  const token = "t".repeat(43);
  await fs.writeFile(settingsPath, JSON.stringify({ scope: "android-and-iphone", enabled: true, token }), { mode: 0o666 });
  await fs.chmod(settingsPath, 0o666);
  const state = await service.restore();
  assert.equal(state.supported, true);
  assert.equal(state.enabled, true);
  assert.equal(service.connectionConfig().token, token);
});
