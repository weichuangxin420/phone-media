/**
 * 覆盖安装脚本单测：只验证生成的脚本内容，不执行命令。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  WINDOWS_UPDATE_ENV,
  buildMacInstallScript,
  buildWindowsInstallCommand,
  buildWindowsLauncherScript,
  buildWindowsUpdateEnvironment,
  quoteShellSingle,
} from "../src/shared/update-install.ts";

const macOptions = {
  pid: 4242,
  targetApp: "/Applications/Phone Media.app",
  stagedApp: "/Applications/Phone Media.app.new-4242",
  logFile: "/Users/me/Library/Logs/Phone Media/update.log",
};

const unicodeOptions = {
  pid: 4242,
  installer: "C:\\Users\\晓丽\\AppData\\Local\\Temp\\Phone Media Setup 0.1.13.exe",
  appExe: "C:\\Users\\晓丽\\AppData\\Local\\Programs\\Phone Media\\Phone Media.exe",
  logFile: "C:\\Users\\晓丽\\AppData\\Roaming\\Phone Media\\logs\\update.log",
  readyFile: "C:\\Users\\晓丽\\AppData\\Local\\Temp\\pmd-update-4242.ready",
  goFile: "C:\\Users\\晓丽\\AppData\\Local\\Temp\\pmd-update-4242.go",
  commandPath: "C:\\Users\\晓丽\\AppData\\Local\\Temp\\pmd update-4242.cmd",
};

test("shell 单引号转义路径中的空格与单引号", () => {
  assert.equal(quoteShellSingle("/Applications/Phone Media.app"), "'/Applications/Phone Media.app'");
  assert.equal(quoteShellSingle("it's here"), "'it'\\''s here'");
  assert.equal(quoteShellSingle(""), "''");
});

test("macOS 脚本：等待原进程退出后原子换包，并可恢复旧包", () => {
  const script = buildMacInstallScript(macOptions);
  assert.match(script, /^#!\/bin\/sh/m);
  assert.match(script, /set -u/);
  assert.match(script, /APP_PID='4242'/);
  assert.match(script, /TARGET='\/Applications\/Phone Media\.app'/);
  assert.match(script, /STAGED='\/Applications\/Phone Media\.app\.new-4242'/);
  assert.match(script, /while kill -0 "\$APP_PID" 2>\/dev\/null/);
  assert.match(script, /mv "\$TARGET" "\$OLD"/);
  assert.match(script, /mv "\$STAGED" "\$TARGET"/);
  assert.match(script, /mv "\$OLD" "\$TARGET" 2>\/dev\/null \|\| true/);
  assert.match(script, /env -u ELECTRON_RUN_AS_NODE \/usr\/bin\/open "\$TARGET"/);
  assert.match(script, /rm -rf "\$OLD"/);
  assert.match(script, /rm -f "\$0"/);
  assert.doesNotMatch(script, /TARGET=__dirname/);
  assert.ok(script.indexOf("while kill -0") < script.indexOf('mv "$TARGET" "$OLD"'));
  assert.ok(script.indexOf('mv "$STAGED" "$TARGET"') < script.indexOf("/usr/bin/open"));
});

test("macOS 脚本：等待上限为 150 秒，日志写入指定文件", () => {
  const script = buildMacInstallScript(macOptions);
  assert.match(script, /-ge 300/);
  assert.match(script, /sleep 0\.5/);
  assert.match(script, /LOG='\/Users\/me\/Library\/Logs\/Phone Media\/update\.log'/);
  assert.match(script, /log "wait for app exit pid=\$\{APP_PID\}"/);
  assert.match(script, /log "timeout waiting for app exit"/);
});

test("Windows 脚本是纯 ASCII，所有路径经环境变量传入", () => {
  const script = buildWindowsInstallCommand();
  assert.doesNotMatch(script, /[^\x00-\x7F]/u);
  assert.match(script, /^@echo off\r\n/u);
  // 路径不再写进脚本正文，只引用环境变量名（脚本自身的路径由 VBScript 读）。
  for (const name of [
    WINDOWS_UPDATE_ENV.installer,
    WINDOWS_UPDATE_ENV.appExe,
    WINDOWS_UPDATE_ENV.logFile,
    WINDOWS_UPDATE_ENV.readyFile,
    WINDOWS_UPDATE_ENV.goFile,
    WINDOWS_UPDATE_ENV.pid,
  ]) {
    assert.ok(script.includes("%" + name + "%"), name);
  }
  assert.ok(!script.includes("%" + WINDOWS_UPDATE_ENV.commandPath + "%"));
  assert.doesNotMatch(script, /C:\\Users/u);
  assert.ok(script.includes("\r\n"));
});

test("Windows 脚本：先写 ready，等到 go 才安装，缺 go 时放弃", () => {
  const script = buildWindowsInstallCommand();
  const readyAt = script.indexOf('> "%PMD_UPDATE_READY%" echo ready');
  const waitGoAt = script.indexOf(":waitgo");
  const nogoAt = script.indexOf(":nogo");
  const goAt = script.indexOf(":go");
  const installerAt = script.indexOf('start "" /wait "%PMD_UPDATE_INSTALLER%" /S');
  assert.ok(readyAt > 0);
  assert.ok(readyAt < waitGoAt);
  assert.ok(waitGoAt < nogoAt);
  assert.ok(nogoAt < goAt);
  assert.ok(goAt < installerAt);
  assert.match(script, /if %WAIT% GEQ 180 goto nogo/);
  assert.match(script, /no go marker, abort/);
  assert.match(script, /exit \/b 4/);
  assert.ok(script.indexOf(":nogo") < script.indexOf("start \"\" /wait"));
});

test("Windows 脚本：按 PID 等待退出并兜底结束，不再按映像名 taskkill", () => {
  const script = buildWindowsInstallCommand();
  assert.match(script, /tasklist \/FI "PID eq %PMD_UPDATE_PID%" \/NH \/FO CSV/);
  assert.match(script, /taskkill \/F \/PID %PMD_UPDATE_PID%/);
  assert.doesNotMatch(script, /\/IM "Phone Media\.exe"/u);
  assert.match(script, /if errorlevel 1 goto exited/);
  assert.match(script, /if %WAIT% GEQ 30 goto forcekill/);
  assert.ok(script.indexOf(":waitexit") < script.indexOf(":exited"));
  assert.ok(script.indexOf('start "" /wait') < script.indexOf('if exist "%PMD_UPDATE_APP%" start ""'));
});

test("Windows 脚本：安装完重启应用并清理标记与自身", () => {
  const script = buildWindowsInstallCommand();
  assert.match(script, /if exist "%PMD_UPDATE_APP%" start "" "%PMD_UPDATE_APP%"/);
  assert.match(script, /del "%PMD_UPDATE_READY%" >nul 2>&1/);
  assert.match(script, /del "%PMD_UPDATE_GO%" >nul 2>&1/);
  assert.match(script, /del "%~f0" >nul 2>&1/);
  assert.ok(script.indexOf("%PMD_UPDATE_APP%") < script.indexOf('del "%~f0"'));
});

test("Windows 环境变量：中文路径原样传递，PID 转成字符串", () => {
  const env = buildWindowsUpdateEnvironment(unicodeOptions);
  assert.equal(env[WINDOWS_UPDATE_ENV.installer], unicodeOptions.installer);
  assert.equal(env[WINDOWS_UPDATE_ENV.commandPath], unicodeOptions.commandPath);
  assert.equal(env[WINDOWS_UPDATE_ENV.pid], "4242");
  assert.equal(Object.keys(env).length, Object.values(WINDOWS_UPDATE_ENV).length);
});

test("Windows VBScript 启动器：纯 ASCII，从环境变量取脚本路径并隐藏控制台", () => {
  const launcher = buildWindowsLauncherScript();
  assert.doesNotMatch(launcher, /[^\x00-\x7F]/u);
  assert.match(launcher, /CreateObject\("WScript\.Shell"\)/u);
  assert.ok(launcher.includes('ExpandEnvironmentStrings("%PMD_UPDATE_CMD%")'));
  assert.ok(launcher.includes('If cmdPath = "" Then WScript.Quit 3'));
  assert.ok(launcher.includes(', 0, False'));
  assert.ok(launcher.includes("\r\n"));
});

/** 轻量校验本启动器使用的 VBScript 字符串字面量是否逐行闭合。 */
function assertVbsStringConstantsClosed(script: string): void {
  for (const [index, line] of script.split("\r\n").entries()) {
    let quoted = false;
    for (let i = 0; i < line.length; i += 1) {
      if (line[i] !== '"') continue;
      if (quoted && line[i + 1] === '"') {
        i += 1; // VBScript 字符串内部的 "" 表示一个普通双引号。
        continue;
      }
      quoted = !quoted;
    }
    assert.equal(quoted, false, `VBScript 第 ${index + 1} 行字符串常量未闭合：${line}`);
  }
}

test("Windows VBScript 启动器：字符串闭合，cmd /s /c 路径保留双层引号", () => {
  const launcher = buildWindowsLauncherScript();
  assertVbsStringConstantsClosed(launcher);
  const runLine = launcher.split("\r\n").find((line) => line.startsWith("sh.Run "));
  assert.equal(
    runLine,
    'sh.Run "cmd.exe /d /s /c " & Chr(34) & Chr(34) & cmdPath & Chr(34) & Chr(34), 0, False',
  );
  assert.doesNotMatch(runLine ?? "", /"{3,}/u);

  const expression = (runLine ?? "").slice("sh.Run ".length, -", 0, False".length);
  const command = expression.split(" & ").map((part) => {
    if (part === '"cmd.exe /d /s /c "') return "cmd.exe /d /s /c ";
    if (part === "Chr(34)") return '"';
    if (part === "cmdPath") return unicodeOptions.commandPath;
    throw new Error(`未知 VBScript 表达式：${part}`);
  }).join("");
  assert.equal(
    command,
    `cmd.exe /d /s /c ""${unicodeOptions.commandPath}""`,
  );
});
