#requires -Version 5.1
param([switch]$Install)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -Force
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1') -Force
$exitCode = 1
$logging = $false
try {
    $logDir = $env:PHONE_MEDIA_LOG_DIR
    if (-not $logDir) { $logDir = Join-Path $env:LOCALAPPDATA 'PhoneMediaDesktop\Logs' }
    $logName = if ($Install) { 'apple-usb-driver-install.log' } else { 'apple-usb-driver-check.log' }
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
    $logging = $true
    $architecture = $env:PROCESSOR_ARCHITEW6432
    if (-not $architecture) { $architecture = $env:PROCESSOR_ARCHITECTURE }
    if ($architecture -ne 'AMD64') { throw '此驱动包仅适用于 x64 Windows，不支持 ARM64 或 32 位系统。' }
    $windows = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    if ([int]$windows.CurrentBuildNumber -lt 14393) { throw '此安装入口使用 Windows 10 1607 或更新版本的 PnPUtil 命令。' }
    # 固定原始文件哈希，也保护不带内嵌签名的 INF；不依赖目标机已登记此 CAT。
    $expected = @{
        'AppleKmdfFilter.sys' = '72fe475d8ada0cc2e26a4e659ca7d03bdb8d3061b4a689016a54eb52b18773a3'
        'AppleLowerFilter.sys' = 'ac3469ac659287626b05cda0da457b63ed78241d4f20c60778f6292d6e158346'
        'AppleUSB.cat' = '775e43292702903d1f3991b655dde23ccb378052d28f7e0e8f89e2f4580a7387'
        'appleusb.inf' = '71ef7dbef3e7b2c1bdc32c1a4400aa5f92c5c7eee9ef6261385c54cd9d0e26a6'
        'AppleUsbFilter.dll' = '17fa26ea576e98f40eb2a353123d27232335e3a20c8d91465ec83710bc1a8eae'
    }
    $driver = Join-Path $PSScriptRoot 'driver'
    foreach ($name in ($expected.Keys | Sort-Object)) {
        $path = Join-Path $driver $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "缺少驱动文件：$name" }
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expected[$name]) { throw "驱动文件哈希不符：$name" }
        Write-Host "[通过] $name"
    }
    $signature = Get-AuthenticodeSignature -LiteralPath (Join-Path $driver 'AppleUSB.cat')
    $publisher = 'CN=Microsoft Windows Hardware Compatibility Publisher, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -ne $publisher) {
        throw "驱动目录签名无效：$($signature.Status)。请检查系统时间、证书和文件来源。"
    }
    Write-Host '原始驱动 538.0.0.0 的五个文件哈希及微软硬件兼容性目录签名通过。'
    if ($Install) {
        $noImmediateMatch = $false
        $partialDeviceResult = $false
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw '请右键“安装USB驱动.cmd”，选择“以管理员身份运行”。'
        }
        $pnputil = Join-Path $env:SystemRoot 'System32\pnputil.exe'
        if ($env:PROCESSOR_ARCHITEW6432) { $pnputil = Join-Path $env:SystemRoot 'Sysnative\pnputil.exe' }
        # PnPUtil 原始输出可能包含手机实例 ID，日志只保留是否已绑定设备的计数。
        $pnputilOutput = @(& $pnputil /add-driver (Join-Path $driver 'appleusb.inf') /install 2>&1)
        $exitCode = $LASTEXITCODE
        $deviceResultCount = @($pnputilOutput | Where-Object {
            [string]$_ -match '(?i)驱动程序包已安装在设备上|设备上的驱动程序包是最新的|Driver package (?:installed on device|is up-to-date on device)'
        }).Count
        if ($exitCode -eq 87 -and $deviceResultCount -gt 0) {
            # 新版 Windows 会在部分设备实际绑定/确认最新版后，仍对另一设备返回 87。
            # 这不是完整成功，但也不能把已完成的驱动登记误报为整体安装失败。
            Write-Host "PnPUtil 对部分设备返回参数错误（87），但已确认 $deviceResultCount 项设备绑定或最新版状态。"
            Write-Host '驱动文件已登记；请重新插拔、解锁并信任 iPhone，再通过诊断和真实媒体读取确认。'
            $partialDeviceResult = $true
            $exitCode = 0
        } elseif ($exitCode -eq 259) {
            Write-Host 'PnPUtil 未立即匹配当前设备（退出码 259）。这不代表驱动文件损坏。'
            Write-Host '当前可能没有匹配的已连接设备，或 Windows 已选择更合适的驱动；请重新插拔、解锁并信任 iPhone 后再检查。'
            $noImmediateMatch = $true
            $exitCode = 0
        }
        if ($exitCode -notin 0, 3010) { throw "PnPUtil 安装失败，退出码 $exitCode。详细系统日志：%WINDIR%\INF\setupapi.dev.log" }
        if ($exitCode -eq 3010) {
            Write-Host 'Windows 报告需要重启。请保存工作后自行重启，脚本不会自动重启。'
        } elseif (-not $noImmediateMatch -and -not $partialDeviceResult) {
            Write-Host 'PnPUtil 执行成功。是否绑定此版本由 Windows 驱动排名决定；请连接并信任 iPhone 后验证真实媒体读取。'
        }
    } else {
        Write-Host '本次仅校验，未安装或改变系统驱动。'
        $exitCode = 0
    }
} catch {
    Write-Host "[失败] $($_.Exception.Message)" -ForegroundColor Red
    if ($exitCode -in 0, 3010) { $exitCode = 1 }
} finally {
    if ($logging) { Stop-Transcript | Out-Null; Write-Host "日志：$logPath" }
}
exit $exitCode
