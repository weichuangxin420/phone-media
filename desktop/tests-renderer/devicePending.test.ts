/**
 * 设备已连接但 activeKey 为空时的兜底展示单测。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  DEVICE_PENDING_TIMEOUT_MS,
  shouldShowDevicePending,
} from "../src/renderer/devicePending.ts";

test("有设备、无 activeKey 且已超时后才显示兜底提示", () => {
  assert.equal(
    shouldShowDevicePending({
      deviceCount: 1,
      activeKey: null,
      devicesError: null,
      timedOut: true,
    }),
    true,
  );
});

test("没有设备、已有 activeKey、有错误或尚未超时都不显示", () => {
  assert.equal(
    shouldShowDevicePending({ deviceCount: 0, activeKey: null, devicesError: null, timedOut: true }),
    false,
  );
  assert.equal(
    shouldShowDevicePending({ deviceCount: 1, activeKey: "device-a", devicesError: null, timedOut: true }),
    false,
  );
  assert.equal(
    shouldShowDevicePending({ deviceCount: 1, activeKey: null, devicesError: "读取设备失败", timedOut: true }),
    false,
  );
  assert.equal(
    shouldShowDevicePending({ deviceCount: 1, activeKey: null, devicesError: null, timedOut: false }),
    false,
  );
});

test("等待超时在 8–10 秒之间，避免骨架屏永久停留", () => {
  assert.equal(DEVICE_PENDING_TIMEOUT_MS, 9000);
  assert.ok(DEVICE_PENDING_TIMEOUT_MS >= 8000 && DEVICE_PENDING_TIMEOUT_MS <= 10000);
});
