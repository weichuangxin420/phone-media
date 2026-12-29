import assert from "node:assert/strict";
import { test } from "node:test";
import type { DeviceInfo } from "../src/shared/contract.ts";
import {
  APK_OPEN_DEVICE_GRACE_MS,
  APK_OPEN_DEVICE_WAIT_MS,
  decideApkOpen,
  packageKindFromPath,
} from "../src/renderer/apk/apkOpen.ts";

function device(kind: DeviceInfo["kind"], identifier = "real-id"): DeviceInfo {
  return { key: kind + ":1", kind, identifier, name: "测试设备", detail: "" };
}

test("decideApkOpen: 当前 Android 且 ID 非空立即安装", () => {
  assert.deepEqual(decideApkOpen(device("android"), true, 0), { action: "install" });
  assert.deepEqual(decideApkOpen(device("android"), false, 0), { action: "install" });
});

test("decideApkOpen: .hap / .app 仅匹配可用 HarmonyOS 设备", () => {
  assert.equal(packageKindFromPath("/tmp/demo.hap"), "harmony");
  assert.equal(packageKindFromPath("/tmp/demo.APP"), "harmony");
  assert.equal(packageKindFromPath("/tmp/demo.apk"), "android");
  assert.deepEqual(decideApkOpen(device("harmony"), true, 0, "/tmp/demo.hap"), { action: "install" });
  assert.deepEqual(decideApkOpen(device("harmony"), false, 0, "/tmp/demo.app"), { action: "install" });
  const android = decideApkOpen(device("android"), true, APK_OPEN_DEVICE_GRACE_MS, "/tmp/demo.hap");
  assert.equal(android.action, "reject");
  assert.match(android.action === "reject" ? android.message : "", /Android/);
  const emptyId = decideApkOpen(device("harmony", "  "), true, APK_OPEN_DEVICE_GRACE_MS, "/tmp/demo.hap");
  assert.equal(emptyId.action, "reject");
  assert.match(emptyId.action === "reject" ? emptyId.message : "", /HarmonyOS 设备还没有准备好/);
});

test("decideApkOpen: 设备列表未就绪时等待，直到硬超时", () => {
  assert.deepEqual(decideApkOpen(null, false, 0), { action: "wait" });
  assert.deepEqual(decideApkOpen(null, false, APK_OPEN_DEVICE_WAIT_MS - 1), { action: "wait" });
  assert.equal(decideApkOpen(null, false, APK_OPEN_DEVICE_WAIT_MS).action, "reject");
});

test("decideApkOpen: 设备列表就绪后留出自动选中宽限期", () => {
  assert.deepEqual(decideApkOpen(null, true, 0), { action: "wait" });
  assert.deepEqual(decideApkOpen(null, true, APK_OPEN_DEVICE_GRACE_MS - 1), { action: "wait" });
  assert.equal(decideApkOpen(null, true, APK_OPEN_DEVICE_GRACE_MS).action, "reject");
});

test("decideApkOpen: 非 Android 设备给针对性中文提示", () => {
  const iphone = decideApkOpen(device("iphone"), true, APK_OPEN_DEVICE_GRACE_MS);
  assert.equal(iphone.action, "reject");
  assert.match(iphone.action === "reject" ? iphone.message : "", /iPhone/);
  const harmony = decideApkOpen(device("harmony"), true, APK_OPEN_DEVICE_GRACE_MS);
  assert.match(harmony.action === "reject" ? harmony.message : "", /HarmonyOS/);
  const androidNoId = decideApkOpen(device("android", "  "), true, APK_OPEN_DEVICE_GRACE_MS);
  assert.match(androidNoId.action === "reject" ? androidNoId.message : "", /Android 设备还没有准备好/);
  const unsupported = decideApkOpen(device("unsupported"), true, APK_OPEN_DEVICE_GRACE_MS);
  assert.match(unsupported.action === "reject" ? unsupported.message : "", /不支持/);
});
