import test from "node:test";
import assert from "node:assert/strict";
import { appendControlRequest, unicodeTextProblem } from "../src/renderer/mirror/input.ts";
import { isCompositionKeyEvent } from "../src/renderer/text/composition.ts";
import type { MirrorInputEvent, MirrorInputRequest } from "../src/shared/contract.ts";
const request = (seq: number, event: MirrorInputEvent): MirrorInputRequest => ({ seq, event, sessionId: "unit", deviceKey: "android:unit" });
test("相邻 MOVE 合并，持续 DOWN/MOVE/UP 次序保持", () => {
  const queue: MirrorInputRequest[] = [];
  appendControlRequest(queue, request(1, { type: "touch", action: "down", x: 0, y: 0 }));
  for (let seq = 2; seq < 100; seq++) appendControlRequest(queue, request(seq, { type: "touch", action: "move", x: .5, y: .5 }));
  appendControlRequest(queue, request(100, { type: "touch", action: "up", x: 1, y: 1 }));
  assert.deepEqual(queue.map((item) => item.seq), [1, 99, 100]);
});
test("满队列抬起优先，保留已配对的按下", () => {
  const queue = [request(1, { type: "touch", action: "down", x: 0, y: 0 })];
  for (let seq = 2; seq <= 8; seq++) appendControlRequest(queue, request(seq, { type: "key", key: "home" }));
  appendControlRequest(queue, request(9, { type: "touch", action: "up", x: 1, y: 1 }));
  assert.equal(queue.length, 8);
  assert.equal(queue[0].event.type, "touch");
  assert.equal(queue.at(-1)?.seq, 9);
});
test("中文、emoji、引号与换行合法，仍有 64 KB 上限", () => {
  assert.equal(unicodeTextProblem("你好🙂 '$&\n第二行"), null);
  assert.match(unicodeTextProblem("字".repeat(22000))!, /64 KB/);
  assert.notEqual(unicodeTextProblem("\0"), null);
});
test("输入法候选确认的 Enter 不能当发送", () => {
  assert.equal(isCompositionKeyEvent(true, 13), true);
  assert.equal(isCompositionKeyEvent(false, 229), true);
  assert.equal(isCompositionKeyEvent(false, 13), false);
});
