import test from "node:test";
import assert from "node:assert/strict";
import { MirrorClipboard, checkedClipboardText, type ClipboardDependencies } from "../src/electron/mirror-clipboard.ts";

const context = { deviceKey: "android:unit", sessionId: "unit-session" };
function setup(t: test.TestContext) {
  const data = { local: "电脑原文" as string | null, remote: "手机原文" as string | null,
    focused: true, current: true, visible: true, reads: 0, writes: [] as [string, boolean][], localWrites: [] as string[] };
  const deps: ClipboardDependencies = {
    readLocal: () => data.local,
    writeLocal: (text) => { data.local = text; data.localWrites.push(text); },
    readRemote: async () => { data.reads++; return data.remote; },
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
test("UTF-8 按字节限额，拒绝 NUL 和不成对代理字符", () => {
  assert.equal(checkedClipboardText("🙂中文"), "🙂中文");
  assert.equal(checkedClipboardText("a".repeat(65536)).length, 65536);
  for (const value of ["字".repeat(22000), "a\0b", "\ud800", "\udc00", 1]) {
    assert.throws(() => checkedClipboardText(value));
  }
});
