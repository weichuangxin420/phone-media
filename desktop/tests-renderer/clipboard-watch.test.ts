import assert from "node:assert/strict";
import { test } from "node:test";

import { clipboardWatchTarget } from "../src/shared/clipboard-watch.ts";

const ANDROID = { key: "android:1", kind: "android", detail: "USB 调试已连接" };
const IPHONE = { key: "iphone:1", kind: "iphone", detail: "USB 已连接" };
const READY = { mirrorActive: false, sidecarRunning: true, quitting: false };

test("Android 为当前设备时返回设备 key", () => {
  assert.equal(clipboardWatchTarget({ activeKey: "android:1", devices: [ANDROID] }, READY), "android:1");
});

test("没有设备、没有当前设备或设备不在列表时不启动", () => {
  assert.equal(clipboardWatchTarget(null, READY), null);
  assert.equal(clipboardWatchTarget({ activeKey: null, devices: [ANDROID] }, READY), null);
  assert.equal(clipboardWatchTarget({ activeKey: "android:2", devices: [ANDROID] }, READY), null);
});

test("只支持 Android：iPhone 与鸿蒙不启动后台同步", () => {
  assert.equal(clipboardWatchTarget({ activeKey: "iphone:1", devices: [IPHONE] }, READY), null);
  const harmony = { key: "harmony:1", kind: "harmony", detail: "HDC Connected" };
  assert.equal(clipboardWatchTarget({ activeKey: "harmony:1", devices: [harmony] }, READY), null);
});

test("投屏进行中、应用退出中或设备服务未就绪时不启动", () => {
  const snapshot = { activeKey: "android:1", devices: [ANDROID] };
  assert.equal(clipboardWatchTarget(snapshot, { ...READY, mirrorActive: true }), null);
  assert.equal(clipboardWatchTarget(snapshot, { ...READY, quitting: true }), null);
  assert.equal(clipboardWatchTarget(snapshot, { ...READY, sidecarRunning: false }), null);
});

test("未授权或离线的 Android 不启动，避免反复重连", () => {
  const unauthorized = { ...ANDROID, detail: "USB 调试未授权" };
  assert.equal(clipboardWatchTarget({ activeKey: "android:1", devices: [unauthorized] }, READY), null);
  const offline = { ...ANDROID, detail: "设备离线" };
  assert.equal(clipboardWatchTarget({ activeKey: "android:1", devices: [offline] }, READY), null);
});
