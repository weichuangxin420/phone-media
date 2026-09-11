#requires -Version 5.1
param(
    [string]$SourceDirectory = '',
    [string]$OutputDirectory = ''
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
Import-Module (Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -Force
$projectRoot = Split-Path $PSScriptRoot -Parent
if (-not $SourceDirectory) { $SourceDirectory = Join-Path $projectRoot 'dist\windows\apple-devices-offline-x64' }
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $projectRoot 'dist\windows' }
$source = (Resolve-Path -LiteralPath $SourceDirectory).Path
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$output = (Resolve-Path -LiteralPath $OutputDirectory).Path
$templates = Join-Path $projectRoot 'packaging\windows\apple-devices-offline'
$manifest = Get-Content -LiteralPath (Join-Path $templates 'package-manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$buildId = [guid]::NewGuid().ToString('N').Substring(0, 12)
$stage = Join-Path $output ".build-cache\ad-$buildId\apple-devices-offline-x64"
New-Item -ItemType Directory -Path $stage -Force | Out-Null
foreach ($file in @('install.ps1', '安装AppleDevices.cmd', '检查离线包.cmd', '使用说明.txt', 'package-manifest.json')) {
    Copy-Item -LiteralPath (Join-Path $templates $file) -Destination $stage
}
foreach ($entry in $manifest.packages) {
    if ([IO.Path]::GetFileName($entry.file) -ne $entry.file) { throw '清单中只允许文件名。' }
    Copy-Item -LiteralPath (Join-Path $source $entry.file) -Destination $stage
}
# 保证从任意 Git 行尾配置检出的中文脚本均兼容 Windows PowerShell 5.1。
foreach ($file in Get-ChildItem -LiteralPath $stage -File | Where-Object {$_.Extension -in '.ps1', '.cmd'}) {
    $content = [IO.File]::ReadAllText($file.FullName).Replace("`r`n", "`n").Replace("`r", "`n").Replace("`n", "`r`n")
    $encoding = New-Object Text.UTF8Encoding($file.Extension -eq '.ps1')
    [IO.File]::WriteAllText($file.FullName, $content, $encoding)
}
& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File (Join-Path $stage 'install.ps1') -CheckOnly
if ($LASTEXITCODE -ne 0) { throw '离线文件验证失败，不生成 ZIP。' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zipName = 'AppleDevices-offline-x64-1.1540.24087.0.zip'
$temporaryZip = Join-Path (Split-Path $stage -Parent) $zipName
[IO.Compression.ZipFile]::CreateFromDirectory($stage, $temporaryZip, [IO.Compression.CompressionLevel]::Optimal, $true)
$zipPath = Join-Path $output $zipName
Move-Item -LiteralPath $temporaryZip -Destination $zipPath -Force
$hash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$zipPath.sha256", "$hash  $zipName`r`n", (New-Object Text.UTF8Encoding($false)))
Write-Host "完成：$zipPath"
Write-Host "SHA-256：$hash"
Write-Host '仅构建和验签，不安装系统组件。实际安装与真机覆盖范围见包内使用说明。'
