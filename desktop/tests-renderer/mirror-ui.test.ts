import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MIRROR_QUALITY_CHOICES,
  apkDragBanner,
  DEVICE_LOSS_CLOSE_ROUNDS,
  apkDropDecision,
  deviceSessionLost,
  nextDeviceLossRounds,
  isApkFileName,
  isCaptureShortcut,
  mirrorConnectionSummary,
  mirrorQualityLabel,
} from "../src/renderer/mirror/mirror-ui.ts";

const BASE_CONNECTION = {
  phase: "streaming" as const,
  deviceName: "Xiaomi 14",
  width: 1080,
  height: 2400,
  fps: 30,
  quality: "native" as const,
};

test("mirrorConnectionSummary 拼出状态、设备名、分辨率、帧率与画质", () => {
  const summary = mirrorConnectionSummary(BASE_CONNECTION);
  assert.equal(summary.tone, "ok");
  assert.equal(summary.state, "已连接");
  assert.equal(summary.device, "Xiaomi 14");
  assert.equal(summary.resolution, "1080×2400");
  assert.equal(summary.fps, "30 fps");
  assert.equal(summary.quality, "原生画质");
  assert.equal(summary.text, "已连接 · Xiaomi 14 · 1080×2400 · 30 fps · 原生画质");
});

test("mirrorConnectionSummary 过滤无效尺寸与帧率", () => {
  const summary = mirrorConnectionSummary({
    ...BASE_CONNECTION,
    phase: "error",
    width: 0,
    height: Number.NaN,
    fps: null,
  });
  assert.equal(summary.tone, "error");
  assert.equal(summary.resolution, null);
  assert.equal(summary.fps, null);
  assert.equal(summary.text, "连接失败 · Xiaomi 14 · 原生画质");
});

test("mirrorConnectionSummary 帧率取整，设备名空白时回落到当前设备", () => {
  const summary = mirrorConnectionSummary({
    ...BASE_CONNECTION,
    phase: "connecting",
    deviceName: "   ",
    width: 720.4,
    height: 1559.6,
    fps: 59.6,
    quality: "720p",
  });
  assert.equal(summary.tone, "busy");
  assert.equal(summary.device, "当前设备");
  assert.equal(summary.resolution, "720×1560");
  assert.equal(summary.fps, "60 fps");
  assert.equal(summary.quality, "720p");
});

test("mirrorConnectionSummary 各阶段的状态与色调", () => {
  const cases = [
    ["idle", "未连接", "idle"],
    ["starting", "正在启动", "busy"],
    ["connecting", "正在连接", "busy"],
    ["streaming", "已连接", "ok"],
    ["error", "连接失败", "error"],
  ] as const;
  for (const [phase, state, tone] of cases) {
    const summary = mirrorConnectionSummary({ ...BASE_CONNECTION, phase });
    assert.equal(summary.state, state);
    assert.equal(summary.tone, tone);
    assert.ok(summary.text.startsWith(state + " · "));
  }
});

test("画质选项以原生画质开头且不重复", () => {
  assert.equal(MIRROR_QUALITY_CHOICES[0], "native");
  assert.equal(new Set(MIRROR_QUALITY_CHOICES).size, MIRROR_QUALITY_CHOICES.length);
  assert.deepEqual([...MIRROR_QUALITY_CHOICES], ["native", "1080p", "720p"]);
  assert.equal(mirrorQualityLabel("native"), "原生画质");
  assert.equal(mirrorQualityLabel("1080p"), "1080p");
  assert.equal(mirrorQualityLabel("720p"), "720p");
});

test("isApkFileName 只接受单个 .apk 扩展名", () => {
  assert.equal(isApkFileName("app.apk"), true);
  assert.equal(isApkFileName("APP.APK"), true);
  assert.equal(isApkFileName("我的应用-1.2.3.apk"), true);
  assert.equal(isApkFileName("app.apk.zip"), false);
  assert.equal(isApkFileName("app"), false);
  assert.equal(isApkFileName(".apk"), false);
  assert.equal(isApkFileName(""), false);
  assert.equal(isApkFileName(null), false);
  assert.equal(isApkFileName(undefined), false);
});

test("apkDropDecision 按设备、连接状态、文件数量与扩展名给出提示", () => {
  const streaming = { deviceKind: "android" as const, streaming: true, fileCount: 1, fileName: "app.apk" };
  assert.deepEqual(apkDropDecision(streaming), { accept: true });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: null }), {
    accept: false,
    message: "请先连接手机后再拖入 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: "iphone" }), {
    accept: false,
    message: "只有 Android 设备支持安装 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: "harmony" }), {
    accept: false,
    message: "只有 Android 设备支持安装 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, streaming: false }), {
    accept: false,
    message: "请等待投屏连接完成后再拖入 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileCount: 0, fileName: null }), {
    accept: false,
    message: "没有读取到文件。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileCount: 2, fileName: "a.apk" }), {
    accept: false,
    message: "一次只能安装一个 APK 安装包。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileName: "app.zip" }), {
    accept: false,
    message: "请拖入 .apk 安装包。",
  });
});

test("apkDragBanner 可安装时显示设备名，不可安装时说明原因", () => {
  assert.deepEqual(apkDragBanner({ deviceKind: "android", streaming: true, deviceLabel: "Xiaomi 14" }), {
    acceptable: true,
    title: "松开安装 APK 到 Xiaomi 14",
    hint: "仅支持一个 .apk 安装包",
  });
  const connecting = apkDragBanner({ deviceKind: "android", streaming: false, deviceLabel: "Xiaomi 14" });
  assert.equal(connecting.acceptable, false);
  assert.match(connecting.title, /投屏连接完成后/);
  const empty = apkDragBanner({ deviceKind: null, streaming: false, deviceLabel: "当前设备" });
  assert.equal(empty.acceptable, false);
  assert.match(empty.title, /还没有连接手机/);
  const iphone = apkDragBanner({ deviceKind: "iphone", streaming: true, deviceLabel: "iPhone" });
  assert.equal(iphone.acceptable, false);
  assert.match(iphone.title, /不支持安装 APK/);
});

test("isCaptureShortcut 只在 Android 投屏且没有浮层/输入时触发 F3", () => {
  const base = {
    key: "F3",
    repeat: false,
    dialogOpen: false,
    editableTarget: false,
    deviceKind: "android" as const,
    capturing: false,
  };
  assert.equal(isCaptureShortcut(base), true);
  assert.equal(isCaptureShortcut({ ...base, key: "F4" }), false);
  assert.equal(isCaptureShortcut({ ...base, repeat: true }), false);
  assert.equal(isCaptureShortcut({ ...base, dialogOpen: true }), false);
  assert.equal(isCaptureShortcut({ ...base, editableTarget: true }), false);
  assert.equal(isCaptureShortcut({ ...base, capturing: true }), false);
  assert.equal(isCaptureShortcut({ ...base, deviceKind: "iphone" }), false);
  assert.equal(isCaptureShortcut({ ...base, deviceKind: null }), false);
});


test("deviceSessionLost 只在设备消失或被切换时判定为断连", () => {
  const sessionDevice = {
    key: "android:d490e50d",
    kind: "android" as const,
    identifier: "d490e50d",
    name: "Xiaomi 14",
    detail: "USB 调试已连接",
  };
  const otherDevice = { ...sessionDevice, key: "android:other", name: "另一台手机" };
  assert.equal(
    deviceSessionLost({ devices: [sessionDevice], activeKey: sessionDevice.key }, sessionDevice.key),
    false,
  );
  assert.equal(
    deviceSessionLost({ devices: [sessionDevice, otherDevice], activeKey: otherDevice.key }, sessionDevice.key),
    true,
  );
  assert.equal(
    deviceSessionLost({ devices: [otherDevice], activeKey: otherDevice.key }, sessionDevice.key),
    true,
  );
  assert.equal(deviceSessionLost(null, sessionDevice.key), false);
});


test("nextDeviceLossRounds 连续确认断连，设备回来就清零", () => {
  const device = {
    key: "android:d490e50d",
    kind: "android" as const,
    identifier: "d490e50d",
    name: "Xiaomi 14",
    detail: "USB 调试已连接",
  };
  const present = { devices: [device], activeKey: device.key };
  const absent = { devices: [], activeKey: null };
  assert.equal(nextDeviceLossRounds(0, present, device.key), 0);
  assert.equal(nextDeviceLossRounds(1, absent, device.key), 2);
  assert.equal(nextDeviceLossRounds(1, present, device.key), 0);
  assert.equal(nextDeviceLossRounds(1, null, device.key), 0);
  assert.equal(nextDeviceLossRounds(0, absent, device.key) >= DEVICE_LOSS_CLOSE_ROUNDS, false);
  assert.equal(nextDeviceLossRounds(1, absent, device.key) >= DEVICE_LOSS_CLOSE_ROUNDS, true);
});
