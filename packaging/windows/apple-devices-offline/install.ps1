#requires -Version 5.1
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$root = $PSScriptRoot
$logDir = $env:PHONE_MEDIA_LOG_DIR
if (-not $logDir) { $logDir = Join-Path $env:LOCALAPPDATA 'PhoneMediaDesktop\Logs' }
$logName = if ($CheckOnly) { 'apple-devices-offline-check.log' } else { 'apple-devices-offline-install.log' }
try {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    $logPath = Join-Path $logDir $logName
    [IO.File]::AppendAllText($logPath, '', (New-Object Text.UTF8Encoding($false)))
} catch {
    $logDir = Join-Path ([IO.Path]::GetTempPath()) 'PhoneMediaDesktop\Logs'
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    $logPath = Join-Path $logDir $logName
}
if (Test-Path -LiteralPath $logPath) { Copy-Item -LiteralPath $logPath -Destination "$logPath.1" -Force }
Start-Transcript -Path $logPath -Force | Out-Null
$exitCode = 1
try {
    # 外部 PowerShell 7 的 PSModulePath 可能遮蔽 5.1 自带模块。
    # 明确加载当前 PowerShell 的系统模块，保持签名检查不受外部模块影响。
    Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -Force
    Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -Force
    $architecture = $env:PROCESSOR_ARCHITEW6432
    if (-not $architecture) { $architecture = $env:PROCESSOR_ARCHITECTURE }
    if ($architecture -ne 'AMD64') { throw '此离线包仅适用于 x64 Windows。ARM64 或 32 位系统需要其他安装包。' }
    $windows = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ([int]$windows.CurrentBuildNumber -lt 19045) {
        throw '此版本要求 Windows 10 22H2（19045）或更新版本。离线安装不能绕过最低系统版本要求。'
    }
    $mainName = 'AppleInc.AppleDevices_1.1540.24087.0_neutral_~_nzyj5cx40ttqa.Msixbundle'
    $expected = @{
        $mainName = 'CN=5BD5593D-A41B-4F89-884E-B4F3E0FBAA75'
        'Microsoft.VCLibs.140.00.UWPDesktop_14.0.33728.0_x64__8wekyb3d8bbwe.Appx' = 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'
        'Microsoft.VCLibs.140.00_14.0.33519.0_x64__8wekyb3d8bbwe.Appx' = 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'
    }
    $manifest = Get-Content (Join-Path $root 'package-manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.product_id -ne '9NP83LWLPZ9K' -or @($manifest.packages).Count -ne 3) { throw '安装文件清单不完整。请重新解压完整 ZIP。' }
    $verified = @{}
    foreach ($entry in $manifest.packages) {
        $name = [string]$entry.file
        if (-not $expected.ContainsKey($name) -or $verified.ContainsKey($name)) { throw '安装清单包含未知或重复的文件。' }
        $path = Join-Path $root $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "缺少安装文件：$name" }
        if ((Get-Item -LiteralPath $path).Length -ne $entry.bytes -or (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.sha256) {
            throw "文件校验失败：$name。请重新复制或解压完整 ZIP。"
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -ne $expected[$name]) {
            throw "数字签名验证失败：$name（$($signature.Status)）。请检查系统时间、证书和文件来源。"
        }
        $verified[$name] = $path
        Write-Host "[通过] $name"
    }
    Write-Host '操作系统、三个安装文件的 SHA-256 和数字签名检查通过。'
    if ($CheckOnly) {
        Write-Host '本次仅检查，未安装或修改 Apple 组件。'
    } else {
        $installed = Get-AppxPackage -Name AppleInc.AppleDevices
        if ($installed -and [string]$installed.Status -ne 'Ok') {
            throw '已安装的 Apple Devices 状态异常。请先通过 Windows 应用设置修复，再重新检查。'
        }
        if ($installed -and [version]$installed.Version -ge [version]'1.1540.24087.0') {
            Write-Host "当前用户已安装相同或更新版本：$($installed.Version)，无需重复安装。"
        } else {
            $dependencies = @($expected.Keys | Where-Object { $_ -ne $mainName } | ForEach-Object {
                $parts = $_ -split '_'
                $framework = Get-AppxPackage -Name $parts[0] | Where-Object {
                    [string]$_.Architecture -eq 'X64' -and [version]$_.Version -ge [version]$parts[1] -and [string]$_.Status -eq 'Ok'
                }
                if (-not $framework) { $verified[$_] }
            })
            Write-Host '正在为当前 Windows 用户安装 Apple Devices 及缺失的依赖...'
            if ($dependencies.Count) {
                Add-AppxPackage -Path $verified[$mainName] -DependencyPath $dependencies -ErrorAction Stop
            } else {
                Add-AppxPackage -Path $verified[$mainName] -ErrorAction Stop
            }
            $installed = Get-AppxPackage -Name AppleInc.AppleDevices
            if (-not $installed -or [version]$installed.Version -lt [version]'1.1540.24087.0' -or [string]$installed.Status -ne 'Ok') { throw '安装命令结束，但未检测到状态正常的目标应用版本。请查看安装日志。' }
            Write-Host "安装完成：Apple Devices $($installed.Version)。请从开始菜单打开，再连接并解锁 iPhone。"
        }
    }
    $exitCode = 0
} catch {
    Write-Host "[失败] $($_.Exception.Message)" -ForegroundColor Red
    Write-Host '若错误涉及许可证或组织策略，请按系统提示处理；脚本不会绕过授权、卸载已有驱动或重启电脑。'
} finally {
    Stop-Transcript | Out-Null
    Write-Host "日志：$logPath"
}
exit $exitCode
