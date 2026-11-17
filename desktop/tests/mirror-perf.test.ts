/**
 * 渲染层投屏性能采样的纯逻辑测试。
 *
 * 运行：cd desktop && node --test tests/mirror-perf.test.ts
 * 已列入 npm run test:renderer 的固定清单；不涉及 DOM、WebCodecs 或真实设备。
 */
import assert from "node:assert/strict";
import test from "node:test";

import {
  MirrorPerfSampler,
  formatMirrorPerfLine,
  installMirrorPerf,
  percentileNearestRank,
} from "../src/renderer/mirror/perf.ts";
import type { VideoStats } from "../src/renderer/mirror/h264.ts";

function videoStats(overrides: Partial<VideoStats> = {}): VideoStats {
  return {
    decoded: 0,
    displayed: 0,
    dropped: 0,
    decodeFps: 0,
    displayFps: 0,
    packets: 0,
    bytes: 0,
    queueMax: 0,
    resets: 0,
    ...overrides,
  };
}

test("percentile uses nearest-rank and returns 0 for an empty window", () => {
  assert.equal(percentileNearestRank([], 0.5), 0);
  const samples = Array.from({ length: 10 }, (_, index) => index + 1);
  assert.equal(percentileNearestRank(samples, 0.5), 5);
  assert.equal(percentileNearestRank(samples, 0.95), 10);
  assert.equal(percentileNearestRank([7], 0.95), 7);
});

test("formatted line exposes every window field in key=value form", () => {
  const line = formatMirrorPerfLine({
    seq: 3,
    windowMs: 5000,
    reason: "window",
    transport: "h264",
    frames: 138,
    fps: 27.6,
    firstFrameMs: 812.34,
    inputN: 4,
    inputP50Ms: 11.2,
    inputP95Ms: 22.4,
    inputMaxMs: 30,
    inputDropped: 1,
    decoded: 140,
    displayed: 139,
    dropped: 2,
    decodeFps: 30.1,
    displayFps: 29.8,
    queueMax: 3,
    resets: 0,
    videoKbps: 8120,
  });
  assert.match(line, /^mirror\.render stats seq=3 windowMs=5000 reason=window transport=h264 /);
  assert.match(line, /fps=27\.6 firstFrameMs=812\.3 /);
  assert.match(line, /inputN=4 inputP50Ms=11\.2 inputP95Ms=22\.4 inputMaxMs=30\.0 inputDropped=1 /);
  assert.match(line, /decoded=140 displayed=139 dropped=2 decodeFps=30\.1 displayFps=29\.8 /);
  assert.match(line, /queueMax=3 resets=0 videoKbps=8120$/);
  assert.match(
    formatMirrorPerfLine({
      seq: 1,
      windowMs: 5000,
      reason: "window",
      transport: "mjpeg",
      frames: 1,
      fps: 0.2,
      firstFrameMs: null,
      inputN: 0,
      inputP50Ms: 0,
      inputP95Ms: 0,
      inputMaxMs: 0,
      inputDropped: 0,
      decoded: 0,
      displayed: 0,
      dropped: 0,
      decodeFps: 0,
      displayFps: 0,
      queueMax: 0,
      resets: 0,
      videoKbps: 0,
    }),
    /firstFrameMs=- /,
  );
});

test("sampler aggregates frames, first frame and input round-trips", () => {
  let now = 0;
  const lines: string[] = [];
  const sampler = new MirrorPerfSampler({
    now: () => now,
    log: (line) => lines.push(line),
  });
  sampler.start("mjpeg");
  now = 2000;
  sampler.noteFrame();
  now = 2500;
  sampler.noteFrame();
  sampler.noteInput(4);
  sampler.noteInput(8);
  sampler.noteDropped(1);
  now = 2600;
  const sample = sampler.flush("window");
  assert.ok(sample);
  assert.equal(sample.seq, 1);
  assert.equal(sample.windowMs, 2600);
  assert.equal(sample.frames, 2);
  assert.equal(sample.firstFrameMs, 2000);
  assert.equal(sample.fps, (2 * 1000) / 2600);
  assert.equal(sample.inputN, 2);
  assert.equal(sample.inputP50Ms, 4);
  assert.equal(sample.inputP95Ms, 8);
  assert.equal(sample.inputMaxMs, 8);
  assert.equal(sample.inputDropped, 1);
  assert.equal(lines.length, 1);
  assert.match(lines[0]!, /^mirror\.render stats seq=1 /);
  assert.equal(sampler.snapshot()?.seq, 1);

  // 空窗口不输出、不推进 seq。
  sampler.stop();
  assert.equal(lines.length, 1);
});

test("input samples stay bounded at 300 and report the retained window", () => {
  let now = 0;
  const lines: string[] = [];
  const sampler = new MirrorPerfSampler({
    maxSamples: 300,
    now: () => now,
    log: (line) => lines.push(line),
  });
  sampler.start("h264");
  for (let index = 0; index < 500; index += 1) {
    sampler.noteInput(index);
  }
  now = 1000;
  const sample = sampler.flush("window");
  assert.ok(sample);
  assert.equal(sample.inputN, 300);
  assert.equal(sample.inputMaxMs, 499);
  assert.equal(sample.inputP50Ms, 349);
  assert.equal(sample.inputP95Ms, 484);
  sampler.stop();
});

test("video decoder counters are windowed and queue max is kept", () => {
  let now = 0;
  const lines: string[] = [];
  const sampler = new MirrorPerfSampler({
    now: () => now,
    log: (line) => lines.push(line),
  });
  sampler.start("h264");
  sampler.feedVideoStats(
    videoStats({
      decoded: 10,
      displayed: 9,
      dropped: 1,
      decodeFps: 30,
      displayFps: 29,
      packets: 11,
      bytes: 1000,
      queueMax: 2,
    }),
  );
  now = 1000;
  let sample = sampler.flush("window");
  assert.ok(sample);
  assert.equal(sample.decoded, 10);
  assert.equal(sample.displayed, 9);
  assert.equal(sample.dropped, 1);
  assert.equal(sample.decodeFps, 30);
  assert.equal(sample.displayFps, 29);
  assert.equal(sample.queueMax, 2);
  // 1000 字节 / 1 秒 = 8000 bit/s = 8 kbps。
  assert.equal(sample.videoKbps, 8);

  // 第二窗口只计算增量；队列峰值按窗口重新累计。
  now = 2000;
  sampler.feedVideoStats(
    videoStats({
      decoded: 25,
      displayed: 24,
      dropped: 1,
      decodeFps: 31,
      displayFps: 30,
      packets: 26,
      bytes: 5000,
      queueMax: 1,
      resets: 1,
    }),
  );
  sample = sampler.flush("window");
  assert.ok(sample);
  assert.equal(sample.frames, 0);
  assert.equal(sample.decoded, 15);
  assert.equal(sample.displayed, 15);
  assert.equal(sample.dropped, 0);
  assert.equal(sample.resets, 1);
  assert.equal(sample.queueMax, 1);
  // 窗口增量 4000 字节 / 1 秒 = 32 kbps。
  assert.equal(sample.videoKbps, 32);
  sampler.stop();
});

test("installMirrorPerf returns a sampler without requiring a window", () => {
  const sampler = installMirrorPerf({ log: () => undefined });
  assert.ok(sampler instanceof MirrorPerfSampler);
  sampler.start("mjpeg");
  sampler.stop();
});
