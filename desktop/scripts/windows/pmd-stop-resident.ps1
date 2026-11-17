param([string]$Root = '')
# 卸载前结束残留在安装目录里的辅助进程（hdc 守护进程、adb server 等）。
# 它们不是 Phone Media.exe 的子进程，卸载器的 WaitForAppExit 看不到，却会锁住
# resources 下的文件，导致 RMDir /r 失败并留下整棵 resources 目录。
#
# 只结束可执行文件路径位于安装目录下的进程，避免误伤同名的系统/第三方进程。
# 两个坑（2026-11-11 Windows 11 Arm64 VM 实测）：
#   1. Windows 对这类子进程上报的映像路径是 8.3 短路径
#      （...\PHONEM~1\RESOUR~1\hdc\hdc.exe），只和长路径比较会一个都匹配不到；
#      这里用 FileSystemObject 同时取安装目录的长/短两种写法。
#   2. 在卸载器上下文里 Get-Process 的 .Path 基本读不到（实测 129 个进程只有 2 个
#      有路径），但 Get-CimInstance Win32_Process 的 ExecutablePath 正常。
#      所以先走 CIM，再用 Get-Process 兜底。
$ErrorActionPreference = 'SilentlyContinue'
if (-not $Root) { $Root = $env:PMD_UNINSTALL_ROOT }
$log = Join-Path $env:LOCALAPPDATA 'pmd-uninstall-resident.log'
$long = $Root
$short = $Root
try {
  $fso = New-Object -ComObject Scripting.FileSystemObject
  $long = $fso.GetFolder($Root).Path
  $short = $fso.GetFolder($Root).ShortPath
} catch { }
Add-Content -LiteralPath $log -Value ('start ' + (Get-Date -Format 'HH:mm:ss') + ' root=' + $Root + ' long=' + $long + ' short=' + $short)

function Test-UnderRoot([string]$path) {
  if (-not $path) { return $false }
  return ($path.StartsWith($long, [System.StringComparison]::OrdinalIgnoreCase) -or $path.StartsWith($short, [System.StringComparison]::OrdinalIgnoreCase))
}

$killedCim = 0
foreach ($ci in @(Get-CimInstance Win32_Process)) {
  $cpath = $ci.ExecutablePath
  if (Test-UnderRoot $cpath) {
    Add-Content -LiteralPath $log -Value ('kill ' + $ci.ProcessId + ' ' + $cpath)
    Stop-Process -Id $ci.ProcessId -Force
    $killedCim = $killedCim + 1
  }
}

$killedGp = 0
foreach ($proc in @(Get-Process)) {
  $gpath = $null
  try { $gpath = $proc.Path } catch { }
  if (Test-UnderRoot $gpath) {
    Add-Content -LiteralPath $log -Value ('kill-gp ' + $proc.Id + ' ' + $gpath)
    Stop-Process -Id $proc.Id -Force
    $killedGp = $killedGp + 1
  }
}

Add-Content -LiteralPath $log -Value ('done killed=' + $killedCim + '+' + $killedGp)
