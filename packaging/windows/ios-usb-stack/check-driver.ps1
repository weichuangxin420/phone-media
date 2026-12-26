# Read-only. Return a fixed status code only. Never emit a device identifier.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try {
    $root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Phone Media USB'
    $bin = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..\bin'))
    $phones = @(Get-CimInstance Win32_PnPEntity -Filter "DeviceID like '%VID_05AC%'" |
        Where-Object DeviceID -match '^USB\\VID_05AC&PID_12A8\\[0-9a-fA-F-]{12,48}$')
    if ($phones.Count -gt 1) { return 'multiple' }
    if (Test-Path "$root\waiting") { return 'waiting' }
    if (!$phones.Count) { return 'disconnected' }
    $phone = $phones[0]
    if ($phone.ConfigManagerErrorCode -ne 0) { return 'binding' }
    $alternative = $phone.Service -eq 'libusb0'
    if (!$alternative -and ($phone.Service -ne 'usbccgp' -or (Test-Path "$root\enabled"))) { return 'binding' }
    $listeners = @(Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -eq 27015 -and $_.LocalAddress -eq '127.0.0.1' })
    if (!$listeners.Count) { if ($alternative) { return 'stopped' }; return 'appleStopped' }
    $owner = Get-Process -Id $listeners[0].OwningProcess
    if ($alternative) {
        if ($owner.Name -ne 'netmuxd') { return 'conflict' }
        if ((Test-Path "$root\enabled") -and $owner.Path -ne "$root\netmuxd.exe") { return 'conflict' }
    } elseif ($owner.Name -notin 'AppleMobileDeviceProcess','AppleMobileDeviceService') { return 'conflict' }
    $env:USBMUXD_SOCKET_ADDRESS = '127.0.0.1:27015'
    $serial = ($phone.DeviceID -split '\\')[-1].Replace('-','')
    $ids = @(& "$bin\idevice_id.exe" -l 2>$null | Where-Object { $_.Replace('-','') -eq $serial })
    if ($LASTEXITCODE -ne 0 -or $ids.Count -ne 1) { return 'missing' }
    if ($alternative) { return 'netmuxd' }
    return 'apple'
} catch { return 'failed' }
