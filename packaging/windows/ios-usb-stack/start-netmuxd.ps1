# Interactive, limited token. Never start a second mux or kill a foreign listener.
. "$PSScriptRoot\common.ps1"
if (!(Test-Path "$Root\enabled")) { exit 0 }
$apple = @('AppleMobileDeviceProcess','AppleMobileDeviceLauncher')
foreach ($listener in Get-Listeners) {
    $owner = Get-Process -Id $listener.OwningProcess
    if ($owner.Path -eq $Exe) { exit 0 }
    if ($owner.Name -notin $apple) { exit 3 }
}
Get-Process -Name $apple -ErrorAction SilentlyContinue |
    Where-Object SessionId -eq (Get-Process -Id $PID).SessionId | Stop-Process
Start-Sleep -Seconds 1
if (Get-Listeners) { exit 3 }
if (!(Test-Path "$Root\enabled")) { exit 0 }
Start-Process -FilePath $Exe -WindowStyle Hidden -WorkingDirectory $Root -ArgumentList '--libusbk --disable-mdns --host 127.0.0.1 --port 27015'
