import test from "node:test";
import assert from "node:assert/strict";
import { gateIosInstallEvent } from "../src/renderer/ios/install-event.ts";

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
