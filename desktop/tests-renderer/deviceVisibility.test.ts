/**
 * 离线设备从设备列表隐藏的单测。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  isOfflineDevice,
  visibleDevices,
} from "../src/renderer/deviceVisibility.ts";
import type { DeviceInfo } from "../src/shared/contract.ts";

function device(key: string, detail: string): DeviceInfo {
  return { key, kind: "android", identifier: key, name: key, detail };
}

test("HDC / ADB 的 Offline 与中文「离线」都判定为离线", () => {
  assert.equal(isOfflineDevice(device("a", "HarmonyOS · HDC Offline")), true);
  assert.equal(isOfflineDevice(device("b", "Android · ADB offline")), true);
  assert.equal(isOfflineDevice(device("c", "Android · ADB 离线")), true);
  assert.equal(isOfflineDevice(device("d", "harmonyos · hdc OFFLINE")), true);
});

test("在线、已信任、未授权与等待授权设备保持可见", () => {
  for (const detail of [
    "Android · USB 调试已连接",
    "iPhone · USB 已信任",
    "Android · 等待 USB 调试授权",
    "HarmonyOS · HDC USB 调试已连接",
    "",
  ]) {
    assert.equal(isOfflineDevice(device("online", detail)), false, detail);
  }
});

test("visibleDevices 只过滤离线设备且保持原顺序", () => {
  const list = [
    device("harmony:offline", "HarmonyOS · HDC Offline"),
    device("android:d490e50d", "Android · USB 调试已连接"),
    device("iphone:trusted", "iPhone · USB 已信任"),
  ];
  assert.deepEqual(
    visibleDevices(list).map((item) => item.key),
    ["android:d490e50d", "iphone:trusted"],
  );
  assert.deepEqual(visibleDevices([]), []);
});
