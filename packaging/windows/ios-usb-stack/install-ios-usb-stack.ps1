param([string]$UserSid, [int]$AutoStart = 1, [switch]$Deferred)
. "$PSScriptRoot\common.ps1"

function Register-StackTasks($State) {
    $options = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    $argsPrefix = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "'
    $action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -WorkingDirectory $Root -Argument ($argsPrefix + "$Root\start-netmuxd.ps1" + '"')
    $account = [Security.Principal.SecurityIdentifier]::new($State.userSid).Translate([Security.Principal.NTAccount]).Value
    $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    $params = @{ TaskName=$TaskName; Action=$action; Principal=$principal; Settings=$options }
    if ($State.autoStart) { $params.Trigger = New-ScheduledTaskTrigger -AtLogOn -User $account }
    Register-ScheduledTask @params -Force -ErrorAction Stop | Out-Null
    if ($State.phase -eq 'waiting') {
        $action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -WorkingDirectory $Root -Argument ($argsPrefix + "$Root\install-ios-usb-stack.ps1" + '" -Deferred')
        $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddSeconds(30) -RepetitionInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -ErrorAction Stop -TaskName $PendingTask -User SYSTEM -Action $action -Trigger $trigger -Settings $options -Force | Out-Null
    }
}

function Test-MuxDevice([string]$Instance) {
    # usbmux ListDevices over loopback. Do not execute a user-installed idevice_id as admin.
    $tcp = [Net.Sockets.TcpClient]::new()
    try {
        $tcp.Connect('127.0.0.1',27015)
        $tcp.ReceiveTimeout = 2000
        $stream = $tcp.GetStream()
        $body = [Text.Encoding]::UTF8.GetBytes('<plist version="1.0"><dict><key>MessageType</key><string>ListDevices</string></dict></plist>')
        $writer = [IO.BinaryWriter]::new($stream)
        foreach ($num in @(($body.Length + 16),1,8,1)) { $writer.Write([int]$num) }
        $writer.Write($body)
        $reader = [IO.BinaryReader]::new($stream)
        $len = $reader.ReadInt32() - 16
        if ($len -lt 1 -or $len -gt 65536 -or $reader.ReadInt32() -ne 1 -or $reader.ReadInt32() -ne 8 -or $reader.ReadInt32() -ne 1) { return $false }
        $xml = [Text.Encoding]::UTF8.GetString($reader.ReadBytes($len))
        $serial = ($Instance -split '\\')[-1].Replace('-','')
        return ($xml -match '<string>USB</string>' -and $xml.Replace('-','') -match ("<string>" + $serial + "</string>"))
    } catch { return $false } finally { $tcp.Dispose() }
}

$lock = $null
try {
    if ($Deferred) {
        $lock = [IO.File]::Open("$Root\setup.lock",'OpenOrCreate','ReadWrite','None')
    }
    $state = Get-Record
    if ($Deferred -and (!$state -or $state.phase -ne 'waiting')) { exit 0 }
    $phones = @(Get-Phones)
    if ($phones.Count -gt 1) { exit 2 }
    if ($Deferred -and !$phones.Count) { exit 0 }
    # Upgrade without the original phone: retain its identity and never queue a new binding.
    $offlineUpgrade = !$phones.Count -and $state -and $state.phase -eq 'ready'
    if (!$offlineUpgrade -and $state -and $state.phase -ne 'waiting' -and (!$phones.Count -or $phones[0].DeviceID -ne $state.instance)) { exit 2 }
    if ($phones.Count -and $phones[0].Service -notin 'usbccgp','libusb0') { exit 4 }
    foreach ($listener in Get-Listeners) {
        $owner = Get-Process -Id $listener.OwningProcess
        if ($owner.Path -ne $Exe -and $owner.Name -notin 'AppleMobileDeviceProcess','AppleMobileDeviceService') { exit 3 }
    }
    if ($phones.Count -and (Get-Process AppleDevices,iTunes -ErrorAction SilentlyContinue)) { exit 3 }
    [void](Get-StackTask $TaskName)
    [void](Get-StackTask $PendingTask)
    if (!$state) {
        New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
        & icacls.exe $StateDir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'ACL failure' }
        $state = [pscustomobject]@{schema=1;instance='';phase='waiting';autoStart=$false;userSid=$UserSid;appleService=$false}
    }
    if (!$Deferred) {
        if ($state.userSid -ne $UserSid) { exit 12 }
        $state.autoStart = [bool]$AutoStart
    }
    if ($phones.Count) { $state.instance = $phones[0].DeviceID; $state.phase = 'binding' }
    Save-Record $state
    if (!$Deferred) { Register-StackTasks $state }
    if (!(Get-StackTask $TaskName)) { throw 'Task unavailable' }
    if ($offlineUpgrade) {
        if (!(Test-Path "$Root\enabled")) { exit 7 }
        Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        for ($i=0;$i -lt 20;$i++) {
            Start-Sleep -Milliseconds 500
            $listeners = @(Get-Listeners)
            if (!$listeners.Count) { continue }
            if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or (Get-Process -Id $listeners[0].OwningProcess).Path -ne $Exe) { exit 3 }
            exit 14
        }
        exit 6
    }
    if (!$phones.Count) {
        New-Item -ItemType File -Path "$Root\waiting" -Force | Out-Null
        exit 10
    }
    Remove-StackTask $PendingTask
    Remove-Item "$Root\waiting","$Root\enabled" -Force -ErrorAction SilentlyContinue
    $service = Get-Service 'Apple Mobile Device Service' -ErrorAction SilentlyContinue
    if ($service -and $service.Status -eq 'Running') {
        $state.appleService = $true
        Save-Record $state
        Stop-Service -InputObject $service
    }
    Get-Process AppleMobileDeviceLauncher,AppleMobileDeviceProcess -ErrorAction SilentlyContinue | Stop-Process
    Stop-OwnedMux
    Start-Sleep 1
    if (Get-Listeners) { exit 3 }
    $now = @(Get-Phones)
    if ($now.Count -ne 1 -or $now[0].DeviceID -ne $state.instance) { exit 2 }
    if ($now[0].Service -eq 'usbccgp') {
        $work = Join-Path $StateDir 'wdi-work'
        New-Item -ItemType Directory -Path $work -Force | Out-Null
        try {
            & "$Root\wdi-simple.exe" -d $work -n 'Apple iPhone (libusb-win32)' -m 'Apple Inc.' -v '0x05ac' -p '0x12a8' -t 1 -s -l 2 *> $null
            if ($LASTEXITCODE -ne 0) { exit 4 }
        } finally { Remove-Item -LiteralPath $work -Recurse -Force }
    }
    for ($i=0;$i -lt 30;$i++) {
        $same = @(Get-Phones | Where-Object DeviceID -eq $state.instance)
        if ($same.Count -eq 1 -and $same[0].Service -eq 'libusb0' -and $same[0].ConfigManagerErrorCode -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($i -eq 30) { exit 4 }
    New-Item -ItemType File -Path "$Root\enabled" -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    for ($i=0;$i -lt 30;$i++) {
        Start-Sleep -Milliseconds 500
        $owners = @(Get-Listeners)
        if (!$owners.Count) { continue }
        if ($owners.Count -ne 1 -or $owners[0].LocalAddress -ne '127.0.0.1' -or (Get-Process -Id $owners[0].OwningProcess).Path -ne $Exe) { exit 3 }
        if (Test-MuxDevice $state.instance) {
            $state.phase = 'ready'
            Save-Record $state
            exit 0
        }
    }
    exit 6
} catch { Write-Output 'USB_INSTALL_FAILED'; exit 1 }
finally { if ($lock) { $lock.Dispose() } }
