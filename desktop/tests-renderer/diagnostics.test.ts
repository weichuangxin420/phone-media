/**
 * 诊断日志脱敏与大小上限单测。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  MAX_DIAGNOSTIC_BYTES,
  buildDiagnosticPayload,
  redactDiagnosticText,
} from "../src/shared/diagnostics.ts";

test("显式 secret 全部替换，最长优先且去重", () => {
  const text = "device deadbeef name Test Phone file Screenshot_2026.jpg and a1b2c3d4";
  const output = redactDiagnosticText(text, ["deadbeef", "a1b2c3d4", "deadbeef", "  "]);
  assert.equal(output.includes("deadbeef"), false);
  assert.equal(output.includes("a1b2c3d4"), false);
  assert.equal(output.includes("Screenshot_2026.jpg"), false);
});

test("过短 secret 不参与替换，避免误伤普通字符", () => {
  const output = redactDiagnosticText("id 12 and 123", ["12"]);
  assert.equal(output, "id 12 and 123");
});

test("UDID、40 位以上十六进制与媒体文件名被隐藏", () => {
  const text =
    "udid 00008150-000648420EC0401C serial " +
    "0123456789abcdef0123456789abcdef01234567" +
    " media IMG_5610.MP4 photo shot.heic";
  const output = redactDiagnosticText(text, []);
  assert.equal(output.includes("00008150-000648420EC0401C"), false);
  assert.equal(output.includes("0123456789abcdef0123456789abcdef01234567"), false);
  assert.equal(output.includes("IMG_5610.MP4"), false);
  assert.equal(output.includes("shot.heic"), false);
  assert.equal(output.includes("[已隐藏]"), true);
});

test("引号、括号与中英文标点包裹的媒体名同样脱敏，分隔符保留", () => {
  const text =
    'media "Screenshot_2026.jpg" (IMG_5610.MP4)、看照片.heic；句末 Screenshot.jpg. 普通文件 keep.log';
  const output = redactDiagnosticText(text, []);
  assert.equal(output.includes("Screenshot_2026.jpg"), false);
  assert.equal(output.includes("IMG_5610.MP4"), false);
  assert.equal(output.includes("看照片.heic"), false);
  assert.equal(output.includes("Screenshot.jpg"), false);
  assert.equal(output.includes("keep.log"), true);
  assert.equal(output.includes('"'), true);
  assert.equal(output.includes("("), true);
  assert.equal(output.includes("[已隐藏]"), true);
});

test("括号内不带空格的媒体名也能脱敏，普通日志文本不受影响", () => {
  const output = redactDiagnosticText(
    "open [/tmp/DCIM/IMG_0001.HEIC] failed, retry 3 times",
    [],
  );
  assert.equal(output.includes("IMG_0001.HEIC"), false);
  assert.equal(output.includes("retry 3 times"), true);
  assert.equal(output.includes("[/tmp/DCIM/"), false);
});

test("buildDiagnosticPayload 生成 schema 1 并脱敏每个日志文件", () => {
  const meta = {
    generatedAt: "2026-11-06T12:00:00.000Z",
    appVersion: "0.1.0",
    electronVersion: "45.0.0",
    platform: "darwin",
    arch: "arm64",
    protocolVersion: 8,
    activeDeviceKind: "android",
  };
  const result = buildDiagnosticPayload(
    meta,
    [
      { name: "sidecar.log", text: "device deadbeef ready" },
      { name: "connection.log", text: "media Screenshot_1.jpg" },
    ],
    ["deadbeef"],
  );
  const parsed = JSON.parse(result.json) as {
    schema: number;
    meta: typeof meta;
    logs: Array<{ name: string; text: string }>;
  };
  assert.equal(parsed.schema, 1);
  assert.equal(parsed.meta.protocolVersion, 8);
  assert.equal(parsed.logs.length, 2);
  assert.equal(parsed.logs[0].name, "sidecar.log");
  assert.equal(parsed.logs[0].text.includes("deadbeef"), false);
  assert.equal(parsed.logs[1].text.includes("Screenshot_1.jpg"), false);
  assert.equal(result.bytes, new TextEncoder().encode(result.json).length);
});

test("超过 2 MB 时抛出中文错误", () => {
  const meta = {
    generatedAt: "2026-11-06T12:00:00.000Z",
    appVersion: "0.1.0",
    electronVersion: "45.0.0",
    platform: "darwin",
    arch: "arm64",
    protocolVersion: 8,
  };
  assert.throws(
    () =>
      buildDiagnosticPayload(meta, [{ name: "sidecar.log", text: "x".repeat(MAX_DIAGNOSTIC_BYTES) }], []),
    /超过 2 MB/,
  );
});
