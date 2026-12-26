#requires -Version 5.1
<#
Windows 10/11 x64 native builder. Run from any working directory:
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_portable.ps1
Downloads and failed build work are retained in dist/windows/.build-cache.
Only the generated runtime receives Python dependencies; no system installation.
#>
[CmdletBinding()]
param(
    [Alias('IncludeAppleInstaller')]
    [switch]$IncludeAppleSupport
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
$projectDir = Split-Path -Parent $PSScriptRoot
$distDir = Join-Path $projectDir 'dist\windows'
$cacheDir = Join-Path $distDir '.build-cache'
$downloadDir = Join-Path $cacheDir 'downloads'
$buildId = [guid]::NewGuid().ToString('N')
$workDir = Join-Path $cacheDir "work\$buildId"
$source = [IO.File]::ReadAllText((Join-Path $projectDir 'app.py'), [Text.Encoding]::UTF8)
$versionMatch = [regex]::Match($source, '(?m)^APP_VERSION\s*=\s*"([0-9.]+)"')
if (-not $versionMatch.Success) { throw 'Cannot read APP_VERSION from app.py.' }
$version = $versionMatch.Groups[1].Value
$packageSuffix = if ($IncludeAppleSupport) { '-apple-devices-full' } else { '' }
$packageName = "phone-media-desktop-windows-x64-$version$packageSuffix"
# Keep staging paths below legacy PowerShell 5.1 Copy-Item path limits.
$packageDir = Join-Path $workDir 'package'
$helper = Join-Path $PSScriptRoot 'windows_build_helpers.py'
$utf8 = New-Object Text.UTF8Encoding($false)
$downloads = New-Object 'System.Collections.Generic.List[object]'
foreach ($directory in @($downloadDir, $workDir, $packageDir)) {
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
}
if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required.' }
$null = Get-Command curl.exe -ErrorAction Stop
$null = Get-Command tar.exe -ErrorAction Stop

function Invoke-Native {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $File $Arguments" }
}

function Get-Download {
    param([string]$Name, [string]$Url, [string]$Sha256 = '')
    $path = Join-Path $downloadDir $Name
    $metadataPath = "$path.json"
    $useCache = $false
    if (Test-Path -LiteralPath $path) {
        $actualHash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($Sha256) {
            $useCache = $actualHash -eq $Sha256
        } elseif (Test-Path -LiteralPath $metadataPath) {
            try {
                $metadata = Get-Content -LiteralPath $metadataPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $useCache = ($metadata.url -eq $Url -and $metadata.sha256 -eq $actualHash)
            } catch {
                Write-Host "Ignoring incomplete cache metadata: $Name"
            }
        }
    }
    if (-not $useCache) {
        Write-Host "Downloading $Name"
        $partialPath = "$path.part"
        if ($Sha256 -and (Test-Path -LiteralPath $partialPath) -and (Get-FileHash -LiteralPath $partialPath -Algorithm SHA256).Hash.ToLowerInvariant() -eq $Sha256) {
            Move-Item -LiteralPath $partialPath -Destination $path -Force
            $downloads.Add([ordered]@{ file = $Name; url = $Url; sha256 = $Sha256 })
            return $path
        }
        # Only resume a partial file when its expected digest or saved URL binds it
        # to this download. Failed transfers are retained for the next run.
        $partialUrlPath = "$partialPath.url"
        $resume = (Test-Path -LiteralPath $partialPath) -and ($Sha256 -or ((Test-Path -LiteralPath $partialUrlPath) -and [IO.File]::ReadAllText($partialUrlPath) -eq $Url))
        [IO.File]::WriteAllText($partialUrlPath, $Url, $utf8)
        $curlArguments = @('--fail', '--location', '--retry', '3', '--connect-timeout', '30', '--max-time', '1800', '--speed-limit', '1024', '--speed-time', '60', '--silent', '--show-error', '--output', $partialPath)
        if ($resume) { $curlArguments += @('--continue-at', '-') }
        Invoke-Native 'curl.exe' ($curlArguments + @($Url))
        if ((Get-Item -LiteralPath $partialPath).Length -eq 0) { throw "Empty download: $Url" }
        $actualHash = (Get-FileHash -LiteralPath $partialPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($Sha256 -and $actualHash -ne $Sha256) {
            Move-Item -LiteralPath $partialPath -Destination "$partialPath.bad-$([guid]::NewGuid().ToString('N'))"
            throw "SHA256 mismatch: $Name. Invalid download retained as .bad; rerun to retry."
        }
        Move-Item -LiteralPath $partialPath -Destination $path -Force
        $metadata = [ordered]@{ file = $Name; url = $Url; sha256 = $actualHash }
        [IO.File]::WriteAllText($metadataPath, ($metadata | ConvertTo-Json), $utf8)
    } else {
        Write-Host "Cached $Name"
    }
    $downloads.Add([ordered]@{ file = $Name; url = $Url; sha256 = $actualHash })
    return $path
}

function Copy-DirectoryContents {
    param([string]$Source, [string]$Destination)
    New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    Get-ChildItem -LiteralPath $Source -Force | Where-Object { $_.Name -ne '__pycache__' -and $_.Extension -notin @('.pyc', '.pyo') } | Copy-Item -Destination $Destination -Recurse -Force
}

Write-Host "Building $packageName (cache: $cacheDir)"
$pythonAsset = 'cpython-3.12.13+20260804-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
$pythonArchive = Get-Download $pythonAsset ('https://github.com/astral-sh/python-build-standalone/releases/download/20260804/' + $pythonAsset.Replace('+', '%2B')) '7651644d6060b44ec4ba0823b8769adba094927fea6acdc46594623f45786076'
Invoke-Native 'tar.exe' @('-xzf', $pythonArchive, '-C', $workDir)
$runtimeDir = Join-Path $packageDir 'runtime'
Copy-DirectoryContents (Join-Path $workDir 'python') $runtimeDir
$python = Join-Path $runtimeDir 'python.exe'
Invoke-Native $python @('-m', 'pip', '--disable-pip-version-check', 'install', '--no-warn-script-location', '--no-compile', '--only-binary=:all:', '--cache-dir', (Join-Path $cacheDir 'pip'), '-r', (Join-Path $projectDir 'requirements.txt'))
$buildToolsDir = Join-Path $cacheDir 'build-tools'
if (-not (Test-Path -LiteralPath (Join-Path $buildToolsDir 'zstandard'))) {
    Invoke-Native $python @('-m', 'pip', '--disable-pip-version-check', 'install', '--no-warn-script-location', '--no-compile', '--only-binary=:all:', '--cache-dir', (Join-Path $cacheDir 'pip'), '--target', $buildToolsDir, 'zstandard==0.25.0')
}

$adbArchive = Get-Download 'platform-tools-windows.zip' 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip'
Expand-Archive -LiteralPath $adbArchive -DestinationPath (Join-Path $workDir 'adb')
Copy-DirectoryContents (Join-Path $workDir 'adb\platform-tools') (Join-Path $packageDir 'platform-tools')
$ffmpegArchive = Get-Download 'ffmpeg-release-essentials.zip' 'https://github.com/GyanD/codexffmpeg/releases/download/9.0.1/ffmpeg-9.0.1-essentials_build.zip' 'fec81ae03971d9dd4be3ebe02e263bd2ec1d789483f931bdba5f5715e65da2e9'
Expand-Archive -LiteralPath $ffmpegArchive -DestinationPath (Join-Path $workDir 'ffmpeg')
$ffmpegBin = Join-Path $packageDir 'ffmpeg\bin'
$licensesDir = Join-Path $packageDir 'licenses'
New-Item -ItemType Directory -Path $ffmpegBin, $licensesDir -Force | Out-Null
foreach ($executable in @('ffmpeg.exe', 'ffplay.exe')) {
    $found = @(Get-ChildItem -LiteralPath (Join-Path $workDir 'ffmpeg') -Filter $executable -File -Recurse)
    if ($found.Count -ne 1) { throw "Expected one $executable in FFmpeg archive." }
    Copy-Item -LiteralPath $found[0].FullName -Destination (Join-Path $ffmpegBin $executable)
}
$ffmpegLicense = Get-ChildItem -LiteralPath (Join-Path $workDir 'ffmpeg') -Filter LICENSE -File -Recurse | Select-Object -First 1
if (-not $ffmpegLicense) { throw 'Missing FFmpeg license.' }
Copy-Item -LiteralPath $ffmpegLicense.FullName -Destination (Join-Path $licensesDir 'FFmpeg-LICENSE.txt')

# Hashes from https://packages.msys2.org/packages/<package-name>.
$msysPackages = @(
    @('libimobiledevice-1.3.0-17', '2f8ede1528372fa0ec7d3ec9f248b22c43e3bb2f573025c9086781413d12a1d1'),
    @('libusbmuxd-2.1.1-1', '27c86acc00eda349947fa0fde05cfca805ab1aee6da4cc4e4a6486aedf054f1c'),
    @('libimobiledevice-glue-1.3.2-1', 'd089c718ab846c5bd1f41fb2788a976fdbda13c9f09128a670eca578da0bc34f'),
    @('libplist-2.7.0-4', '665607c34dbf923ebb820d78b376db59de4d2d3874a45d70f24f51eb1d64f127'),
    @('openssl-3.6.4-1', '0b7b6497910450d9c9c0feef66f00493dc54f4afeab1e1144447e8f9d6e4366f')
)
$msysDir = Join-Path $workDir 'msys2'
New-Item -ItemType Directory -Path $msysDir -Force | Out-Null
foreach ($package in $msysPackages) {
    $filename = "mingw-w64-ucrt-x86_64-$($package[0])-any.pkg.tar.zst"
    $archive = Get-Download $filename "https://mirror.msys2.org/mingw/ucrt64/$filename" $package[1]
    Invoke-Native $python @($helper, 'extract-zstd', $archive, $msysDir, $buildToolsDir)
}
$binDir = Join-Path $packageDir 'bin'
New-Item -ItemType Directory -Path $binDir -Force | Out-Null
foreach ($filename in @('idevice_id.exe', 'ideviceinfo.exe', 'libimobiledevice-1.0.dll', 'libimobiledevice-glue-1.0.dll', 'libplist-2.0.dll', 'libusbmuxd-2.0.dll', 'libcrypto-3-x64.dll', 'libssl-3-x64.dll')) {
    Copy-Item -LiteralPath (Join-Path $msysDir "ucrt64\bin\$filename") -Destination (Join-Path $binDir $filename)
}

# Windows WPD 助手。特意放 bin\wpd\ 子目录：verify() 会 glob bin\*.dll 并逐个
# 用 ctypes.CDLL 加载，而助手依赖的互操作程序集是托管程序集，放在 bin\ 下会
# 让构建校验失败。详见该构建脚本头部的说明。
& (Join-Path $PSScriptRoot 'build_windows_wpd_helper.ps1') -OutputDirectory (Join-Path $binDir 'wpd')
foreach ($filename in @('wpd-helper.exe', 'wpd-bridge.exe', 'Interop.PortableDeviceApiLib.dll')) {
    if (-not (Test-Path -LiteralPath (Join-Path $binDir "wpd\$filename"))) {
        throw "WPD 助手文件未生成：$filename"
    }
}
$licenseDownloads = @(
    @('libimobiledevice-LGPL-2.1.txt', 'https://raw.githubusercontent.com/libimobiledevice/libimobiledevice/1.3.0/COPYING.LESSER'),
    @('libimobiledevice-GPL-2.0.txt', 'https://raw.githubusercontent.com/libimobiledevice/libimobiledevice/1.3.0/COPYING'),
    @('libusbmuxd-LGPL-2.1.txt', 'https://raw.githubusercontent.com/libimobiledevice/libusbmuxd/2.1.1/COPYING'),
    @('libimobiledevice-glue-LGPL-2.1.txt', 'https://raw.githubusercontent.com/libimobiledevice/libimobiledevice-glue/1.3.2/COPYING'),
    @('libplist-LGPL-2.1.txt', 'https://raw.githubusercontent.com/libimobiledevice/libplist/2.7.0/COPYING.LESSER')
)
foreach ($license in $licenseDownloads) {
    $download = Get-Download $license[0] $license[1]
    Copy-Item -LiteralPath $download -Destination (Join-Path $licensesDir $license[0])
}
Copy-Item -LiteralPath (Join-Path $msysDir 'ucrt64\share\licenses\openssl\LICENSE') -Destination (Join-Path $licensesDir 'OpenSSL-LICENSE.txt')
[IO.File]::WriteAllText((Join-Path $licensesDir 'upstream-downloads.json'), ($downloads | ConvertTo-Json -Depth 4), $utf8)

foreach ($filename in @('app.py', 'adb_shell_v2.py', 'launch_app.py', 'afc_backend.py', 'automation_backend.py', 'wpd_backend.py', 'memory_diagnostics.py', 'requirements.txt')) {
    Copy-Item -LiteralPath (Join-Path $projectDir $filename) -Destination (Join-Path $packageDir $filename)
}
Copy-DirectoryContents (Join-Path $projectDir 'assets') (Join-Path $packageDir 'assets')
$nativeDir = Join-Path $packageDir 'native'
New-Item -ItemType Directory -Path $nativeDir -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $projectDir 'desktop\native\android-media-helper.jar') -Destination (Join-Path $nativeDir 'android-media-helper.jar')
foreach ($filename in @('启动应用.cmd', '诊断启动.cmd', '检查依赖.cmd', '首次使用.cmd', '使用说明.txt', 'launch_windows.ps1', 'setup_windows.ps1', 'check_windows.py')) {
    Copy-Item -LiteralPath (Join-Path $projectDir "packaging\windows\$filename") -Destination (Join-Path $packageDir $filename)
}
Copy-Item -LiteralPath (Join-Path $projectDir 'docs\windows-itunes-validation.md') -Destination (Join-Path $packageDir 'iPhone连接排查.md')
if ($IncludeAppleSupport) {
    $appleDevicesSource = Join-Path $distDir 'apple-devices-offline-x64'
    $appleUsbDriverSource = Join-Path $distDir 'apple-usb-driver-x64-538.0.0.0\driver'
    Invoke-Native $python @($helper, 'stage-apple-offline', $projectDir, $appleDevicesSource, $appleUsbDriverSource, $packageDir)
}
Invoke-Native $python @($helper, 'verify-layout', $packageDir)
Invoke-Native $python @($helper, 'normalize', $packageDir)
Invoke-Native $python @('-I', $helper, 'verify', $packageDir)
Invoke-Native $python @('-m', 'py_compile', (Join-Path $packageDir 'app.py'), (Join-Path $packageDir 'adb_shell_v2.py'), (Join-Path $packageDir 'afc_backend.py'), (Join-Path $packageDir 'automation_backend.py'), (Join-Path $packageDir 'wpd_backend.py'), (Join-Path $packageDir 'memory_diagnostics.py'))
Invoke-Native $python @((Join-Path $packageDir 'app.py'), '--smoke-test')

# Publish only after validation. Previous generated packages are preserved.
$finalPackage = Join-Path $distDir $packageName
if (Test-Path -LiteralPath $finalPackage) {
    $resolvedFinal = (Resolve-Path -LiteralPath $finalPackage).Path
    $resolvedDist = (Resolve-Path -LiteralPath $distDir).Path.TrimEnd('\') + '\'
    if (-not $resolvedFinal.StartsWith($resolvedDist, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe package path.' }
    $backupDir = Join-Path $cacheDir "previous\$buildId"
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
    Move-Item -LiteralPath $resolvedFinal -Destination $backupDir
}
$resolvedSource = (Resolve-Path -LiteralPath $packageDir).Path
$resolvedWork = (Resolve-Path -LiteralPath $workDir).Path.TrimEnd('\') + '\'
if (-not $resolvedSource.StartsWith($resolvedWork, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe work path.' }
Move-Item -LiteralPath $resolvedSource -Destination $finalPackage
$python = Join-Path $finalPackage 'runtime\python.exe'
# Running after relocation detects hidden absolute runtime paths.
Invoke-Native $python @('-I', $helper, 'verify', $finalPackage)
Invoke-Native $python @((Join-Path $finalPackage 'app.py'), '--smoke-test')
Invoke-Native 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $finalPackage 'launch_windows.ps1'), '-SmokeTest', '-NoErrorDialog', '-Diagnostic')
$archive = Join-Path $distDir "$packageName.zip"
$stagingArchive = Join-Path $workDir "$packageName.zip"
Invoke-Native $python @($helper, 'zip', $finalPackage, $stagingArchive)
Move-Item -LiteralPath $stagingArchive -Destination $archive -Force
$zipHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$archive.sha256", "$zipHash  $packageName.zip`n", $utf8)
Write-Host 'WINDOWS_PORTABLE_OK'
Write-Host $archive
Write-Host "SHA256 $zipHash"
