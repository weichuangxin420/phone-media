import assert from "node:assert/strict";
import { test } from "node:test";

import {
  TRACKPAD_MAX_CARRY,
  TRACKPAD_MAX_STEP,
  TRACKPAD_MIN_STEP,
  TRACKPAD_SCROLL_RATIO,
  TRACKPAD_STEP_INTERVAL_H264_MS,
  TRACKPAD_STEP_INTERVAL_SWIPE_MS,
  TRACKPAD_LIVE_MAX_AGE_MS,
  TRACKPAD_MOMENTUM_FADE_MS,
  TRACKPAD_MOMENTUM_MAX_MS,
  TrackpadScrollPump,
  accumulateLiveScroll,
  accumulateScroll,
  hasScrollCarry,
  momentumScrollScale,
  preciseScrollGain,
  preciseScrollSpeedFactor,
  softLimitScroll,
  takeScrollStep,
  trackpadStepInterval,
  wheelDeltaCss,
} from "../src/renderer/mirror/trackpad.ts";

const VIEWPORT = { width: 400, height: 900 };
const SPAN_X = TRACKPAD_SCROLL_RATIO * VIEWPORT.width; // 180
const SPAN_Y = TRACKPAD_SCROLL_RATIO * VIEWPORT.height; // 405

function close(actual: number, expected: number, epsilon = 1e-6): void {
  assert.ok(
    Math.abs(actual - expected) <= epsilon,
    `expected ${actual} ≈ ${expected}`,
  );
}

test("wheelDeltaCss 按 deltaMode 折算成 CSS 像素", () => {
  assert.equal(wheelDeltaCss(12.5, 0, 900), 12.5);
  assert.equal(wheelDeltaCss(2, 1, 900), 32);
  assert.equal(wheelDeltaCss(1, 2, 900), 900);
  assert.equal(wheelDeltaCss(1, 2, 0), 1);
  assert.equal(wheelDeltaCss(Number.NaN, 0, 900), 0);
  assert.equal(wheelDeltaCss(Number.POSITIVE_INFINITY, 1, 900), 0);
});

test("accumulateScroll 累加两个方向的增量", () => {
  let carry = { x: 0, y: 0 };
  carry = accumulateScroll(carry, 3, 10, VIEWPORT);
  carry = accumulateScroll(carry, -1, 5, VIEWPORT);
  assert.deepEqual(carry, { x: 2, y: 15 });
});

test("accumulateScroll 忽略非法增量并保留已有累计", () => {
  const carry = accumulateScroll({ x: 4, y: 8 }, Number.NaN, Number.POSITIVE_INFINITY, VIEWPORT);
  assert.deepEqual(carry, { x: 4, y: 8 });
});

test("accumulateScroll 按画面尺寸截断到 2 屏", () => {
  const carry = accumulateScroll({ x: 0, y: 0 }, 5000, -5000, VIEWPORT);
  const limitX = TRACKPAD_MAX_CARRY * SPAN_X;
  const limitY = TRACKPAD_MAX_CARRY * SPAN_Y;
  close(carry.x, limitX);
  close(carry.y, -limitY);
});

test("accumulateScroll 画面尺寸无效时退回固定上限", () => {
  const carry = accumulateScroll({ x: 0, y: 0 }, 5000, -5000, { width: Number.NaN, height: 0 });
  assert.equal(carry.x, 2000);
  assert.equal(carry.y, -2000);
});

test("takeScrollStep 画面尺寸无效时返回 null", () => {
  assert.equal(takeScrollStep({ x: 40.5, y: 40.5 }, { width: 0, height: 900 }), null);
  assert.equal(
    takeScrollStep({ x: 40.5, y: 40.5 }, { width: 400, height: Number.NaN }),
    null,
  );
});

test("takeScrollStep 不足一步时保留累计量", () => {
  assert.equal(takeScrollStep({ x: 0, y: 1.5 }, VIEWPORT), null);
  assert.equal(takeScrollStep({ x: 0, y: 0 }, VIEWPORT), null);
});

test("takeScrollStep 把 CSS 像素换算成 0.45 屏的归一化增量", () => {
  const result = takeScrollStep({ x: 0, y: 40.5 }, VIEWPORT);
  assert.ok(result);
  assert.equal(result.step.deltaY, 0.1);
  assert.equal(result.step.deltaX, 0);
  close(result.rest.y, 0);
  close(result.rest.x, 0);
});

test("takeScrollStep 单步限幅并保留剩余量继续补发", () => {
  const result = takeScrollStep({ x: 0, y: 1000 }, VIEWPORT);
  assert.ok(result);
  assert.equal(result.step.deltaY, TRACKPAD_MAX_STEP);
  close(result.rest.y, 1000 - TRACKPAD_MAX_STEP * SPAN_Y);
});

test("takeScrollStep 主轴优势明显时只走单轴", () => {
  const vertical = takeScrollStep({ x: 10, y: 40.5 }, VIEWPORT);
  assert.ok(vertical);
  assert.equal(vertical.step.deltaX, 0);
  assert.equal(vertical.step.deltaY, 0.1);

  const horizontal = takeScrollStep({ x: 40.5, y: 10 }, VIEWPORT);
  assert.ok(horizontal);
  assert.equal(horizontal.step.deltaX, TRACKPAD_MAX_STEP);
  assert.equal(horizontal.step.deltaY, 0);
  close(horizontal.rest.x, 40.5 - TRACKPAD_MAX_STEP * SPAN_X);
  assert.equal(horizontal.rest.y, 0, "锁定的副轴不能留到停手后再补发");
  assert.equal(vertical.rest.x, 0);
});

test("takeScrollStep 斜滑接近等比时保留两个方向", () => {
  const result = takeScrollStep({ x: 40.5, y: 40.5 }, { width: 900, height: 900 });
  assert.ok(result);
  assert.equal(result.step.deltaX, 0.1);
  assert.equal(result.step.deltaY, 0.1);
});

test("主轴按 CSS 像素判断，不能被竖屏或横屏的宽高比例带偏", () => {
  const vertical = takeScrollStep({ x: 10, y: 20 }, { width: 300, height: 1200 });
  assert.ok(vertical); assert.equal(vertical.step.deltaX, 0); assert.ok(vertical.step.deltaY > 0);
  const horizontal = takeScrollStep({ x: 20, y: 10 }, { width: 1200, height: 300 });
  assert.ok(horizontal); assert.equal(horizontal.step.deltaY, 0); assert.ok(horizontal.step.deltaX > 0);
});

test("takeScrollStep 保留负方向并取整到 4 位小数", () => {
  const negative = takeScrollStep({ x: 0, y: -40.5 }, VIEWPORT);
  assert.ok(negative);
  assert.equal(negative.step.deltaY, -0.1);
  close(negative.rest.y, 0);

  const rounded = takeScrollStep({ x: 0, y: 2 }, VIEWPORT);
  assert.ok(rounded);
  assert.equal(rounded.step.deltaY, 0.0049);
  close(rounded.rest.y, 2 - 0.0049 * SPAN_Y, 1e-9);
});

test("takeScrollStep 阈值边界按最小步长判断", () => {
  const boundary = TRACKPAD_MIN_STEP * SPAN_Y; // 1.62
  const hit = takeScrollStep({ x: 0, y: boundary }, VIEWPORT);
  assert.ok(hit);
  assert.equal(hit.step.deltaY, TRACKPAD_MIN_STEP);
  assert.equal(takeScrollStep({ x: 0, y: boundary - 0.001 }, VIEWPORT), null);
});

test("连续取步能把累计量吃完且不放大总量", () => {
  const total = 300;
  let carry = accumulateScroll({ x: 0, y: 0 }, 0, total, VIEWPORT);
  let sent = 0;
  for (let index = 0; index < 100; index += 1) {
    const result = takeScrollStep(carry, VIEWPORT);
    if (!result) break;
    sent += result.step.deltaY * SPAN_Y;
    carry = result.rest;
  }
  assert.ok(Math.abs(sent - total) <= 0.5, `sent ${sent}`);
  assert.equal(hasScrollCarry(carry, VIEWPORT), false);
});

test("trackpadStepInterval 只给 h264 常驻通道提高发送频率", () => {
  /* scrcpy 常驻控制通道每条 0.2ms，可以按刷新率逐帧发；旧 swipe 通道每条
   * 120ms，仍必须用 140ms 单飞，否则侧车输入队列会堆满并丢步。 */
  assert.equal(TRACKPAD_STEP_INTERVAL_H264_MS, 16);
  assert.equal(TRACKPAD_STEP_INTERVAL_SWIPE_MS, 140);
  assert.equal(trackpadStepInterval("h264"), TRACKPAD_STEP_INTERVAL_H264_MS);
  assert.equal(trackpadStepInterval("mjpeg"), TRACKPAD_STEP_INTERVAL_SWIPE_MS);
  assert.equal(trackpadStepInterval(""), TRACKPAD_STEP_INTERVAL_SWIPE_MS);
  assert.equal(trackpadStepInterval(null), TRACKPAD_STEP_INTERVAL_SWIPE_MS);
  assert.equal(trackpadStepInterval(undefined), TRACKPAD_STEP_INTERVAL_SWIPE_MS);
  assert.equal(trackpadStepInterval("H264"), TRACKPAD_STEP_INTERVAL_SWIPE_MS);
});

test("hasScrollCarry 按最小步长判断是否还要补发", () => {
  assert.equal(hasScrollCarry({ x: 0, y: 1 }, VIEWPORT), false);
  assert.equal(hasScrollCarry({ x: 0, y: 3 }, VIEWPORT), true);
  assert.equal(hasScrollCarry({ x: -3, y: 0 }, VIEWPORT), true);
  assert.equal(hasScrollCarry({ x: 100, y: 100 }, { width: 0, height: 0 }), false);
});

function harness(transport = "h264") {
  let now = 0, timerId = 0, allowed = true;
  const timers = new Map<number, { at: number; callback: () => void }>();
  const sent: Array<{ at: number; deltaX: number; deltaY: number; remaining?: number }> = [];
  let sender = async () => {};
  const pump = new TrackpadScrollPump({
    transport, now: () => now, viewport: () => VIEWPORT, canSend: () => allowed,
    send: async (step, remaining) => { sent.push({ at: now, ...step, remaining }); await sender(); },
    setTimer: (callback, delay) => { timers.set(++timerId, { at: now + delay, callback }); return timerId; },
    clearTimer: (id) => { timers.delete(id); },
  });
  async function advance(ms: number) {
    const target = now + ms;
    for (let iterations = 0; iterations < 1000; iterations++) {
      // Allow the awaited RPC and its finally/schedule chain to finish.
      for (let i = 0; i < 5; i++) await Promise.resolve();
      const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > target) { now = target; return; }
      now = Math.max(now, next[1].at); timers.delete(next[0]); next[1].callback();
    }
    assert.fail("发送器发生了定时器忙循环");
  }
  return { pump, sent, advance, timers,
    allow(value: boolean) { allowed = value; },
    sender(value: () => Promise<void>) { sender = value; },
    stall(ms: number) { now += ms; },
  };
}

test("实时通道只保留两步预算，反向输入立即放弃旧方向积压", () => {
  const burst = accumulateLiveScroll({ x: 0, y: 0 }, 0, 5000, VIEWPORT);
  close(burst.y, 2 * TRACKPAD_MAX_STEP * SPAN_Y);
  assert.equal(accumulateLiveScroll(burst, 0, -10, VIEWPORT).y, -10);
});

test("大突发最多补两帧，停手后不再播放两屏位移", async () => {
  const h = harness();
  h.pump.push(0, 5000);
  await h.advance(500);
  assert.deepEqual(h.sent.map((s) => s.at), [0, 16]);
  assert.equal(h.timers.size, 0);
});

test("左右滑动都只发主轴，并清掉副轴残量而不是停手后再上下漂移", async () => {
  for (const direction of [-1, 1]) {
    const h = harness();
    for (let i = 0; i < 20; i++) { h.pump.push(direction * 6, .3); await h.advance(8); }
    await h.advance(100);
    assert.ok(h.sent.length > 1);
    assert.ok(h.sent.every((s) => Math.sign(s.deltaX) === direction && s.deltaY === 0));
    close(h.sent.reduce((sum, s) => sum + s.deltaX * SPAN_X, 0), direction * 120, 1);
    assert.ok(h.sent.at(-1)!.at <= 152 + TRACKPAD_LIVE_MAX_AGE_MS);
  }
});

test("左右反向不先消耗旧横向积压", async () => {
  const h = harness(); h.pump.push(500, 0); await h.advance(0);
  h.pump.push(-12, 0); await h.advance(100);
  assert.equal(h.sent.length, 2);
  assert.ok(h.sent[0].deltaX > 0 && h.sent[1].deltaX < 0);
});

test("120Hz 小增量按帧合并，保持总位移并在两帧内结束", async () => {
  const h = harness();
  for (let i = 0; i < 30; i++) { h.pump.push(0, 6); await h.advance(8); }
  await h.advance(100);
  close(h.sent.reduce((sum, s) => sum + s.deltaY * SPAN_Y, 0), 180, 1);
  assert.ok(h.sent.length <= 17);
  assert.ok(h.sent.every((s, i) => !i || s.at - h.sent[i - 1].at >= 16));
  assert.ok(h.sent.at(-1)!.at <= 232 + TRACKPAD_LIVE_MAX_AGE_MS);
});

test("一次慢 RPC 期间保持单飞，返回后不补发过期位移", async () => {
  const h = harness();
  let release!: () => void;
  h.sender(() => new Promise<void>((resolve) => { release = resolve; }));
  h.pump.push(0, 40);
  await h.advance(0);
  h.pump.push(0, 200);
  await h.advance(100);
  assert.equal(h.sent.length, 1);
  h.sender(async () => {}); release();
  await h.advance(100);
  assert.equal(h.sent.length, 1);
});

test("浏览器定时器被挂起后，不重放挂起前的动作", async () => {
  const h = harness(); h.pump.push(0, 60); h.stall(100);
  await h.advance(0);
  assert.equal(h.sent.length, 0);
  h.pump.push(0, -20); await h.advance(0);
  assert.equal(h.sent.length, 1); assert.ok(h.sent[0].deltaY < 0);
});

test("清理和切设备会取消定时器，也不复用旧发送器的积压", async () => {
  const h = harness(); h.pump.push(0, 400); await h.advance(0);
  assert.equal(h.pump.clear(), true);
  await h.advance(100); assert.equal(h.sent.length, 1);
  h.pump.push(0, -20); h.pump.dispose();
  await h.advance(100); assert.equal(h.sent.length, 1);
});

test("窗口不可发送时丢弃旧输入，恢复后只处理新输入", async () => {
  const h = harness(); h.pump.push(0, 80); h.allow(false);
  await h.advance(100); assert.equal(h.sent.length, 0);
  h.allow(true); h.pump.push(0, 20); await h.advance(0);
  close(h.sent[0].deltaY * SPAN_Y, 20, .03);
});

test("旧 MJPEG 仍保持 140ms 单飞和既有位移语义", async () => {
  const h = harness("mjpeg"); h.pump.push(0, 150); await h.advance(500);
  assert.deepEqual(h.sent.map((s) => s.at), [0, 140, 280]);
  close(h.sent.reduce((sum, s) => sum + s.deltaY * SPAN_Y, 0), 150, .1);
});

test("系统惯性按 450ms 截断，最后 120ms 线性渐隐", () => {
  const fadeStart = TRACKPAD_MOMENTUM_MAX_MS - TRACKPAD_MOMENTUM_FADE_MS;
  assert.equal(momentumScrollScale(0), 1);
  assert.equal(momentumScrollScale(fadeStart), 1);
  close(momentumScrollScale(fadeStart + TRACKPAD_MOMENTUM_FADE_MS / 2), .5);
  assert.equal(momentumScrollScale(TRACKPAD_MOMENTUM_MAX_MS), 0);
  assert.equal(momentumScrollScale(TRACKPAD_MOMENTUM_MAX_MS + 10), 0);
  assert.equal(momentumScrollScale(-1), 1);
});

test("原始采样间隔区分快扫与慢滑，低速不放大，高速最多增益 10%", () => {
  assert.equal(preciseScrollGain(.3), 1);
  assert.equal(preciseScrollGain(4), 1.1);
  assert.ok(preciseScrollSpeedFactor(0, 10, 8) > preciseScrollSpeedFactor(0, 10, 32));
  assert.equal(preciseScrollSpeedFactor(10, 0, 100), preciseScrollSpeedFactor(10, 0, 16));
  const limited = softLimitScroll({ x: 90, y: 360 }, VIEWPORT);
  assert.ok(limited.y < 360);
  close(limited.y / limited.x, 4);
});

test("系统惯性样本沿用原始位移，不再叠加速度增益", async () => {
  const normal = harness(), momentum = harness();
  normal.pump.push(0, 100, { timestampMs: 8, ageMs: 0 });
  momentum.pump.push(0, 100, { timestampMs: 8, ageMs: 0, momentum: true });
  await normal.advance(20);
  await momentum.advance(20);
  assert.equal(normal.sent.length, 1);
  assert.equal(momentum.sent.length, 1);
  close(momentum.sent[0].deltaY * SPAN_Y, 100, .5);
  assert.ok(normal.sent[0].deltaY > momentum.sent[0].deltaY);
});

test("原生快扫不会被削成相同位移，也不会在后续帧补播超限量", async () => {
  const small = harness(), large = harness();
  for (const [h, delta] of [[small, 180], [large, 360]] as const) {
    h.pump.push(0, delta, { timestampMs: 10, ageMs: 3 });
    await h.advance(200);
    assert.equal(h.sent.length, 1);
    assert.equal(h.sent[0].remaining, TRACKPAD_LIVE_MAX_AGE_MS - 3);
    assert.ok(h.sent[0].deltaY * SPAN_Y < .24 * VIEWPORT.height);
  }
  assert.ok(large.sent[0].deltaY > small.sent[0].deltaY);
});

test("等待 IPC 的旧方向在反向或明确松手时丢弃，后到原生事件不延长时效", async () => {
  const h = harness();
  h.pump.push(0, 10, { timestampMs: 0, ageMs: 0 });
  await h.advance(0);
  h.pump.push(0, 200, { timestampMs: 4, ageMs: 0 });
  h.pump.push(0, -10, { timestampMs: 5, ageMs: 0 });
  await h.advance(16);
  assert.ok(h.sent[1].deltaY < 0);
  h.pump.push(0, 60, { timestampMs: 17, ageMs: 0 });
  assert.equal(h.pump.clear(), true);
  await h.advance(80);
  assert.equal(h.sent.length, 2);

  const stalled = harness();
  stalled.pump.push(0, 3, { timestampMs: 0, ageMs: 20 });
  stalled.stall(8);
  stalled.pump.push(0, 3, { timestampMs: 26, ageMs: 0 });
  stalled.stall(6);
  await stalled.advance(0);
  assert.equal(stalled.sent.length, 0);
});
