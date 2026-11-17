import test from "node:test";
import assert from "node:assert/strict";
import { MirrorClipboard, checkedClipboardText, type ClipboardDependencies } from "../src/electron/mirror-clipboard.ts";

const context = { deviceKey: "android:unit", sessionId: "unit-session" };
function setup(t: test.TestContext) {
  const data = { local: "电脑原文" as string | null, remote: "手机原文" as string | null,
    focused: true, current: true, reads: 0, writes: [] as [string, boolean][], localWrites: [] as string[] };
  const deps: ClipboardDependencies = {
    readLocal: () => data.local,
    writeLocal: (text) => { data.local = text; data.localWrites.push(text); },
    readRemote: async () => { data.reads++; return data.remote; },
    writeRemote: async (_context, text, paste) => { data.remote = text; data.writes.push([text, paste]); },
    isCurrent: () => data.current,
    isFocused: () => data.focused,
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
test("UTF-8 按字节限额，拒绝 NUL 和不成对代理字符", () => {
  assert.equal(checkedClipboardText("🙂中文"), "🙂中文");
  assert.equal(checkedClipboardText("a".repeat(65536)).length, 65536);
  for (const value of ["字".repeat(22000), "a\0b", "\ud800", "\udc00", 1]) {
    assert.throws(() => checkedClipboardText(value));
  }
});
