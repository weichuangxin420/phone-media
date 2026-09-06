param(
    [ValidateSet('Menu', 'Check', 'AppleDevices', 'DownloadAppleInstaller')]
    [string]$Action = 'Menu',
    [string]$PackageRoot = $PSScriptRoot,
    [string]$InstallerDirectory = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding
$PackageRoot = [IO.Path]::GetFullPath($PackageRoot)
if (-not $InstallerDirectory) { $InstallerDirectory = Join-Path $PackageRoot 'installers' }
$InstallerDirectory = [IO.Path]::GetFullPath($InstallerDirectory)
$appleUrl = 'https://www.apple.com/itunes/download/win64'

function Get-AppleDevices {
    # 商店版使用进程托管，不能仅凭没有传统 AMDS 服务判定驱动缺失。
    @(Get-AppxPackage -Name AppleInc.AppleDevices -ErrorAction SilentlyContinue)
}

function Show-AppleStatus {
    $devices = @(Get-AppleDevices)
    $storeItunes = @(Get-AppxPackage -Name AppleInc.iTunes -ErrorAction SilentlyContinue)
    $service = Get-Service -Name 'Apple Mobile Device Service' -ErrorAction SilentlyContinue
    if ($devices.Count) {
        Write-Host "[已安装] Apple Devices $($devices[0].Version)，不需要再安装 iTunes。"
    } elseif ($storeItunes.Count -or $service) {
        Write-Host '[已安装] 检测到 iTunes / Apple Mobile Device Support。先连接手机验证，无需重复安装。'
    } else {
        Write-Host '[提示] 未检测到 Apple 设备支持。使用 iPhone 时请选择 2 安装 Apple Devices。'
    }
    if ($service) { Write-Host "Apple Mobile Device Service：$($service.Status)" }
    Write-Host '安装状态不代表 USB 已连接或已信任；请解锁手机，并确认“信任此电脑”。'
}

function Invoke-Checks {
    Show-AppleStatus
    $python = Join-Path $PackageRoot 'runtime\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        Write-Host '[失败] 缺少包内 runtime\python.exe，请完整解压便携 ZIP。'
        return 1
    }
    & $python -X utf8 (Join-Path $PSScriptRoot 'check_windows.py') --root $PackageRoot | Out-Host
    return $LASTEXITCODE
}

function Open-AppleDevices {
    Write-Host '即将打开 Microsoft Store 的 Apple Devices 页面，点击“获取/安装”。'
    Write-Host '安装后先打开一次 Apple Devices，再连接并解锁 iPhone，确认信任。'
    Start-Process 'ms-windows-store://pdp/?ProductId=9NP83LWLPZ9K'
}

function Assert-AppleSignature([string]$Path) {
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid' -or
        $signature.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Apple Inc\.(,|$)') {
        throw "安装包未通过 Apple Inc. 有效数字签名检查（$($signature.Status)），请勿运行。"
    }
    return $signature
}

function Save-AppleInstaller {
    New-Item -ItemType Directory -Path $InstallerDirectory -Force | Out-Null
    $target = Join-Path $InstallerDirectory 'iTunes64Setup.exe'
    if (Test-Path -LiteralPath $target) {
        $signature = Assert-AppleSignature $target
        Write-Host '[已存在] 复用已通过签名检查的本地安装包。'
    } else {
        # 使用唯一临时文件；下载失败不留下可被误执行的 exe，也不覆盖已有安装包。
        $partial = Join-Path $InstallerDirectory ('.itunes-' + [guid]::NewGuid().ToString('N') + '.download')
        try {
            Write-Host '正在从 Apple 官方下载完整 iTunes x64 安装包（约 200 MB），不会自动安装。'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
            if ($curl) {
                & $curl.Source --fail --location --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 30 --max-time 1800 --output $partial $appleUrl
                if ($LASTEXITCODE -ne 0) { throw "下载失败，curl 退出码 $LASTEXITCODE。" }
            } else {
                Invoke-WebRequest -Uri $appleUrl -OutFile $partial -UseBasicParsing -TimeoutSec 1800
            }
            $signature = Assert-AppleSignature $partial
            Move-Item -LiteralPath $partial -Destination $target
        } finally {
            if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
        }
    }
    $item = Get-Item -LiteralPath $target
    [ordered]@{
        source = $appleUrl
        file = $item.Name
        version = $item.VersionInfo.ProductVersion
        bytes = $item.Length
        sha256 = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
        signer = $signature.SignerCertificate.Subject
        signature_status = [string]$signature.Status
        verified_at = (Get-Date).ToUniversalTime().ToString('o')
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $InstallerDirectory 'apple-installer.json') -Encoding UTF8
    Write-Host "已准备：$target"
    Write-Host '适用于无法使用 Microsoft Store 的电脑。双击安装包，按 Apple 安装向导操作，系统可能要求管理员权限。'
    Write-Host '已经安装 Apple Devices 的电脑请继续使用 Apple Devices；无需安装另一套 iTunes。'
}

try {
    switch ($Action) {
        'Check' { $code = Invoke-Checks; exit $code }
        'AppleDevices' { Open-AppleDevices; exit 0 }
        'DownloadAppleInstaller' { Save-AppleInstaller; exit 0 }
    }
    Write-Host '手机最近媒体 · Windows 首次使用'
    Write-Host '程序已自带 Python、HEIC、ADB、FFmpeg 和 iPhone 读取库，无需手工安装。'
    Show-AppleStatus
    while ($true) {
        Write-Host ''
        Write-Host '1  检查便携包和手机连接'
        Write-Host '2  安装 Apple Devices（推荐，打开 Microsoft Store）'
        Write-Host '3  准备 Apple 官方离线安装包（无商店电脑备用，仅下载）'
        Write-Host '0  退出；随后双击“启动应用.cmd”'
        switch (Read-Host '请选择') {
            '1' { $code = Invoke-Checks; Write-Host "检查结束（退出码 $code）。" }
            '2' { Open-AppleDevices }
            '3' { Save-AppleInstaller }
            '0' { exit 0 }
            default { Write-Host '请输入 0、1、2 或 3。' }
        }
    }
} catch {
    Write-Host "[失败] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
