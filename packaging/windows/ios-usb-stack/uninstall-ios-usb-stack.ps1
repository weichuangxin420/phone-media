. "$PSScriptRoot\common.ps1"
try {
    $state = Get-Record
    if (!$state) {
        if ((Get-StackTask $TaskName) -or (Get-StackTask $PendingTask) -or (Test-Path "$Root\enabled") -or (Test-Path "$Root\waiting")) { exit 7 }
        exit 0
    }
    Remove-StackTask $PendingTask
    Remove-Item "$Root\enabled" -Force -ErrorAction SilentlyContinue
    Remove-StackTask $TaskName
    Stop-OwnedMux
    if ($state.phase -ne 'waiting') {
        $state.phase = 'removing'
        Save-Record $state
        Restore-Binding $state.instance
    }
    if ($state.appleService) { Start-Service 'Apple Mobile Device Service' }
    exit 0
} catch { Write-Output 'USB_RESTORE_PENDING'; exit 7 }
