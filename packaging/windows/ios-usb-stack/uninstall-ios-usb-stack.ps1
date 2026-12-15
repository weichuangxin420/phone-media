param(
    [string]$InstallDir = '',
    [switch]$NoElevate
)

# Phone Media: remove the alternative iPhone USB stack and try to restore Apple's USB driver binding.
# Run elevated (UAC) while the iPhone is connected so Windows can re-enumerate it on the Apple driver.
# Exit codes: 0 clean, 7 services removed but Apple driver restore is pending, 1 other, 11/12 elevation.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$TaskName = 'PMD_Usbmuxd_Qvh'
$StackRoot = Join-Path $env:ProgramData 'Phone Media\ios-usb-stack'
$LogDir = Join-Path $StackRoot 'logs'
$ProxyPort = 27015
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

function Invoke-Netsh {
    param([string[]]$NetShArgs)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $text = (& netsh @NetShArgs 2>&1 | Out-String).Trim()
        $script:LastNetshExit = $LASTEXITCODE
        return $text
    } finally { $ErrorActionPreference = $previous }
}

function Test-RestorePending {
    param([string]$Message)
    Write-Log ('DRIVER_RESTORE_PENDING: ' + $Message)
    try {
        $file = Join-Path $StackRoot 'driver-restore-pending.txt'
        Set-Content -LiteralPath $file -Value @(
            'The Phone Media alternative iPhone USB stack services were removed, but restoring',
            'the Apple USB driver binding is still pending.',
            'Reconnect and unlock the iPhone, then run elevated PowerShell:',
            '  powershell -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $StackRoot 'remove-stack.ps1') + '"',
            'Details: ' + $Message
        ) -Encoding UTF8
    } catch { }
}

if (-not (Test-Administrator)) {
    if ($NoElevate) { Write-Output 'PMD_IOS_USB_STACK_ERROR administrator privileges required'; exit 12 }
    if (-not $PSCommandPath) { Write-Output 'PMD_IOS_USB_STACK_ERROR script path unavailable'; exit 11 }
    $innerArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $PSCommandPath + '"'
    try {
        $powershell = Join-Path $PSHOME 'powershell.exe'
        $elevated = Start-Process -FilePath $powershell -Verb RunAs -ArgumentList $innerArgs -Wait -PassThru -WindowStyle Hidden -ErrorAction Stop
        $code = 1
        if ($elevated -and ($null -ne $elevated.ExitCode)) { $code = [int]$elevated.ExitCode }
        exit $code
    } catch { Write-Output ('PMD_IOS_USB_STACK_ERROR elevation failed: ' + $_.Exception.Message); exit 11 }
}

try {
    if (Test-Path -LiteralPath $LogDir) {
        $script:LogFile = Join-Path $LogDir ('uninstall-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
    }
    Write-Log ('uninstall start; stackRoot=' + $StackRoot)

    # Stop and remove the scheduled task and its usbmuxd instance.
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { Write-Log ('warning: Stop-ScheduledTask: ' + $_.Exception.Message) }
        try { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue; Write-Log ('removed task ' + $TaskName) } catch { Write-Log ('warning: Unregister-ScheduledTask: ' + $_.Exception.Message) }
        Start-Sleep -Seconds 2
    } else { Write-Log 'scheduled task not present' }
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='usbmuxd.exe'" -ErrorAction SilentlyContinue)
    foreach ($item in $procs) {
        $path = [string]$item.ExecutablePath
        if ($path -and $path.StartsWith($StackRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-Log ('stopping usbmuxd pid=' + $item.ProcessId)
            try { Stop-Process -Id $item.ProcessId -Force -ErrorAction Stop } catch { Write-Log ('warning: ' + $_.Exception.Message) }
        }
    }

    # Remove only our exact portproxy mapping and verify it is gone.
    $before = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    $hadRule = [bool]($before -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015')
    if ($hadRule) {
        [void](Invoke-Netsh @('interface', 'portproxy', 'delete', 'v4tov4', 'listenport=27015', 'listenaddress=127.0.0.1'))
        Write-Log ('portproxy delete exit=' + $script:LastNetshExit)
    }
    $afterText = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    if ($afterText -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015') { Write-Log ('warning: the 27015 -> 37015 portproxy rule still appears present: ' + ($afterText -replace '\s+', ' ')) } else { Write-Log 'portproxy rule for 27015 -> 37015 removed (or was absent)' }

    # Restore only the iPhone recorded at install time (when the record exists).
    $recordedInstance = ''
    $stateFile = Join-Path $StackRoot 'installed.json'
    if (Test-Path -LiteralPath $stateFile) {
        try {
            $savedState = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $recordedInstance = [string]$savedState.instanceId
        } catch { Write-Log ('warning: could not read installed.json: ' + $_.Exception.Message) }
    }
    Write-Log ('recorded iPhone instanceId=' + $recordedInstance)
    # Try to restore the Apple USB driver binding through a device re-enumeration.
    $allDevices = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
        $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$'
    })
    $devices = $allDevices
    if ($recordedInstance) {
        $devices = @($allDevices | Where-Object { [string]$_.InstanceId -ieq $recordedInstance })
        if ($devices.Count -eq 0) { Write-Log ('the recorded iPhone is not connected: ' + $recordedInstance) }
    }
    $pending = $false
    $pendingMessage = ''
    if ($devices.Count -eq 0) {
        $pending = $true
        if ($recordedInstance) { $pendingMessage = 'the recorded iPhone is not connected; driver binding was not changed.' }
        else { $pendingMessage = 'iPhone is not connected; driver binding was not changed.' }
    } else {
        $dev = $devices[0]
        $instanceId = [string]$dev.InstanceId
        $svc = ''
        try { $svc = [string](Get-PnpDeviceProperty -InstanceId $instanceId -KeyName 'DEVPKEY_Device_Service' -ErrorAction Stop).Data } catch { }
        if ($svc -ne 'libusb0') {
            Write-Log ('iPhone is no longer bound to libusb0 (service=' + $svc + '); no driver restore needed')
        } else {
            $oldInf = ''
            try { $oldInf = [string](Get-PnpDeviceProperty -InstanceId $instanceId -KeyName 'DEVPKEY_Device_DriverInfPath' -ErrorAction Stop).Data } catch { }
            $pnLog = Join-Path $LogDir ('pnputil-restore-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
            $previous = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                & pnputil /remove-device $instanceId *> $pnLog
                Write-Log ('pnputil remove-device exit=' + $LASTEXITCODE + ' log=' + $pnLog)
                Start-Sleep -Seconds 2
                & pnputil /scan-devices *>> $pnLog
                Write-Log ('pnputil scan-devices exit=' + $LASTEXITCODE)
            } finally { $ErrorActionPreference = $previous }
            Start-Sleep -Seconds 4
            $after = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
                $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$'
            } | Where-Object { (-not $recordedInstance) -or ([string]$_.InstanceId -ieq $recordedInstance) })
            $svcAfter = ''
            if ($after.Count -gt 0) {
                try { $svcAfter = [string](Get-PnpDeviceProperty -InstanceId ([string]$after[0].InstanceId) -KeyName 'DEVPKEY_Device_Service' -ErrorAction Stop).Data } catch { }
            }
            Write-Log ('after re-enumeration: deviceCount=' + $after.Count + ' service=' + $svcAfter)
            $restored = ($after.Count -gt 0 -and $svcAfter -eq 'usbccgp')
            if (-not $restored) {
                if ($svcAfter -eq 'libusb0' -and $oldInf -match '^oem\d+\.inf$') {
                    Write-Log ('device still on libusb0; trying pnputil delete-driver ' + $oldInf)
                    $previous = $ErrorActionPreference
                    $ErrorActionPreference = 'Continue'
                    try {
                        & pnputil /delete-driver $oldInf /uninstall /force *>> $pnLog
                        Write-Log ('pnputil delete-driver exit=' + $LASTEXITCODE)
                        Start-Sleep -Seconds 2
                        & pnputil /scan-devices *>> $pnLog
                    } finally { $ErrorActionPreference = $previous }
                    Start-Sleep -Seconds 4
                    $after = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
                        $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$'
                    } | Where-Object { (-not $recordedInstance) -or ([string]$_.InstanceId -ieq $recordedInstance) })
                    $svcAfter = ''
                    if ($after.Count -gt 0) {
                        try { $svcAfter = [string](Get-PnpDeviceProperty -InstanceId ([string]$after[0].InstanceId) -KeyName 'DEVPKEY_Device_Service' -ErrorAction Stop).Data } catch { }
                    }
                    Write-Log ('after driver package removal: deviceCount=' + $after.Count + ' service=' + $svcAfter)
                }
                $restored = ($after.Count -gt 0 -and $svcAfter -eq 'usbccgp')
                if (-not $restored) {
                    $pending = $true
                    $pendingMessage = 'device restore not confirmed (count=' + $after.Count + ', service=' + $svcAfter + '); see pnputil log in ' + $LogDir
                }
            }
        }
    }

    if ($pending) {
        Test-RestorePending $pendingMessage
        # Keep remove-stack.ps1 (and logs) so the user can finish after reconnecting the phone.
        if (-not (Test-Path -LiteralPath (Join-Path $StackRoot 'remove-stack.ps1'))) {
            try { Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $StackRoot 'remove-stack.ps1') -Force } catch { }
        }
        Write-Log 'UNINSTALL_PARTIAL: services removed; driver restore pending.'
        Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_PENDING'
        exit 7
    }

    Write-Log 'driver binding restored or no iPhone was bound to libusb0; removing stack directory'
    if (Test-Path -LiteralPath $StackRoot) {
        try { Remove-Item -LiteralPath $StackRoot -Recurse -Force -ErrorAction Stop } catch { Write-Log ('warning: could not remove stack directory: ' + $_.Exception.Message) }
    }
    Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_OK'
    exit 0
} catch {
    $message = $_.Exception.Message
    Write-Log ('ERROR: ' + $message)
    exit 1
}
