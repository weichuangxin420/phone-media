$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Phone Media USB'
if ($PSScriptRoot -ne $Root) { throw 'Run from the protected installation directory' }
$TaskName = 'PMD_Netmuxd'
$PendingTask = 'PMD_iPhone_Bind'
$StateDir = Join-Path $Root 'state'
$Record = Join-Path $StateDir 'installed.json'
$PhonePattern = '^USB\\VID_05AC&PID_12A8\\[0-9a-fA-F-]{12,48}$'
$Exe = Join-Path $Root 'netmuxd.exe'

function Get-Phones {
    Get-CimInstance Win32_PnPEntity -Filter "DeviceID like '%VID_05AC%'" | Where-Object { $_.DeviceID -match $PhonePattern }
}

function Get-Listeners {
    Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -eq 27015 }
}

function Get-StackTask([string]$Name) {
    $task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $Name
    if ($task) {
        $file = if ($Name -eq $PendingTask) { 'install-ios-usb-stack.ps1' } else { 'start-netmuxd.ps1' }
        if (@($task.Actions).Count -ne 1 -or $task.Actions.Execute -ne "$PSHOME\powershell.exe" -or
            !$task.Actions.Arguments.Contains('"' + (Join-Path $Root $file) + '"')) { throw 'Task name already in use' }
    }
    return $task
}

function Remove-StackTask([string]$Name) {
    if (Get-StackTask $Name) {
        if ($Name -eq $TaskName) { Stop-ScheduledTask -TaskName $Name -TaskPath '\' -ErrorAction Stop }
        Unregister-ScheduledTask -TaskName $Name -TaskPath '\' -Confirm:$false -ErrorAction Stop
        if (Get-StackTask $Name) { throw 'Task removal failed' }
    }
}

function Stop-OwnedMux {
    foreach ($process in @(Get-Process netmuxd -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe })) {
        Stop-Process -InputObject $process -Force -ErrorAction Stop
        if (!$process.WaitForExit(5000)) { throw 'netmuxd shutdown timeout' }
    }
    if (Get-Process netmuxd -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe }) { throw 'netmuxd busy' }
}

function Get-Record {
    if (!(Test-Path -LiteralPath $Record)) { return $null }
    $s = Get-Content -LiteralPath $Record -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($s.schema -ne 1 -or $s.phase -notin 'waiting','binding','ready','removing' -or
        ($s.phase -ne 'waiting' -and (!$s.instance -or $s.instance -notmatch $PhonePattern)) -or
        ($s.phase -eq 'waiting' -and $s.instance -ne '') -or !$s.userSid) { throw 'Bad USB state' }
    return $s
}

function Save-Record($State) {
    $State | ConvertTo-Json | Set-Content -LiteralPath "$Record.tmp" -Encoding UTF8
    if (Test-Path -LiteralPath $Record) { [IO.File]::Replace("$Record.tmp",$Record,"$Record.bak") }
    else { [IO.File]::Move("$Record.tmp",$Record) }
}

function Restore-Binding([string]$Instance) {
    if ($Instance -notmatch $PhonePattern) { throw 'Invalid device record' }
    $phone = @(Get-Phones | Where-Object DeviceID -eq $Instance)
    if ($phone.Count -ne 1) { throw 'Reconnect original phone' }
    if ($phone[0].Service -eq 'libusb0') {
        & "$env:SystemRoot\System32\pnputil.exe" /remove-device $Instance | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Device removal failed' }
        & "$env:SystemRoot\System32\pnputil.exe" /scan-devices | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Device rescan failed' }
    } elseif ($phone[0].Service -ne 'usbccgp') { throw 'Unexpected USB service' }
    for ($i=0; $i -lt 20; $i++) {
        $same = @(Get-Phones | Where-Object DeviceID -eq $Instance)
        if ($same.Count -eq 1 -and $same[0].Service -eq 'usbccgp' -and $same[0].ConfigManagerErrorCode -eq 0) { return }
        Start-Sleep -Milliseconds 500
    }
    throw 'Driver restore pending'
}
