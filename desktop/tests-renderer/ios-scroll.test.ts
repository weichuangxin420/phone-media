import assert from "node:assert/strict";
import { test } from "node:test";

import {
  IOS_SCROLL_IDLE_MS,
  IOS_SCROLL_LIVE_MAX_AGE_MS,
  IOS_SCROLL_LIVE_STEP_MAX,
  IOS_SCROLL_LIVE_STEP_MS,
  IOS_SCROLL_STEP_MAX,
  IOS_SCROLL_STEP_MS,
  IOSScrollDrag,
  type IOSScrollPoint,
} from "../src/renderer/mirror/ios-scroll.ts";
import {
  NATIVE_IOS_SCROLL_COALESCE_MS,
  NATIVE_IOS_SCROLL_IDLE_MS,
  NativeIOSScroll,
  nativeIOSScrollSupported,
  type NativeIOSScrollEvent,
} from "../src/renderer/mirror/native-ios-scroll.ts";
import type { MirrorControlState } from "../src/shared/contract.ts";

function close(actual: number, expected: number, epsilon = 1e-6): void {
  assert.ok(
    Math.abs(actual - expected) <= epsilon,
    `expected ${actual} ≈ ${expected}`,
  );
}

interface SentTouch {
  at: number;
  action: string;
  x: number;
  y: number;
  remaining?: number;
  from?: IOSScrollPoint;
}

function harness(live = false) {
  let now = 0;
  let timerId = 0;
  let allowed = true;
  const timers = new Map<number, { at: number; callback: () => void }>();
  const sent: SentTouch[] = [];
  const drag = new IOSScrollDrag({
    live,
    now: () => now,
    canSend: () => allowed,
    send: (action, point, remaining, from) => {
      sent.push({ at: now, action, x: point.x, y: point.y, remaining, from });
    },
    setTimer: (callback, delay) => {
      timers.set(++timerId, { at: now + delay, callback });
      return timerId;
    },
    clearTimer: (id) => {
      timers.delete(id);
    },
  });
  function advance(ms: number): void {
    const target = now + ms;
    for (let iterations = 0; iterations < 1000; iterations++) {
      const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > target) {
        now = target;
        return;
      }
      now = Math.max(now, next[1].at);
      timers.delete(next[0]);
      next[1].callback();
    }
    assert.fail("拖动手势发生了定时器忙循环");
  }
  return {
    drag,
    sent,
    timers,
    advance,
    get now() {
      return now;
    },
    allow(value: boolean) {
      allowed = value;
    },
    jump(ms: number) {
      now += ms;
    },
  };
}

function moves(sent: SentTouch[]): SentTouch[] {
  return sent.filter((item) => item.action === "move");
}

test("一次滚动产生连续的按下、移动与抬手，位移等于输入增量", () => {
  const h = harness();
  h.drag.push(0, 0.1);
  assert.deepEqual(h.sent.map((s) => s.action), ["down"]);
  assert.deepEqual({ x: h.sent[0].x, y: h.sent[0].y }, { x: 0.5, y: 0.5 });
  h.advance(500);
  assert.equal(h.sent[0].action, "down");
  assert.equal(h.sent.at(-1)!.action, "up");
  const moved = moves(h.sent);
  assert.ok(moved.length >= 2);
  close(h.sent[0].y - h.sent.at(-1)!.y, 0.1);
  assert.equal(h.timers.size, 0);
  assert.equal(h.drag.dragging, false);
});

test("单步不超过上限，大增量被拆成多步而不是一次跳远", () => {
  const h = harness();
  h.drag.push(0, 0.12);
  h.advance(500);
  const moved = moves(h.sent);
  assert.ok(moved.length >= 2);
  let previous = 0.5;
  for (const item of moved) {
    assert.ok(Math.abs(item.y - previous) <= IOS_SCROLL_STEP_MAX + 1e-9);
    previous = item.y;
  }
  close(0.5 - previous, 0.12);
});

test("120Hz 触控板的小增量按 16ms 合并发送，不逐事件打设备", () => {
  const h = harness();
  for (let i = 0; i < 30; i++) {
    h.drag.push(0, 0.0004);
    h.advance(8);
  }
  h.advance(200);
  const moved = moves(h.sent);
  assert.ok(moved.length > 1);
  for (let i = 1; i < moved.length; i++) {
    assert.ok(moved[i].at - moved[i - 1].at >= IOS_SCROLL_STEP_MS);
  }
  close(0.5 - moved.at(-1)!.y, 30 * 0.0004);
  assert.equal(h.sent.at(-1)!.action, "up");
});

test("反向输入先清掉旧方向的积压", () => {
  const h = harness();
  h.drag.push(0, 0.2);
  h.drag.push(0, -0.05);
  h.advance(500);
  const moved = moves(h.sent);
  assert.equal(moved.length, 1);
  close(h.sent[0].y - moved[0].y, -0.05);
  assert.equal(h.sent.at(-1)!.action, "up");
});

test("触点顶到边界时原地抬手并从中心重新按下继续滚动", () => {
  const h = harness();
  h.drag.push(0, 0.01, { x: 0.5, y: 0.08 });
  h.advance(300);
  assert.deepEqual(h.sent.map((s) => s.action), ["down", "up", "down", "move", "up"]);
  close(h.sent[0].y, 0.08);
  close(h.sent[1].y, 0.08);
  close(h.sent[2].y, 0.5);
  close(h.sent[3].y, 0.49);
});

test("控制不可用时立即取消手势，不会把触点留在屏幕上", () => {
  const h = harness();
  h.drag.push(0, 0.2);
  h.allow(false);
  h.advance(200);
  assert.deepEqual(h.sent.map((s) => s.action), ["down", "cancel"]);
  assert.equal(h.timers.size, 0);
  assert.equal(h.drag.dragging, false);
  // 控制仍然关闭时新的滚动不会再按下。
  h.drag.push(0, 0.2);
  assert.deepEqual(h.sent.map((s) => s.action), ["down", "cancel"]);
});

test("长时间没有新输入时先结束旧手势再重新按下，不接旧积压", () => {
  const h = harness();
  h.drag.push(0, 0.01);
  h.jump(IOS_SCROLL_IDLE_MS + 100);
  h.drag.push(0, 0.01);
  h.advance(500);
  const actions = h.sent.map((s) => s.action);
  assert.deepEqual(actions.slice(0, 2), ["down", "up"]);
  assert.ok(actions.includes("down"));
  assert.equal(actions.at(-1), "up");
});

test("clear 只在真的有手势时通知设备，dispose 后不再发送", () => {
  const h = harness();
  assert.equal(h.drag.clear(), false);
  assert.equal(h.sent.length, 0);
  h.drag.push(0, 0.05);
  assert.equal(h.drag.clear(true), true);
  assert.deepEqual(h.sent.map((s) => s.action), ["down", "cancel"]);
  h.drag.dispose();
  h.drag.push(0, 0.05);
  assert.deepEqual(h.sent.map((s) => s.action), ["down", "cancel"]);
  assert.equal(h.timers.size, 0);
});

test("滚动增量为非数字时被忽略", () => {
  const h = harness();
  h.drag.push(Number.NaN, Number.POSITIVE_INFINITY);
  assert.equal(h.sent.length, 0);
  h.drag.push(0, 0);
  assert.equal(h.sent.length, 0);
});

test("新 MOVE 不等 80ms 抬手定时器，按 USB 通道可消费的节奏发送", () => {
  const h = harness(true);
  h.drag.push(0, .015);
  h.advance(8);
  h.drag.push(0, .015);
  h.advance(IOS_SCROLL_LIVE_STEP_MS - 8);
  assert.deepEqual(moves(h.sent).map(({ at, remaining }) => [at, remaining]),
    [[0, IOS_SCROLL_LIVE_MAX_AGE_MS], [IOS_SCROLL_LIVE_STEP_MS, IOS_SCROLL_LIVE_MAX_AGE_MS - IOS_SCROLL_LIVE_STEP_MS + 8]]);
});

test("原生首帧立即发送，太旧而来不及起手的帧不排队", () => {
  const h = harness(true);
  h.drag.push(0, .03, undefined, 16);
  assert.deepEqual(h.sent, []);
  h.drag.push(0, .02, undefined, 2);
  assert.equal(h.sent[0]?.action, "move");
  assert.equal(h.sent[0]?.remaining, IOS_SCROLL_LIVE_MAX_AGE_MS - 2);
  close(h.sent[0].y, .48);
});

test("渲染线程阻塞后还会发送较新的采样，不补发排在前面的过期位移", () => {
  const h = harness(true);
  h.drag.push(0, .02);
  h.advance(8);
  h.drag.push(0, .06, undefined, 24);
  h.advance(4);
  h.drag.push(0, .025);
  h.advance(IOS_SCROLL_LIVE_STEP_MS - 12);
  const [, latest] = moves(h.sent);
  assert.equal(latest?.at, IOS_SCROLL_LIVE_STEP_MS);
  assert.equal(latest?.remaining, IOS_SCROLL_LIVE_MAX_AGE_MS - IOS_SCROLL_LIVE_STEP_MS + 12);
  close(latest.y, .455);
});

test("原生松手立即结束，不补出排队的 MOVE 或晚到的孤立 DOWN", () => {
  const h = harness(true);
  h.drag.push(.04, 0, { x: .8, y: .6 });
  h.advance(4);
  h.drag.push(.07, 0);
  h.drag.finish();
  h.advance(200);
  assert.deepEqual(h.sent.map(({ action, at }) => [action, at]), [["move", 0], ["up", 4]]);
  assert.deepEqual(h.sent[0].from, { x: .8, y: .6 });
  assert.equal(h.sent.at(-1)!.x, h.sent[0].x);
  const stalled = harness(true);
  stalled.drag.push(.07, 0, undefined, 20);
  stalled.jump(50);
  stalled.advance(200);
  assert.deepEqual(stalled.sent, []);
  assert.equal(stalled.drag.dragging, false);
});

test("原生触点撞边只发送 UP，下一帧带中心起点继续移动", () => {
  const h = harness(true);
  for (let frame = 0; frame < 4; frame++) {
    h.drag.push(0, .025, { x: .5, y: .11 });
    h.advance(frame === 3 ? 0 : IOS_SCROLL_LIVE_STEP_MS);
  }
  assert.deepEqual(h.sent.map(({ action, at }) => [action, at]), [
    ["move", 0], ["move", IOS_SCROLL_LIVE_STEP_MS], ["up", 2 * IOS_SCROLL_LIVE_STEP_MS], ["move", 3 * IOS_SCROLL_LIVE_STEP_MS],
  ]);
  assert.deepEqual(h.sent.at(-1)!.from, { x: .5, y: .5 });
  close(h.sent.at(-1)!.y, .475);
  assert.equal(h.sent.at(-1)!.remaining, IOS_SCROLL_LIVE_MAX_AGE_MS);
});

test("撞边抬手后若没有新帧，不会自行重新按下", () => {
  const h = harness(true);
  for (let frame = 0; frame < 3; frame++) {
    h.drag.push(0, .025, { x: .5, y: .11 });
    h.advance(IOS_SCROLL_LIVE_STEP_MS);
  }
  h.drag.finish();
  h.advance(160);
  assert.deepEqual(h.sent.map(({ action }) => action), ["move", "move", "up"]);
});

test("横滑撞边后在原轮播行续滑，轻微垂直漂移不会阻止碰边释放", () => {
  const h = harness(true);
  for (let frame = 0; frame < 4; frame++) {
    h.drag.push(.025, .002, { x: .11, y: .71 });
    h.advance(frame === 3 ? 0 : IOS_SCROLL_LIVE_STEP_MS);
  }
  assert.deepEqual(h.sent.map(({ action }) => action), ["move", "move", "up", "move"]);
  assert.deepEqual(h.sent[3].from, { x: .5, y: h.sent[2].y });
  close(h.sent[3].from!.y, .706);
});

test("iPhone 原生限幅保留快慢差异，且大增量不会分多帧追赶", () => {
  const displacement = (delta: number) => {
    const h = harness(true);
    h.drag.push(0, delta);
    h.advance(200);
    assert.equal(moves(h.sent).length, 1);
    const result = .5 - moves(h.sent)[0].y;
    assert.ok(result < IOS_SCROLL_LIVE_STEP_MAX);
    return result;
  };
  assert.ok(displacement(.35) > displacement(.15));
  close(displacement(.02), .02);
});

interface SentNativeScroll {
  at: number;
  phase: NativeIOSScrollEvent["phase"];
  x: number;
  y: number;
  deltaX: number;
  deltaY: number;
  momentum?: true;
}

function nativeHarness() {
  let now = 0;
  let timerId = 0;
  let allowed = true;
  const timers = new Map<number, { at: number; callback: () => void }>();
  const sent: SentNativeScroll[] = [];
  const scroll = new NativeIOSScroll({
    now: () => now,
    canSend: () => allowed,
    send: (event) => sent.push({
      at: now,
      phase: event.phase,
      x: event.x,
      y: event.y,
      deltaX: event.deltaX,
      deltaY: event.deltaY,
      ...(event.momentum === true ? { momentum: true as const } : {}),
    }),
    setTimer: (callback, delay) => {
      timers.set(++timerId, { at: now + delay, callback });
      return timerId;
    },
    clearTimer: (id) => {
      timers.delete(id);
    },
  });
  function advance(ms: number): void {
    const target = now + ms;
    for (let iterations = 0; iterations < 1000; iterations++) {
      const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > target) {
        now = target;
        return;
      }
      now = Math.max(now, next[1].at);
      timers.delete(next[0]);
      next[1].callback();
    }
    assert.fail("原生滚动发生了定时器忙循环");
  }
  return {
    scroll,
    sent,
    timers,
    advance,
    get now() {
      return now;
    },
    allow(value: boolean) {
      allowed = value;
    },
  };
}

test("原生滚动首帧立即 begin，并携带首帧契约方向位移", () => {
  const h = nativeHarness();
  h.scroll.push(12, -8, { x: .25, y: .75 });
  assert.deepEqual(h.sent, [{ at: 0, phase: "begin", x: .25, y: .75, deltaX: 12, deltaY: -8 }]);
  assert.equal(h.scroll.dragging, true);
});

test("原生滚动 20ms 合并 change，首帧之后按窗口发送", () => {
  const h = nativeHarness();
  h.scroll.push(10, 0);
  h.advance(8);
  h.scroll.push(2, 1);
  h.advance(8);
  h.scroll.push(3, 2);
  assert.deepEqual(h.sent.map((item) => item.phase), ["begin"]);
  h.advance(NATIVE_IOS_SCROLL_COALESCE_MS - 16);
  assert.deepEqual(h.sent.map((item) => item.phase), ["begin", "change"]);
  assert.deepEqual({ at: h.sent[1].at, deltaX: h.sent[1].deltaX, deltaY: h.sent[1].deltaY },
    { at: 20, deltaX: 5, deltaY: 3 });
  h.advance(8);
  h.scroll.push(1, 0);
  h.advance(NATIVE_IOS_SCROLL_COALESCE_MS - 8);
  assert.equal(h.sent[2].at, 40);
  assert.equal(h.sent[2].deltaX, 1);
});

test("原生滚动手松开立即 end，80ms 后补第二次 end 释放", () => {
  const h = nativeHarness();
  h.scroll.push(10, 2);
  h.advance(10);
  h.scroll.finish();
  assert.deepEqual(
    h.sent.map(({ at, phase, deltaX, deltaY }) => [at, phase, deltaX, deltaY]),
    [[0, "begin", 10, 2], [10, "end", 0, 0]],
  );
  assert.equal(h.scroll.dragging, true);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS - 1);
  assert.equal(h.sent.filter((item) => item.phase === "end").length, 1);
  h.advance(1);
  assert.equal(h.sent.filter((item) => item.phase === "end").length, 2);
  assert.equal(h.sent.at(-1)!.at, 10 + NATIVE_IOS_SCROLL_IDLE_MS);
  assert.equal(h.scroll.dragging, false);
  assert.equal(h.timers.size, 0);
});

test("原生滚动惯性继续用 change，不重新 begin；安静 80ms 后第二次 end", () => {
  const h = nativeHarness();
  h.scroll.push(10, 0);
  h.scroll.finish();
  h.advance(10);
  h.scroll.push(4, 0, { x: .5, y: .5 }, true);
  h.advance(10);
  assert.deepEqual(
    h.sent.map(({ at, phase, deltaX, momentum }) => [at, phase, deltaX, momentum === true]),
    [[0, "begin", 10, false], [0, "end", 0, false], [20, "change", 4, true]],
  );
  assert.equal(h.sent.filter((item) => item.phase === "begin").length, 1);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS - 10);
  assert.equal(h.sent.filter((item) => item.phase === "end").length, 2);
  assert.equal(h.sent.at(-1)!.at, 90);
  assert.equal(h.scroll.dragging, false);
});


test("原生滚动第二次 finish 立即 end 释放，不等待 80ms", () => {
  const h = nativeHarness();
  h.scroll.push(10, 0);
  h.scroll.finish();
  h.advance(10);
  h.scroll.push(3, 0, undefined, true);
  h.advance(10);
  h.scroll.finish();
  assert.equal(h.sent.at(-1)!.phase, "end");
  assert.equal(h.sent.at(-1)!.at, 20);
  assert.equal(h.sent.at(-1)!.deltaX, 0);
  assert.equal(h.scroll.dragging, false);
  assert.equal(h.timers.size, 0);
});

test("手指按住超过 80ms 时保留手势，空闲不伪造 end", () => {
  const h = nativeHarness();
  h.scroll.push(6, 0);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS * 3);
  assert.deepEqual(h.sent.map((item) => item.phase), ["begin"]);
  assert.equal(h.scroll.dragging, true);
  h.scroll.push(2, 0);
  assert.equal(h.sent.filter((item) => item.phase === "begin").length, 1);
  h.advance(NATIVE_IOS_SCROLL_COALESCE_MS);
  assert.equal(h.sent.at(-1)!.phase, "change");
  assert.equal(h.scroll.dragging, true);
});

test("没有松手样本时保持手势；显式 finish 后才补正常双 end", () => {
  const h = nativeHarness();
  h.scroll.push(6, 0);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS);
  assert.deepEqual(h.sent.map((item) => item.phase), ["begin"]);
  h.scroll.finish();
  assert.deepEqual(h.sent.map((item) => item.phase), ["begin", "end"]);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS);
  assert.equal(h.sent.filter((item) => item.phase === "end").length, 2);
  assert.equal(h.sent.at(-1)!.at, 2 * NATIVE_IOS_SCROLL_IDLE_MS);
  assert.equal(h.scroll.dragging, false);
  assert.equal(h.timers.size, 0);
});

test("原生滚动忽略非法位移，并限幅锚点与单帧位移", () => {
  const h = nativeHarness();
  h.scroll.push(Number.NaN, 1);
  h.scroll.push(1, Number.POSITIVE_INFINITY);
  h.scroll.push(0, 0);
  assert.equal(h.sent.length, 0);
  h.scroll.push(5_000, -5_000, { x: 2, y: -3 }, true);
  assert.deepEqual(
    h.sent.map(({ phase, x, y, deltaX, deltaY, momentum }) => [phase, x, y, deltaX, deltaY, momentum]),
    [["begin", 1, 0, 4_000, -4_000, undefined]],
  );
  h.advance(20);
  h.scroll.push(0.5, -0.5, { x: Number.NaN, y: Number.NaN });
  assert.deepEqual(
    h.sent.at(-1),
    { at: 20, phase: "change", x: 1, y: 0, deltaX: 0.5, deltaY: -0.5 },
  );
});

test("原生滚动取消/销毁立即 cancel，不等待 80ms", () => {
  const h = nativeHarness();
  h.scroll.push(10, 0);
  h.advance(5);
  assert.equal(h.scroll.clear(true), true);
  assert.deepEqual(
    h.sent.map(({ at, phase, deltaX }) => [at, phase, deltaX]),
    [[0, "begin", 10], [5, "cancel", 0]],
  );
  assert.equal(h.timers.size, 0);
  assert.equal(h.scroll.dragging, false);
  h.scroll.push(2, 0);
  assert.equal(h.sent.at(-1)!.phase, "begin");
  h.scroll.dispose();
  assert.equal(h.sent.at(-1)!.phase, "cancel");
  assert.equal(h.sent.at(-1)!.deltaX, 0);
  const count = h.sent.length;
  h.scroll.push(3, 0);
  assert.equal(h.sent.length, count);
});

test("控制不可用时原生滚动在下一次输入或释放时 cancel", () => {
  const h = nativeHarness();
  h.scroll.push(10, 0);
  h.allow(false);
  h.advance(NATIVE_IOS_SCROLL_IDLE_MS * 2);
  assert.equal(h.sent.filter((item) => item.phase === "cancel").length, 0);
  h.scroll.push(5, 0);
  assert.equal(h.sent.at(-1)!.phase, "cancel");
  assert.equal(h.scroll.dragging, false);
  h.allow(true);
  h.scroll.push(7, 0);
  assert.equal(h.sent.at(-1)!.phase, "begin");
  assert.equal(h.sent.filter((item) => item.phase === "begin").length, 2);
});

test("nativeScroll 能力为 false 时保持合成触摸回退", () => {
  const control = (
    nativeScroll: boolean | undefined,
    transport: MirrorControlState["transport"] = "coredevice",
  ): Pick<MirrorControlState, "transport" | "nativeScroll"> => ({ transport, nativeScroll });
  assert.equal(nativeIOSScrollSupported("iphone", control(true)), true);
  assert.equal(nativeIOSScrollSupported("iphone", control(false)), false);
  assert.equal(nativeIOSScrollSupported("iphone", control(undefined)), false);
  assert.equal(nativeIOSScrollSupported("iphone", control(true, "bluetooth_hid")), false);
  assert.equal(nativeIOSScrollSupported("android", control(true)), false);
  assert.equal(nativeIOSScrollSupported(null, control(true)), false);
});
