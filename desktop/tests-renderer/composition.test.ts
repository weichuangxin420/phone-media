/**
 * 输入法 composition 判定单测：组合期间不能劫持按键或触发发送。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { isCompositionKeyEvent } from "../src/renderer/text/composition.ts";

test("isComposing 为 true 时判定为组合事件", () => {
  assert.equal(isCompositionKeyEvent(true, 13), true);
  assert.equal(isCompositionKeyEvent(true, 37), true);
});

test("部分平台组合期间 isComposing 为 false 但 keyCode 为 229", () => {
  assert.equal(isCompositionKeyEvent(false, 229), true);
});

test("普通按键不判定为组合事件", () => {
  assert.equal(isCompositionKeyEvent(false, 13), false);
  assert.equal(isCompositionKeyEvent(false, 37), false);
  assert.equal(isCompositionKeyEvent(false, 40), false);
});
