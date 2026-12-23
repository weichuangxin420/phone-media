/**
 * 预设脚本目录工具单测：列表过滤/排序/上限与启动路径 realpath containment、符号链接/目录穿越、后缀校验。
 */
import test, { type TestContext } from "node:test";
import assert from "node:assert/strict";
import {
  chmodSync,
  mkdirSync,
  mkdtempSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  AUTOMATION_MAX_SCRIPT_OPTIONS,
  AUTOMATION_MAX_SCRIPT_PATH_LENGTH,
  AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE,
  AUTOMATION_SCRIPT_NOT_FILE_MESSAGE,
  AUTOMATION_SCRIPT_NOT_FOUND_MESSAGE,
  AUTOMATION_SCRIPT_OUTSIDE_MESSAGE,
  AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE,
  AUTOMATION_SCRIPT_SYMLINK_MESSAGE,
  listAutomationScripts,
  resolveAutomationScriptPath,
} from "../src/shared/automation-scripts.ts";

function tempDir(t: TestContext, prefix = "pmd-automation-scripts-"): string {
  const dir = mkdtempSync(path.join(os.tmpdir(), prefix));
  t.after(() => {
    try {
      chmodSync(dir, 0o700);
    } catch {
      // 清理前尽力恢复权限，忽略不存在或平台差异。
    }
    rmSync(dir, { recursive: true, force: true });
  });
  return dir;
}

test("列表只收当前平台后缀的顶层普通文件，忽略隐藏文件/目录/符号链接并按名称排序", (t) => {
  const dir = tempDir(t);
  const outside = tempDir(t, "pmd-automation-outside-");
  for (const name of ["b.py", "a.py", "C.PY", "notes.txt", ".hidden.py", "README.md"]) {
    writeFileSync(path.join(dir, name), "# test\n");
  }
  mkdirSync(path.join(dir, "nested.py"));
  writeFileSync(path.join(outside, "escape.py"), "print(1)\n");
  symlinkSync(path.join(outside, "escape.py"), path.join(dir, "escape.py"));
  symlinkSync(path.join(dir, "a.py"), path.join(dir, "inside-link.py"));

  const listed = listAutomationScripts(dir, [".py", ".sh"]);
  assert.deepEqual(
    listed.map((option) => option.name),
    ["C.PY", "a.py", "b.py"],
  );
  const root = realpathSync(dir);
  for (const option of listed) {
    assert.equal(option.path, path.join(root, option.name));
    assert.ok(path.isAbsolute(option.path));
  }
});

test("列表支持 .command、大小写后缀与非点号后缀写法；suffixes 为空返回空列表", (t) => {
  const dir = tempDir(t);
  writeFileSync(path.join(dir, "run.command"), "#!/bin/sh\n");
  writeFileSync(path.join(dir, "upper.PY"), "print(1)\n");
  writeFileSync(path.join(dir, "other.sh"), "#!/bin/sh\n");
  assert.deepEqual(
    listAutomationScripts(dir, [".command", "py"]).map((option) => option.name),
    ["run.command", "upper.PY"],
  );
  assert.deepEqual(listAutomationScripts(dir, []), []);
  assert.deepEqual(listAutomationScripts(dir, ["", "."]), []);
});

test("列表最多返回 200 项且先按名称稳定排序再截断", (t) => {
  const dir = tempDir(t);
  for (let index = 0; index < AUTOMATION_MAX_SCRIPT_OPTIONS + 5; index += 1) {
    writeFileSync(path.join(dir, "s" + String(index).padStart(3, "0") + ".py"), "#\n");
  }
  const listed = listAutomationScripts(dir, [".py"]);
  assert.equal(listed.length, AUTOMATION_MAX_SCRIPT_OPTIONS);
  assert.equal(listed[0].name, "s000.py");
  assert.equal(listed[listed.length - 1].name, "s199.py");
});

test("列表目录缺失、不是目录或输入为空时抛中文错误", (t) => {
  const dir = tempDir(t);
  const missing = path.join(dir, "missing");
  const file = path.join(dir, "not-dir.py");
  writeFileSync(file, "#\n");
  assert.throws(() => listAutomationScripts(missing, [".py"]), { message: AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE });
  assert.throws(() => listAutomationScripts(file, [".py"]), { message: AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE });
  assert.throws(() => listAutomationScripts("   ", [".py"]), { message: AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE });
  assert.throws(() => listAutomationScripts("bad\u0000dir", [".py"]), { message: AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE });
});

test("启动校验接受目录内允许后缀的普通文件并返回 realpath", (t) => {
  const dir = tempDir(t);
  const file = path.join(dir, "a b.py");
  writeFileSync(file, "print(1)\n");
  assert.equal(resolveAutomationScriptPath(file, dir, [".py"]), realpathSync(file));
  assert.equal(resolveAutomationScriptPath("  " + file + "  ", dir, [".py"]), realpathSync(file));
  const upper = path.join(dir, "UPPER.PY");
  writeFileSync(upper, "print(1)\n");
  assert.equal(resolveAutomationScriptPath(upper, dir, [".py"]), realpathSync(upper));
  const command = path.join(dir, "run.command");
  writeFileSync(command, "#!/bin/sh\n");
  assert.equal(resolveAutomationScriptPath(command, dir, [".py", ".command"]), realpathSync(command));
});

test("启动校验拒绝非法路径、相对路径、超长路径与不支持的脚本后缀", (t) => {
  const dir = tempDir(t);
  const file = path.join(dir, "a.py");
  writeFileSync(file, "print(1)\n");
  for (const value of [null, 42, {}, "", "   ", "a.py", "./a.py", file + "\u0000x", path.join(dir, "missing.py")]) {
    assert.throws(() => resolveAutomationScriptPath(value, dir, [".py"]), Error);
  }
  assert.throws(() => resolveAutomationScriptPath("a.py", dir, [".py"]), {
    message: AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE,
  });
  assert.throws(
    () => resolveAutomationScriptPath("x".repeat(AUTOMATION_MAX_SCRIPT_PATH_LENGTH + 1), dir, [".py"]),
    { message: AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE },
  );
  assert.throws(() => resolveAutomationScriptPath(file, dir, [".sh"]), /当前系统不支持 \.py 脚本，可用类型：\.sh/);
  const text = path.join(dir, "notes.txt");
  writeFileSync(text, "x\n");
  assert.throws(() => resolveAutomationScriptPath(text, dir, [".py", ".sh"]), /当前系统不支持 \.txt 脚本，可用类型：\.py、\.sh/);
  const noExt = path.join(dir, "README");
  writeFileSync(noExt, "x\n");
  assert.throws(() => resolveAutomationScriptPath(noExt, dir, [".py"]), /当前系统不支持 无扩展名 脚本/);
});

test("启动校验拒绝预设目录外的路径与相同前缀的兄弟目录", (t) => {
  const parent = tempDir(t);
  const dir = path.join(parent, "automation");
  const sibling = path.join(parent, "automation-other");
  mkdirSync(dir);
  mkdirSync(sibling);
  const outsideFile = path.join(parent, "outside.py");
  writeFileSync(outsideFile, "print(1)\n");
  const siblingFile = path.join(sibling, "evil.py");
  writeFileSync(siblingFile, "print(1)\n");
  assert.throws(() => resolveAutomationScriptPath(outsideFile, dir, [".py"]), {
    message: AUTOMATION_SCRIPT_OUTSIDE_MESSAGE,
  });
  assert.throws(() => resolveAutomationScriptPath(siblingFile, dir, [".py"]), {
    message: AUTOMATION_SCRIPT_OUTSIDE_MESSAGE,
  });
  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "..", "outside.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_OUTSIDE_MESSAGE,
  });
});

test("启动校验拒绝符号链接、符号链接父目录逃逸、目录与不存在的脚本", (t) => {
  const parent = tempDir(t);
  const dir = path.join(parent, "automation");
  const outside = path.join(parent, "outside");
  mkdirSync(dir);
  mkdirSync(outside);
  const outsideFile = path.join(outside, "evil.py");
  writeFileSync(outsideFile, "print(1)\n");
  const insideFile = path.join(dir, "ok.py");
  writeFileSync(insideFile, "#\n");
  symlinkSync(outsideFile, path.join(dir, "escape.py"));
  symlinkSync(insideFile, path.join(dir, "link-inside.py"));
  symlinkSync(outside, path.join(dir, "linked-dir"));

  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "escape.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_SYMLINK_MESSAGE,
  });
  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "link-inside.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_SYMLINK_MESSAGE,
  });
  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "linked-dir", "evil.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_OUTSIDE_MESSAGE,
  });
  mkdirSync(path.join(dir, "folder.py"));
  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "folder.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_NOT_FILE_MESSAGE,
  });
  assert.throws(() => resolveAutomationScriptPath(path.join(dir, "ghost.py"), dir, [".py"]), {
    message: AUTOMATION_SCRIPT_NOT_FOUND_MESSAGE,
  });
});

test("启动校验在预设目录缺失时报告目录不可用，不依赖后缀通过", (t) => {
  const dir = tempDir(t);
  const file = path.join(dir, "a.py");
  writeFileSync(file, "#\n");
  const missing = path.join(dir, "gone");
  assert.throws(() => resolveAutomationScriptPath(file, missing, [".py"]), {
    message: AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE,
  });
});
