# 构建 Windows WPD 助手（wpd-helper.exe）。
#
# 只使用 Windows 自带的 .NET Framework 工具链，不依赖 Visual Studio 或
# Windows SDK：
#   - 用 csc.exe 编译 native\windows\WpdHelper.cs；
#   - 用 System.Runtime.InteropServices.TypeLibConverter 从系统自带的
#     portabledeviceapi.dll 类型库现场生成互操作程序集（相当于内联的
#     tlbimp.exe，见 19-wpd-gen-interop.ps1 的验证结果）。
#
# 输出布局刻意是子目录而不是直接放 bin\：
#   bin\wpd\wpd-helper.exe
#   bin\wpd\Interop.PortableDeviceApiLib.dll
# 因为 windows_build_helpers.verify() 会 glob bin\*.dll 并逐个用
# ctypes.CDLL 加载，而互操作程序集是托管程序集，直接放在 bin\ 下会让
# 构建校验以“不是有效的 Win32 应用程序”失败。

$ErrorActionPreference = 'Stop'

$projectDir = Split-Path -Parent $PSScriptRoot
$sourcePath = Join-Path $projectDir 'native\windows\WpdHelper.cs'

# 在 PowerShell 5.1 下，原生命令只要往 stderr 写东西就会被包装成
# NativeCommandError；在本脚本的 $ErrorActionPreference='Stop' 下，那会直接
# 变成终止错误。类型库转换器会对无法封送的参数（例如
# IPortableDeviceValues.GetBufferValue）发出这样的告警——它是良性的，但足以
# 让构建以“失败”收场。这里统一把 stderr 并入输出流，并把该调用期间的
# ErrorActionPreference 放回 Continue，让真实退出码来说明成败。
function Invoke-Tool {
    param([string]$Path, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Path @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    $output | ForEach-Object { Write-Host ('  ' + $_) }
    return $code
}

$outputDirectory = $null
for ($i = 0; $i -lt $args.Count - 1; $i++) {
    if ($args[$i] -eq '-OutputDirectory') { $outputDirectory = $args[$i + 1] }
}
if (-not $outputDirectory) { $outputDirectory = Join-Path $projectDir 'bin\wpd' }

if (-not (Test-Path -LiteralPath $sourcePath)) {
    throw "缺少 C# 源文件：$sourcePath"
}

$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) {
    throw "未找到 .NET Framework 编译器：$csc"
}

$typeLib = Join-Path $env:SystemRoot 'System32\portabledeviceapi.dll'
if (-not (Test-Path -LiteralPath $typeLib)) {
    throw "未找到 Portable Devices 类型库：$typeLib"
}

New-Item -ItemType Directory -Path $outputDirectory -Force | Out-Null
$outputDirectory = (Resolve-Path -LiteralPath $outputDirectory).Path

# ---- 1. 生成互操作程序集 -------------------------------------------------
# 类型库会引用 oaidl/stdole 等其它类型库，转换器需要为每个引用再生成一个
# 程序集，所以必须有 ITypeLibImporterNotifySink 实现，否则转换会在第一个
# 引用处失败。
$generator = @'
using System;
using System.IO;
using System.Reflection;
using System.Reflection.Emit;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

public class WpdTlbResolver : ITypeLibImporterNotifySink
{
    public string OutDir;

    public Assembly ResolveRef(object typeLib)
    {
        ITypeLib tlb = (ITypeLib)typeLib;
        string doc;
        string helpFile;
        string helpContext;
        int helpContextId;
        try { tlb.GetDocumentation(-1, out doc, out helpFile, out helpContextId, out helpContext); }
        catch { doc = "Unknown" + Guid.NewGuid().ToString("N").Substring(0, 8); }
        string asmName = "Interop." + doc + ".dll";
        AssemblyBuilder ab = new TypeLibConverter().ConvertTypeLibToAssembly(
            tlb, Path.Combine(OutDir, asmName), TypeLibImporterFlags.None, this, null, null, null, null);
        ab.Save(asmName);
        return ab;
    }

    public void ReportEvent(ImporterEventKind eventKind, int eventCode, string eventMsg)
    {
        // eventCode 1..3 是类型库导入的常规提示，只有警告才需要打印。
        if (eventKind == ImporterEventKind.NOTIF_TYPECONVERTED) return;
        Console.Error.WriteLine("[" + eventKind + " #" + eventCode + "] " + eventMsg);
    }
}

public class WpdTlbGen
{
    [DllImport("oleaut32.dll", PreserveSig = false, CharSet = CharSet.Unicode)]
    private static extern void LoadTypeLibEx(string path, RegKind regKind, out ITypeLib typeLib);

    private enum RegKind { Default = 0, Register = 1, None = 2 }

    public static int Main(string[] args)
    {
        string dll = args[0];
        string outDir = args[1];
        Directory.CreateDirectory(outDir);
        string previous = Environment.CurrentDirectory;
        Environment.CurrentDirectory = outDir;
        try
        {
            ITypeLib tlb;
            LoadTypeLibEx(dll, RegKind.None, out tlb);
            WpdTlbResolver sink = new WpdTlbResolver();
            sink.OutDir = outDir;
            string mainAsmPath = Path.Combine(outDir, "Interop.PortableDeviceApiLib.dll");
            AssemblyBuilder ab = new TypeLibConverter().ConvertTypeLibToAssembly(
                tlb, mainAsmPath, TypeLibImporterFlags.None, sink, null, null, null, null);
            ab.Save("Interop.PortableDeviceApiLib.dll");
            Console.WriteLine("[ok] Interop.PortableDeviceApiLib.dll");
            return 0;
        }
        finally { Environment.CurrentDirectory = previous; }
    }
}
'@

$generatorSource = Join-Path $outputDirectory 'WpdTlbGen.cs'
Set-Content -Path $generatorSource -Value $generator -Encoding UTF8
$generatorExe = Join-Path $outputDirectory 'WpdTlbGen.exe'
$code = Invoke-Tool $csc @('/nologo', '/target:exe', "/out:$generatorExe", $generatorSource)
if (-not (Test-Path -LiteralPath $generatorExe)) { throw "互操作程序集生成器编译失败（csc 退出码 $code）" }

$interopAssembly = Join-Path $outputDirectory 'Interop.PortableDeviceApiLib.dll'
if (Test-Path -LiteralPath $interopAssembly) { Remove-Item -LiteralPath $interopAssembly -Force }
$code = Invoke-Tool $generatorExe @($typeLib, $outputDirectory)
if (-not (Test-Path -LiteralPath $interopAssembly)) { throw "互操作程序集生成失败（退出码 $code）" }

# ---- 2. 编译助手 ---------------------------------------------------------
$helperExe = Join-Path $outputDirectory 'wpd-helper.exe'
$code = Invoke-Tool $csc @('/nologo', '/target:exe', "/out:$helperExe", "/r:$interopAssembly", $sourcePath)
if (-not (Test-Path -LiteralPath $helperExe)) { throw "wpd-helper.exe 编译失败（csc 退出码 $code）" }

# 固定路径的启动器：计划任务只指向这个 exe，它自己去读请求文件，因此 SYSTEM
# 侧执行的永远是这个固定二进制，而不是调用方写出来的命令行。它只调用同目录
# 的 wpd-helper.exe，不碰互操作程序集，所以不需要 /r。
$bridgeSource = Join-Path $projectDir 'native\windows\WpdBridge.cs'
if (-not (Test-Path -LiteralPath $bridgeSource)) { throw "找不到 WpdBridge.cs：$bridgeSource" }
$bridgeExe = Join-Path $outputDirectory 'wpd-bridge.exe'
$code = Invoke-Tool $csc @('/nologo', '/target:exe', "/out:$bridgeExe", $bridgeSource)
if (-not (Test-Path -LiteralPath $bridgeExe)) { throw "wpd-bridge.exe 编译失败（csc 退出码 $code）" }

# 生成器只用于构建，不随包分发。
Remove-Item -LiteralPath $generatorSource, $generatorExe -Force -ErrorAction SilentlyContinue

# ---- 3. 自检 -------------------------------------------------------------
# version 子命令只走 JSON 输出，不加载 WPD 类型库，因此在没有连接手机、且
# 没有任何设备权限的构建机上也能验证二进制本身可用。
$probe = & $helperExe version
if ($LASTEXITCODE -ne 0) { throw "wpd-helper.exe version 退出码 $LASTEXITCODE" }
$parsed = $probe | ConvertFrom-Json
if (-not $parsed.ok) { throw "wpd-helper.exe version 返回异常：$probe" }
Write-Host ("WPD_HELPER_OK build={0} framework={1}" -f $parsed.build, $parsed.framework)
Write-Host $helperExe
