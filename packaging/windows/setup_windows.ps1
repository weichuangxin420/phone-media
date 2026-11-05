param(
    [ValidateSet('Menu', 'Check', 'AppleDevicesOfflineCheck', 'InstallAppleDevicesOffline', 'AppleUsbDriverCheck', 'InstallAppleUsbDriver', 'AppleConnectionCheck')]
    [string]$Action = 'Menu',
    [string]$PackageRoot = $PSScriptRoot
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding
$PackageRoot = [IO.Path]::GetFullPath($PackageRoot)

function Get-AppleDevices {
    # Apple Devices 可由独立进程托管，不能仅凭传统 AMDS 服务不存在就判定缺失。
    @(Get-AppxPackage -Name AppleInc.AppleDevices -ErrorAction SilentlyContinue)
}

function Get-AppleMobileDeviceServiceInfo {
    $service = Get-Service -Name 'Apple Mobile Device Service' -ErrorAction SilentlyContinue
    if (-not $service) { return $null }
    $startMode = $null
    try {
        $cim = Get-CimInstance -ClassName Win32_Service -Filter "Name='Apple Mobile Device Service'" -ErrorAction Stop
        if ($cim) { $startMode = [string]$cim.StartMode }
    } catch {}
    [pscustomobject]@{ Status = [string]$service.Status; StartMode = $startMode }
}

function Show-AppleStatus {
    $devices = @(Get-AppleDevices)
    $storeItunes = @(Get-AppxPackage -Name AppleInc.iTunes -ErrorAction SilentlyContinue)
    $service = Get-AppleMobileDeviceServiceInfo
    if ($devices.Count) {
        Write-Host "[已安装] Apple Devices $($devices[0].Version)。先连接手机验证；USB 异常时再使用包内驱动。"
    } elseif ($storeItunes.Count -or $service) {
        Write-Host '[已安装] 检测到 iTunes / Apple Mobile Device Support。先连接手机验证，无需重复安装。'
    } else {
        Write-Host '[提示] 未检测到 Apple 设备支持。完整包可使用菜单 2 检查、菜单 3 安装包内 Apple Devices。'
    }
    if ($service) {
        $startMode = if ($service.StartMode) { "，启动类型 $($service.StartMode)" } else { '' }
        Write-Host "Apple Mobile Device Service：$($service.Status)$startMode"
    }
    Write-Host '安装状态不代表 USB 已连接或已信任；请解锁手机，并确认“信任此电脑”。'
}

function Get-AppleUsbDeviceSummary {
    if (-not (Get-Command Get-PnpDevice -ErrorAction SilentlyContinue)) {
        return [pscustomobject]@{ Available = $false; Devices = @() }
    }
    try {
        $devices = @(Get-PnpDevice -PresentOnly -ErrorAction Stop | Where-Object {
            $friendlyName = [string]$_.FriendlyName
            $instanceId = [string]$_.InstanceId
            $friendlyName -match '(?i)apple|iphone' -or $instanceId -match '(?i)^USB\\VID_05AC'
        })
        $summaries = @(
            foreach ($device in $devices) {
                $driverVersion = $null
                $problemCode = $null
                try {
                    $properties = @(Get-PnpDeviceProperty -InstanceId $device.InstanceId `
                        -KeyName 'DEVPKEY_Device_DriverVersion', 'DEVPKEY_Device_ProblemCode' -ErrorAction Stop)
                    foreach ($property in $properties) {
                        if ($property.KeyName -eq 'DEVPKEY_Device_DriverVersion') { $driverVersion = [string]$property.Data }
                        if ($property.KeyName -eq 'DEVPKEY_Device_ProblemCode') { $problemCode = [string]$property.Data }
                    }
                } catch {}
                $name = [string]$device.FriendlyName
                if ([string]::IsNullOrWhiteSpace($name)) { $name = [string]$device.Class }
                if ([string]::IsNullOrWhiteSpace($name)) { $name = 'Apple USB 设备' }
                [pscustomobject]@{
                    Name = $name; Status = [string]$device.Status
                    DriverVersion = $driverVersion; ProblemCode = $problemCode
                }
            }
        )
        return [pscustomobject]@{ Available = $true; Devices = $summaries }
    } catch {
        return [pscustomobject]@{ Available = $false; Devices = @() }
    }
}

function Test-AppleUsbMuxEndpoint {
    $client = $null
    $waitHandle = $null
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $pending = $client.BeginConnect('127.0.0.1', 27015, $null, $null)
        $waitHandle = $pending.AsyncWaitHandle
        if (-not $waitHandle.WaitOne(1000, $false)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch {
        return $false
    } finally {
        if ($waitHandle) { $waitHandle.Close() }
        if ($client) { $client.Close() }
    }
}

function Get-IdeviceUsbSummary([string]$Root) {
    $tool = Join-Path $Root 'bin\idevice_id.exe'
    if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) {
        return [pscustomobject]@{ State = 'Missing'; Count = 0; ExitCode = $null }
    }
    try {
        # 只统计输出行，绝不回显 iPhone 设备 ID。
        $output = @(& $tool -l 2>&1)
        $exitCode = [int]$LASTEXITCODE
        if ($exitCode -ne 0) {
            return [pscustomobject]@{ State = 'Failed'; Count = 0; ExitCode = $exitCode }
        }
        $count = @($output | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) }).Count
        return [pscustomobject]@{ State = 'Ok'; Count = $count; ExitCode = 0 }
    } catch {
        return [pscustomobject]@{ State = 'Failed'; Count = 0; ExitCode = $null }
    }
}

function Show-AppleConnectionDiagnostics {
    Write-Host 'iPhone 连接诊断（只读，不会安装、卸载或修改驱动）'
    $service = Get-AppleMobileDeviceServiceInfo
    $devicesApp = @(Get-AppleDevices)
    if ($service) {
        $startMode = if ($service.StartMode) { "，启动类型 $($service.StartMode)" } else { '' }
        Write-Host "Apple Mobile Device Service：$($service.Status)$startMode"
        if ($service.Status -eq 'Running') {
            if (Test-AppleUsbMuxEndpoint) {
                Write-Host '[正常] 本机 usbmux 端口可连接（仍需 USB 驱动和手机信任）。'
            } else {
                Write-Host '[提示] 本机 usbmux 端口暂不可连接；请按文档检查 AMDS 服务及其错误记录。'
            }
        }
    } elseif ($devicesApp.Count) {
        Write-Host '[说明] 未发现传统 AMDS 服务；Apple Devices 可使用独立进程托管。'
    } else {
        Write-Host '[提示] 未发现 Apple Devices 或传统 AMDS 服务。'
    }

    $usb = Get-AppleUsbDeviceSummary
    if (-not $usb.Available) {
        Write-Host '[提示] 无法读取 Windows PnP USB 状态；可在设备管理器检查 Apple/iPhone 设备。'
    } elseif (-not $usb.Devices.Count) {
        Write-Host '[提示] 当前未发现 Apple/iPhone USB 设备；请连接、解锁手机并检查数据线。'
    } else {
        foreach ($device in $usb.Devices) {
            $details = @()
            if ($device.DriverVersion) { $details += "驱动 $($device.DriverVersion)" }
            if ($device.ProblemCode -and $device.ProblemCode -ne '0') { $details += "问题码 $($device.ProblemCode)" }
            $suffix = if ($details.Count) { '，' + ($details -join '，') } else { '' }
            Write-Host "USB：$($device.Name)，状态 $($device.Status)$suffix"
        }
    }

    $idevice = Get-IdeviceUsbSummary $PackageRoot
    switch ($idevice.State) {
        'Ok' {
            if ($idevice.Count) {
                Write-Host "[正常] 包内 iPhone 工具枚举到 $($idevice.Count) 台 USB 设备（仍需信任与 AFC 读取验证）。"
            } else {
                Write-Host '[提示] iPhone 工具可运行，但当前未枚举到 USB 设备。'
            }
        }
        'Missing' { Write-Host '[失败] 缺少包内 bin\idevice_id.exe，请完整解压便携 ZIP。' }
        default { Write-Host "[提示] iPhone 枚举工具未完成（退出码 $($idevice.ExitCode)），请运行“检查依赖.cmd”。" }
    }
    Write-Host '如服务、USB 或信任异常，请按便携包根目录的“iPhone连接排查.md”对应项人工恢复。'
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

function Confirm-AppleSystemChange([string]$Prompt) {
    $confirmation = Read-Host $Prompt
    return $confirmation -match '(?i)^y$'
}

function Invoke-ElevatedSystemProcess {
    param(
        [Parameter(Mandatory=$true)][string]$FilePath,
        [Parameter(Mandatory=$true)][string[]]$ArgumentList
    )
    $process = Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -Verb RunAs -Wait -PassThru -ErrorAction Stop
    if ($null -eq $process) { throw '系统未返回安装进程状态。' }
    return [int]$process.ExitCode
}

function Get-BundledAppleScript([string]$RelativePath) {
    $candidate = [IO.Path]::GetFullPath((Join-Path $PackageRoot $RelativePath))
    $prefix = $PackageRoot.TrimEnd([char[]]@('\', '/')) + [IO.Path]::DirectorySeparatorChar
    if (-not $candidate.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) -or
        -not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "缺少包内 Apple 离线组件：$RelativePath。请完整解压 Apple Devices 完整包。"
    }
    return $candidate
}

function Invoke-BundledApplePowerShell {
    param(
        [Parameter(Mandatory=$true)][string]$RelativePath,
        [string[]]$ScriptArguments = @(),
        [switch]$Elevated
    )
    $script = Get-BundledAppleScript $RelativePath
    $powershell = Join-Path $PSHOME 'powershell.exe'
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $script)) + $ScriptArguments
    if ($Elevated) {
        $exitCode = Invoke-ElevatedSystemProcess -FilePath $powershell -ArgumentList $arguments
    } else {
        & $powershell @arguments
        $exitCode = [int]$LASTEXITCODE
    }
    if ($exitCode -ne 0) { throw "包内 Apple 离线组件执行失败（退出码 $exitCode）。" }
}

function Check-BundledAppleDevices {
    Invoke-BundledApplePowerShell -RelativePath 'apple-devices-offline\install.ps1' -ScriptArguments @('-CheckOnly')
}

function Install-BundledAppleDevices {
    Write-Host '将为当前 Windows 用户安装包内 Apple Devices 和缺失的微软依赖。'
    Write-Host '安装前会校验三个原始文件的 SHA-256 与数字签名；不会安装 iTunes。'
    if (-not (Confirm-AppleSystemChange '继续安装 Apple Devices？输入 Y 确认，其他输入取消')) {
        Write-Host '已取消，未修改系统。'
        return
    }
    Invoke-BundledApplePowerShell -RelativePath 'apple-devices-offline\install.ps1'
    Write-Host 'Apple Devices 安装完成。请从开始菜单打开一次，再连接、解锁并信任 iPhone。'
}

function Check-BundledAppleUsbDriver {
    Invoke-BundledApplePowerShell -RelativePath 'apple-usb-driver\install.ps1'
}

function Install-AppleUsbDriver {
    Write-Host '将校验并请求 Windows 安装包内 Apple USB 538.0.0.0 驱动。'
    Write-Host '它不会卸载现有驱动、强制降级或安装网络共享驱动；Windows 自行决定实际绑定版本。'
    if (-not (Confirm-AppleSystemChange '继续安装/修复 Apple USB 驱动？输入 Y 确认，其他输入取消')) {
        Write-Host '已取消，未修改系统。'
        return
    }
    Invoke-BundledApplePowerShell -RelativePath 'apple-usb-driver\install.ps1' -ScriptArguments @('-Install') -Elevated
    Write-Host '驱动步骤已结束。请重新插拔、解锁并信任 iPhone，再选择菜单 6 诊断；最终以应用读取真实媒体为准。'
}

try {
    switch ($Action) {
        'Check' { $code = Invoke-Checks; exit $code }
        'AppleDevicesOfflineCheck' { Check-BundledAppleDevices; exit 0 }
        'InstallAppleDevicesOffline' { Install-BundledAppleDevices; exit 0 }
        'AppleUsbDriverCheck' { Check-BundledAppleUsbDriver; exit 0 }
        'InstallAppleUsbDriver' { Install-AppleUsbDriver; exit 0 }
        'AppleConnectionCheck' { Show-AppleConnectionDiagnostics; exit 0 }
    }
    Write-Host 'Phone Media · Windows 首次使用'
    Write-Host '程序已自带 Python、HEIC、ADB、FFmpeg 和 iPhone 读取库，无需手工安装。'
    Show-AppleStatus
    while ($true) {
        Write-Host ''
        Write-Host '1  检查便携包和手机连接'
        Write-Host '2  检查包内 Apple Devices 离线文件（只读）'
        Write-Host '3  安装包内 Apple Devices（当前用户，无需 iTunes）'
        Write-Host '4  检查包内 Apple USB 驱动 538.0.0.0（只读）'
        Write-Host '5  安装/修复 Apple USB 驱动（需管理员）'
        Write-Host '6  诊断 iPhone 连接（只读：服务、USB、usbmux 与设备数量）'
        Write-Host '0  退出；随后双击“启动应用.cmd”'
        switch (Read-Host '请选择') {
            '1' { $code = Invoke-Checks; Write-Host "检查结束（退出码 $code）。" }
            '2' { Check-BundledAppleDevices }
            '3' { Install-BundledAppleDevices }
            '4' { Check-BundledAppleUsbDriver }
            '5' { Install-AppleUsbDriver }
            '6' { Show-AppleConnectionDiagnostics }
            '0' { exit 0 }
            default { Write-Host '请输入 0、1、2、3、4、5 或 6。' }
        }
    }
} catch {
    Write-Host "[失败] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
