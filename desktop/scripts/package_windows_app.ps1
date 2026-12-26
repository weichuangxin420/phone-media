# 在 Windows 原生组装 Phone Media x64 桌面端并编译 NSIS 单文件安装器。
# 兼容 Windows PowerShell 5.1 与 PowerShell 7；不会自动安装、不会启动 Electron。

param(
    [switch]$NoBuild,
    [string]$AssetsDir = '',
    [string]$ElectronDir = '',
    [string]$ElectronZip = '',
    [string]$WindowsRuntime = '',
    [string]$WpdHelperDir = '',
    [string]$HdcDir = '',
    [string]$CoreDeviceDir = '',
    [string]$AppleUsbDriverDir = '',
    [string]$IosUsbStackDir = '',
    [string]$AdbutilsWheels = '',
    [string]$OutDir = '',
    [string]$DistDir = '',
    [string]$DistElectronDir = '',
    [string]$PythonPath = '',
    [string]$MakeNsisPath = '',
    [switch]$AllowNoCoreDevice,
    [switch]$Help
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Show-Usage {
    @'
用法: package_windows_app.ps1 [选项]

选项:
  -NoBuild                   复用已有 dist 与 dist-electron，不执行 npm run build
  -AssetsDir <目录>          Windows 打包底座目录（默认自动探测 $env:PMD_WIN_ASSETS_DIR 或 D:\dev\pmd-win-assets）
  -ElectronDir <目录>        已解压的 Electron 45.0.0 win32-x64 目录（含 electron.exe）
  -ElectronZip <文件>        Electron 45.0.0 win32-x64 压缩包（按固定 SHA-256 校验）
  -WindowsRuntime <目录>     Windows Python/ADB/FFmpeg/libimobiledevice 运行时目录
  -WpdHelperDir <目录>       WPD 助手目录（默认 <WindowsRuntime>\bin\wpd）
  -HdcDir <目录>             鸿蒙 hdc.exe 所在目录
  -CoreDeviceDir <目录>      Windows CoreDevice 运行时目录（含 manifest.json）
  -AppleUsbDriverDir <目录>  Apple USB 538 驱动原始包目录（含 driver\appleusb.inf）
  -IosUsbStackDir <目录>    iPhone USB 替代驱动栈二进制目录（含 wdi-simple.exe、netmuxd.exe、libusbK.dll、libusb0.dll；默认 artifacts\toolchains\ios-usb-stack）
  -AdbutilsWheels <路径>     adbutils 2.12.0 离线 wheel 目录或 .zip 包（默认自动探测 AssetsDir/toolchains 或 Downloads）
  -OutDir <目录>             安装器输出目录（默认 desktop\artifacts\windows-native\installer；不能位于 desktop\dist 下）
  -DistDir <目录>            自定义渲染层产物目录（仅配合 -NoBuild）
  -DistElectronDir <目录>    自定义 Electron 主进程产物目录（仅配合 -NoBuild）
  -PythonPath <文件>         Python 解释器路径（默认优先复用 <WindowsRuntime>\runtime\python.exe）
  -MakeNsisPath <文件>       makensis.exe 路径（默认查找 PATH / D:\tools\nsis / Program Files）
  -AllowNoCoreDevice         缺少 CoreDevice 运行时时仍继续打包
  -Help                      显示本帮助
'@ | Write-Output
}

function Fail([string]$Message) {
    [Console]::Error.WriteLine("错误: $Message")
    exit 1
}

function Resolve-FirstDir([string[]]$Candidates) {
    foreach ($c in $Candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Container)) {
            return (Resolve-Path -LiteralPath $c).Path
        }
    }
    return ''
}

function Resolve-FirstFile([string[]]$Candidates) {
    foreach ($c in $Candidates) {
        if ($c -and (Test-Path -LiteralPath $c -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $c).Path
        }
    }
    return ''
}

function Invoke-Native([string]$FilePath, [string[]]$Arguments, [string]$WorkingDir = '') {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $code = 1
    try {
        if ($WorkingDir) { Push-Location -LiteralPath $WorkingDir }
        & $FilePath @Arguments 2>&1 | ForEach-Object { [Console]::Out.WriteLine([string]$_) }
        $code = [int]$LASTEXITCODE
    } finally {
        if ($WorkingDir) { Pop-Location }
        $ErrorActionPreference = $prev
    }
    return $code
}

if ($Help) {
    Show-Usage
    exit 0
}

$StartAt = Get-Date
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DesktopDir = (Resolve-Path -LiteralPath (Join-Path $ScriptDir '..')).Path
$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $DesktopDir '..')).Path
$ArtifactDir = Join-Path $DesktopDir 'artifacts\windows-native'
$BuildDir = Join-Path $ArtifactDir 'build'

if (-not $AssetsDir) {
    $AssetsDir = Resolve-FirstDir @(
        $env:PMD_WIN_ASSETS_DIR,
        'D:\dev\pmd-win-assets'
    )
} elseif (Test-Path -LiteralPath $AssetsDir -PathType Container) {
    $AssetsDir = (Resolve-Path -LiteralPath $AssetsDir).Path
} else {
    Fail "指定的 -AssetsDir 不存在：$AssetsDir"
}

$PkgJsonPath = Join-Path $DesktopDir 'package.json'
if (-not (Test-Path -LiteralPath $PkgJsonPath -PathType Leaf)) {
    Fail "缺少 desktop\package.json"
}
$PkgObj = Get-Content -LiteralPath $PkgJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json
$Version = [string]$PkgObj.version
if (-not $Version -or ($Version -notmatch '^[0-9]+(\.[0-9]+){1,3}$')) {
    Fail "package.json 版本号格式不支持：$Version"
}
$VerParts = $Version.Split('.')
while ($VerParts.Count -lt 4) { $VerParts += '0' }
$NsisVersion = ($VerParts[0..3] -join '.')

$DefaultDist = Join-Path $DesktopDir 'dist'
$DefaultDistElectron = Join-Path $DesktopDir 'dist-electron'
if (-not $DistDir) { $DistDir = $DefaultDist }
if (-not $DistElectronDir) { $DistElectronDir = $DefaultDistElectron }
if ((-not $NoBuild) -and (($DistDir -ne $DefaultDist) -or ($DistElectronDir -ne $DefaultDistElectron))) {
    Fail '构建模式会写入 desktop\dist 与 desktop\dist-electron；使用 -DistDir/-DistElectronDir 时必须加 -NoBuild'
}

if (-not $OutDir) { $OutDir = Join-Path $ArtifactDir 'installer' }
$DistFull = [System.IO.Path]::GetFullPath($DefaultDist).TrimEnd('\')
$OutFull = [System.IO.Path]::GetFullPath($OutDir).TrimEnd('\')
if (($OutFull -ieq $DistFull) -or $OutFull.StartsWith($DistFull + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
    Fail '安装器输出目录不能位于 desktop\dist 下：npm run build 会清空该目录'
}

# 解析底座资产路径
if (-not $WindowsRuntime) {
    $WindowsRuntime = Resolve-FirstDir @(
        $(if ($AssetsDir) { Join-Path $AssetsDir 'windows-runtime' }),
        (Join-Path $RepoRoot 'dist\windows\phone-media-desktop-windows-x64-0.6.13-apple-devices-full')
    )
}
if (-not $WindowsRuntime -or -not (Test-Path -LiteralPath $WindowsRuntime -PathType Container)) {
    Fail '未找到 Windows runtime 目录，请通过 -WindowsRuntime 或 -AssetsDir 指定。'
}
$WindowsRuntime = (Resolve-Path -LiteralPath $WindowsRuntime).Path

if (-not $WpdHelperDir) {
    $WpdHelperDir = Resolve-FirstDir @(
        (Join-Path $WindowsRuntime 'bin\wpd'),
        (Join-Path $DesktopDir 'artifacts\windows-desktop-20261103\wpd-helper\bin\wpd')
    )
}
if (-not $WpdHelperDir) {
    Fail '未找到 WPD 助手目录（需要 wpd-helper.exe / wpd-bridge.exe / Interop.PortableDeviceApiLib.dll）。请运行 scripts\build_windows_wpd_helper.ps1 构建或通过 -WpdHelperDir 指定。'
}

if (-not $ElectronZip -and -not $ElectronDir) {
    $ElectronDir = Resolve-FirstDir @(
        $(if ($AssetsDir) { Join-Path $AssetsDir 'electron-win32-x64' })
    )
    if (-not $ElectronDir) {
        $ElectronZip = Resolve-FirstFile @(
            $(if ($AssetsDir) { Join-Path $AssetsDir 'electron-v45.0.0-win32-x64.zip' }),
            (Join-Path $DesktopDir 'artifacts\windows-desktop-20261103\vendor\electron-v45.0.0-win32-x64.zip')
        )
    }
}
if (-not $ElectronDir -and -not $ElectronZip) {
    Fail '未找到 Electron 45.0.0 win32-x64 目录或压缩包，请通过 -ElectronDir、-ElectronZip 或 -AssetsDir 指定。'
}

if (-not $HdcDir) {
    $HdcDir = Resolve-FirstDir @(
        $env:PHONE_MEDIA_HDC_DIR,
        $(if ($AssetsDir) { Join-Path $AssetsDir 'hdc-windows' }),
        (Join-Path $DesktopDir 'artifacts\toolchains\hdc-windows')
    )
}
if (-not $HdcDir) {
    Fail '未找到 Windows hdc 目录（需要 hdc.exe），请通过 -HdcDir 或 -AssetsDir 指定。'
}

if (-not $CoreDeviceDir) {
    $CoreDeviceDir = Resolve-FirstDir @(
        $env:PMD_WIN_COREDEVICE_BUNDLE,
        $(if ($AssetsDir) { Join-Path $AssetsDir 'coredevice-runtime-win32' }),
        (Join-Path $DesktopDir 'artifacts\coredevice-runtime-win32')
    )
}

if (-not $AppleUsbDriverDir) {
    $AppleUsbDriverDir = Resolve-FirstDir @(
        $env:PHONE_MEDIA_APPLE_USB_DRIVER_DIR,
        $(if ($AssetsDir) { Join-Path $AssetsDir 'apple-usb-driver-x64-538.0.0.0' }),
        (Join-Path $RepoRoot 'dist\windows\apple-usb-driver-x64-538.0.0.0')
    )
}
if (-not $AppleUsbDriverDir) {
    Fail '未找到 Apple USB 驱动包目录，请通过 -AppleUsbDriverDir 或 -AssetsDir 指定。'
}

if (-not $IosUsbStackDir) {
    $IosUsbStackDir = Resolve-FirstDir @(
        $env:PMD_IOS_USB_STACK_DIR,
        $(if ($AssetsDir) { Join-Path $AssetsDir 'ios-usb-stack' }),
        (Join-Path $DesktopDir 'artifacts\toolchains\ios-usb-stack')
    )
}
if (-not $IosUsbStackDir) {
    Fail '未找到 iPhone USB 替代驱动栈二进制目录（需要 wdi-simple.exe 和 netmuxd.exe、libusbK.dll、libusb0.dll），请通过 -IosUsbStackDir 指定。'
}

$ToolchainsDir = Resolve-FirstDir @(
    $(if ($AssetsDir) { Join-Path $AssetsDir 'toolchains' })
)

if (-not $AdbutilsWheels) {
    $AdbutilsWheels = Resolve-FirstDir @(
        $(if ($env:PMD_ADBUTILS_WHEELS -and (Test-Path -LiteralPath $env:PMD_ADBUTILS_WHEELS -PathType Container)) { $env:PMD_ADBUTILS_WHEELS }),
        $(if ($AssetsDir) { Join-Path $AssetsDir 'adbutils-wheels' }),
        $(if ($ToolchainsDir) { Join-Path $ToolchainsDir 'adbutils-wheels' })
    )
    if (-not $AdbutilsWheels) {
        $AdbutilsWheels = Resolve-FirstFile @(
            $(if ($env:PMD_ADBUTILS_WHEELS) { $env:PMD_ADBUTILS_WHEELS }),
            $(if ($AssetsDir) { Join-Path $AssetsDir 'adbutils-2.12.0-py312-win_amd64-offline.zip' }),
            $(if ($ToolchainsDir) { Join-Path $ToolchainsDir 'adbutils-2.12.0-py312-win_amd64-offline.zip' }),
            $(if ($env:USERPROFILE) { Join-Path $env:USERPROFILE 'Downloads\adbutils-2.12.0-py312-win_amd64-offline.zip' })
        )
    }
} elseif (Test-Path -LiteralPath $AdbutilsWheels) {
    $AdbutilsWheels = (Resolve-Path -LiteralPath $AdbutilsWheels).Path
} else {
    Fail "指定的 -AdbutilsWheels 不存在：$AdbutilsWheels"
}

# 解析 Python 与 makensis
if (-not $PythonPath) {
    $PythonPath = Resolve-FirstFile @(
        (Join-Path $WindowsRuntime 'runtime\python.exe')
    )
    if (-not $PythonPath) {
        $pyCmd = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($pyCmd) { $PythonPath = $pyCmd.Source }
    }
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    Fail '找不到 Python 解释器，请通过 -PythonPath 指定。'
}

if (-not $MakeNsisPath) {
    $nsisCmd = Get-Command makensis.exe -ErrorAction SilentlyContinue
    if ($nsisCmd) {
        $MakeNsisPath = $nsisCmd.Source
    } else {
        $MakeNsisPath = Resolve-FirstFile @(
            'D:\tools\nsis\makensis.exe',
            'C:\Program Files (x86)\NSIS\makensis.exe',
            'C:\Program Files\NSIS\makensis.exe'
        )
    }
}
if (-not $MakeNsisPath -or -not (Test-Path -LiteralPath $MakeNsisPath -PathType Leaf)) {
    Fail '找不到 makensis.exe，请安装 NSIS 或通过 -MakeNsisPath 指定。'
}

# 构建主进程与渲染层
if (-not $NoBuild) {
    Write-Output '[1/6] 构建 Electron 主进程与渲染层（npm run build）...'
    $npmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $npmCmd) {
        $npmFallback = Resolve-FirstFile @('D:\tools\node\npm.cmd', 'C:\Program Files\nodejs\npm.cmd')
        if (-not $npmFallback) { Fail '找不到 npm.cmd，请安装 Node.js 并加入 PATH。' }
        $npmExe = $npmFallback
        $nodeDir = Split-Path -Parent $npmFallback
        if ($env:PATH -notlike "*$nodeDir*") { $env:PATH = "$nodeDir;$env:PATH" }
    } else {
        $npmExe = $npmCmd.Source
    }
    $rc = Invoke-Native $npmExe @('run', 'build') $DesktopDir
    if ($rc -ne 0) { Fail "npm run build 失败（rc=$rc）" }
} else {
    Write-Output '[1/6] 跳过构建，使用已有产物'
}

New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
New-Item -ItemType Directory -Path $BuildDir -Force | Out-Null
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path
$BuildDir = (Resolve-Path -LiteralPath $BuildDir).Path

$StagingDir = Join-Path $BuildDir 'staging'
$InstallerName = "Phone Media Setup $Version.exe"
$InstallerPath = Join-Path $OutDir $InstallerName
$ShaFile = "$InstallerPath.sha256"
$MakeNsisLog = Join-Path $BuildDir 'makensis.log'
$IconFile = Join-Path $BuildDir 'installer.ico'
$StagePy = Join-Path $ScriptDir 'windows\package_windows_stage.py'
$ResidentPs = Join-Path $ScriptDir 'windows\pmd-stop-resident.ps1'
$InstallerNsi = Join-Path $ScriptDir 'windows\installer.nsi'

Remove-Item -LiteralPath $InstallerPath, $ShaFile -Force -ErrorAction SilentlyContinue

$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'

$stageArgs = @(
    $StagePy, 'stage',
    '--repo-root', $RepoRoot,
    '--build-dir', $BuildDir,
    '--dist-dir', $DistDir,
    '--dist-electron-dir', $DistElectronDir,
    '--windows-runtime', $WindowsRuntime,
    '--wpd-helper-dir', $WpdHelperDir,
    '--hdc-dir', $HdcDir,
    '--apple-usb-driver-dir', $AppleUsbDriverDir,
    '--ios-usb-stack-dir', $IosUsbStackDir
)
if ($ElectronZip) { $stageArgs += @('--electron-zip', $ElectronZip) }
if ($ElectronDir) { $stageArgs += @('--electron-dir', $ElectronDir) }
if ($CoreDeviceDir) { $stageArgs += @('--coredevice-dir', $CoreDeviceDir) }
if ($ToolchainsDir) { $stageArgs += @('--toolchains-dir', $ToolchainsDir) }
if ($AdbutilsWheels) { $stageArgs += @('--adbutils-wheels', $AdbutilsWheels) }
if ($NoBuild) { $stageArgs += '--check-stale' }
if ($AllowNoCoreDevice) { $stageArgs += '--allow-no-coredevice' }

$rc = Invoke-Native $PythonPath $stageArgs
if ($rc -ne 0) { Fail "staging 组装失败（rc=$rc）" }

Write-Output '[5/6] 编译 NSIS 安装器（LZMA 压缩，可能需要几分钟）...'
$nsisArgs = @(
    '/V2',
    '/INPUTCHARSET', 'UTF8',
    "/DAPP_VERSION=$Version",
    "/DRESIDENT_PS=$ResidentPs",
    "/DSTAGING_DIR=$StagingDir",
    "/DOUT_FILE=$InstallerPath",
    "/DICON_FILE=$IconFile",
    $InstallerNsi
)
$prevErr = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & $MakeNsisPath @nsisArgs 2>&1 | Out-File -LiteralPath $MakeNsisLog -Encoding UTF8
    $nsisRc = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevErr
}
if ($nsisRc -ne 0) {
    Get-Content -LiteralPath $MakeNsisLog -Tail 50 -ErrorAction SilentlyContinue | ForEach-Object { [Console]::Error.WriteLine($_) }
    Fail "NSIS 构建失败（rc=$nsisRc），完整日志：$MakeNsisLog"
}

$verifyArgs = @(
    $StagePy, 'verify',
    '--repo-root', $RepoRoot,
    '--staging-dir', $StagingDir,
    '--installer-path', $InstallerPath
)
if ($AllowNoCoreDevice) { $verifyArgs += '--allow-no-coredevice' }

$rc = Invoke-Native $PythonPath $verifyArgs
if ($rc -ne 0) { Fail "安装包自检失败（rc=$rc）" }

$Elapsed = [int]((Get-Date) - $StartAt).TotalSeconds
Write-Output "  耗时: $Elapsed 秒"
Write-Output "  NSIS 日志: $MakeNsisLog"
Write-Output "  版本: $Version (NSIS $NsisVersion)"
