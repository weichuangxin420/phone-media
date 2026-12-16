param(
    [string]$InstallDir = '',
    [switch]$NoElevate
)

# Phone Media: remove the alternative iPhone USB stack and try to restore Apple's USB driver binding.
# Run elevated (UAC) while the iPhone is connected so Windows can re-enumerate it on the Apple driver.
# Exit codes: 0 clean, 7 cleanup incomplete or Apple driver restore pending, 1 other, 11/12 elevation.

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

function Get-DeviceService {
    param([string]$InstanceId)
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        try {
            $property = Get-PnpDeviceProperty -InstanceId $InstanceId -KeyName 'DEVPKEY_Device_Service' -ErrorAction Stop
            if ($property) {
                $value = ([string]$property.Data).Trim()
                if ($value) { return $value }
            }
        } catch { }
        if ($attempt -lt 2) { Start-Sleep -Milliseconds 500 }
    }
    return ''
}

function Save-RecoveryScript {
    if (-not (Test-Path -LiteralPath $StackRoot)) { return }
    $target = Join-Path $StackRoot 'remove-stack.ps1'
    if (Test-Path -LiteralPath $target) { return }
    try {
        if ($script:ScriptSource) {
            Set-Content -LiteralPath $target -Value $script:ScriptSource -Encoding UTF8 -ErrorAction Stop
        } elseif ($PSCommandPath -and (Test-Path -LiteralPath $PSCommandPath)) {
            Copy-Item -LiteralPath $PSCommandPath -Destination $target -Force -ErrorAction Stop
        }
    } catch { Write-Log ('warning: could not restore remove-stack.ps1: ' + $_.Exception.Message) }
}

function Test-RestorePending {
    param([string]$Message)
    Write-Log ('DRIVER_RESTORE_PENDING: ' + $Message)
    try {
        $file = Join-Path $StackRoot 'driver-restore-pending.txt'
        Set-Content -LiteralPath $file -Value @(
            'The Phone Media alternative iPhone USB stack cleanup is incomplete and/or',
            'restoring the Apple USB driver binding is still pending.',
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

    # Keep the script text in memory so a partially failed directory deletion can
    # restore remove-stack.ps1 instead of losing the only automatic recovery entry.
    $script:ScriptSource = ''
    try {
        if ($PSCommandPath -and (Test-Path -LiteralPath $PSCommandPath)) {
            $script:ScriptSource = Get-Content -LiteralPath $PSCommandPath -Raw -Encoding UTF8 -ErrorAction Stop
        }
    } catch { Write-Log ('warning: could not snapshot recovery script: ' + $_.Exception.Message) }

    $cleanupProblems = @()

    # Stop and remove the scheduled task and verify it is gone. Failure to verify
    # keeps the stack directory (and recovery script) and makes this run exit 7.
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch { Write-Log ('warning: Stop-ScheduledTask: ' + $_.Exception.Message) }
        try {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
            Start-Sleep -Milliseconds 500
            if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'task still exists after unregister' }
            Write-Log ('removed task ' + $TaskName)
        } catch {
            $cleanupProblems += ('scheduled task removal failed: ' + $_.Exception.Message)
            Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
        }
        Start-Sleep -Seconds 2
    } else { Write-Log 'scheduled task not present' }

    $procs = @(Get-CimInstance Win32_Process -Filter "Name='usbmuxd.exe'" -ErrorAction SilentlyContinue)
    foreach ($item in $procs) {
        $path = [string]$item.ExecutablePath
        if ($path -and $path.StartsWith($StackRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-Log ('stopping usbmuxd pid=' + $item.ProcessId)
            try { Stop-Process -Id $item.ProcessId -Force -ErrorAction Stop } catch {
                $cleanupProblems += ('Stop-Process failed: ' + $_.Exception.Message)
                Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
            }
        }
    }
    Start-Sleep -Seconds 1
    try {
        $leftover = @(Get-CimInstance Win32_Process -Filter "Name='usbmuxd.exe'" -ErrorAction Stop | Where-Object {
            $p = [string]$_.ExecutablePath
            $p -and $p.StartsWith($StackRoot, [System.StringComparison]::OrdinalIgnoreCase)
        })
        if ($leftover.Count -gt 0) {
            $leftoverPids = @($leftover | ForEach-Object { [string]$_.ProcessId }) -join ','
            $cleanupProblems += ('usbmuxd process is still running: pid=' + $leftoverPids)
            Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
        }
    } catch {
        $cleanupProblems += ('could not verify usbmuxd process exit: ' + $_.Exception.Message)
        Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
    }

    # Remove only our exact portproxy mapping and verify it is gone.
    $before = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    if ($script:LastNetshExit -ne 0) {
        $cleanupProblems += ('netsh portproxy show (before) failed: exit=' + $script:LastNetshExit)
        Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
    }
    $hadRule = [bool]($before -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015')
    if ($hadRule) {
        [void](Invoke-Netsh @('interface', 'portproxy', 'delete', 'v4tov4', 'listenport=27015', 'listenaddress=127.0.0.1'))
        $deleteExit = $script:LastNetshExit
        Write-Log ('portproxy delete exit=' + $deleteExit)
        if ($deleteExit -ne 0) {
            $cleanupProblems += ('portproxy delete failed: exit=' + $deleteExit)
            Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
        }
    }
    $afterText = Invoke-Netsh @('interface', 'portproxy', 'show', 'v4tov4')
    if ($script:LastNetshExit -ne 0) {
        $cleanupProblems += ('netsh portproxy show (after) failed: exit=' + $script:LastNetshExit)
        Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
    }
    if ($afterText -match '127\.0\.0\.1\s+27015\s+127\.0\.0\.1\s+37015') {
        $cleanupProblems += ('the 27015 -> 37015 portproxy rule is still present')
        Write-Log ('CLEANUP_FAILED: ' + $cleanupProblems[-1])
    } else { Write-Log 'portproxy rule for 27015 -> 37015 removed (or was absent)' }

    # Refuse to guess which iPhone to restore. A missing or invalid installed.json
    # is fail-closed: keep services/recovery information and return 7.
    $recordedInstance = ''
    $stateFile = Join-Path $StackRoot 'installed.json'
    if (Test-Path -LiteralPath $stateFile) {
        try {
            $savedState = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $recordedInstance = ([string]$savedState.instanceId).Trim()
        } catch { Write-Log ('warning: could not read installed.json: ' + $_.Exception.Message) }
    }
    $recordValid = ($recordedInstance -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$')
    if ($recordValid) {
        Write-Log ('recorded iPhone instanceId=' + $recordedInstance)
    } else {
        $recordedInstance = ''
        Write-Log 'installed.json is missing or has no valid instanceId; refusing automatic driver restore'
    }

    # Only restore the exact iPhone recorded at install time. Never fall back to the
    # first matching iPhone. Only an observed usbccgp binding counts as restored.
    $allDevices = @(Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
        $_.InstanceId -match '^USB\\VID_05AC&PID_12A8\\[^\\]+$'
    })
    $devices = @()
    if ($recordValid) {
        $devices = @($allDevices | Where-Object { [string]$_.InstanceId -ieq $recordedInstance })
        if ($devices.Count -eq 0) { Write-Log ('the recorded iPhone is not connected: ' + $recordedInstance) }
    }
    $pending = $false
    $pendingMessage = ''
    if (-not $recordValid) {
        $pending = $true
        $pendingMessage = 'installed.json is missing or invalid; driver binding was not changed automatically.'
    } elseif ($devices.Count -eq 0) {
        $pending = $true
        $pendingMessage = 'the recorded iPhone is not connected; driver binding was not changed.'
    } else {
        $dev = $devices[0]
        $instanceId = [string]$dev.InstanceId
        $svc = Get-DeviceService $instanceId
        if ($svc -eq 'usbccgp') {
            Write-Log 'iPhone is already back on usbccgp; no driver restore needed'
        } elseif ($svc -ne 'libusb0') {
            $pending = $true
            $pendingMessage = 'could not confirm the iPhone USB service (value="' + $svc + '"); driver restore not attempted.'
            Write-Log ('DRIVER_SERVICE_UNKNOWN: ' + $pendingMessage)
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
            } | Where-Object { [string]$_.InstanceId -ieq $recordedInstance })
            $svcAfter = ''
            if ($after.Count -gt 0) { $svcAfter = Get-DeviceService ([string]$after[0].InstanceId) }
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
                    } | Where-Object { [string]$_.InstanceId -ieq $recordedInstance })
                    $svcAfter = ''
                    if ($after.Count -gt 0) { $svcAfter = Get-DeviceService ([string]$after[0].InstanceId) }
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
        if ($cleanupProblems.Count -gt 0) { $pendingMessage = $pendingMessage + '; cleanup: ' + ($cleanupProblems -join ' | ') }
        Test-RestorePending $pendingMessage
        # Keep remove-stack.ps1 (and logs) so the user can finish after reconnecting the phone.
        Save-RecoveryScript
        Write-Log 'UNINSTALL_PARTIAL: driver restore pending or not confirmed.'
        Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_PENDING'
        exit 7
    }

    if ($cleanupProblems.Count -gt 0) {
        $details = ($cleanupProblems -join ' | ')
        Save-RecoveryScript
        try {
            $note = Join-Path $StackRoot 'cleanup-pending.txt'
            Set-Content -LiteralPath $note -Value @(
                'The Phone Media alternative iPhone USB stack could not be fully removed.',
                'Details: ' + $details,
                'Retry after closing the app with elevated PowerShell:',
                '  powershell -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $StackRoot 'remove-stack.ps1') + '"'
            ) -Encoding UTF8
        } catch { Write-Log ('warning: could not write cleanup-pending.txt: ' + $_.Exception.Message) }
        Write-Log ('UNINSTALL_PARTIAL: cleanup is incomplete: ' + $details)
        Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_PENDING'
        exit 7
    }

    Write-Log 'driver binding restored or already usbccgp; removing stack directory'
    if (Test-Path -LiteralPath $StackRoot) {
        try { Remove-Item -LiteralPath $StackRoot -Recurse -Force -ErrorAction Stop } catch {
            $cleanupProblems += ('could not remove stack directory: ' + $_.Exception.Message)
        }
    }
    if ($cleanupProblems.Count -gt 0 -or (Test-Path -LiteralPath $StackRoot)) {
        if ($cleanupProblems.Count -eq 0) { $cleanupProblems += 'stack directory still exists after removal' }
        $details = ($cleanupProblems -join ' | ')
        Save-RecoveryScript
        try {
            $note = Join-Path $StackRoot 'cleanup-pending.txt'
            Set-Content -LiteralPath $note -Value @(
                'The Phone Media alternative iPhone USB stack directory could not be fully removed.',
                'Details: ' + $details,
                'Retry with elevated PowerShell:',
                '  powershell -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $StackRoot 'remove-stack.ps1') + '"'
            ) -Encoding UTF8
        } catch { Write-Log ('warning: could not write cleanup-pending.txt: ' + $_.Exception.Message) }
        Write-Log ('UNINSTALL_PARTIAL: ' + $details)
        Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_PENDING'
        exit 7
    }

    Write-Output 'PMD_IOS_USB_STACK_UNINSTALL_OK'
    exit 0
} catch {
    $message = $_.Exception.Message
    Write-Log ('ERROR: ' + $message)
    exit 1
}
