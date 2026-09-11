# Windows 部署与依赖

目标为 Windows 10/11 x64 桌面环境。最简交付是一个便携 ZIP，iPhone 用户再安装一次 Apple 官方设备支持；应用不要求手机安装 App。当前版本为 0.6.10。

## 普通用户

1. 把 ZIP 完整解压到可写文件夹，例如 `D:\Apps\PhoneMediaDesktop`，不要在压缩软件里直接运行。
2. iPhone 用户双击“首次使用.cmd”：已有 Apple Devices 或 iTunes 时直接复用；否则选择 2 打开 Microsoft Store，安装 Apple Devices。
3. 打开一次 Apple Devices，插入并解锁 iPhone，在手机上确认“信任此电脑”。
4. 双击“启动应用.cmd”。不必配置环境变量或安装 Python。

推荐用 [Apple Devices 官方商店页面](https://apps.microsoft.com/detail/9np83lwlpz9k)。这是 [Apple 官方安装文档](https://support.apple.com/zh-cn/guide/devices-windows/mchl5ded2763/windows)提供的渠道。只读管理本地媒体无需 Apple Music、Apple TV 或手机端 App。

“检查依赖.cmd”会检查包内依赖和界面能否启动，并报告 USB 设备数量、ADB 授权状态；不会输出完整手机 ID，也不会请求文字后端。未插入手机时显示 0 台是正常情况。真正可用还需手机信任授权及 AFC/DCIM 媒体读取成功。

## 启动失败与日志（0.6.10 起）

双击启动经 `launch_windows.ps1` 调用包内 Python，再由 `launch_app.py` 在导入 Tk/Pillow 等组件前初始化日志。Python、Tk 的外部环境变量不会覆盖包内运行时。诊断入口使用同一条启动链路，保留真实退出码；启动失败会显示日志目录。

默认日志目录为 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\`，也可设置 `PHONE_MEDIA_LOG_DIR`；不可写时回退到 `%TEMP%\PhoneMediaDesktop\Logs\`。

- `launcher.log`：缺少包文件、Windows 版本、Python 启动失败和退出码，达到 1 MiB 时保留上一份。
- `startup.log`：Python/应用/Tk 版本、`APP_IMPORTED`、`UI_READY`、`EXIT_OK`，以及启动异常堆栈。单文件最多约 1 MiB，保留两份历史日志，单次输出最多 8 KiB。
- `bootstrap-stderr.log` / `bootstrap-stdout.log`：Python 启动前的输出，每次启动保留上一份；Python 启动后常规输出进入有界的 `startup.log`。
- `startup-native.log`：原生崩溃时的 Python 调用栈，每次启动重建。

运行期间的未捕获异常只记异常类型、错误码和代码栈，不附带可能包含手机 ID、媒体名或文字内容的异常消息。日志只保存在电脑本地，不自动上传。报告启动失败时优先提供 `launcher.log`、`startup.log`、`bootstrap-stderr.log`；它们也能区分“Python 没运行起来”和“界面初始化失败”。

本轮审查已复现并修复 PowerShell 5.1 对无 BOM 中文构建脚本的误读，以及完整包长临时目录引发的 Copy-Item 失败。跨平台构建统一生成 CRLF 批处理和 UTF-8 BOM PowerShell 文件。构建会实际调用用户启动链路做 smoke 检查，避免只验证 `python app.py` 而遗漏启动器。

回归测试可运行：

```powershell
$env:PHONE_MEDIA_TEST_PACKAGE = (Resolve-Path dist/windows/phone-media-desktop-windows-x64-0.6.10-iphone-full).Path
python -m unittest discover -s tests -p test_windows_startup.py -v
```

当前开发机是 Windows 11，已使用系统 Windows PowerShell 5.1 验证兼容路径；故障 Windows 10 电脑尚未提供异常日志，不能据此认定其具体失败原因已经确认。

## 无商店或需要提前准备安装包

若希望使用 Apple Devices，可下载 [Apple Devices 离线安装验证包](apple-devices-offline.md)，包含原始应用和两个微软运行库，要求 Windows 10 22H2 / 19045 或更新的 x64 系统。本机 Windows 11 已通过实际安装、启动与真实 iPhone 媒体读取；全新、完全断网的 Windows 10 首次安装尚未验证。

在“首次使用.cmd”选择 3，会准备完整的 `iTunes64Setup.exe`：标准包从 [Apple 官方 iTunes x64 下载入口](https://www.apple.com/itunes/download/win64)获取，文件名带 `-iphone-full` 的完整包直接复用 `installers/` 内置文件。两种方式都会在 Windows 校验 Apple Inc. 数字签名；只准备文件，不静默安装、不拆包、不重打包驱动。

开发者可在项目根目录提前准备：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging/windows/setup_windows.ps1 -Action DownloadAppleInstaller -InstallerDirectory dist/windows/apple-dependencies
```

准备好的 EXE 可以拷贝到目标电脑，双击后按 Apple 安装向导操作；系统可能要求管理员权限或重启。Apple 安装包单独存放，避免所有 Android 用户都额外下载约 200 MB。已安装 Apple Devices 的电脑不需要再安装 iTunes。

下载助手要求 Authenticode 状态为 `Valid`、签名发布者为 Apple Inc.，并生成 `apple-installer.json`，记录版本、大小、SHA-256、官方来源和验证时间。下载失败或签名无效时不会生成最终 EXE；已有文件会重新验证签名。官方入口会随 Apple 发布更新变化，不把旧版哈希永久固定为最新版本。离线复制后可对照该 JSON 校验文件：

```powershell
Get-FileHash .\iTunes64Setup.exe -Algorithm SHA256
Get-AuthenticodeSignature .\iTunes64Setup.exe
```

不把 Apple 安装程序提交到 Git，也不将独立剥离的 Apple MSI/DLL 当作自制驱动包分发。Apple Devices 的商店安装和完整官方 iTunes 安装都是系统依赖路径；便携 ZIP 不能完成系统驱动注册。

## 哪些依赖已经包含

| 组件 | 便携包 | 用户需要做什么 |
| --- | --- | --- |
| Python、Tk、拖放组件 | 内置 | 无需系统 Python/pip |
| Pillow、HEIC 解码、OpenCV | 内置 | 无需另装图片/视频插件 |
| FFmpeg、ffplay | 内置 | 支持视频封面与音频 |
| Android ADB | 内置 | 开启 USB 调试并授权；必要时安装手机厂商 USB 驱动 |
| libimobiledevice 与关联 DLL | 内置 | 无需自行查找 DLL |
| Apple 系统 USB 支持 | 系统安装 | 首选 Apple Devices；无商店时完整官方 iTunes |
| HarmonyOS HDC | 未内置 | 安装 DevEco Studio/HarmonyOS SDK，或设置 `PHONE_MEDIA_HDC` |

旧版 `py-scrcpy-sdk` 和镜像工作进程已随远程 0.6.8 移除；Android 保留最近媒体、按需截图与 APK 安装。

## Apple 连接排错

使用 Apple Devices 或 iTunes 的电脑，可先检查对应应用能否看到手机；仅安装 AMDS 的电脑可通过本应用继续检查，不要求安装商店应用。手机解锁和信任授权、数据线、USB 端口都可能影响发现结果，参见 [Apple 官方连接排错](https://support.apple.com/zh-cn/108643)。

传统 iTunes 使用 `Apple Mobile Device Service`，可按 [Apple 官方 AMDS 排错](https://support.apple.com/zh-cn/102347)检查服务。商店 Apple Devices 可使用独立进程托管，未发现这个传统服务名不等于缺少驱动；本应用的助手会识别商店应用，不会因此提示重复安装。

包内 `bin\idevice_id.exe -l` 可检查 USB 可见设备。它能运行但输出为空只说明目前没有可见设备，不能单独证明驱动有问题；能列出设备也不等于已获得 AFC 相册读取权限。

设备支持组件缺失、AMDS 反复停止、USB 驱动绑定异常、更新后失效、信任授权失效以及安装失败的处理步骤，见 [组件失效恢复方案](windows-itunes-validation.md#组件失效时的恢复方案)。每种方案均列出检查方法、恢复步骤与验收条件，按实际故障执行。

## 开发者构建

在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1
```

默认生成不含 Apple 安装程序的标准包。需要生成 iPhone 完整版时增加开关：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1 -IncludeAppleInstaller
```

脚本下载可搬移的 Python/Tk 运行时、Windows Python 依赖、官方 Android Platform Tools、FFmpeg 和 MSYS2 的 libimobiledevice 运行库，并保留相关许可证。无需预先安装 Python、Git Bash、MSYS2 或 Visual Studio。下载需要联网；运行应用与读取媒体无需联网。只有主动使用“传输文字”会访问后端。

构建产物和下载缓存放在 `dist/windows/`，不提交 Git。标准包名为 `phone-media-desktop-windows-x64-<版本>.zip`，iPhone 完整版增加 `-iphone-full` 后缀并包含未经改写的 Apple 官方完整安装程序。最终便携包版本读取 `app.py` 的 `APP_VERSION`，在 Windows 上完成模块、DLL 和 smoke 检查后再生成 ZIP。不要仅凭构建成功就宣称真机验证成功。

当前 Windows 修复保留了 HEIC 解码注册、64 位剪贴板指针声明和隐藏后台命令窗口，并修复新版“传输文字”按钮使用 macOS 光标导致的 Windows 启动异常。具体本轮验证结果见 `AGENTS.md` 的 Windows 交接记录。

## 本次交付验证（2026-09-07）

- `0.6.10` 完整包：`dist/windows/phone-media-desktop-windows-x64-0.6.10-iphone-full.zip`，约 364.7 MiB，内置 Apple 官方 iTunes 安装程序。
- ZIP SHA-256：`e95afa2f98c7159c720ae8c7fafdc49a220d2e9892eadd87b315e5765f379a9e`。
- Windows PowerShell 5.1 原生构建、包内模块/DLL 检查、迁移后的实际启动入口检查、ZIP CRC 校验均通过。最终 ZIP 解压到中文带空格路径后，8 项启动回归和依赖诊断通过。
- 验证宿主为 Windows 11，当前无 USB 手机；故障 Windows 10 机器尚未提供日志，因此尚不能确认该机器的具体失败原因或宣称 Win10 实机验证通过。

## 上次交付验证（2026-09-06）

- 应用 ZIP：`dist/windows/phone-media-desktop-windows-x64-0.6.9.zip`，约 166.2 MiB；旁边的同名目录可直接运行，`.zip.sha256` 保存校验值。
- iPhone 完整 ZIP：`dist/windows/phone-media-desktop-windows-x64-0.6.9-iphone-full.zip`，约 364.5 MiB，内置 Apple 官方完整 `iTunes64Setup.exe`；ZIP SHA-256 为 `0eeb078eba20ba0b113995b6f05b86a88a1a01545dd82080f2dcaff23d15ba50`。
- Apple 离线安装包：`dist/windows/apple-dependencies/iTunes64Setup.exe`，版本 12.13.10.3，约 198.4 MiB；已验证有效 Apple Inc. 签名，旁边的 JSON 保存来源和 SHA-256。
- 已通过实际 Windows PowerShell 5.1 构建、包内模块和 DLL 检查、迁移后的 Smoke、ZIP 完整性检查，以及中文/空格路径解压后的依赖诊断与 `pythonw.exe` 短时运行退出。无设备状态下三次 RSS 采样约 56.6 MiB，退出后无应用进程残留。
- 本机已有 Apple Devices，因此未重复安装 iTunes；当前未发现 USB 手机，真机媒体读取、预览和复制仍需接上并信任手机后验证。
