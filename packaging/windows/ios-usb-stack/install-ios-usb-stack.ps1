param(
    [string]$InstallDir = '',
    [switch]$NoElevate
)

# Phone Media: install the alternative iPhone USB stack (libusb-win32 + user-mode usbmuxd).
# This is an opt-in, administrator-only compatibility path. It never touches PDD/NAC components.
# Exit codes: 0 ok, 2 no iPhone connected, 3 port conflict, 4 driver bind failed,
#             5 usbmuxd/portproxy failed, 6 iPhone UDID not visible, 11/12 elevation issue, 1 other.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$TaskName = 'PMD_Usbmuxd_Qvh'
$StackRoot = Join-Path $env:ProgramData 'Phone Media\ios-usb-stack'
$LogDir = Join-Path $StackRoot 'logs'
$UsbmuxdPort = 37015
$ProxyPort = 27015
$PhonePid = '12a8'
$DriverLabel = 'Apple iPhone (libusb-win32)'
$WdiHash = '27b6d9847d874674b7c412af124acf64b0b1efa397e3bbea8eab9950a6a08ee0'
$UsbmuxdHash = '9d8253830bebddafd0444e1e8a04a9a35615a9666070ed20619aa379d1c60707'
$script:LogFile = $null

function Test-Administrator {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-Log {
    param([string]$Message)
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Output $line
    if ($script:LogFile) {
        try { Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue } catch { }
    }
}

function Get-DeviceProperty {
    param([string]$InstanceId, [string]$Key)
    try {
        $item = Get-PnpDeviceProperty -InstanceId $InstanceId -KeyName $Key -ErrorAction Stop
        if ($null -eq $item) { return '' }
        return [string]$item.Data
    } catch { return '' }
}

function Invoke-Netsh {
    param([string[]]$NetShArgs)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $text = (& netsh @NetShArgs 2>&1 | Out-String)
        $script:LastNetshExit = $LASTEXITCODE
        return $text.Trim()
    } finally { $ErrorActionPreference = $previous }
}

function Assert-AdminOwnedDirectory {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw ('refusing reparse point for stack directory: ' + $Path)
    }
    $ownerSid = (Get-Acl -LiteralPath $Path).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    if ($ownerSid -notin @('S-1-5-32-544', 'S-1-5-18')) {
        throw ('refusing directory owned by an untrusted principal: ' + $Path + ' owner=' + $ownerSid)
    }
}

function Get-IphoneParents {
    return @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
        $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$'
    })
}

function Stop-ExistingTaskProcesses {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $oldExe = ''
    if ($task) {
        $action = @($task.Actions | Select-Object -First 1)
        if ($action.Count -gt 0) { $oldExe = [string]$action[0].Execute }
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { }
        Start-Sleep -Seconds 2
    }
    $targets = @(Get-CimInstance Win32_Process -Filter "Name='usbmuxd.exe'" -ErrorAction SilentlyContinue)
    foreach ($item in $targets) {
        $path = [string]$item.ExecutablePath
        $isOurs = ($path -and $path.StartsWith($StackRoot, [System.StringComparison]::OrdinalIgnoreCase))
        if ($oldExe -and $path -and ($path -ieq $oldExe)) { $isOurs = $true }
        if ($isOurs) {
            Write-Log ('stopping existing usbmuxd pid=' + $item.ProcessId + ' path=' + $path)
            try { Stop-Process -Id $item.ProcessId -Force -ErrorAction Stop } catch { Write-Log ('warning: ' + $_.Exception.Message) }
        }
    }
}

if (-not (Test-Administrator)) {
    if ($NoElevate) {
        Write-Output 'PMD_IOS_USB_STACK_ERROR administrator privileges required'
        exit 12
    }
    if (-not $PSCommandPath) { Write-Output 'PMD_IOS_USB_STACK_ERROR script path unavailable'; exit 11 }
    $innerArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '"'
    if ($InstallDir) { $innerArgs += ' -InstallDir "' + $InstallDir + '"' }
    try {
        $powershell = Join-Path $PSHOME 'powershell.exe'
        $elevated = Start-Process -FilePath $powershell -Verb RunAs -ArgumentList $innerArgs -Wait -PassThru -WindowStyle Hidden -ErrorAction Stop
        $code = 1
        if ($elevated -and ($null -ne $elevated.ExitCode)) { $code = [int]$elevated.ExitCode }
        exit $code
    } catch {
        Write-Output ('PMD_IOS_USB_STACK_ERROR elevation failed: ' + $_.Exception.Message)
        exit 11
    }
}

try {
    if (-not $InstallDir) {
        $candidate = Join-Path $PSScriptRoot '..\..\..\..'
        $InstallDir = (Resolve-Path -LiteralPath $candidate).Path
    }
    # Validate the bundled tools and the connected iPhone before creating or tightening
    # any ProgramData directory. A no-iPhone/multiple-iPhone early exit must not leave a
    # locked-down directory behind without installed.json (which the uninstaller keys on).
    $wdi = Join-Path $PSScriptRoot 'wdi-simple.exe'
    $usbmuxd = Join-Path $PSScriptRoot 'usbmuxd.exe'
    foreach ($pair in @(@($wdi, $WdiHash), @($usbmuxd, $UsbmuxdHash))) {
        $file = $pair[0]
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw ('missing bundled tool: ' + $file) }
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()
        if ($hash -ne $pair[1]) { throw ('bundled tool hash mismatch: ' + $file) }
    }

    $devices = @(Get-IphoneParents)
    if ($devices.Count -eq 0) {
        Write-Log 'NO_IPHONE: no present USB\\VID_05AC&PID_12A8 composite device found. Connect and unlock the iPhone, then run this installer option again.'
        exit 2
    }
    if ($devices.Count -gt 1) {
        Write-Log 'MULTIPLE_IPHONES: more than one iPhone composite device is present; aborting to avoid binding the wrong device.'
        exit 2
    }
    $device = $devices[0]
    $instanceId = [string]$device.InstanceId

    # Reject a foreign listener before creating ProgramData directories, stopping Apple processes, or changing the driver.
    # A svchost listener is accepted only when a 27015 portproxy rule already exists.
    $proxyRulesBefore = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    $hasProxyRule = [bool]($proxyRulesBefore -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015')
    $earlyOwners = @(Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($ownerPid in $earlyOwners) {
        $owner = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        if ($owner -and ($owner.ProcessName -like 'Apple*')) { continue }
        if ($owner -and ($owner.ProcessName -ieq 'svchost') -and $hasProxyRule) { continue }
        $ownerName = 'unknown'
        if ($owner) { $ownerName = $owner.ProcessName }
        Write-Log ('PORT_CONFLICT: 127.0.0.1:27015 is held by pid=' + $ownerPid + ' name=' + $ownerName)
        exit 3
    }
    $stackBase = Join-Path $env:ProgramData 'Phone Media'
    Assert-AdminOwnedDirectory $stackBase
    Assert-AdminOwnedDirectory $StackRoot
    if (-not (Test-Path -LiteralPath $stackBase)) { New-Item -ItemType Directory -Force -Path $stackBase | Out-Null }
    if (-not (Test-Path -LiteralPath $StackRoot)) { New-Item -ItemType Directory -Force -Path $StackRoot | Out-Null }
    Assert-AdminOwnedDirectory $stackBase
    Assert-AdminOwnedDirectory $StackRoot
    $aclOut = @(& icacls $StackRoot /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' /T /C 2>&1)
    if ($LASTEXITCODE -ne 0) { throw ('could not lock stack directory ACL: ' + ($aclOut -join ' ')) }
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    $script:LogFile = Join-Path $LogDir ('install-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    Write-Log ('install start; toolDir=' + $PSScriptRoot + '; installDir=' + $InstallDir + '; admin=True; ps64=' + [Environment]::Is64BitProcess)
    Write-Log ('found iPhone composite device: ' + $instanceId + '; class=' + $device.Class + '; status=' + $device.Status)

    $stateDir = Join-Path $StackRoot 'state'
    New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
    $beforeFile = Join-Path $stateDir 'before-stack.txt'
    if (-not (Test-Path -LiteralPath $beforeFile)) {
        try {
            $lines = @()
            $lines += 'Snapshot captured before installing the Phone Media iPhone USB alternative stack.'
            $lines += ('Time: ' + (Get-Date -Format o))
            $lines += ('InstanceId: ' + $instanceId)
            $lines += ('Class: ' + [string]$device.Class)
            $lines += ('Service: ' + [string]$device.Service)
            $lines += ('DriverInfPath: ' + (Get-DeviceProperty $instanceId 'DEVPKEY_Device_DriverInfPath'))
            $lines += ('DriverVersion: ' + (Get-DeviceProperty $instanceId 'DEVPKEY_Device_DriverVersion'))
            Set-Content -LiteralPath $beforeFile -Value $lines -Encoding UTF8
        } catch { Write-Log ('snapshot warning: ' + $_.Exception.Message) }
    }


    # Record that the stack installer started making system changes before stopping
    # Apple processes or binding the driver. The uninstaller keys off installed.json,
    # so write it early; a later wdi-simple/usbmuxd failure must still be uninstallable.
    $state = [ordered]@{
        installedAt = (Get-Date -Format o)
        taskName = $TaskName
        usbmuxdExe = (Join-Path $StackRoot 'usbmuxd.exe')
        usbmuxdPort = $UsbmuxdPort
        proxyPort = $ProxyPort
        instanceId = $instanceId
        installDir = $InstallDir
        driver = 'libusb-win32'
        complete = $false
    }
    $state | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $StackRoot 'installed.json') -Encoding UTF8
    try { Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall-ios-usb-stack.ps1') -Destination (Join-Path $StackRoot 'remove-stack.ps1') -Force -ErrorAction Stop } catch { Write-Log ('warning: could not persist remove-stack.ps1: ' + $_.Exception.Message) }

    # Stop Apple's user-mode USB holders so port 27015 can be forwarded to our usbmuxd.
    foreach ($name in @('AppleDevices', 'AppleMobileDeviceLauncher', 'AppleMobileDeviceProcess')) {
        Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object {
            Write-Log ('stopping process ' + $name + ' pid=' + $_.Id)
            try { Stop-Process -Id $_.Id -Force -ErrorAction Stop } catch { Write-Log ('warning: ' + $_.Exception.Message) }
        }
    }
    foreach ($serviceName in @('Apple Mobile Device Service')) {
        $svc = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
        if ($svc -and ($svc.Status -ne 'Stopped')) {
            Write-Log ('stopping service ' + $serviceName)
            try { Stop-Service -Name $serviceName -Force -ErrorAction Stop } catch { Write-Log ('warning: ' + $_.Exception.Message) }
        }
    }
    Start-Sleep -Seconds 2

    # A portproxy listener is a svchost process and is allowed (it will be replaced below).
    $owners = @(Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($ownerPid in $owners) {
        $owner = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
        if ($owner -and ($owner.ProcessName -ieq 'svchost') -and $hasProxyRule) { continue }
        if ($owner -and ($owner.ProcessName -like 'Apple*')) {
            Write-Log ('stopping Apple listener ' + $owner.ProcessName + ' pid=' + $ownerPid)
            try { Stop-Process -Id $ownerPid -Force -ErrorAction Stop; Start-Sleep -Seconds 2; continue } catch { }
        }
        $ownerName = 'unknown'
        if ($owner) { $ownerName = $owner.ProcessName }
        Write-Log ('PORT_CONFLICT: 127.0.0.1:27015 is held by pid=' + $ownerPid + ' name=' + $ownerName)
        exit 3
    }

    $service = Get-DeviceProperty $instanceId 'DEVPKEY_Device_Service'
    if ($service -ne 'libusb0') {
        Write-Log ('binding driver: current service=' + $service + '; running wdi-simple for libusb-win32')
        $wdiLog = Join-Path $LogDir ('wdi-simple-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
        # wdi-simple extracts its embedded libusb-win32 files to its current
        # directory unless -d is given. Running without -d left an unmanaged
        # usb_driver\ folder in the app install directory after uninstall.
        $wdiWork = Join-Path $stateDir 'wdi-work'
        if (Test-Path -LiteralPath $wdiWork) { Remove-Item -LiteralPath $wdiWork -Recurse -Force -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Force -Path $wdiWork | Out-Null
        $wdiArgs = @('-d', $wdiWork, '-n', $DriverLabel, '-m', 'Apple Inc.', '-v', '0x05ac', '-p', ('0x' + $PhonePid), '-t', '1', '-s', '-l', '2')
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & $wdi @wdiArgs *> $wdiLog } finally { $ErrorActionPreference = $previous }
        $wdiRc = $LASTEXITCODE
        Write-Log ('wdi-simple exit=' + $wdiRc + '; log=' + $wdiLog)
        if ($wdiRc -ne 0) {
            $tail = ''
            try { $tail = ((Get-Content -LiteralPath $wdiLog -ErrorAction SilentlyContinue | Select-Object -Last 12) -join ' | ') } catch { }
            Write-Log ('wdi-simple output: ' + $tail)
            exit 4
        }
        $bound = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            $again = @(Get-IphoneParents)
            if ($again.Count -gt 0) {
                $svc2 = Get-DeviceProperty ([string]$again[0].InstanceId) 'DEVPKEY_Device_Service'
                if ($svc2 -eq 'libusb0') { $bound = $true; break }
            }
        }
        if (-not $bound) {
            Write-Log 'DRIVER_BIND_FAILED: device did not reach service=libusb0 after wdi-simple.'
            exit 4
        }
        Write-Log 'driver binding OK: service=libusb0'
        try { Remove-Item -LiteralPath $wdiWork -Recurse -Force -ErrorAction Stop } catch { Write-Log ('warning: could not remove wdi extraction directory: ' + $_.Exception.Message) }
    } else {
        Write-Log 'iPhone composite device is already bound to libusb0; skipping driver install.'
    }

    # Replace the usbmuxd binary and the scheduled task with paths under ProgramData.
    Stop-ExistingTaskProcesses
    $busy37015 = @(Get-NetTCPConnection -LocalPort $UsbmuxdPort -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($busy37015.Count -gt 0) {
        Write-Log ('PORT_CONFLICT: 127.0.0.1:37015 is already in use by pid=' + ($busy37015 -join ','))
        exit 3
    }
    if ($hasProxyRule) {
        $proxyBefore = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
        Write-Log ('portproxy before: ' + ($proxyBefore -replace '\s+', ' '))
        [void](Invoke-Netsh @('interface', 'portproxy', 'delete', 'v4tov4', 'listenport=27015', 'listenaddress=127.0.0.1'))
        if ($script:LastNetshExit -ne 0) {
            Write-Log ('PORTPROXY_DELETE_FAILED: exit=' + $script:LastNetshExit)
            exit 5
        }
    }

    $targetExe = Join-Path $StackRoot 'usbmuxd.exe'
    try { Copy-Item -LiteralPath $usbmuxd -Destination $targetExe -Force -ErrorAction Stop } catch { throw ('could not copy usbmuxd.exe: ' + $_.Exception.Message) }
    $targetHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $targetExe).Hash.ToLowerInvariant()
    if ($targetHash -ne $UsbmuxdHash) { throw 'copied usbmuxd.exe hash mismatch' }

    $taskLog = Join-Path $LogDir 'usbmuxd.log'
    # Do not add -v/-w: libusb verbose logging grew usbmuxd.log past 1 GB
    # within minutes of real-device streaming. Default logging is sufficient.
    $taskArgs = '-f -t -p -l "' + $taskLog + '"'
    $action = New-ScheduledTaskAction -Execute $targetExe -Argument $taskArgs -WorkingDirectory $StackRoot
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Write-Log ('registered and started scheduled task ' + $TaskName)

    $listen = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        $listenerPids = @(Get-NetTCPConnection -LocalPort $UsbmuxdPort -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
        if ($listenerPids.Count -gt 0) {
            $listenerPid = [int]$listenerPids[0]
            $listenerProc = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $listenerPid) -ErrorAction SilentlyContinue
            $listenerExe = ''
            if ($listenerProc) { $listenerExe = [string]$listenerProc.ExecutablePath }
            if ($listenerExe -ieq $targetExe) { $listen = $true; break }
            Write-Log ('PORT_CONFLICT: 127.0.0.1:37015 is owned by pid=' + $listenerPid + ' path=' + $listenerExe)
            exit 3
        }
    }
    if (-not $listen) {
        Write-Log 'USBMUXD_NOT_LISTENING: 127.0.0.1:37015 did not open.'
        exit 5
    }
    $proxyAdd = Invoke-Netsh @('interface', 'portproxy', 'add', 'v4tov4', 'listenport=27015', 'listenaddress=127.0.0.1', 'connectport=37015', 'connectaddress=127.0.0.1')
    $proxyAddExit = $script:LastNetshExit
    Write-Log ('portproxy add result: exit=' + $proxyAddExit + '; ' + ($proxyAdd -replace '\s+', ' '))
    if ($proxyAddExit -ne 0) {
        Write-Log ('PORTPROXY_ADD_FAILED: exit=' + $proxyAddExit)
        exit 5
    }
    $proxyUp = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Get-NetTCPConnection -LocalPort $ProxyPort -State Listen -ErrorAction SilentlyContinue) { $proxyUp = $true; break }
    }
    if (-not $proxyUp) {
        Write-Log 'PORTPROXY_NOT_LISTENING: 127.0.0.1:27015 did not open.'
        exit 5
    }
    $proxyRulesAfter = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    if (-not ($proxyRulesAfter -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015')) {
        Write-Log ('PORTPROXY_VERIFY_FAILED: ' + ($proxyRulesAfter -replace '\s+', ' '))
        exit 5
    }

    Write-Log 'stack files and services configured; verifying iPhone visibility through the app idevice_id'

    $ideviceId = Join-Path $InstallDir 'resources\bin\idevice_id.exe'
    if (-not (Test-Path -LiteralPath $ideviceId -PathType Leaf)) {
        Write-Log ('IDEVICE_ID_MISSING: ' + $ideviceId)
        exit 6
    }
    $udidText = ''
    $ideviceRc = -1
    $udidLines = @()
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # Fresh libusb-win32 binding re-enumerates the iPhone. In real-device
        # testing idevice_id was briefly empty for ~2 s after the proxy opened.
        for ($attempt = 0; $attempt -lt 40; $attempt++) {
            $udidText = ((& $ideviceId -l 2>&1 | Out-String).Trim())
            $ideviceRc = $LASTEXITCODE
            $udidLines = @($udidText -split '\s+' | Where-Object { $_ -match '^(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16})$' })
            if ($ideviceRc -eq 0 -and $udidLines.Count -gt 0) { break }
            Start-Sleep -Milliseconds 500
        }
    } finally { $ErrorActionPreference = $previous }
    if ($ideviceRc -ne 0 -or $udidLines.Count -eq 0) {
        Write-Log ('IDEVICE_ID_EMPTY: rc=' + $ideviceRc + ' output=' + $udidText + ' after 20s; the stack is configured. Unlock and trust the iPhone (or replug it), then rerun the installer with the option checked.')
        exit 6
    }
    # Only mark the stack complete after the UDID was actually read back through
    # 27015 -> 37015. If this check fails, installed.json intentionally stays
    # complete=false so the uninstaller still sees the partial installation.
    $state['installedAt'] = (Get-Date -Format o)
    $state['usbmuxdExe'] = $targetExe
    $state['complete'] = $true
    $state | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $StackRoot 'installed.json') -Encoding UTF8
    try { Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall-ios-usb-stack.ps1') -Destination (Join-Path $StackRoot 'remove-stack.ps1') -Force -ErrorAction Stop } catch { Write-Log ('warning: could not persist remove-stack.ps1: ' + $_.Exception.Message) }
    Write-Log ('SUCCESS: iPhone UDID visible through 27015 -> 37015 (' + $udidText + ')')
    Write-Output 'PMD_IOS_USB_STACK_OK'
    exit 0
} catch {
    $message = $_.Exception.Message
    try { Write-Log ('ERROR: ' + $message) } catch { Write-Output ('ERROR: ' + $message) }
    exit 1
}
