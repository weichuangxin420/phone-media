import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ANDROID_EDGE_BACK_MAX_DURATION_MS,
  ANDROID_EDGE_BACK_MIN_DISTANCE,
  ANDROID_EDGE_BACK_ZONE,
  androidEdgeBackStart,
  androidEdgeBackTriggered,
} from "../src/renderer/mirror/edge-back.ts";

test("左右边缘起手区与中间区域", () => {
  assert.equal(androidEdgeBackStart(0.02, 0.5, 100)?.side, "left");
  assert.equal(androidEdgeBackStart(ANDROID_EDGE_BACK_ZONE, 0.5, 100)?.side, "left");
  assert.equal(androidEdgeBackStart(0.5, 0.5, 100), null);
  assert.equal(androidEdgeBackStart(1 - ANDROID_EDGE_BACK_ZONE, 0.5, 100)?.side, "right");
  assert.equal(androidEdgeBackStart(0.98, 0.5, 100)?.side, "right");
});

test("左边缘向右滑动达到距离才触发", () => {
  const start = androidEdgeBackStart(0.01, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(start, 0.1, 0.5, 300), false);
  assert.equal(androidEdgeBackTriggered(start, 0.01 + ANDROID_EDGE_BACK_MIN_DISTANCE, 0.5, 300), true);
  assert.equal(androidEdgeBackTriggered(start, 0.4, 0.52, 300), true);
});

test("右边缘向左滑动达到距离才触发", () => {
  const start = androidEdgeBackStart(0.99, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(start, 0.9, 0.5, 300), false);
  assert.equal(androidEdgeBackTriggered(start, 0.99 - ANDROID_EDGE_BACK_MIN_DISTANCE, 0.5, 300), true);
});

test("方向反了不触发", () => {
  const left = androidEdgeBackStart(0.02, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(left, 0.0, 0.5, 300), false);
  const right = androidEdgeBackStart(0.98, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(right, 1.0, 0.5, 300), false);
});

test("纵向偏移过大不触发", () => {
  const start = androidEdgeBackStart(0.02, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(start, 0.3, 0.9, 300), false);
});

test("慢速拖动不触发", () => {
  const start = androidEdgeBackStart(0.02, 0.5, 100)!;
  assert.equal(
    androidEdgeBackTriggered(start, 0.4, 0.5, 100 + ANDROID_EDGE_BACK_MAX_DURATION_MS),
    true,
  );
  assert.equal(
    androidEdgeBackTriggered(start, 0.4, 0.5, 101 + ANDROID_EDGE_BACK_MAX_DURATION_MS),
    false,
  );
});

test("非法坐标与时间不触发", () => {
  assert.equal(androidEdgeBackStart(Number.NaN, 0.5, 100), null);
  assert.equal(androidEdgeBackStart(-0.1, 0.5, 100), null);
  const start = androidEdgeBackStart(0.02, 0.5, 100)!;
  assert.equal(androidEdgeBackTriggered(start, Number.NaN, 0.5, 300), false);
  assert.equal(androidEdgeBackTriggered(start, 0.4, 0.5, 99), false);
});
