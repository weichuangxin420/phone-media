/**
 * stderr 分块拼行测试：只覆盖纯函数，不启动 Python 子进程。
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { splitStderrLines } from "../src/electron/stderr-lines.ts";

test("跨块的半行留到下一块拼接", () => {
  const first = splitStderrLines("", "[mirror] session start kind=android");
  assert.deepEqual(first.lines, []);
  assert.equal(first.remainder, "[mirror] session start kind=android");

  const second = splitStderrLines(
    first.remainder,
    " quality=native\n[mirror] phase prepare ms=1\n[mirror] client jo",
  );
  assert.deepEqual(second.lines, [
    "[mirror] session start kind=android quality=native",
    "[mirror] phase prepare ms=1",
  ]);
  assert.equal(second.remainder, "[mirror] client jo");

  const third = splitStderrLines(second.remainder, "ined clients=1\n");
  assert.deepEqual(third.lines, ["[mirror] client joined clients=1"]);
  assert.equal(third.remainder, "");
});

test("空行与纯空白行被跳过，两端空白被去掉", () => {
  const split = splitStderrLines("", "\n  \n[mirror] stats seq=1  \n");
  assert.deepEqual(split.lines, ["[mirror] stats seq=1"]);
});

test("超长行截断到 500 字符", () => {
  const split = splitStderrLines("", "x".repeat(900) + "\n");
  assert.equal(split.lines.length, 1);
  assert.equal(split.lines[0].length, 500);
});

test("没有换行的超长残留片段被丢弃", () => {
  const long = splitStderrLines("", "y".repeat(5000));
  assert.deepEqual(long.lines, []);
  assert.equal(long.remainder, "");
  const after = splitStderrLines(long.remainder, "\n[mirror] after\n");
  assert.deepEqual(after.lines, ["[mirror] after"]);
});
