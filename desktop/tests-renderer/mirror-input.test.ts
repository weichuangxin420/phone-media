import test from "node:test";
import assert from "node:assert/strict";
import { appendControlRequest, continuousInput, unicodeTextProblem } from "../src/renderer/mirror/input.ts";
import { isCompositionKeyEvent } from "../src/renderer/text/composition.ts";
import { MacosTrackpadFilter, type NativeTrackpadFilter } from "../src/electron/macos-trackpad.ts";
import { isAndroidScrcpySession, type MirrorInputEvent, type MirrorInputRequest, type MirrorSessionInfo, type NativeTrackpadSample } from "../src/shared/contract.ts";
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

test("原生收尾只替换当次会话尚未发送的原生位移", () => {
  const queue: MirrorInputRequest[] = [];
  const enqueue = (seq: number, event: MirrorInputEvent) => appendControlRequest(queue, request(seq, event));
  enqueue(1, { type: "touch", action: "move", x: .5, y: .5 });
  enqueue(2, { type: "touch", action: "move", x: .4, y: .5, scrollGesture: true, scrollFrom: { x: .5, y: .5 } });
  enqueue(3, { type: "touch", action: "move", x: .3, y: .5, scrollGesture: true, scrollFrom: { x: .4, y: .5 } });
  enqueue(4, { type: "touch", action: "up", x: .3, y: .5, scrollGesture: true });
  assert.deepEqual(queue.map(({ seq }) => seq), [1, 4]);
  enqueue(5, { type: "scroll", deltaX: 0, deltaY: .1 });
  enqueue(6, { type: "scroll", deltaX: .4, deltaY: 0, budgetMs: 20 });
  enqueue(7, { type: "scroll", deltaX: 0, deltaY: 0, finish: "end" });
  assert.deepEqual(queue.map(({ seq }) => seq), [1, 4, 5, 7]);
});

test("满队列保留所有按键和普通 UP，原生收尾只占一个额外名额", () => {
  const queue: MirrorInputRequest[] = [];
  appendControlRequest(queue, request(1, { type: "touch", action: "up", x: .4, y: .6 }));
  for (let seq = 2; seq <= 8; seq++) assert.ok(appendControlRequest(queue, request(seq, { type: "key", key: "back" })));
  const end: MirrorInputEvent = { type: "scroll", deltaX: 0, deltaY: 0, finish: "end" };
  assert.ok(appendControlRequest(queue, request(9, end)));
  assert.ok(appendControlRequest(queue, request(10, end)));
  assert.equal(appendControlRequest(queue, request(11, { type: "key", key: "home" })), false);
  assert.deepEqual(queue.map(({ seq }) => seq), Array.from({ length: 9 }, (_, i) => i + 1));
});

test("AppKit 数据映射到相容 IPC，并只在已经配置的窗口会话内发送", () => {
  let report!: Parameters<NativeTrackpadFilter["start"]>[5];
  const native: NativeTrackpadFilter = {
    apiVersion: 3,
    start: (_handle, _x, _y, _w, _h, callback) => { report = callback; },
    stop() {},
    stats: () => ({ physicalEvents: 1, momentumForwarded: 1, endedEvents: 1, inputDropped: 0 }),
  };
  const filter = new MacosTrackpadFilter("darwin", () => native);
  const received: Array<Omit<NativeTrackpadSample, "sessionId">> = [];
  assert.equal(filter.configure(true, Buffer.alloc(8), { x: 0, y: 0, width: 600, height: 900 }, (sample) => received.push(sample)), true);
  report(0, -20, 0, 50, 3, .3, .6, false);
  report(0, -20, 0, 50, 3, 1.3, .6, false);
  report(1, 0, 0, 55, 100, .3, .6, false);
  report(0, -8, 0, 58, 0, .3, .6, true);
  report(1, 0, 0, 60, 0, .3, .6, true);
  report(0, -8, 0, 61, 0, .3, .6, undefined as unknown as boolean);
  filter.stop();
  report(0, -20, 0, 57, 0, .3, .6, false);
  assert.deepEqual(received.map(({ phase, deltaX, timestampMs, momentum }) => [phase, deltaX, timestampMs, momentum]),
    [["update", -20, 50, false], ["end", 0, 55, false], ["update", -8, 58, true], ["end", 0, 60, true]]);
  assert.throws(() => new MacosTrackpadFilter("darwin", () => ({ ...native, apiVersion: 2 }))
    .configure(true, Buffer.alloc(8), { x: 0, y: 0, width: 1, height: 1 }, () => {}), /Incompatible/);
});

test("原生滚动的 end/cancel 清掉未发送轨迹，cancel 优先替换手势", () => {
  const queue: MirrorInputRequest[] = [];
  const enqueue = (seq: number, event: MirrorInputEvent) => appendControlRequest(queue, request(seq, event));
  const begin: MirrorInputEvent = { type: "native_scroll", phase: "begin", x: .5, y: .5, deltaX: 10, deltaY: 0 };
  const change: MirrorInputEvent = { type: "native_scroll", phase: "change", x: .5, y: .5, deltaX: 4, deltaY: 0, momentum: true };
  const end: MirrorInputEvent = { type: "native_scroll", phase: "end", x: .5, y: .5, deltaX: 0, deltaY: 0 };
  const cancel: MirrorInputEvent = { type: "native_scroll", phase: "cancel", x: .5, y: .5, deltaX: 0, deltaY: 0 };
  enqueue(1, begin);
  enqueue(2, change);
  enqueue(3, end);
  assert.deepEqual(queue.map(({ seq }) => seq), [3]);
  enqueue(4, begin);
  enqueue(5, change);
  enqueue(6, cancel);
  assert.deepEqual(queue.map(({ seq }) => seq), [3, 6]);
});

test("原生滚动两次 end 都保留，满队列优先淘汰 native_scroll change", () => {
  const queue: MirrorInputRequest[] = [];
  const begin: MirrorInputEvent = { type: "native_scroll", phase: "begin", x: .5, y: .5, deltaX: 10, deltaY: 0 };
  const change: MirrorInputEvent = { type: "native_scroll", phase: "change", x: .5, y: .5, deltaX: 4, deltaY: 0 };
  const end: MirrorInputEvent = { type: "native_scroll", phase: "end", x: .5, y: .5, deltaX: 0, deltaY: 0 };
  appendControlRequest(queue, request(1, begin));
  appendControlRequest(queue, request(2, change));
  for (let seq = 3; seq <= 8; seq++) appendControlRequest(queue, request(seq, { type: "key", key: "home" }));
  assert.equal(queue.length, 8);
  assert.equal(appendControlRequest(queue, request(9, { type: "key", key: "home" })), true);
  assert.equal(queue.some(({ seq }) => seq === 2), false);
  assert.equal(queue.length, 8);
  assert.equal(appendControlRequest(queue, request(10, end)), true);
  assert.equal(appendControlRequest(queue, request(11, end)), true);
  assert.deepEqual(queue.map(({ seq }) => seq).slice(-2), [10, 11]);
  assert.equal(appendControlRequest(queue, request(12, { type: "key", key: "home" })), false);
});

test("满队列时原生滚动的 cancel 替换排队手势而不丢失", () => {
  const queue: MirrorInputRequest[] = [];
  for (let seq = 1; seq <= 8; seq++) appendControlRequest(queue, request(seq, { type: "key", key: "back" }));
  const end: MirrorInputEvent = { type: "native_scroll", phase: "end", x: .5, y: .5, deltaX: 0, deltaY: 0 };
  const cancel: MirrorInputEvent = { type: "native_scroll", phase: "cancel", x: .5, y: .5, deltaX: 0, deltaY: 0 };
  assert.equal(appendControlRequest(queue, request(9, end)), true);
  assert.equal(appendControlRequest(queue, request(10, cancel)), true);
  const last = queue.at(-1)!;
  assert.equal(last.seq, 10);
  assert.equal(last.event.type, "native_scroll");
  assert.equal(last.event.type === "native_scroll" ? last.event.phase : null, "cancel");
});

test("三级架构解耦：screenrecord H.264 画面与 adb 控制不误判为 scrcpy", () => {
  const base: MirrorSessionInfo = {
    sessionId: "s1",
    url: "http://127.0.0.1:9999/stream/abcdefghijklmnop",
    deviceKey: "android:1",
    deviceName: "Xiaomi 14",
    deviceKind: "android",
    width: 1200,
    height: 2670,
    fps: 30,
    quality: "native",
    transport: "h264",
  };
  // 缺省 controlTransport 时按旧约定兼容 scrcpy
  assert.equal(isAndroidScrcpySession(base), true);
  assert.equal(continuousInput(base), true);
  // 显式 controlTransport="adb"（第 2 级 screenrecord H.264）不启用 scrcpy 能力
  const tier2: MirrorSessionInfo = { ...base, controlTransport: "adb" };
  assert.equal(isAndroidScrcpySession(tier2), false);
  assert.equal(continuousInput(tier2), false);
  // 显式 controlTransport="scrcpy"（第 1 级）保持完整能力
  const tier1: MirrorSessionInfo = { ...base, controlTransport: "scrcpy" };
  assert.equal(isAndroidScrcpySession(tier1), true);
  assert.equal(continuousInput(tier1), true);
  // status.control.transport 优先级高于缺省推导
  assert.equal(isAndroidScrcpySession(base, { transport: "adb" }), false);
  assert.equal(isAndroidScrcpySession(tier2, { transport: "scrcpy" }), true);
  // iPhone 无论如何都不是 android scrcpy，但保留 continuousInput
  const ios: MirrorSessionInfo = { ...base, deviceKind: "iphone", controlTransport: "coredevice" };
  assert.equal(isAndroidScrcpySession(ios), false);
  assert.equal(continuousInput(ios), true);
});
