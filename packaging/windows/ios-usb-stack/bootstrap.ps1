# The installer authenticates these bytes before invoking them. Elevation receives
# the verified code in memory, never a script path in the per-user install tree.
param([string]$Source, [string]$Mode, [int]$AutoStart, [int]$Silent, [string]$UserSid)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if ($Mode -notin 'Install','Remove' -or $AutoStart -notin 0,1) { exit 13 }
if (!$UserSid) { $UserSid = $identity.User.Value }
if ($UserSid -notmatch '^S-1-5-21-[0-9-]+$' -and $UserSid -notmatch '^S-1-12-1-[0-9-]+$') { exit 12 }
if (!([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole('Administrators')) {
    if ($Silent) { exit 12 }
    $path64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Source))
    $cmd = '& {' + $MyInvocation.MyCommand.ScriptBlock.ToString() + "} ([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('$path64'))) '$Mode' $AutoStart 1 '$UserSid'"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
    try {
        $child = Start-Process "$PSHOME\powershell.exe" -Verb RunAs -WindowStyle Hidden -Wait -PassThru -WorkingDirectory $PSHOME -ArgumentList "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $encoded"
        exit $child.ExitCode
    } catch { exit 11 }
}
$env:PSModulePath = "$PSHOME\Modules"
$env:Path = "$env:SystemRoot\System32;$PSHOME;$env:SystemRoot"
Set-Location $PSHOME
$root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Phone Media USB'
$legacy = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Phone Media\ios-usb-stack\installed.json'
$expected = @{ # PAYLOAD_HASHES
}
try {
    # Never execute a file from the source directory as administrator. Prepare
    # verified bytes first, including every DLL that the two tools may load.
    $payload = @{}
    foreach ($name in $expected.Keys) {
        if ($Mode -eq 'Remove' -and $name -notin 'remove-legacy-stack.ps1','uninstall-ios-usb-stack.ps1','common.ps1') { continue }
        $bytes = [IO.File]::ReadAllBytes((Join-Path $Source $name))
        $hash = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','')
        if ($hash -ne $expected[$name]) { exit 13 }
        $payload[$name] = $bytes
    }
    if ((Test-Path (Join-Path (Split-Path $legacy) 'remove-stack.ps1')) -and !(Test-Path -LiteralPath $legacy)) { exit 7 }
    if (!(Test-Path -LiteralPath $root)) {
        if ($Mode -eq 'Remove' -and !(Test-Path -LiteralPath $legacy)) { exit 0 }
        New-Item -ItemType Directory -Path $root | Out-Null
    }
    $dir = Get-Item -LiteralPath $root -Force
    if (($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        (Get-Acl -LiteralPath $root).GetOwner([Security.Principal.SecurityIdentifier]).Value -notin 'S-1-5-18','S-1-5-32-544') { exit 13 }
    if (!(Test-Path "$root\setup.lock") -and (Get-ChildItem -LiteralPath $root -Force)) { exit 13 }
    $lock = [IO.File]::Open((Join-Path $root 'setup.lock'),'OpenOrCreate','ReadWrite','None')
    try {
        if (Test-Path -LiteralPath $legacy) {
            $old = Join-Path $root 'remove-legacy-stack.ps1'
            [IO.File]::WriteAllBytes($old,$payload['remove-legacy-stack.ps1'])
            & $old -NoElevate
            if ($LASTEXITCODE -ne 0) { exit 7 }
        }
        if ($Mode -eq 'Install') {
            # Refuse a different owner or phone before interrupting a working mux.
            $record = Join-Path $root 'state\installed.json'
            if (Test-Path $record) {
                $previous = Get-Content $record -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($previous.userSid -ne $UserSid) { exit 12 }
                if ($previous.instance) {
                    $phones = @(Get-CimInstance Win32_PnPEntity -Filter "DeviceID like '%VID_05AC%'" | Where-Object DeviceID -match '^USB\\VID_05AC&PID_12A8\\[0-9a-fA-F-]{12,48}$')
                    if ($phones.Count -gt 1 -or ($phones.Count -and $previous.instance -ne $phones[0].DeviceID)) { exit 2 }
                    if (!$phones.Count -and $previous.phase -ne 'ready') { exit 2 }
                }
            }
            if (Get-Process AppleDevices,iTunes -ErrorAction SilentlyContinue) { exit 3 }
            foreach ($process in @(Get-Process netmuxd -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "$root\netmuxd.exe" })) {
                Stop-Process -InputObject $process -Force
                if (!$process.WaitForExit(5000)) { exit 3 }
            }
        }
        foreach ($name in $payload.Keys) {
            [IO.File]::WriteAllBytes((Join-Path $root $name),$payload[$name])
        }
        if ($Mode -eq 'Remove') {
            & "$root\uninstall-ios-usb-stack.ps1"
        } else {
            & "$root\install-ios-usb-stack.ps1" -UserSid $UserSid -AutoStart $AutoStart
        }
        $rc = $LASTEXITCODE
    } finally { $lock.Dispose() }
    if ($Mode -eq 'Remove' -and $rc -eq 0) { Remove-Item -LiteralPath $root -Recurse -Force }
    exit $rc
} catch { Write-Output 'USB_SETUP_FAILED'; exit 1 }
