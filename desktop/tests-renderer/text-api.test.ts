/**
 * 后端域名规则单测：只允许 origin，路径固定 /msg 与 /logs。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULT_TEXT_API_ORIGIN,
  MAX_TEXT_API_ORIGIN_LENGTH,
  normalizeTextApiOrigin,
  resolveTextApiOrigin,
  textApiLogsUrl,
  textApiMessageUrl,
} from "../src/shared/text-api.ts";

test("默认域名指向新的文案后端", () => {
  assert.equal(DEFAULT_TEXT_API_ORIGIN, "http://hanshousang-hss.test.net");
  assert.equal(
    textApiMessageUrl(DEFAULT_TEXT_API_ORIGIN, "device-1"),
    "http://hanshousang-hss.test.net/msg/device-1",
  );
  assert.equal(textApiLogsUrl(DEFAULT_TEXT_API_ORIGIN), "http://hanshousang-hss.test.net/logs");
});

test("默认域名与带尾部斜杠的地址都归一为 origin", () => {
  assert.equal(normalizeTextApiOrigin(DEFAULT_TEXT_API_ORIGIN), DEFAULT_TEXT_API_ORIGIN);
  assert.equal(
    normalizeTextApiOrigin("https://api.example.com:8443/"),
    "https://api.example.com:8443",
  );
  assert.equal(
    normalizeTextApiOrigin("  http://127.0.0.1:8080/  "),
    "http://127.0.0.1:8080",
  );
});

test("兼容旧地址里的 /msg 路径，其余路径拒绝", () => {
  assert.equal(
    normalizeTextApiOrigin("https://example.com/msg"),
    "https://example.com",
  );
  assert.equal(
    normalizeTextApiOrigin("https://example.com/msg/"),
    "https://example.com",
  );
  assert.throws(() => normalizeTextApiOrigin("https://example.com/logs"), /域名和端口/);
  assert.throws(() => normalizeTextApiOrigin("https://example.com/api/v1"), /域名和端口/);
});

test("空值、非字符串、空格与超长输入被拒绝", () => {
  assert.throws(() => normalizeTextApiOrigin(""), /请输入后端域名/);
  assert.throws(() => normalizeTextApiOrigin("   "), /请输入后端域名/);
  assert.throws(() => normalizeTextApiOrigin(null), /格式不正确/);
  assert.throws(() => normalizeTextApiOrigin(42), /格式不正确/);
  assert.throws(() => normalizeTextApiOrigin("https://exa mple.com"), /不能包含空格/);
  assert.throws(
    () => normalizeTextApiOrigin("https://example.com/" + "a".repeat(MAX_TEXT_API_ORIGIN_LENGTH)),
    /过长/,
  );
});

test("协议、账号密码、查询参数与锚点被拒绝", () => {
  assert.throws(() => normalizeTextApiOrigin("ftp://example.com"), /http 或 https/);
  assert.throws(() => normalizeTextApiOrigin("file:///tmp/api"), /http 或 https/);
  assert.throws(() => normalizeTextApiOrigin("https://user:pass@example.com"), /账号或密码/);
  assert.throws(() => normalizeTextApiOrigin("https://example.com?debug=1"), /查询参数或锚点/);
  assert.throws(() => normalizeTextApiOrigin("https://example.com#top"), /查询参数或锚点/);
  assert.throws(() => normalizeTextApiOrigin("not-a-url"), /格式不正确/);
});

test("resolveTextApiOrigin 对非法值回退默认域名", () => {
  assert.equal(resolveTextApiOrigin("https://example.com/"), "https://example.com");
  assert.equal(resolveTextApiOrigin("ftp://example.com"), DEFAULT_TEXT_API_ORIGIN);
  assert.equal(resolveTextApiOrigin(undefined), DEFAULT_TEXT_API_ORIGIN);
  assert.equal(resolveTextApiOrigin("https://example.com/path"), DEFAULT_TEXT_API_ORIGIN);
});

test("文案与日志 URL 固定路径，设备 ID 百分号编码", () => {
  const origin = "https://api.example.com:8443";
  assert.equal(
    textApiMessageUrl(origin, "android:test1234"),
    "https://api.example.com:8443/msg/android%3Atest1234",
  );
  assert.equal(
    textApiMessageUrl(origin + "/", "00008150-0000000000000000"),
    "https://api.example.com:8443/msg/00008150-0000000000000000",
  );
  assert.equal(textApiLogsUrl(origin), "https://api.example.com:8443/logs");
});
