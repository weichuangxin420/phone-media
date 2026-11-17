/**
 * 更新就绪文案语气单测：installMode=none 必须是非成功语气，避免误导用户。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { resolveUpdateReadyStatus } from "../src/renderer/settings/updateStatus.ts";

test("auto/manual 安装模式使用成功语气", () => {
  assert.equal(resolveUpdateReadyStatus("auto").tone, "success");
  assert.equal(resolveUpdateReadyStatus("manual").tone, "success");
});

test("installMode=none 落到错误语气并提示手动运行", () => {
  const status = resolveUpdateReadyStatus("none");
  assert.equal(status.tone, "error");
  assert.equal(status.text.includes("手动运行"), true);
  assert.equal(status.text.includes("成功"), false);
});

test("三种安装模式的文案互不相同且非空", () => {
  const texts = (["auto", "manual", "none"] as const).map((mode) => resolveUpdateReadyStatus(mode).text);
  assert.equal(texts.every((text) => text.length > 0), true);
  assert.equal(new Set(texts).size, 3);
});
