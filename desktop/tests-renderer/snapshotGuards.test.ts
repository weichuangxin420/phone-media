/**
 * 设备/媒体快照代际与 deviceKey 校验的单元测试（node --test，无额外依赖）。
 * 覆盖旧响应丢弃、手动选择不被回退、目标消失兜底与 retryMedia 的 key 校验。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  isLatestRequest,
  shouldApplyDeviceSnapshot,
  shouldApplyMediaSnapshot,
} from "../src/renderer/snapshotGuards.ts";

test("isLatestRequest 只承认最新代际", () => {
  assert.equal(isLatestRequest(3, 3), true);
  assert.equal(isLatestRequest(2, 3), false);
  assert.equal(isLatestRequest(4, 3), false);
});

test("旧代际的设备快照必须丢弃", () => {
  assert.equal(
    shouldApplyDeviceSnapshot({
      requestSeq: 1,
      latestSeq: 2,
      pendingDeviceKey: null,
      snapshotActiveKey: "device-a",
      snapshotDeviceKeys: ["device-a"],
    }),
    false,
  );
});

test("没有手动选择时最新设备快照可以落地", () => {
  assert.equal(
    shouldApplyDeviceSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      pendingDeviceKey: null,
      snapshotActiveKey: null,
      snapshotDeviceKeys: ["device-a"],
    }),
    true,
  );
});

test("手动选择等待中，旧 activeKey 的轮询响应不能把设备回退", () => {
  assert.equal(
    shouldApplyDeviceSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      pendingDeviceKey: "device-b",
      snapshotActiveKey: "device-a",
      snapshotDeviceKeys: ["device-a", "device-b"],
    }),
    false,
  );
});

test("手动选择完成后允许目标快照落地", () => {
  assert.equal(
    shouldApplyDeviceSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      pendingDeviceKey: "device-b",
      snapshotActiveKey: "device-b",
      snapshotDeviceKeys: ["device-a", "device-b"],
    }),
    true,
  );
});

test("选择目标已从设备列表消失时允许落地，避免界面卡在幻影设备", () => {
  assert.equal(
    shouldApplyDeviceSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      pendingDeviceKey: "device-b",
      snapshotActiveKey: "device-a",
      snapshotDeviceKeys: ["device-a"],
    }),
    true,
  );
});

test("媒体快照：旧代际丢弃", () => {
  assert.equal(
    shouldApplyMediaSnapshot({
      requestSeq: 1,
      latestSeq: 2,
      requestedDeviceKey: "device-a",
      currentDeviceKey: "device-a",
      snapshotDeviceKey: "device-a",
    }),
    false,
  );
});

test("媒体快照：retryMedia 发起后设备已切换则丢弃", () => {
  assert.equal(
    shouldApplyMediaSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      requestedDeviceKey: "device-a",
      currentDeviceKey: "device-b",
      snapshotDeviceKey: "device-a",
    }),
    false,
  );
});

test("媒体快照：当前没有活动设备或响应 deviceKey 不匹配时丢弃", () => {
  assert.equal(
    shouldApplyMediaSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      requestedDeviceKey: "device-a",
      currentDeviceKey: null,
      snapshotDeviceKey: "device-a",
    }),
    false,
  );
  assert.equal(
    shouldApplyMediaSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      requestedDeviceKey: "device-a",
      currentDeviceKey: "device-a",
      snapshotDeviceKey: "device-b",
    }),
    false,
  );
});

test("媒体快照：代际与全部 deviceKey 匹配才落地", () => {
  assert.equal(
    shouldApplyMediaSnapshot({
      requestSeq: 2,
      latestSeq: 2,
      requestedDeviceKey: "device-a",
      currentDeviceKey: "device-a",
      snapshotDeviceKey: "device-a",
    }),
    true,
  );
});
