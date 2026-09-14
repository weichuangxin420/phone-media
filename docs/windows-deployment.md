# Windows 部署与依赖

目标为 Windows 10/11 x64 桌面环境。最简交付是一个便携 ZIP；需要离线安装 Apple 组件时使用 Apple Devices 完整包。应用不要求手机安装 App。当前版本为 0.6.13。

## 普通用户

1. 把 ZIP 完整解压到可写文件夹，例如 `D:\Apps\PhoneMediaDesktop`，不要在压缩软件里直接运行。
2. iPhone 用户使用 `-apple-devices-full` 完整包时，双击“首次使用.cmd”，选择 **2** 检查包内 Apple Devices 文件，再选 **3** 安装 Apple Devices。它为当前用户安装 Apple Devices 与缺失的微软依赖，不安装 iTunes。
3. 插入并解锁 iPhone，在手机上确认“信任此电脑”。
4. 双击“启动应用.cmd”。不必配置环境变量或安装 Python。

完整包还附带 Apple USB 538.0.0.0 原始驱动备份。仅当 USB 驱动缺失或异常时，先选 **4** 做只读校验，再选 **5** 安装/修复；此步骤会要求管理员权限。它不卸载、强制降级或安装网络共享驱动，Windows 自行决定最终绑定的版本。Apple Devices 也可从 [Microsoft Store](https://apps.microsoft.com/detail/9np83lwlpz9k) 安装。

“检查依赖.cmd”会检查包内依赖和界面能否启动，并报告 USB 设备数量、ADB 授权状态；不会输出完整手机 ID，也不会请求文字后端。未插入手机时显示 0 台是正常情况。真正可用还需手机信任授权及 AFC/DCIM 媒体读取成功。

## 启动失败与日志（0.6.10 起）

双击启动经 `launch_windows.ps1` 调用包内 Python，再由 `launch_app.py` 在导入 Tk/Pillow 等组件前初始化日志。Python、Tk 的外部环境变量不会覆盖包内运行时。诊断入口使用同一条启动链路，保留真实退出码；启动失败会显示日志目录。

默认日志目录为 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\`，也可设置 `PHONE_MEDIA_LOG_DIR`；不可写时回退到 `%TEMP%\PhoneMediaDesktop\Logs\`。

- `launcher.log`：缺少包文件、Windows 版本、Python 启动失败和退出码，达到 1 MiB 时保留上一份。
- `startup.log`：Python/应用/Tk 版本、`APP_IMPORTED`、`UI_READY`、`EXIT_OK`，以及启动异常堆栈。单文件最多约 1 MiB，保留两份历史日志，单次输出最多 8 KiB。
- `bootstrap-stderr.log` / `bootstrap-stdout.log`：Python 启动前的输出，每次启动保留上一份；Python 启动后常规输出进入有界的 `startup.log`。
- `startup-native.log`：原生崩溃时的 Python 调用栈，每次启动重建。

运行期间的未捕获异常只记异常类型、错误码和代码栈，不附带可能包含手机 ID、媒体名或文字内容的异常消息。日志只保存在电脑本地，不自动上传。报告启动失败时优先提供 `launcher.log`、`startup.log`、`bootstrap-stderr.log`；它们也能区分“Python 没运行起来”和“界面初始化失败”。

`0.6.10` 已修复 PowerShell 5.1 对无 BOM 中文构建脚本的误读，以及完整包长临时目录引发的 Copy-Item 失败。跨平台构建统一生成 CRLF 批处理和 UTF-8 BOM PowerShell 文件。Windows 原生构建会实际调用用户启动链路做 smoke 检查，避免只验证 `python app.py` 而遗漏启动器。

`0.6.11` 修复 macOS/Linux 交叉构建的 HEIC DLL 安装位置。用户提供的启动日志显示 Python 正常启动，在注册 HEIC 解码时 `_pi_heif` 报 DLL 加载失败；旧跨平台脚本直接解压 wheel，把 5 个依赖 DLL 留在 `.data/platlib`，没有安装到扩展模块旁边。新脚本改用 pip 的 Windows 目标安装规则，并逐文件校验安装位置与 SHA-256。“检查依赖.cmd”和 Windows 原生构建也会真正注册 HEIC 解码，避免只导入 Python 包却漏掉原生依赖错误。

遇到上述 `_pi_heif` 错误，请把 `0.6.11` 完整包解压到新文件夹后运行“启动应用.cmd”，不要覆盖旧目录；无需为这个 DLL 路径问题重装 Apple 驱动或安装额外 HEIC 插件。

回归测试可运行：

```powershell
$env:PHONE_MEDIA_TEST_PACKAGE = (Resolve-Path dist/windows/phone-media-desktop-windows-x64-0.6.13-apple-devices-full).Path
python -m unittest discover -s tests -p test_windows_startup.py -v
```

跨平台 wheel 回归可执行 `python3 -m unittest discover -s tests -p test_windows_wheels.py -v`，覆盖原始解压错误目录、真实 pip 安装、DLL 缺失/损坏和 RECORD 重写。当前修复宿主为 macOS，这些检查不执行 Windows 原生 DLL；仍需在目标 Windows 运行依赖检查和启动入口。

## Apple Devices 离线完整包

`phone-media-desktop-windows-x64-<版本>-apple-devices-full.zip` 不再包含 `iTunes64Setup.exe`。它在根目录提供四个入口，并在子目录保留各组件的原始文件和清单：

- `检查AppleDevices离线包.cmd`：只校验系统版本、3 个原始安装文件的大小、SHA-256 与数字签名；
- `安装AppleDevices.cmd`：为当前用户安装 Apple Devices 和缺失依赖，不需要管理员权限；
- `检查USB驱动包.cmd`：只校验 Apple USB 538.0.0.0 的 5 个原始文件和 CAT 签名；
- `安装USB驱动.cmd`：仅在 USB 驱动异常时，以管理员身份运行，调用 `pnputil /add-driver ... /install`。

Apple Devices 要求 Windows 10 22H2 / 19045 或更新的 x64 系统；USB 驱动入口最低为 Windows 10 1607 / 14393 x64。离线文件不等于 Apple 的首次授权、证书检查或组织策略全过程都无需网络。所有安装入口先做哈希和签名校验，失败时不会继续安装。`259` 表示 Windows 未立刻匹配设备或已选择更适合的驱动，不代表文件损坏；若 `87` 同时确认至少一项设备已绑定或为最新版，助手会提示“部分完成”。重新插拔、解锁和信任后通过菜单 **6** 诊断。

Apple Devices 原始 MSIX 与微软依赖、以及 USB 驱动原件都不提交 Git。构建时从忽略的 `dist/windows/apple-devices-offline-x64/` 和 `dist/windows/apple-usb-driver-x64-538.0.0.0/driver/` 读取，逐文件核验固定 SHA-256 后复制进完整包。

## 哪些依赖已经包含

| 组件 | 便携包 | 用户需要做什么 |
| --- | --- | --- |
| Python、Tk、拖放组件 | 内置 | 无需系统 Python/pip |
| Pillow、HEIC 解码、OpenCV | 内置 | 无需另装图片/视频插件 |
| FFmpeg、ffplay | 内置 | 支持视频封面与音频 |
| Android ADB | 内置 | 开启 USB 调试并授权；必要时安装手机厂商 USB 驱动 |
| libimobiledevice 与关联 DLL | 内置 | 无需自行查找 DLL |
| Apple 系统设备支持 | Apple Devices 完整包或系统已有组件 | 完整包菜单 2/3 安装 Apple Devices；USB 异常时才用 4/5 |
| HarmonyOS HDC | 未内置 | 安装 DevEco Studio/HarmonyOS SDK，或设置 `PHONE_MEDIA_HDC` |

旧版 `py-scrcpy-sdk` 和镜像工作进程已随远程 0.6.8 移除；Android 保留最近媒体、按需截图与 APK 安装。

## Apple 连接排错

使用 Apple Devices 的电脑可先检查对应应用能否看到手机；仅安装 AMDS 的电脑可通过本应用继续检查，不要求安装商店应用。手机解锁和信任授权、数据线、USB 端口都可能影响发现结果，参见 [Apple 官方连接排错](https://support.apple.com/zh-cn/108643)。

传统 AMDS 使用 `Apple Mobile Device Service`，可按 [Apple 官方 AMDS 排错](https://support.apple.com/zh-cn/102347)检查服务。商店 Apple Devices 可使用独立进程托管，未发现这个传统服务名不等于缺少驱动；本应用的助手会识别商店应用。

包内 `bin\idevice_id.exe -l` 可检查 USB 可见设备。它能运行但输出为空只说明目前没有可见设备，不能单独证明驱动有问题；能列出设备也不等于已获得 AFC 相册读取权限。

设备支持组件缺失、AMDS 反复停止、USB 驱动绑定异常、更新后失效、信任授权失效以及安装失败的处理步骤，见 [组件失效恢复方案](windows-itunes-validation.md#组件失效时的恢复方案)。每种方案均列出检查方法、恢复步骤与验收条件，按实际故障执行。

便携包的“首次使用.cmd”选项 **6** 是同一流程的只读诊断入口：它只显示传统 AMDS 服务和本机 usbmux 端口、当前 Apple/iPhone USB 设备状态/驱动版本，以及包内工具枚举的设备数量；不会输出设备 ID，也不会自动修复系统。选项 **5** 仅在用户输入 `Y` 并确认 UAC 后安装/修复 Apple USB 驱动。构建后的 ZIP 会在根目录附带 `iPhone连接排查.md`，供离线电脑按实际故障人工恢复。

## 开发者构建

在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1
```

默认生成不含 Apple 系统组件的标准包。需要生成 Apple Devices 离线完整版时增加开关：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1 -IncludeAppleSupport
```

脚本下载可搬移的 Python/Tk 运行时、Windows Python 依赖、官方 Android Platform Tools、FFmpeg 和 MSYS2 的 libimobiledevice 运行库，并保留相关许可证。无需预先安装 Python、Git Bash、MSYS2 或 Visual Studio。下载需要联网；运行应用与读取媒体无需联网。只有主动使用“传输文字”会访问后端。

构建产物和下载缓存放在 `dist/windows/`，不提交 Git。标准包名为 `phone-media-desktop-windows-x64-<版本>.zip`，Apple Devices 完整版增加 `-apple-devices-full` 后缀；`-IncludeAppleInstaller` 仍作为旧命令别名兼容，但新包不会再携带 iTunes。最终便携包版本读取 `app.py` 的 `APP_VERSION`，在 Windows 上完成模块、DLL 和 smoke 检查后再生成 ZIP。不要仅凭构建成功就宣称真机验证成功。

当前 Windows 修复保留了 HEIC 解码注册、64 位剪贴板指针声明和隐藏后台命令窗口，并修复新版“传输文字”按钮使用 macOS 光标导致的 Windows 启动异常。具体本轮验证结果见 `AGENTS.md` 的 Windows 交接记录。

## 本次交付验证（0.6.13，2026-09-11）

- Apple Devices 完整包：`dist/windows/phone-media-desktop-windows-x64-0.6.13-apple-devices-full.zip`，431,856,781 字节（约 411.8 MiB），SHA-256 为 `28bab7c9dc486a897e8620bd6c00fdac5987451aed64e1c417a483ecdfd5eb54`；同目录也提供 `.zip.sha256` 文件。
- 包内没有 iTunes 文件；3 个 Apple Devices 原始安装文件、5 个 Apple USB 538.0.0.0 驱动原件均按固定大小和 SHA-256 清单复核，根目录的四个检查/安装 CMD 已存在，ZIP CRC、脚本 BOM/CRLF 和中文文件名均通过。
- 本次 macOS 交叉构建在下载 MSYS2 时遭遇 TLS 连接中断，因此基于此前已校验的 0.6.11 完整包复制 Windows 运行时、iPhone DLL、ADB 与 FFmpeg，并逐目录做字节比对；随后替换 0.6.13 源码、当前启动/部署脚本和 Apple Devices 离线组件。新增 PnPUtil `87` 部分完成分支只记录绑定/最新版计数而不记录设备实例 ID。源码 26 项 Python 回归通过（15 项 Windows/PowerShell 用例因当前宿主跳过），语法和 Smoke 通过。
- 当前宿主不能执行 Windows DLL，也未在目标 Windows 实际运行此包；交付后仍需依次运行“检查依赖.cmd”“检查AppleDevices离线包.cmd”、安装 Apple Devices，并连接真机验证媒体读取。

## 历史 Windows 原生交付验证（0.6.10，2026-09-07）

- `0.6.10` 完整包：`dist/windows/phone-media-desktop-windows-x64-0.6.10-iphone-full.zip`，约 364.7 MiB，内置 Apple 官方 iTunes 安装程序。
- ZIP SHA-256：`e95afa2f98c7159c720ae8c7fafdc49a220d2e9892eadd87b315e5765f379a9e`。
- Windows PowerShell 5.1 原生构建、包内模块/DLL 检查、迁移后的实际启动入口检查、ZIP CRC 校验均通过。最终 ZIP 解压到中文带空格路径后，8 项启动回归和依赖诊断通过。
- 当时验证宿主为 Windows 11，无 USB 手机；这些结果仅适用于上述 SHA-256 的原生构建包，不适用于同版本的 macOS 交叉构建包，也不能代替用户故障机器的验证。

## 上次交付验证（2026-09-06）

- 应用 ZIP：`dist/windows/phone-media-desktop-windows-x64-0.6.9.zip`，约 166.2 MiB；旁边的同名目录可直接运行，`.zip.sha256` 保存校验值。
- iPhone 完整 ZIP：`dist/windows/phone-media-desktop-windows-x64-0.6.9-iphone-full.zip`，约 364.5 MiB，内置 Apple 官方完整 `iTunes64Setup.exe`；ZIP SHA-256 为 `0eeb078eba20ba0b113995b6f05b86a88a1a01545dd82080f2dcaff23d15ba50`。
- Apple 离线安装包：`dist/windows/apple-dependencies/iTunes64Setup.exe`，版本 12.13.10.3，约 198.4 MiB；已验证有效 Apple Inc. 签名，旁边的 JSON 保存来源和 SHA-256。
- 已通过实际 Windows PowerShell 5.1 构建、包内模块和 DLL 检查、迁移后的 Smoke、ZIP 完整性检查，以及中文/空格路径解压后的依赖诊断与 `pythonw.exe` 短时运行退出。无设备状态下三次 RSS 采样约 56.6 MiB，退出后无应用进程残留。
- 本机已有 Apple Devices，因此未重复安装 iTunes；当前未发现 USB 手机，真机媒体读取、预览和复制仍需接上并信任手机后验证。
