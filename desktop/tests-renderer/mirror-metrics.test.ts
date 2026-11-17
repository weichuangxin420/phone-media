import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MIRROR_DECODE_SAMPLE_LIMIT,
  MIRROR_MAX_DECODE_MS,
  MIRROR_MAX_FIRST_FRAME_MS,
  MIRROR_MAX_RENDER_DIMENSION,
  MIRROR_RENDER_MAX_FPS,
  MirrorRenderWindow,
  aggregateRenderWindow,
  computeWindowFps,
  normalizeDecodeMs,
  normalizeFirstFrameMs,
  normalizeRenderDimension,
  percentileMs,
} from "../src/renderer/mirror/metrics.ts";

test("percentileMs 空样本返回 0", () => {
  assert.equal(percentileMs([], 0.5), 0);
  assert.equal(percentileMs([Number.NaN, -1, MIRROR_MAX_DECODE_MS + 1], 0.95), 0);
});

test("percentileMs 使用最近秩并保留 1 位小数", () => {
  assert.equal(percentileMs([3, 1, 2], 0.5), 2);
  assert.equal(percentileMs([1, 2, 3, 4], 0.5), 2);
  assert.deepEqual(percentileMs([1.24, 2.26], 0.5), 1.2);
});

test("percentileMs 丢弃非法样本后再计算", () => {
  assert.equal(percentileMs([Number.NaN, -0.5, 10, 20, 30], 0.5), 20);
  assert.equal(percentileMs([10, MIRROR_MAX_DECODE_MS + 1, 30, 40], 0.5), 30);
});

test("percentileMs 对 ratio 做夹取", () => {
  assert.equal(percentileMs([5, 10, 15], -1), 5);
  assert.equal(percentileMs([5, 10, 15], 2), 15);
  assert.equal(percentileMs([5, 10, 15], Number.NaN), 5);
});

test("percentileMs 支持 p95", () => {
  const samples = Array.from({ length: 100 }, (_value, index) => index + 1);
  assert.equal(percentileMs(samples, 0.95), 95);
});

test("computeWindowFps 按窗口帧数与时长换算", () => {
  assert.equal(computeWindowFps(60, 1000), 60);
  assert.equal(computeWindowFps(150, 5000), 30);
  assert.equal(computeWindowFps(1, 5), 200);
});

test("computeWindowFps 非法输入返回 0 且上限 240", () => {
  assert.equal(computeWindowFps(0, 1000), 0);
  assert.equal(computeWindowFps(-3, 1000), 0);
  assert.equal(computeWindowFps(60, 0), 0);
  assert.equal(computeWindowFps(Number.NaN, 1000), 0);
  assert.equal(computeWindowFps(1000, 1000), MIRROR_RENDER_MAX_FPS);
});

test("normalizeDecodeMs 清洗越界与非法值", () => {
  assert.equal(normalizeDecodeMs(null), null);
  assert.equal(normalizeDecodeMs(undefined), null);
  assert.equal(normalizeDecodeMs(-1), null);
  assert.equal(normalizeDecodeMs(MIRROR_MAX_DECODE_MS + 1), null);
  assert.equal(normalizeDecodeMs(12.34), 12.3);
  assert.equal(normalizeDecodeMs(0), 0);
});

test("normalizeFirstFrameMs 允许更长的启动时间", () => {
  assert.equal(normalizeFirstFrameMs(null), null);
  assert.equal(normalizeFirstFrameMs(1234.56), 1234.6);
  assert.equal(normalizeFirstFrameMs(MIRROR_MAX_FIRST_FRAME_MS + 1), null);
});

test("normalizeRenderDimension 取整并在上限处夹取", () => {
  assert.equal(normalizeRenderDimension(1200.4), 1200);
  assert.equal(normalizeRenderDimension(0), 0);
  assert.equal(normalizeRenderDimension(-5), 0);
  assert.equal(normalizeRenderDimension(Number.NaN), 0);
  assert.equal(normalizeRenderDimension(MIRROR_MAX_RENDER_DIMENSION * 2), MIRROR_MAX_RENDER_DIMENSION);
});

test("aggregateRenderWindow 无帧无掉帧无解码样本返回 null", () => {
  assert.equal(
    aggregateRenderWindow({
      transport: "h264",
      frames: 0,
      drops: 0,
      windowMs: 5000,
      decodeSamples: [],
      width: 1200,
      height: 2670,
    }),
    null,
  );
});

test("aggregateRenderWindow 拒绝非法 transport 与非法尺寸", () => {
  const base = { frames: 10, drops: 0, windowMs: 5000, decodeSamples: [4], width: 1200, height: 2670 };
  assert.equal(aggregateRenderWindow({ ...base, transport: "raw" as "h264" }), null);
  assert.equal(aggregateRenderWindow({ ...base, transport: "h264", width: 0 }), null);
  assert.equal(aggregateRenderWindow({ ...base, transport: "mjpeg", height: Number.NaN }), null);
});

test("aggregateRenderWindow 聚合帧率、百分位与首次帧耗时", () => {
  const stats = aggregateRenderWindow({
    transport: "h264",
    frames: 150,
    drops: 2,
    windowMs: 5000,
    decodeSamples: [10, 20, 30, 40],
    firstFrameMs: 1876.54,
    width: 1200,
    height: 2670,
  });
  assert.deepEqual(stats, {
    fps: 30,
    firstFrameMs: 1876.5,
    decodeP50Ms: 20,
    decodeP95Ms: 40,
    drops: 2,
    width: 1200,
    height: 2670,
    transport: "h264",
  });
});

test("aggregateRenderWindow 无解码样本时百分位为 null", () => {
  const stats = aggregateRenderWindow({
    transport: "mjpeg",
    frames: 24,
    drops: 0,
    windowMs: 5000,
    decodeSamples: [],
    width: 480,
    height: 1013,
  });
  assert.ok(stats);
  assert.equal(stats.decodeP50Ms, null);
  assert.equal(stats.decodeP95Ms, null);
  assert.equal(stats.firstFrameMs, null);
  assert.equal(stats.fps, 4.8);
});

test("aggregateRenderWindow 对帧数与掉帧取整并夹到非负", () => {
  const stats = aggregateRenderWindow({
    transport: "h264",
    frames: 59.9,
    drops: -4,
    windowMs: 1000,
    decodeSamples: [],
    width: 1200,
    height: 2670,
  });
  assert.ok(stats);
  assert.equal(stats.fps, 59);
  assert.equal(stats.drops, 0);
});

test("MirrorRenderWindow flush 后重置窗口并重新计时", () => {
  const window = new MirrorRenderWindow("h264", 1000);
  window.noteFrame(60);
  window.noteDrop(1);
  window.noteDecode(8.5);
  const first = window.flush(2000, { firstFrameMs: 900, width: 1200, height: 2670 });
  assert.ok(first);
  assert.equal(first.fps, 60);
  assert.equal(first.drops, 1);
  assert.equal(first.decodeP50Ms, 8.5);

  const empty = window.flush(3000, { width: 1200, height: 2670 });
  assert.equal(empty, null);

  window.noteFrame(30);
  const second = window.flush(4000, { width: 1200, height: 2670 });
  assert.ok(second);
  assert.equal(second.fps, 30);
});

test("MirrorRenderWindow 忽略非法计数与非法解码样本", () => {
  const window = new MirrorRenderWindow("mjpeg", 0);
  window.noteFrame(0);
  window.noteFrame(-2);
  window.noteFrame(Number.NaN);
  window.noteDrop(Number.POSITIVE_INFINITY);
  window.noteDecode(-1);
  window.noteDecode(MIRROR_MAX_DECODE_MS + 5);
  assert.equal(window.flush(5000, { width: 480, height: 1013 }), null);

  window.noteFrame(5);
  const stats = window.flush(10000, { width: 480, height: 1013 });
  assert.ok(stats);
  assert.equal(stats.fps, 1);
  assert.equal(stats.decodeP50Ms, null);
});

test("MirrorRenderWindow 解码样本有界", () => {
  const window = new MirrorRenderWindow("h264", 0);
  for (let index = 0; index < MIRROR_DECODE_SAMPLE_LIMIT + 50; index += 1) window.noteDecode(index / 10);
  window.noteFrame(1);
  const stats = window.flush(MIRROR_DECODE_SAMPLE_LIMIT * 10, { width: 1200, height: 2670 });
  assert.ok(stats);
  assert.ok(stats.decodeP50Ms !== null && stats.decodeP50Ms > 0);
});

test("MirrorRenderWindow reset 丢弃当前窗口并从新时间计时", () => {
  const window = new MirrorRenderWindow("h264", 0);
  window.noteFrame(100);
  window.reset(9000);
  window.noteFrame(60);
  const stats = window.flush(10000, { width: 1200, height: 2670 });
  assert.ok(stats);
  assert.equal(stats.fps, 60);
});

test("MirrorRenderWindow 非有限时间不产生 NaN 帧率", () => {
  const window = new MirrorRenderWindow("h264", Number.NaN);
  window.noteFrame(10);
  const stats = window.flush(Number.NaN, { width: 1200, height: 2670 });
  assert.ok(stats);
  assert.equal(stats.fps, 0);
});
