/** 主进程 USB 恢复提示：不启动 Electron、不连接设备。 */
import assert from "node:assert/strict";
import test from "node:test";
import { MirrorWarningNotifier, USB_RESTORE_WARNING } from "../src/electron/mirror-warning.ts";

const warning = (id = "a".repeat(32)) => ({ code: "usb_restore_failed", warningId: id });

test("恢复失败只展示固定文案，不依赖已关闭的会话或窗口", async () => {
  const shown: unknown[] = [];
  const notifier = new MirrorWarningNotifier((message) => { shown.push(message); }, assert.fail);
  notifier.handle({ ...warning(), message: "PRIVATE_USB_ERROR", deviceId: "PRIVATE_DEVICE" });
  await notifier.waitForIdle();
  assert.deepEqual(shown, [USB_RESTORE_WARNING]);
  assert.match(USB_RESTORE_WARNING.detail, /重新插拔 iPhone/);
  assert.doesNotMatch(JSON.stringify(shown), /PRIVATE/);
});

test("非法代码、标识及任意错误文本不会触发提示", async () => {
  const shown: unknown[] = [];
  const notifier = new MirrorWarningNotifier((message) => { shown.push(message); }, assert.fail);
  for (const data of [null, undefined, "restore_failed", {}, { ...warning(), code: "private" },
    { ...warning(), warningId: "private-device-id" }, { ...warning(), warningId: "a".repeat(100000) }]) {
    notifier.handle(data);
  }
  await notifier.waitForIdle();
  assert.deepEqual(shown, []);
});

test("stderr 与强杀重复报告去重，退出必须等待提示关闭", async () => {
  let close!: () => void;
  let calls = 0;
  const notifier = new MirrorWarningNotifier(() => {
    calls += 1;
    return new Promise<void>((resolve) => { close = resolve; });
  }, assert.fail);
  notifier.handle(warning());
  notifier.handle(warning());
  let finished = false;
  const waiting = notifier.waitForIdle().then(() => { finished = true; });
  await Promise.resolve();
  assert.equal(calls, 1);
  assert.equal(finished, false);
  close();
  await waiting;
  notifier.handle(warning());
  await notifier.waitForIdle();
  assert.equal(calls, 1);
});

test("同时收尾合并提示，后续新会话仍会警告，去重历史有界", async () => {
  let calls = 0;
  const notifier = new MirrorWarningNotifier(() => { calls += 1; }, assert.fail);
  notifier.handle(warning());
  notifier.handle(warning("b".repeat(32)));
  await notifier.waitForIdle();
  assert.equal(calls, 1);
  for (let index = 1; index <= 65; index += 1) {
    notifier.handle(warning(index.toString(16).padStart(32, "0")));
    await notifier.waitForIdle();
  }
  assert.equal(calls, 66);
  notifier.handle(warning()); // oldest ID has expired, not retained forever
  await notifier.waitForIdle();
  assert.equal(calls, 67);
});

test("提示系统失败不会产生未处理拒绝，也不记录原始错误", async () => {
  const logs: string[] = [];
  const notifier = new MirrorWarningNotifier(() => { throw new Error("PRIVATE_DETAILS"); }, (message) => logs.push(message));
  notifier.handle(warning());
  await notifier.waitForIdle();
  assert.equal(logs.length, 1);
  assert.match(logs[0], /重新插拔/);
  assert.doesNotMatch(logs[0], /PRIVATE/);
});
