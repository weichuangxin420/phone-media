#requires -Version 5.1
# Windows 系统 OCR helper：只读指定 PNG，stdout 输出单行 JSON；不联网、不写文件、不记录识别文字。
# 用法：pmd_ocr.ps1 -ImagePath <png> [-Mode accurate|fast]（也接受 --ImagePath/--Mode 写法）。
# 依赖 Windows 10/11 自带的 Windows.Media.Ocr；缺少简体中文 OCR 语言包时返回可诊断错误码 4。

$ErrorActionPreference = "Stop"

trap {
    [Console]::Error.WriteLine("windows.ocr error=internal_error exit=5 message=" + $_.Exception.GetType().Name)
    exit 5
}

$script:MaxInputBytes = 20 * 1024 * 1024
$script:MaxPixels = 40000000
$script:MaxItems = 200
$script:MaxTextChars = 2000
$script:MaxOutputBytes = 512 * 1024

function Write-Diagnostic([string]$Line) {
    [Console]::Error.WriteLine($Line)
}

function Fail([string]$Message, [int]$Code, [string]$ErrorCode, [long]$ElapsedMs = -1) {
    $suffix = if ($ElapsedMs -ge 0) { " elapsedMs=" + $ElapsedMs } else { "" }
    Write-Diagnostic ("windows.ocr error=" + $ErrorCode + " exit=" + $Code + $suffix + " message=" + $Message)
    exit $Code
}

# ---- 参数解析：不依赖 param 块，同时接受 -Name 与 --Name 两种写法 ----
$imagePath = $null
$mode = "accurate"
$arguments = @($args)
$index = 0
while ($index -lt $arguments.Count) {
    $argument = [string]$arguments[$index]
    if ($argument -ieq "-ImagePath" -or $argument -ieq "--ImagePath") {
        $index += 1
        if ($index -ge $arguments.Count) { Fail "-ImagePath 需要 PNG 文件路径。" 2 "invalid_argument" }
        $imagePath = [string]$arguments[$index]
    } elseif ($argument -ieq "-Mode" -or $argument -ieq "--Mode") {
        $index += 1
        if ($index -ge $arguments.Count) { Fail "-Mode 需要 accurate 或 fast。" 2 "invalid_argument" }
        $mode = ([string]$arguments[$index]).ToLowerInvariant()
        if ($mode -ne "accurate" -and $mode -ne "fast") { Fail "-Mode 只支持 accurate 或 fast。" 2 "invalid_argument" }
    } elseif ($argument -ieq "-h" -or $argument -ieq "--help") {
        Write-Output "用法: pmd_ocr.ps1 -ImagePath <png> [-Mode accurate|fast]"
        exit 0
    } else {
        Fail ("未知参数：" + $argument) 2 "invalid_argument"
    }
    $index += 1
}
if ([string]::IsNullOrWhiteSpace($imagePath)) { Fail "缺少 -ImagePath 参数。" 2 "invalid_argument" }

$stopwatch = [System.Diagnostics.Stopwatch]::StartNew()

# ---- 读取并校验 PNG 头部（尺寸以 IHDR 为准，供调用方核对）----
try { $fullPath = [System.IO.Path]::GetFullPath($imagePath) } catch { Fail "图片路径不正确。" 2 "invalid_argument" }
if (-not [System.IO.File]::Exists($fullPath)) { Fail "图片文件不存在。" 3 "input_missing" $stopwatch.ElapsedMilliseconds }
$fileInfo = New-Object System.IO.FileInfo($fullPath)
if ($fileInfo.Length -le 0) { Fail "图片文件为空。" 2 "invalid_argument" $stopwatch.ElapsedMilliseconds }
if ($fileInfo.Length -gt $script:MaxInputBytes) { Fail "图片超过 20 MiB 上限。" 2 "input_too_large" $stopwatch.ElapsedMilliseconds }
$bytes = [System.IO.File]::ReadAllBytes($fullPath)
if ($bytes.Length -lt 33) { Fail "输入不是有效 PNG。" 2 "invalid_png" $stopwatch.ElapsedMilliseconds }
$signature = @(0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)
for ($i = 0; $i -lt 8; $i += 1) {
    if ([int]$bytes[$i] -ne [int]$signature[$i]) { Fail "输入不是有效 PNG。" 2 "invalid_png" $stopwatch.ElapsedMilliseconds }
}
$width = [int]([uint32]$bytes[16] * 16777216 + [uint32]$bytes[17] * 65536 + [uint32]$bytes[18] * 256 + [uint32]$bytes[19])
$height = [int]([uint32]$bytes[20] * 16777216 + [uint32]$bytes[21] * 65536 + [uint32]$bytes[22] * 256 + [uint32]$bytes[23])
if ($width -le 0 -or $height -le 0) { Fail "PNG 尺寸无效。" 3 "invalid_image" $stopwatch.ElapsedMilliseconds }
if ($width * $height -gt $script:MaxPixels) { Fail "图片尺寸超过 40 兆像素上限。" 3 "image_too_large" $stopwatch.ElapsedMilliseconds }

# ---- 加载 WinRT 与异步等待桥（PowerShell 5.1 没有原生 await）----
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [Windows.Storage.StorageFile, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.FileAccessMode, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.Streams.IRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
} catch {
    Fail "当前系统不支持 Windows.Media.Ocr（需要 Windows 10/11 与 PowerShell 5.1）。" 4 "ocr_unavailable" $stopwatch.ElapsedMilliseconds
}
$script:asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
if ($null -eq $script:asTaskGeneric) { Fail "当前系统缺少 WinRT 异步等待支持。" 4 "ocr_unavailable" $stopwatch.ElapsedMilliseconds }

function Await([object]$Operation, [Type]$ResultType) {
    $asTask = $script:asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($Operation))
    [void]$netTask.Wait(-1)
    return $netTask.Result
}

# ---- OCR 语言包：显式创建简体中文引擎，避免用户配置语言导致静默英文识别 ----
function Test-ChineseOcrTag([string]$Tag) {
    if ([string]::IsNullOrWhiteSpace($Tag)) { return $false }
    return ($Tag -like "zh-Hans*" -or $Tag -like "zh-CN*" -or $Tag -like "zh-SG*")
}

function Get-OcrLanguageTag([object]$OcrEngine) {
    if ($null -eq $OcrEngine) { return "" }
    try { return [string]$OcrEngine.RecognizerLanguage.LanguageTag } catch { return "" }
}

$availableLanguages = @()
try {
    foreach ($language in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages) {
        $availableLanguages += [string]$language.LanguageTag
    }
} catch { $availableLanguages = @() }
$chineseTag = $null
foreach ($tag in $availableLanguages) {
    if (Test-ChineseOcrTag $tag) { $chineseTag = $tag; break }
}
if ([string]::IsNullOrWhiteSpace($chineseTag)) {
    $installed = if ($availableLanguages.Count -gt 0) { $availableLanguages -join "," } else { "无" }
    Fail ("缺少简体中文 OCR 语言包（已安装：" + $installed + "）。请在 Windows 设置 → 时间和语言 → 语言 中安装简体中文。") 4 "ocr_language_missing" $stopwatch.ElapsedMilliseconds
}

$engine = $null
$engineSource = "language"
try {
    $language = [Windows.Globalization.Language]::new($chineseTag)
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
} catch { $engine = $null }
if ($null -ne $engine -and -not (Test-ChineseOcrTag (Get-OcrLanguageTag $engine))) {
    $engine = $null
}
# 仅当 profile 引擎明确是中文时才回退；绝不能回退到英文引擎而静默输出错误语言结果
if ($null -eq $engine) {
    $engineSource = "profile"
    try { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() } catch { $engine = $null }
    if ($null -ne $engine -and -not (Test-ChineseOcrTag (Get-OcrLanguageTag $engine))) {
        $engine = $null
    }
}
if ($null -eq $engine) {
    $installed = if ($availableLanguages.Count -gt 0) { $availableLanguages -join "," } else { "无" }
    Fail ("无法创建简体中文 OCR 引擎（已安装：" + $installed + "）。请确认系统 OCR 功能可用并已安装简体中文 OCR 语言包后重试。") 4 "ocr_language_missing" $stopwatch.ElapsedMilliseconds
}

# ---- 解码 PNG 并识别 ----
$stream = $null
$bitmap = $null
$ocrResult = $null
try {
    $storageFile = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($fullPath)) ([Windows.Storage.StorageFile])
    $stream = Await ($storageFile.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
} catch {
    if ($null -ne $stream) { try { $stream.Dispose() } catch { } }
    Fail ("无法解码 PNG 图片（" + $_.Exception.GetType().Name + "）。") 3 "image_decode_failed" $stopwatch.ElapsedMilliseconds
}
$maxDimension = 10000
try { $maxDimension = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension } catch { }
if ($width -gt $maxDimension -or $height -gt $maxDimension) {
    try { $bitmap.Dispose() } catch { }
    try { $stream.Dispose() } catch { }
    Fail ("图片尺寸超过系统 OCR 上限（" + $maxDimension + " 像素）。") 3 "image_too_large" $stopwatch.ElapsedMilliseconds
}
try {
    $ocrResult = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
} catch {
    Fail ("文字识别失败（" + $_.Exception.GetType().Name + "）。") 5 "recognize_failed" $stopwatch.ElapsedMilliseconds
} finally {
    if ($null -ne $bitmap) { try { $bitmap.Dispose() } catch { } }
    if ($null -ne $stream) { try { $stream.Dispose() } catch { } }
}

# ---- 按阅读顺序组装有界条目；Windows OCR 不返回逐行置信度，固定填 1.0（文档已说明）----
$items = New-Object System.Collections.ArrayList
foreach ($line in $ocrResult.Lines) {
    if ($items.Count -ge $script:MaxItems) { break }
    $text = ([string]$line.Text).Trim()
    if ($text.Length -eq 0) { continue }
    if ($text.Length -gt $script:MaxTextChars) {
        $text = $text.Substring(0, $script:MaxTextChars)
        if ([char]::IsHighSurrogate($text[$text.Length - 1])) { $text = $text.Substring(0, $text.Length - 1) }
    }
    $minX = [double]::PositiveInfinity
    $minY = [double]::PositiveInfinity
    $maxX = [double]::NegativeInfinity
    $maxY = [double]::NegativeInfinity
    foreach ($word in $line.Words) {
        $rect = $word.BoundingRect
        $x1 = [double]$rect.X
        $y1 = [double]$rect.Y
        $x2 = $x1 + [double]$rect.Width
        $y2 = $y1 + [double]$rect.Height
        if ($x1 -lt $minX) { $minX = $x1 }
        if ($y1 -lt $minY) { $minY = $y1 }
        if ($x2 -gt $maxX) { $maxX = $x2 }
        if ($y2 -gt $maxY) { $maxY = $y2 }
    }
    if ([double]::IsInfinity($minX) -or [double]::IsInfinity($minY)) { continue }
    $boxX = [int][Math]::Max(0, [Math]::Min($width - 1, [Math]::Round($minX)))
    $boxY = [int][Math]::Max(0, [Math]::Min($height - 1, [Math]::Round($minY)))
    $boxW = [int][Math]::Max(1, [Math]::Min($width - $boxX, [Math]::Round($maxX - $minX)))
    $boxH = [int][Math]::Max(1, [Math]::Min($height - $boxY, [Math]::Round($maxY - $minY)))
    $normX = [Math]::Max(0.0, [Math]::Min(1.0, $minX / $width))
    $normY = [Math]::Max(0.0, [Math]::Min(1.0, $minY / $height))
    $normW = [Math]::Max(0.0, [Math]::Min(1.0 - $normX, ($maxX - $minX) / $width))
    $normH = [Math]::Max(0.0, [Math]::Min(1.0 - $normY, ($maxY - $minY) / $height))
    [void]$items.Add([pscustomobject]@{
        Text = $text; X = $boxX; Y = $boxY; W = $boxW; H = $boxH
        NX = $normX; NY = $normY; NW = $normW; NH = $normH
    })
}

function Format-Invariant([double]$Value, [string]$Format) {
    return $Value.ToString($Format, [System.Globalization.CultureInfo]::InvariantCulture)
}

$itemParts = New-Object System.Collections.Generic.List[string]
foreach ($item in $items) {
    $textJson = ConvertTo-Json -InputObject ([string]$item.Text) -Compress
    $part = '{"text":' + $textJson + ',"confidence":1.0' +
        ',"box":{"x":' + $item.X + ',"y":' + $item.Y + ',"w":' + $item.W + ',"h":' + $item.H + '}' +
        ',"normalized":{"x":' + (Format-Invariant $item.NX "0.######") + ',"y":' + (Format-Invariant $item.NY "0.######") +
        ',"w":' + (Format-Invariant $item.NW "0.######") + ',"h":' + (Format-Invariant $item.NH "0.######") + '}}'
    $itemParts.Add($part)
}
$elapsedMs = [long]$stopwatch.ElapsedMilliseconds
$base = '{"width":' + $width + ',"height":' + $height + ',"elapsedMs":' + $elapsedMs
while ($true) {
    $json = $base + ',"items":[' + ($itemParts -join ',') + ']}'
    if ([System.Text.Encoding]::UTF8.GetByteCount($json) -le $script:MaxOutputBytes) { break }
    if ($itemParts.Count -eq 0) { Fail "OCR 结果超过输出字节上限。" 6 "output_too_large" $elapsedMs }
    $itemParts.RemoveAt($itemParts.Count - 1)
}

try {
    $writer = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), (New-Object System.Text.UTF8Encoding($false)))
    $writer.NewLine = [string][char]10
    $writer.WriteLine($json)
    $writer.Flush()
} catch {
    Fail "无法写入 OCR 结果。" 6 "output_failed" $elapsedMs
}
Write-Diagnostic ("windows.ocr ok mode=" + $mode + " lang=" + (Get-OcrLanguageTag $engine) + " engine=" + $engineSource + " elapsedMs=" + $elapsedMs + " items=" + $itemParts.Count)
exit 0
