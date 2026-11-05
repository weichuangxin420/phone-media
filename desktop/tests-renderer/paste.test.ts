/**
 * 单行输入框粘贴合并规则的单元测试（node --test，无额外依赖）。
 * 覆盖换行压平、首尾空白去除、光标映射、纯空白剪贴板与选区替换。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { flattenPastedText, mergePastedText } from "../src/renderer/text/paste.ts";

test("换行压平：CRLF / CR / LF 各一个空格", () => {
  assert.equal(flattenPastedText("a\r\nb"), "a b");
  assert.equal(flattenPastedText("a\rb"), "a b");
  assert.equal(flattenPastedText("a\nb"), "a b");
  assert.equal(flattenPastedText("a\r\n\r\nb"), "a  b");
});

test("换行压平：U+2028 / 制表符 / NBSP 保持原样", () => {
  assert.equal(flattenPastedText("ls\u2028sep"), "ls\u2028sep");
  assert.equal(flattenPastedText("a\tb"), "a\tb");
  assert.equal(flattenPastedText("a\u00a0b"), "a\u00a0b");
});

test("空输入框粘贴：去掉首尾空白，光标落在末尾", () => {
  assert.deepEqual(mergePastedText("", 0, 0, "  hello  "), { value: "hello", caret: 5 });
  assert.deepEqual(mergePastedText("", 0, 0, "\u00a0hi\u00a0"), { value: "hi", caret: 2 });
});

test("多行文本：内部换行→空格，末尾换行与尾随空格被去掉", () => {
  assert.deepEqual(mergePastedText("", 0, 0, "line1\nline2"), {
    value: "line1 line2",
    caret: 11,
  });
  assert.deepEqual(mergePastedText("", 0, 0, "abc\n"), { value: "abc", caret: 3 });
  assert.deepEqual(mergePastedText("", 0, 0, "abc\r\n"), { value: "abc", caret: 3 });
  assert.deepEqual(mergePastedText("", 0, 0, "abc \n"), { value: "abc", caret: 3 });
  assert.deepEqual(mergePastedText("", 0, 0, "abc\n "), { value: "abc", caret: 3 });
  /* 中间内容不受影响：两个换行仍是两个空格。 */
  assert.deepEqual(mergePastedText("", 0, 0, "a\n\nb"), { value: "a  b", caret: 4 });
});

test("纯空白剪贴板：返回 null（不插入、不改动）", () => {
  assert.equal(mergePastedText("", 0, 0, ""), null);
  assert.equal(mergePastedText("abc", 3, 3, "   "), null);
  assert.equal(mergePastedText("abc", 3, 3, "\n\t "), null);
  assert.equal(mergePastedText("abc", 3, 3, "\u00a0"), null);
});

test("光标在末尾追加：保留中间分隔空格，去掉尾随空白", () => {
  assert.deepEqual(mergePastedText("abc", 3, 3, " def"), { value: "abc def", caret: 7 });
  assert.deepEqual(mergePastedText("abc", 3, 3, " def "), { value: "abc def", caret: 7 });
  assert.deepEqual(mergePastedText("abc", 3, 3, "def\n"), { value: "abcdef", caret: 6 });
});

test("光标在开头插入：去掉整段首部空白，光标映射到插入内容之后", () => {
  assert.deepEqual(mergePastedText("abc", 0, 0, " x "), { value: "x abc", caret: 2 });
});

test("替换选中内容：等价于用粘贴文本替换整段", () => {
  assert.deepEqual(mergePastedText("abcdef", 0, 6, " hi "), { value: "hi", caret: 2 });
  assert.deepEqual(mergePastedText("abcdef", 2, 4, "X"), { value: "abXef", caret: 3 });
});

test("光标收敛：插入点在末尾时落在文本末尾", () => {
  assert.deepEqual(mergePastedText("abc", 3, 3, "x\n"), { value: "abcx", caret: 4 });
});

test("越界选区被收敛，不抛异常", () => {
  assert.deepEqual(mergePastedText("abc", 99, 120, "X"), { value: "abcX", caret: 4 });
  assert.deepEqual(mergePastedText("abc", -5, -1, "X"), { value: "Xabc", caret: 1 });
});

test("单行文本原样保留（回归：不误删中间/原有内容）", () => {
  assert.deepEqual(mergePastedText("", 0, 0, "https://example.com/a?b=1"), {
    value: "https://example.com/a?b=1",
    caret: 25,
  });
  assert.deepEqual(mergePastedText("", 0, 0, "ABC123"), { value: "ABC123", caret: 6 });
  assert.deepEqual(mergePastedText("", 0, 0, "a b"), { value: "a b", caret: 3 });
});
