# Apple Devices 离线安装文件与验证

已准备 Apple Devices **1.1540.24087.0 x64** 及两个必需的微软运行库。2026-09-11 在开发机完成本地文件安装、Apple Devices 启动和真实 iPhone 媒体读取。由于尚未验证全新、完全断网的 Windows 10 环境，先作为**预发布验证包**提供。

## 下载与使用

从 [离线包 Release](https://github.com/weichuangxin420/iphone-media-desktop/releases/tag/apple-devices-offline-1.1540.24087.0) 下载 ZIP 和同名 `.sha256` 文件，完整解压后：

1. 双击“检查离线包.cmd”，检查系统要求、文件大小、SHA-256 和原始数字签名。
2. 双击“安装AppleDevices.cmd”，为当前 Windows 用户安装主包和缺失的依赖；已有正常的同版本或更新版本时跳过安装。
3. 从开始菜单打开“Apple 设备”，完成 Apple 首次设置，连接、解锁并信任 iPhone。
4. 打开 Phone Media 应用，确认最近媒体、真实缩略图和高清图片都能读取。

安装助手不下载文件，不需要 Python、WinGet 或手机端 App。Windows 的证书检查、应用授权和 Apple 首次设置仍可能使用网络；有本地安装文件不能证明首次使用全过程都可断网完成。

日志默认位于 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\`：安装写入 `apple-devices-offline-install.log`，检查写入 `apple-devices-offline-check.log`，各保留一份 `.1`；不可写时回退到系统 TEMP。可用 `PHONE_MEDIA_LOG_DIR` 指定目录。日志不自动上传。

## 系统与文件要求

最低系统版本来自原始主包 `AppxManifest.xml`：**Windows 10 22H2 / 19045 或更新的桌面系统，x64**。Win10 LTSC 2021 / 19044、更老 Win10、32 位和 ARM64 不适用。不能通过修改清单绕过版本要求，否则会破坏原始签名。

| 原始组件 | 版本 | 大小（字节） |
| --- | --- | ---: |
| AppleInc.AppleDevices MSIXBundle | 1.1540.24087.0 | 251,368,737 |
| Microsoft.VCLibs.140.00.UWPDesktop x64 | 14.0.33728.0 | 6,757,465 |
| Microsoft.VCLibs.140.00 x64 | 14.0.33519.0 | 896,581 |

主包及两个依赖来自微软 Delivery CDN，保留原始内容和数字签名。主包使用 Microsoft Store 的 Apple 发布者标识 `CN=5BD5593D-A41B-4F89-884E-B4F3E0FBAA75`；两个依赖由 Microsoft Corporation 签名。不能套用 iTunes EXE 的 Apple Inc. 证书名称检查 MSIXBundle。

完整哈希、来源主机和微软更新 ID 见 [package-manifest.json](../packaging/windows/apple-devices-offline/package-manifest.json)。ZIP 外层校验值随 Release 提供；安装助手同时验证内部三个文件的哈希和发布者。

## 实际覆盖范围

| 检查 | 2026-09-11 结果 |
| --- | --- |
| 三个文件的大小、哈希、Authenticode | 全部通过 |
| 主包和依赖身份、架构、版本、最低系统版本 | 原始清单一致，包含全部两个 PackageDependency |
| Windows PowerShell 5.1、中文带空格解压路径 | 实际安装退出码 0，应用包状态 Ok |
| Apple Devices 启动 | 完成许可步骤并进入主界面，识别真实 iPhone |
| 连接宿主 | 27015 由本次 Apple Devices 内的 AppleMobileDeviceProcess 托管 |
| AFC 最近媒体 | 连续 3 次返回 100 项（80 图、20 视频），耗时约 1.95 / 0.02 / 0.02 秒 |
| 实际文件读取 | 使用新临时磁盘缓存；480×480 缩略图、1,622,561 字节照片下载、大小校验和 3024×4032 解码通过 |
| 本应用常规启动入口 | 0.6.10 显示 100 项、30 个驻留缩略图，RSS 约 82 MiB，2 个线程，UI 队列 0；退出码 0、EXIT_OK，无应用 Python 进程残留 |
| 损坏包防护 | 原始文件通过；缺文件、错误哈希、哈希匹配但签名无效、未知文件名均拒绝，检查模式不安装 |

验证宿主是 **Windows 11 Pro x64 / 26200**，安装前 Apple Devices 不在当前用户注册，已有 VCLibs、Apple USB 驱动和手机配对记录，系统保持联网。不能将这次结果当作全新 Win10、缺驱动系统或完全断网首次安装通过；也未验证视频播放、剪贴板写入、热拔插、备份或手机系统更新。

安装前存在 iTunes 的传统 AMDS 19.4.0.10；Apple Devices 启动后该服务不再注册，连接由其自带进程接管。安装助手本身不卸载组件，但 Apple 官方首次设置可能调整旧 iTunes 组件；不要假定两套服务会始终共存。当前已保留安装后的 Apple Devices。

原始安装/运行日志仅留在开发机忽略的 `dist/windows/validation/`，不发布含手机信息或媒体内容的日志、截图和缓存。

## 构建与回归

辅助脚本及清单在 `packaging/windows/apple-devices-offline/`；原始二进制不进入 Git。将清单对应的三个原始文件放入 `dist/windows/apple-devices-offline-x64/`，运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_apple_devices_offline.ps1
python -m unittest discover -s tests -p test_apple_devices_offline.py -v
```

可通过 `-SourceDirectory` 指定已有文件目录、`-OutputDirectory` 指定输出目录；测试使用环境变量 `APPLE_DEVICES_TEST_PAYLOAD` 指定原始文件。构建在短暂存目录中组装，强制 PowerShell UTF-8 BOM、CMD CRLF，调用同一只读校验入口后生成 ZIP 和 SHA-256，不安装任何组件。测试也只运行 `-CheckOnly`，不对手机或系统组件做写入。

回归发现从 Python 等程序继承 PowerShell 7 的 `PSModulePath` 时，Windows PowerShell 5.1 可能误加载新版模块，使 `Get-FileHash` 无法使用。助手已改为显式加载当前 PowerShell 自带的 Utility/Security 模块；含中文路径的实际回归通过。

## 目标电脑失败时

- 系统低于 19045：此包不可用，可按 [iTunes/AMDS 验证与恢复方案](windows-itunes-validation.md) 使用适合该系统的官方设备支持路径。
- 哈希不符或缺文件：重新下载或复制、完整解压；签名失败则检查系统时间、证书和文件来源。
- AppX 安装失败：保留安装日志中的 HRESULT / Activity ID，按 [微软 AppX 部署排错](https://learn.microsoft.com/en-us/windows/win32/appxpkg/troubleshooting) 查看详细原因；已有包状态异常时先在 Windows 应用设置中修复。
- 应用能装但无法连接：检查 USB 驱动绑定、解锁与信任；只有看到设备并成功读取真实媒体才完成连接验收。
- 缺少 Apple USB 驱动时，可按需使用 [538.0.0.0 x64 原始驱动备份](apple-usb-driver-export.md)，它与 Apple Devices 应用包分开下载；目标 Win10 的首次驱动安装仍需实机验证。
- 需要许可证、联网授权或组织策略许可：此集合未附带组织离线许可证，按系统/组织的正常流程处理。微软 [WinGet download](https://learn.microsoft.com/en-us/windows/package-manager/winget/download) 的 Store 离线分发支持许可证获取，本机该流程要求 Microsoft Entra 工作账号；不删除或绕过授权检查。

官方产品入口：[Apple Devices](https://apps.microsoft.com/detail/9NP83LWLPZ9K)；本地安装机制：[Add-AppxPackage](https://learn.microsoft.com/en-us/powershell/module/appx/add-appxpackage)。
