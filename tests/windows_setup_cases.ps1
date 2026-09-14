param([Parameter(Mandatory=$true)][string]$SetupScript)
$ErrorActionPreference = 'Stop'
$tokens = $null
$parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($SetupScript, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }

# 仅加载函数定义；所有 Apple 子脚本、UAC 和系统命令均由替身拦截。
foreach ($definition in $ast.FindAll({ param($node)
    $node -is [Management.Automation.Language.FunctionDefinitionAst]
}, $false)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}

function Get-AppxPackage {
    param($Name, $ErrorAction)
    if ($Name -eq 'AppleInc.AppleDevices' -and $state.AppleDevices) {
        [pscustomobject]@{ Version = 'test' }
    }
}
function Get-AppleMobileDeviceServiceInfo {
    if ($state.DiagnosticService) {
        [pscustomobject]@{ Status = $state.DiagnosticServiceStatus; StartMode = $state.DiagnosticServiceStartMode }
    }
}
function Get-AppleUsbDeviceSummary {
    [pscustomobject]@{ Available = $state.DiagnosticUsbAvailable; Devices = @($state.DiagnosticUsbDevices) }
}
function Test-AppleUsbMuxEndpoint { $state.DiagnosticUsbMuxReachable }
function Get-IdeviceUsbSummary {
    param($Root)
    [pscustomobject]@{
        State = $state.DiagnosticIdeviceState; Count = $state.DiagnosticIdeviceCount
        ExitCode = $state.DiagnosticIdeviceExitCode
    }
}
function Read-Host { param($Prompt); $state.Prompts++; $state.Answer }
function Write-Host { param($Object, $ForegroundColor); $state.Messages += [string]$Object }
function Invoke-BundledApplePowerShell {
    param($RelativePath, $ScriptArguments, $Elevated)
    $state.BundledCalls += [pscustomobject]@{
        RelativePath = $RelativePath; ScriptArguments = @($ScriptArguments); Elevated = [bool]$Elevated
    }
}

$appleCases = @(
    @{ Name='devices-check'; Run={ Check-BundledAppleDevices }; ExpectedPath='apple-devices-offline\install.ps1'; ExpectedArgs=@('-CheckOnly'); Elevated=$false; Prompts=0 },
    @{ Name='devices-install'; Run={ Install-BundledAppleDevices }; ExpectedPath='apple-devices-offline\install.ps1'; ExpectedArgs=@(); Elevated=$false; Prompts=1 },
    @{ Name='devices-install-declined'; Run={ Install-BundledAppleDevices }; Answer='N'; ExpectedPath=$null; ExpectedArgs=@(); Elevated=$false; Prompts=1 },
    @{ Name='driver-check'; Run={ Check-BundledAppleUsbDriver }; ExpectedPath='apple-usb-driver\install.ps1'; ExpectedArgs=@(); Elevated=$false; Prompts=0 },
    @{ Name='driver-install'; Run={ Install-AppleUsbDriver }; ExpectedPath='apple-usb-driver\install.ps1'; ExpectedArgs=@('-Install'); Elevated=$true; Prompts=1 },
    @{ Name='driver-install-declined'; Run={ Install-AppleUsbDriver }; Answer='N'; ExpectedPath=$null; ExpectedArgs=@(); Elevated=$false; Prompts=1 }
)
foreach ($case in $appleCases) {
    $state = @{
        Answer='Y'; AppleDevices=$false; BundledCalls=@(); Prompts=0; Messages=@()
        DiagnosticService=$false; DiagnosticServiceStatus='Running'; DiagnosticServiceStartMode=$null
        DiagnosticUsbAvailable=$true; DiagnosticUsbDevices=@(); DiagnosticUsbMuxReachable=$false
        DiagnosticIdeviceState='Ok'; DiagnosticIdeviceCount=0; DiagnosticIdeviceExitCode=0
    }
    if ($case.ContainsKey('Answer')) { $state.Answer = $case.Answer }
    try { & $case.Run } catch { throw "$($case.Name): $($_.Exception.Message)" }
    if ($state.Prompts -ne $case.Prompts) { throw "$($case.Name): unexpected confirmation count" }
    if (-not $case.ExpectedPath) {
        if ($state.BundledCalls.Count) { throw "$($case.Name): cancelled flow invoked Apple component" }
        continue
    }
    if ($state.BundledCalls.Count -ne 1) { throw "$($case.Name): expected one Apple component invocation" }
    $call = $state.BundledCalls[0]
    if ($call.RelativePath -ne $case.ExpectedPath -or ($call.ScriptArguments -join '|') -ne ($case.ExpectedArgs -join '|') -or $call.Elevated -ne $case.Elevated) {
        throw "$($case.Name): Apple component invocation mismatch"
    }
}

$diagnosticCases = @(
    @{
        Name='no-device-support'; AppleDevices=$false; DiagnosticService=$false
        DiagnosticUsbAvailable=$true; DiagnosticUsbDevices=@(); DiagnosticUsbMuxReachable=$false
        DiagnosticIdeviceState='Ok'; DiagnosticIdeviceCount=0; DiagnosticIdeviceExitCode=0
        Expected=@('未发现 Apple Devices 或传统 AMDS 服务', '未发现 Apple/iPhone USB 设备', '当前未枚举到 USB 设备')
    },
    @{
        Name='traditional-service-and-phone'; AppleDevices=$false; DiagnosticService=$true
        DiagnosticServiceStatus='Running'; DiagnosticServiceStartMode='Auto'
        DiagnosticUsbAvailable=$true; DiagnosticUsbDevices=@([pscustomobject]@{
            Name='Apple USB Multiplexor'; Status='OK'; DriverVersion='538.0.0.0'; ProblemCode='0'
        }); DiagnosticUsbMuxReachable=$true
        DiagnosticIdeviceState='Ok'; DiagnosticIdeviceCount=1; DiagnosticIdeviceExitCode=0
        Expected=@('启动类型 Auto', 'usbmux 端口可连接', 'Apple USB Multiplexor', '枚举到 1 台 USB 设备')
    },
    @{
        Name='apple-devices-and-tool-failure'; AppleDevices=$true; DiagnosticService=$false
        DiagnosticUsbAvailable=$false; DiagnosticUsbDevices=@(); DiagnosticUsbMuxReachable=$false
        DiagnosticIdeviceState='Failed'; DiagnosticIdeviceCount=0; DiagnosticIdeviceExitCode=3
        Expected=@('Apple Devices 可使用独立进程托管', '无法读取 Windows PnP USB 状态', '退出码 3')
    }
)
foreach ($case in $diagnosticCases) {
    $state = @{
        Answer='Y'; AppleDevices=$false; BundledCalls=@(); Prompts=0; Messages=@()
        DiagnosticService=$false; DiagnosticServiceStatus='Running'; DiagnosticServiceStartMode=$null
        DiagnosticUsbAvailable=$true; DiagnosticUsbDevices=@(); DiagnosticUsbMuxReachable=$false
        DiagnosticIdeviceState='Ok'; DiagnosticIdeviceCount=0; DiagnosticIdeviceExitCode=0
    }
    foreach ($key in $case.Keys) {
        if ($key -notin @('Name', 'Expected')) { $state[$key] = $case[$key] }
    }
    try { Show-AppleConnectionDiagnostics } catch { throw "$($case.Name): $($_.Exception.Message)" }
    $messages = $state.Messages -join "`n"
    foreach ($expected in $case.Expected) {
        if ($messages -notmatch [regex]::Escape($expected)) { throw "$($case.Name): missing $expected" }
    }
    if ($state.BundledCalls.Count -or $state.Prompts) { throw "$($case.Name): diagnostic must not change the system or prompt" }
}
[Console]::WriteLine("WINDOWS_SETUP_FLOW_OK apple_cases=$($appleCases.Count) diagnostic_cases=$($diagnosticCases.Count)")
