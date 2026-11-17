/**
 * 投屏会话汇总（mirror.log 的 mirror-summary）纯逻辑测试。
 *
 * 运行：cd desktop && node --test tests/mirror-trace.test.ts
 * 不启动 Electron、不连设备：只覆盖累计规则与一行格式。
 */
import assert from "node:assert/strict";
import test from "node:test";

import {
  createMirrorSessionTrace,
  formatMirrorSessionSummary,
  noteMirrorTraceFirstFrame,
  noteMirrorTraceRender,
  noteMirrorTraceStatus,
} from "../src/electron/mirror-trace.ts";

test("createMirrorSessionTrace 归一化 transport 与 quality", () => {
  const h264 = createMirrorSessionTrace(1000, "h264", "1080P");
  assert.equal(h264.transport, "h264");
  assert.equal(h264.quality, "1080p");
  assert.equal(h264.firstFrameMs, null);
  assert.equal(h264.frames, 0);
  assert.equal(h264.sourceFps, null);
  assert.equal(h264.renderSamples, 0);
  assert.equal(h264.minFps, null);
  assert.equal(h264.maxDecodeP95Ms, null);
  assert.equal(h264.drops, 0);

  const unknown = createMirrorSessionTrace(Number.NaN, "bogus", "bad quality!");
  assert.equal(unknown.transport, "mjpeg");
  assert.equal(unknown.quality, "unknown");
  assert.equal(unknown.startedAt, 0);
});

test("noteMirrorTraceStatus 只增帧数、忽略非法源帧率", () => {
  const trace = createMirrorSessionTrace(0, "mjpeg", "native");
  noteMirrorTraceStatus(trace, 120.7, 29.97);
  assert.equal(trace.frames, 120);
  assert.equal(trace.sourceFps, 29.97);
  noteMirrorTraceStatus(trace, 60, 0);
  assert.equal(trace.frames, 120);
  assert.equal(trace.sourceFps, 29.97);
  noteMirrorTraceStatus(trace, Number.NaN, 999);
  assert.equal(trace.frames, 120);
  assert.equal(trace.sourceFps, 29.97);
});

test("noteMirrorTraceFirstFrame 只记第一次且拒绝非法耗时", () => {
  const trace = createMirrorSessionTrace(0, "mjpeg", "native");
  noteMirrorTraceFirstFrame(trace, Number.NaN);
  noteMirrorTraceFirstFrame(trace, -5);
  assert.equal(trace.firstFrameMs, null);
  noteMirrorTraceFirstFrame(trace, 812.4);
  assert.equal(trace.firstFrameMs, 812);
  noteMirrorTraceFirstFrame(trace, 9999);
  assert.equal(trace.firstFrameMs, 812);
});

test("noteMirrorTraceRender 累计样本、最低 fps、最大解码 p95 与丢帧", () => {
  const trace = createMirrorSessionTrace(0, "h264", "native");
  noteMirrorTraceRender(trace, { fps: 59.6, decodeP95Ms: 8.2, drops: 0 });
  noteMirrorTraceRender(trace, { fps: 57.1, decodeP95Ms: 12.4, drops: 3 });
  noteMirrorTraceRender(trace, { fps: 60, decodeP95Ms: 3.5, drops: 1 });
  assert.equal(trace.renderSamples, 3);
  assert.equal(trace.minFps, 57.1);
  assert.equal(trace.maxDecodeP95Ms, 12.4);
  assert.equal(trace.drops, 4);

  // 非法样本仍计入样本数，但不污染极值。
  noteMirrorTraceRender(trace, { fps: Number.NaN, decodeP95Ms: -1, drops: Number.NaN });
  noteMirrorTraceRender(trace, { fps: 0, decodeP95Ms: 60000, drops: 2.9 });
  assert.equal(trace.renderSamples, 5);
  assert.equal(trace.minFps, 57.1);
  assert.equal(trace.maxDecodeP95Ms, 12.4);
  assert.equal(trace.drops, 6);
});

test("formatMirrorSessionSummary 输出固定字段顺序并用 - 表示缺失", () => {
  const trace = createMirrorSessionTrace(1_000, "mjpeg", "720p");
  assert.equal(
    formatMirrorSessionSummary(trace, 62_234, "stop"),
    "reason=stop totalMs=61234 firstFrameMs=- frames=0 sourceFps=- transport=mjpeg quality=720p" +
      " renderSamples=0 minFps=- maxDecodeP95Ms=- drops=0",
  );

  noteMirrorTraceFirstFrame(trace, 812.6);
  noteMirrorTraceStatus(trace, 3560, 58.94);
  noteMirrorTraceRender(trace, { fps: 58.2, decodeP95Ms: 9.44, drops: 7 });
  assert.equal(
    formatMirrorSessionSummary(trace, 63_000, "user-stop"),
    "reason=user-stop totalMs=62000 firstFrameMs=813 frames=3560 sourceFps=58.9" +
      " transport=mjpeg quality=720p renderSamples=1 minFps=58.2 maxDecodeP95Ms=9.4 drops=7",
  );
});

test("formatMirrorSessionSummary 清理非法 reason 与负总时长", () => {
  const trace = createMirrorSessionTrace(5_000, "mjpeg", "native");
  assert.match(formatMirrorSessionSummary(trace, 4_000, "User Stop!"), /^reason=unknown totalMs=0 /);
  assert.match(formatMirrorSessionSummary(trace, 6_000, ""), /^reason=unknown totalMs=1000 /);
});
