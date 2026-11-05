#requires -Version 5.1
param([switch]$Diagnostic, [switch]$SmokeTest, [switch]$NoErrorDialog)
$ErrorActionPreference = 'Stop'
$utf8 = New-Object Text.UTF8Encoding($false)
$packageRoot = $PSScriptRoot
$logDir = $env:PHONE_MEDIA_LOG_DIR
if (-not $logDir) { $logDir = Join-Path $env:LOCALAPPDATA 'PhoneMediaDesktop\Logs' }
try {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    [IO.File]::AppendAllText((Join-Path $logDir 'launcher.log'), '', $utf8)
} catch {
    $logDir = Join-Path ([IO.Path]::GetTempPath()) 'PhoneMediaDesktop\Logs'
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}
$env:PHONE_MEDIA_LOG_DIR = [IO.Path]::GetFullPath($logDir)
$logDir = $env:PHONE_MEDIA_LOG_DIR
$launcherLog = Join-Path $logDir 'launcher.log'
$stdoutLog = Join-Path $logDir 'bootstrap-stdout.log'
$stderrLog = Join-Path $logDir 'bootstrap-stderr.log'

function Rotate-Log([string]$Path) {
    if (Test-Path -LiteralPath $Path) {
        Move-Item -LiteralPath $Path -Destination "$Path.1" -Force
    }
}

function Write-LaunchLog([string]$Text) {
    if ((Test-Path -LiteralPath $launcherLog) -and (Get-Item -LiteralPath $launcherLog).Length -ge 1MB) {
        Rotate-Log $launcherLog
    }
    [IO.File]::AppendAllText($launcherLog, "$(Get-Date -Format o) $Text`r`n", $utf8)
    if ($Diagnostic) { Write-Host $Text }
}

$exitCode = 1
try {
    Write-LaunchLog "START Windows=$([Environment]::OSVersion.Version) Is64BitOS=$([Environment]::Is64BitOperatingSystem)"
    $python = Join-Path $packageRoot 'runtime\python.exe'
    $entry = Join-Path $packageRoot 'launch_app.py'
    foreach ($required in @($python, $entry, (Join-Path $packageRoot 'app.py'))) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            throw "Missing package file: $([IO.Path]::GetFileName($required)). Extract the complete ZIP before launching."
        }
    }
    # Keep host Python/Tcl installations from overriding the bundled runtime.
    Remove-Item Env:PYTHONHOME, Env:PYTHONPATH, Env:TCL_LIBRARY, Env:TK_LIBRARY -ErrorAction SilentlyContinue
    Rotate-Log $stdoutLog
    Rotate-Log $stderrLog
    $arguments = @('-I', '-X', 'utf8', '-u', ('"' + $entry + '"'))
    if ($SmokeTest) { $arguments += '--smoke-test' }
    $process = Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $packageRoot `
        -WindowStyle Hidden -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -PassThru
    # Wait only for the app, not a shared ADB server it may have started.
    $null = $process.Handle # PS 5.1 must retain the handle to read ExitCode after exit.
    $process.WaitForExit()
    $exitCode = $process.ExitCode
    if ($null -eq $exitCode) { throw 'Python did not return an exit code.' }
    Write-LaunchLog "PYTHON_EXIT code=$exitCode"
    if ($exitCode -ne 0) { throw "Python failed (exit code $exitCode). See startup.log and bootstrap-stderr.log." }
} catch {
    if ($null -eq $exitCode -or $exitCode -eq 0) { $exitCode = 1 }
    Write-LaunchLog "FAILED $($_.Exception.Message)"
    if (-not $NoErrorDialog) {
        Add-Type -AssemblyName System.Windows.Forms
        [void][Windows.Forms.MessageBox]::Show("应用启动失败，请查看日志：`r`n$logDir`r`n`r`n请将 launcher.log、startup.log 和 bootstrap-stderr.log 提供给开发者。", 'Phone Media', 'OK', 'Error')
    }
}
if ($Diagnostic) { Write-Host "日志目录：$logDir" }
exit $exitCode
