/**
 * 覆盖安装脚本的纯构造逻辑（主进程与单测共用）。
 *
 * 更新包下载并校验后，主进程会先把新版本暂存到当前应用包旁边，再启动一个
 * 脱离 Electron 的短脚本：等待当前进程退出 -> 原子替换应用包/运行安装器 ->
 * 重新启动应用。脚本放在这里而不是内联，便于测试引号与顺序，也避免路径中
 * 的空格、单引号破坏命令。
 *
 * 注意：这里只生成字符串，不执行任何命令，也不读取文件。
 */

export interface MacInstallScriptOptions {
  /** 当前主进程 PID，脚本会等待它退出后再替换应用包。 */
  pid: number;
  /** 正在运行的 .app 完整路径。 */
  targetApp: string;
  /** 已复制到同一卷、等待换入的新 .app 路径。 */
  stagedApp: string;
  /** 追加日志文件；目录由主进程提前创建。 */
  logFile: string;
}

/** 单引号包裹 shell 参数，内部的单引号转义为 '\''。 */
export function quoteShellSingle(value: string): string {
  return "'" + value.replace(/'/gu, "'\\''") + "'";
}

/** macOS 覆盖安装脚本：等待退出、换包、重新打开；失败时尽量恢复旧包。 */
export function buildMacInstallScript(options: MacInstallScriptOptions): string {
  const log = quoteShellSingle(options.logFile);
  const target = quoteShellSingle(options.targetApp);
  const staged = quoteShellSingle(options.stagedApp);
  return `#!/bin/sh
set -u
LOG=${log}
mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
log() { printf '%s %s\\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG" 2>/dev/null || true; }
APP_PID=${quoteShellSingle(String(options.pid))}
TARGET=${target}
STAGED=${staged}
OLD="\${TARGET}.old-\${APP_PID}"

log "wait for app exit pid=\${APP_PID}"
i=0
while kill -0 "$APP_PID" 2>/dev/null; do
  i=$((i + 1))
  if [ "$i" -ge 300 ]; then
    log "timeout waiting for app exit"
    exit 1
  fi
  sleep 0.5
done

sleep 1
if ! mv "$TARGET" "$OLD"; then
  log "move current app failed"
  exit 2
fi
if ! mv "$STAGED" "$TARGET"; then
  log "move staged app failed; restoring"
  mv "$OLD" "$TARGET" 2>/dev/null || true
  exit 3
fi

log "installed; relaunching"
env -u ELECTRON_RUN_AS_NODE /usr/bin/open "$TARGET" >>"$LOG" 2>&1 || log "open failed"
sleep 5
rm -rf "$OLD"
rm -f "$0"
`;
}

/**
 * Windows 覆盖安装脚本读取的环境变量名。
 *
 * 脚本内容保持纯 ASCII：把路径写进 .cmd 文件时，中文用户名或 %TEMP% 里的
 * 非 ASCII 字符会因为文件编码（UTF-8 无 BOM）与 cmd 的 OEM 代码页不一致而
 * 变成乱码；改成经环境变量传递后，路径由 Windows 以 UTF-16 传给子进程，
 * 脚本只引用变量名，不再依赖文件编码。
 */
export const WINDOWS_UPDATE_ENV = {
  installer: "PMD_UPDATE_INSTALLER",
  appExe: "PMD_UPDATE_APP",
  logFile: "PMD_UPDATE_LOG",
  readyFile: "PMD_UPDATE_READY",
  goFile: "PMD_UPDATE_GO",
  pid: "PMD_UPDATE_PID",
  commandPath: "PMD_UPDATE_CMD",
} as const;

export interface WindowsUpdateEnvironmentOptions {
  pid: number;
  installer: string;
  appExe: string;
  logFile: string;
  readyFile: string;
  /** 主进程在就绪握手成功后写入；脚本看到它才开始安装。 */
  goFile: string;
  /** .cmd 脚本自身的路径，供 VBScript 启动器读取。 */
  commandPath: string;
}

/** 构造覆盖安装脚本与启动器需要的环境变量（全部为「变量名 → 值」）。 */
export function buildWindowsUpdateEnvironment(
  options: WindowsUpdateEnvironmentOptions,
): Record<string, string> {
  return {
    [WINDOWS_UPDATE_ENV.installer]: options.installer,
    [WINDOWS_UPDATE_ENV.appExe]: options.appExe,
    [WINDOWS_UPDATE_ENV.logFile]: options.logFile,
    [WINDOWS_UPDATE_ENV.readyFile]: options.readyFile,
    [WINDOWS_UPDATE_ENV.goFile]: options.goFile,
    [WINDOWS_UPDATE_ENV.pid]: String(options.pid),
    [WINDOWS_UPDATE_ENV.commandPath]: options.commandPath,
  };
}

/**
 * Windows 覆盖安装脚本（.cmd，纯 ASCII）：握手、等待安装许可、等应用退出、静默安装、重启。
 *
 * 两段握手解决「就绪超时后可能装两次」：脚本先写 ready 标记，主进程看到后才写 go
 * 标记并退出；没有 go 标记时脚本最多等约 3 分钟就自行放弃，绝不运行安装器。
 * 退出等待用 tasklist 按 PID 判断，最后再用 taskkill 按 PID 兜底——早期版本用
 * `taskkill /IM "Phone Media.exe"`，会误杀用户后来手动启动的新实例。
 */
export function buildWindowsInstallCommand(): string {
  // ping 用作延时，避免 timeout.exe 在无控制台（stdio: ignore）时因输入重定向报错。
  const pause = "ping -n 2 127.0.0.1 >nul";
  return [
    "@echo off",
    "setlocal enableextensions",
    `if "%PMD_UPDATE_INSTALLER%"=="" goto noenv`,
    `if "%PMD_UPDATE_READY%"=="" goto noenv`,
    `if "%PMD_UPDATE_GO%"=="" goto noenv`,
    `if "%PMD_UPDATE_PID%"=="" goto noenv`,
    `> "%PMD_UPDATE_READY%" echo ready`,
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% staged pid=%PMD_UPDATE_PID%`,
    "set WAIT=0",
    ":waitgo",
    `if exist "%PMD_UPDATE_GO%" goto go`,
    pause,
    "set /a WAIT+=1",
    "if %WAIT% GEQ 180 goto nogo",
    "goto waitgo",
    ":nogo",
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% no go marker, abort`,
    `del "%PMD_UPDATE_READY%" >nul 2>&1`,
    "exit /b 4",
    ":go",
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% go marker received`,
    "set WAIT=0",
    ":waitexit",
    `tasklist /FI "PID eq %PMD_UPDATE_PID%" /NH /FO CSV 2>nul | find "%PMD_UPDATE_PID%" >nul`,
    "if errorlevel 1 goto exited",
    pause,
    "set /a WAIT+=1",
    "if %WAIT% GEQ 30 goto forcekill",
    "goto waitexit",
    ":forcekill",
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% app still running, force kill`,
    `taskkill /F /PID %PMD_UPDATE_PID% >nul 2>&1`,
    pause,
    ":exited",
    // 无论上面的等待如何结束，都再按 PID 收一次尾：进程已退出时 taskkill 只是报错。
    `taskkill /F /PID %PMD_UPDATE_PID% >nul 2>&1`,
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% run installer`,
    `start "" /wait "%PMD_UPDATE_INSTALLER%" /S`,
    `>> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% installer exit %ERRORLEVEL%`,
    "ping -n 3 127.0.0.1 >nul",
    `if exist "%PMD_UPDATE_APP%" start "" "%PMD_UPDATE_APP%"`,
    `del "%PMD_UPDATE_READY%" >nul 2>&1`,
    `del "%PMD_UPDATE_GO%" >nul 2>&1`,
    `del "%~f0" >nul 2>&1`,
    "exit /b 0",
    ":noenv",
    `if not "%PMD_UPDATE_LOG%"=="" >> "%PMD_UPDATE_LOG%" echo %DATE% %TIME% missing environment, abort`,
    "exit /b 3",
    "",
  ].join("\r\n");
}

/**
 * VBScript 启动器（纯 ASCII）：从环境变量取 .cmd 路径，用 WScript.Shell.Run 的
 * window style 0 隐藏 cmd 控制台。直接 spawn cmd.exe 时 windowsHide 在 detached
 * 组合下仍会闪出控制台窗口。路径引号通过 Chr(34) 拼接，避免连续双引号被
 * VBScript 解析成未结束的字符串常量。cmd /s /c 会去掉最外层引号，因此路径
 * 两侧各保留两个双引号，确保带空格的 .cmd 路径仍作为一个参数传递。
 */
export function buildWindowsLauncherScript(): string {
  return [
    "Set sh = CreateObject(\"WScript.Shell\")",
    `cmdPath = sh.ExpandEnvironmentStrings("%${WINDOWS_UPDATE_ENV.commandPath}%")`,
    `If cmdPath = "" Then WScript.Quit 3`,
    `sh.Run "cmd.exe /d /s /c " & Chr(34) & Chr(34) & cmdPath & Chr(34) & Chr(34), 0, False`,
    "",
  ].join("\r\n");
}
