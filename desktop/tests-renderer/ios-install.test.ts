import test from "node:test";
import assert from "node:assert/strict";
import { canInstallIosApp, gateIosInstallEvent, iosInstallNeedsAfc } from "../src/renderer/ios/install-event.ts";

test("Windows 与 macOS 的 iPhone 都显示安装入口", () => {
  assert.equal(canInstallIosApp("darwin", "iphone"), true);
  assert.equal(canInstallIosApp("win32", "iphone"), true);
  // win32 + iPhone 不受名称影响（AFC 通道的 kind 已足够可信）。
  assert.equal(canInstallIosApp("win32", "iphone", "U盘", "USB 大容量存储"), true);
  assert.equal(canInstallIosApp("darwin", "wpd"), false);
  assert.equal(canInstallIosApp("linux", "iphone"), false);
  assert.equal(canInstallIosApp("win32", "android"), false);
  assert.equal(canInstallIosApp(null, "iphone"), false);
  assert.equal(canInstallIosApp("win32", null), false);
});

test("Windows WPD 只对像 Apple 设备的条目显示安装入口", () => {
  // Windows 默认 WPD 通道下 iPhone 的 kind 为 wpd，名称/详情必须能认出 Apple 设备。
  assert.equal(canInstallIosApp("win32", "wpd", "Apple iPhone", "USB · WPD 媒体通道"), true);
  assert.equal(canInstallIosApp("win32", "wpd", "iPhone", ""), true);
  assert.equal(canInstallIosApp("win32", "wpd", "我的 iPad", "USB · WPD 媒体通道"), true);
  assert.equal(canInstallIosApp("win32", "wpd", "Apple Inc. iPhone", "请通过 USB 连接并解锁手机"), true);
  // WPD 也会列出 U 盘/移动硬盘，非 Apple 设备不能误显示入口。
  assert.equal(canInstallIosApp("win32", "wpd", "U盘", "USB · WPD 媒体通道"), false);
  assert.equal(canInstallIosApp("win32", "wpd", "新加卷", "USB 大容量存储"), false);
  assert.equal(canInstallIosApp("win32", "wpd", "", ""), false);
  assert.equal(canInstallIosApp("win32", "wpd"), false);
  assert.equal(canInstallIosApp("darwin", "wpd", "Apple iPhone", "USB · WPD 媒体通道"), false);
});

test("Windows WPD 入口点击先引导切换到 AFC 通道", () => {
  assert.equal(iosInstallNeedsAfc("win32", "wpd"), true);
  assert.equal(iosInstallNeedsAfc("win32", "iphone"), false);
  assert.equal(iosInstallNeedsAfc("darwin", "wpd"), false);
  assert.equal(iosInstallNeedsAfc(null, "wpd"), false);
  // 可见 + 点击走引导分支（纯函数组合断言，无需渲染 UI）。
  assert.equal(canInstallIosApp("win32", "wpd", "Apple iPhone", "USB · WPD 媒体通道"), true);
  assert.equal(iosInstallNeedsAfc("win32", "wpd"), true);
});

test("空闲时忽略旧安装事件", () => {
  assert.deepEqual(gateIosInstallEvent(null, "old", false), { accept: false, installId: null });
});

test("启动请求返回前绑定第一个事件", () => {
  assert.deepEqual(gateIosInstallEvent(null, "current", true), { accept: true, installId: "current" });
});

test("只接受当前 installId 的事件", () => {
  assert.deepEqual(gateIosInstallEvent("current", "current", true), { accept: true, installId: "current" });
  assert.deepEqual(gateIosInstallEvent("current", "old", true), { accept: false, installId: "current" });
});
