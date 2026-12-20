import test from "node:test";
import assert from "node:assert/strict";
import { MirrorClipboard, checkedClipboardText, type ClipboardDependencies } from "../src/electron/mirror-clipboard.ts";
import {
  CLIPBOARD_AUTO_MESSAGE,
  CLIPBOARD_LOCAL_NON_TEXT_MESSAGE,
  CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE,
  CLIPBOARD_LOCAL_UNREADABLE_MESSAGE,
  CLIPBOARD_PHONE_TOO_LARGE_MESSAGE,
  isClipboardAttentionMessage,
  isClipboardManualCopyHint,
} from "../src/shared/clipboard-messages.ts";

const context = { deviceKey: "android:unit", sessionId: "unit-session" };
function setup(t: test.TestContext) {
  const data = { local: "电脑原文" as string | null, remote: "手机原文" as string | null,
    localError: null as Error | null, remoteError: null as Error | null,
    focused: true, current: true, visible: true, reads: 0, writes: [] as [string, boolean][], localWrites: [] as string[] };
  const deps: ClipboardDependencies = {
    readLocal: () => { if (data.localError) throw data.localError; return data.local; },
    writeLocal: (text) => { data.local = text; data.localWrites.push(text); },
    readRemote: async () => { data.reads++; if (data.remoteError) throw data.remoteError; return data.remote; },
    writeRemote: async (_context, text, paste) => { data.remote = text; data.writes.push([text, paste]); },
    isCurrent: () => data.current,
    isFocused: () => data.focused,
    isVisible: () => data.visible,
  };
  const clipboard = new MirrorClipboard(deps);
  t.after(() => clipboard.stop());
  return { data, deps, clipboard };
}

test("默认关闭，不读取任何端的剪贴板", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.tick();
  assert.equal(clipboard.state().enabled, false);
  assert.equal(data.reads, 0);
  assert.deepEqual(data.writes, []);
});
test("启用只记录基线，不覆盖已有两端内容", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  await clipboard.tick();
  assert.equal(data.local, "电脑原文");
  assert.equal(data.remote, "手机原文");
  assert.equal(clipboard.state().enabled, true);
});
test("电脑新复制同步到手机但不自动粘贴", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  data.local = "电脑新复制🙂";
  await clipboard.tick();
  await clipboard.tick();
  assert.deepEqual(data.writes, [["电脑新复制🙂", false]]);
  assert.deepEqual(data.localWrites, []);
});
test("手机新复制同步到电脑，不回声循环", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  data.remote = "手机新复制";
  await clipboard.tick();
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["手机新复制"]);
  assert.deepEqual(data.writes, []);
});
test("失焦完全停止读取，重新聚焦不补发其他应用内容", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  const reads = data.reads;
  data.focused = false;
  data.local = "其他应用内容";
  await clipboard.tick();
  assert.equal(data.reads, reads);
  data.focused = true;
  await clipboard.tick();
  assert.deepEqual(data.writes, []);
  assert.equal(data.remote, "手机原文");
});
test("图片或文件剪贴板不会被手机文字自动覆盖", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  data.local = null;
  data.remote = "手机文字";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
});
test("读取期间电脑再次复制时，不能被旧手机响应覆盖", async (t) => {
  const { data, deps, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  deps.readRemote = async () => { data.local = "更晚的电脑复制"; return "手机复制"; };
  await clipboard.tick();
  assert.equal(data.local, "更晚的电脑复制");
  assert.deepEqual(data.localWrites, []);
});
test("关闭互通后在途读取不能再写电脑", async (t) => {
  const { data, deps, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  let resolve!: (text: string) => void;
  let started!: () => void;
  const ready = new Promise<void>((r) => { started = r; });
  deps.readRemote = () => new Promise((r) => { resolve = r; started(); });
  const reading = clipboard.tick();
  await ready;
  clipboard.stop();
  resolve("过期手机内容");
  await reading;
  assert.deepEqual(data.localWrites, []);
});
test("设备切换后在途读取不能写新窗口", async (t) => {
  const { data, deps, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  deps.readRemote = async () => { data.current = false; return "旧设备内容"; };
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
});
test("手动复制粘贴不需要开启自动互通", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "paste");
  assert.deepEqual(data.writes, [["电脑原文", true]]);
  data.remote = "手动手机复制";
  await clipboard.act(context, "copy");
  assert.equal(data.local, "手动手机复制");
  assert.equal(clipboard.state().enabled, false);
});
test("超限或失败自动暂停，不写日志正文、不重试风暴", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.act(context, "enable");
  data.local = "字".repeat(22000);
  await clipboard.tick();
  assert.equal(clipboard.state().enabled, false);
  assert.deepEqual(data.writes, []);
});
test("投屏开始时自动同步：只建基线，不覆盖任何一端", async (t) => {
  const { data, clipboard } = setup(t);
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(data.local, "电脑原文");
  assert.equal(data.remote, "手机原文");
  assert.equal(clipboard.state().enabled, false);
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  assert.deepEqual(data.writes, []);
});
test("窗口失焦也把手机新复制映射到电脑，且不回写手机", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.focused = false;
  data.remote = "手机新复制";
  await clipboard.tick();
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["手机新复制"]);
  assert.equal(data.local, "手机新复制");
  assert.deepEqual(data.writes, []);
});
test("投屏窗口不可见时暂停自动读取，恢复可见后继续", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.visible = false;
  const reads = data.reads;
  data.remote = "后台复制";
  await clipboard.tick();
  assert.equal(data.reads, reads);
  assert.deepEqual(data.localWrites, []);
  data.visible = true;
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["后台复制"]);
});
test("自动同步不覆盖电脑侧图片或文件剪贴板", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.local = null;
  data.remote = "手机文字";
  await clipboard.tick();
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
});
test("电脑剪贴板曾是图片，恢复为文字后手机新复制仍能同步", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.local = null;
  data.remote = "图片期间手机复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  data.local = "电脑新文字";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  data.remote = "恢复文字后的手机复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["恢复文字后的手机复制"]);
});
test("互通开关只管电脑到手机：关闭后手机到电脑仍自动同步", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  await clipboard.act(context, "enable");
  data.local = "电脑新复制";
  await clipboard.tick();
  assert.deepEqual(data.writes, [["电脑新复制", false]]);
  await clipboard.act(context, "disable");
  assert.equal(clipboard.state().enabled, false);
  data.focused = false;
  data.local = "失焦时的电脑新复制";
  await clipboard.tick();
  assert.deepEqual(data.writes, [["电脑新复制", false]]);
  data.local = "电脑新复制";
  // 电脑侧变化先对齐基线（电脑优先，不回写手机），之后手机新复制仍能同步。
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  data.remote = "关闭互通后的手机复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["关闭互通后的手机复制"]);
});
test("自动同步启动失败返回 false，可在下一轮重试", async (t) => {
  const { data, deps, clipboard } = setup(t);
  const original = deps.readRemote;
  deps.readRemote = async () => { throw new Error("sidecar 未就绪"); };
  assert.equal(await clipboard.startAuto(context), false);
  deps.readRemote = original;
  data.remote = "手机原文2";
  assert.equal(await clipboard.startAuto(context), true);
  await clipboard.tick();
  assert.equal(data.local, "电脑原文");
});
test("设备切换后自动同步停止且不再读取", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.current = false;
  await clipboard.tick();
  const reads = data.reads;
  await clipboard.tick();
  assert.equal(data.reads, reads);
  assert.equal(clipboard.state().enabled, false);
});

test("启动时电脑剪贴板是图片：立即提示不会自动覆盖，手动取用后提示解除", async (t) => {
  const { data, clipboard } = setup(t);
  data.local = null;
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(clipboard.state().message, CLIPBOARD_LOCAL_NON_TEXT_MESSAGE);
  data.remote = "手机新文字";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().message, CLIPBOARD_LOCAL_NON_TEXT_MESSAGE);
  assert.ok(data.reads > 0);
  await clipboard.act(context, "copy");
  assert.equal(data.local, "手机新文字");
  assert.equal(clipboard.state().message, CLIPBOARD_AUTO_MESSAGE);
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["手机新文字"]);
});
test("电脑剪贴板超过 64 KB 不会中断自动同步，恢复为文字后继续", async (t) => {
  const { data, clipboard } = setup(t);
  data.localError = new Error("剪贴板文字不能超过 64 KB。");
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(clipboard.state().message, CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE);
  data.remote = "超限期间手机复制";
  await clipboard.tick();
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().message, CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE);
  const reads = data.reads;
  data.localError = null;
  data.local = "电脑较短文字";
  await clipboard.tick();
  assert.ok(data.reads > reads);
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().message, CLIPBOARD_AUTO_MESSAGE);
  data.remote = "恢复后的手机新复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["恢复后的手机新复制"]);
});
test("手机剪贴板超过 64 KB 时自动同步仍能启动，短文本出现后按新增同步", async (t) => {
  const { data, clipboard } = setup(t);
  data.remoteError = new Error("剪贴板文字不能超过 64 KB。");
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(clipboard.state().message, CLIPBOARD_PHONE_TOO_LARGE_MESSAGE);
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().message, CLIPBOARD_PHONE_TOO_LARGE_MESSAGE);
  data.remoteError = null;
  data.remote = "手机短文本";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["手机短文本"]);
  assert.equal(clipboard.state().message, CLIPBOARD_AUTO_MESSAGE);
});
test("基线首读为空时二次确认，旧文本不会被当成新增覆盖电脑", async (t) => {
  const { data, deps, clipboard } = setup(t);
  data.remote = "会话前旧手机文本";
  let calls = 0;
  deps.readRemote = async () => { data.reads++; calls++; return calls === 1 ? null : data.remote; };
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(calls, 2);
  assert.equal(data.local, "电脑原文");
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  data.remote = "之后的新复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["之后的新复制"]);
});
test("自动同步基线不覆盖电脑，基线建立后的手机新复制立即写入", async (t) => {
  const { data, clipboard } = setup(t);
  assert.equal(await clipboard.startAuto(context), true);
  assert.equal(data.local, "电脑原文");
  assert.deepEqual(data.localWrites, []);
  data.remote = "基线后第一条新复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["基线后第一条新复制"]);
});
test("电脑剪贴板读取失败不覆盖手机文字，恢复后继续自动同步", async (t) => {
  const { data, clipboard } = setup(t);
  await clipboard.startAuto(context);
  data.localError = new Error("剪贴板暂时不可用");
  data.remote = "读不到电脑时手机复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().message, CLIPBOARD_LOCAL_UNREADABLE_MESSAGE);
  data.localError = null;
  data.local = "电脑恢复文字";
  await clipboard.tick();
  assert.equal(clipboard.state().message, CLIPBOARD_AUTO_MESSAGE);
  data.remote = "恢复后的手机复制";
  await clipboard.tick();
  assert.deepEqual(data.localWrites, ["恢复后的手机复制"]);
});
test("停止投屏后手机新复制不再写入电脑", async (t) => {
  const { data, clipboard } = setup(t);
  assert.equal(await clipboard.startAuto(context), true);
  clipboard.stop();
  const reads = data.reads;
  data.remote = "停止后的手机复制";
  await clipboard.tick();
  assert.equal(data.reads, reads);
  assert.deepEqual(data.localWrites, []);
  assert.equal(clipboard.state().enabled, false);
});
test("阻断文案仅在需要提醒/手动取用时可识别，常规同步文案不打扰", () => {
  for (const message of [
    CLIPBOARD_LOCAL_NON_TEXT_MESSAGE,
    CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE,
    CLIPBOARD_LOCAL_UNREADABLE_MESSAGE,
    CLIPBOARD_PHONE_TOO_LARGE_MESSAGE,
  ]) {
    assert.equal(isClipboardAttentionMessage(message), true);
  }
  assert.equal(isClipboardAttentionMessage(CLIPBOARD_AUTO_MESSAGE), false);
  assert.equal(isClipboardManualCopyHint(CLIPBOARD_LOCAL_NON_TEXT_MESSAGE), true);
  assert.equal(isClipboardManualCopyHint(CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE), true);
  assert.equal(isClipboardManualCopyHint(CLIPBOARD_LOCAL_UNREADABLE_MESSAGE), true);
  assert.equal(isClipboardManualCopyHint(CLIPBOARD_PHONE_TOO_LARGE_MESSAGE), false);
  assert.equal(isClipboardManualCopyHint(CLIPBOARD_AUTO_MESSAGE), false);
});
test("UTF-8 按字节限额，拒绝 NUL 和不成对代理字符", () => {
  assert.equal(checkedClipboardText("🙂中文"), "🙂中文");
  assert.equal(checkedClipboardText("a".repeat(65536)).length, 65536);
  for (const value of ["字".repeat(22000), "a\0b", "\ud800", "\udc00", 1]) {
    assert.throws(() => checkedClipboardText(value));
  }
});
