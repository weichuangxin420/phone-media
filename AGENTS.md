# AGENTS.md

## 沟通与文件规范

- 面向用户的说明、界面文案和项目文档优先使用简体中文。
- 文本文件统一按 UTF-8 读取和保存。
- 修改前先阅读本文件与 `README.md`，不要让实现、README 和本文件互相矛盾。
- 项目必须连接真实手机工作，不添加或回退到 mock、演示媒体、随机设备数据。

## 项目定位

这是一个基于 Python/Tkinter 的 Windows、macOS 桌面应用，用 USB 管理手机最近媒体：

- iPhone：通过 `libimobiledevice` 的 AFC/DCIM 通道读取照片和视频，不要求安装手机 App。
- Android：通过 ADB 查询 MediaStore、拉取媒体、获取当前屏幕截图并安装 APK，不要求安装手机 App；产品已移除屏幕镜像和控制。
- HarmonyOS：通过官方 HDC 和 Media Library/`mediatool` 读取照片与视频，不要求安装手机 App；产品已明确不做鸿蒙投屏或控制。
- 所有媒体处理均在本机完成，不上传媒体或文件名；只有用户主动使用“传输文字”功能时，才把输入文字和当前手机 ID 发送到指定后端。
- 当前重点是稳定读取、低内存、快速预览和多设备切换，不要为了视觉效果牺牲这些目标。

## 当前交接快照（2026-10-09）

### 代码与运行状态

- Windows 项目路径：`D:\Develop\CodeHome\iphone-media-desktop`；macOS 项目路径：`/Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop`。
- 当前代码版本：`0.6.15`，定义在 `app.py` 的 `APP_VERSION`；iPhone AFC 候选排序从文件名主体提取序号，避免 MP4/M4V 扩展名中的数字挤掉新视频，目录编号排序和 100 项/20 个视频优先名额保持不变。Windows 便携包现包含启动必需的 `wpd_backend.py`，构建前检查 WPD 助手文件；WPD 列表缓存仅保存持久 ID 并设定容量上限，快速/完整扫描恢复批量缩略图，长扫描完成后至少间隔 15 秒再刷新。未接入应用的旧 macOS ImageCaptureCore 助手已删除。此前 Windows 分阶段启动日志、Python/Tcl 环境隔离、PowerShell 5.1 编码、64 位剪贴板及 HEIC wheel 重定位修复继续保留；Android 镜像和工作进程继续保持删除。
- 此目录已初始化 Git，远程仓库为 `weichuangxin420/iphone-media-desktop`，默认分支为 `main`；修改时仍需保留用户已有改动，并保持改动小而可验证。
- 上次 macOS 交接中的实例由用户图形会话中的临时 LaunchAgent 后台托管，任务标签为 `com.phone-media-desktop`；当前 Windows 调试未检查远端 macOS 运行状态。它没有配置 KeepAlive，关闭应用后不应自动重启。
- 检查后台实例：`launchctl print gui/$(id -u)/com.phone-media-desktop`。
- 停止后台实例：`launchctl remove com.phone-media-desktop`。重新提交前先检查并移除旧标签，禁止同时启动两个实例争抢 AFC/ADB 连接。
- 当前后台启动方式为：

```bash
launchctl submit \
  -l com.phone-media-desktop \
  -o "$HOME/Library/Logs/PhoneMediaDesktop/app.log" \
  -e "$HOME/Library/Logs/PhoneMediaDesktop/app.log" \
  -- /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
  /Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop/app.py
```

- 应用输出日志：`~/Library/Logs/PhoneMediaDesktop/app.log`；结构化内存日志：`~/Library/Logs/PhoneMediaDesktop/memory.jsonl`。
- Windows 便携包通过 `scripts/build_windows_portable.ps1` 在 Windows 原生构建，版本从 `app.py` 读取，输出到 `dist/windows/`。仅构建成功不代表已通过真机验证，交付时必须列出实际覆盖情况。

### Windows 部署与依赖

- 2026-09-11 按用户要求通过 `pnputil /export-driver oem42.inf` 导出本机 Apple USB 538.0.0.0 x64 的完整原始包，五个文件与 DriverStore 哈希一致、微软硬件兼容性 CAT 签名 Valid。原始二进制仅放 `dist/windows/` 和独立 Release，辅助入口与固定清单位于 `packaging/windows/apple-usb-driver/`，详情见 `docs/apple-usb-driver-export.md`。导出时无连接手机，本轮只验证备份、签名、CRC 和缺文件/篡改拒绝；未重新安装驱动或做全新 Win10 驱动安装测试。此驱动此前配合 AMDS 和 Apple Devices 均已通过真机读取。只读校验不修改系统；显式安装入口用 PnPUtil，由 Windows 排名决定绑定，不强制降级、不自动重启；不分发无关 Ethernet 驱动、系统文件或配对记录。

- 2026-09-11 已从本地原始 MSIXBundle 安装并保留 Apple Devices 1.1540.24087.0，包状态 Ok，正常启动并识别真实 iPhone。随后传统 AMDS 服务不再注册，27015 由 Apple Devices 内的 AppleMobileDeviceProcess 托管。AFC 连续三次返回 100 项（80 图/20 视频），新临时缓存中的缩略图和 1,622,561 字节高清照片下载、大小校验、解码通过。0.6.10 普通启动链路显示 100 项、30 个驻留缩略图，RSS 约 82 MiB、2 个线程、UI 队列 0，退出码 0，无文字请求。未做剪贴板、视频播放或热拔插测试。
- Apple Devices 离线助手和固定清单位于 `packaging/windows/apple-devices-offline/`，构建为 `scripts/build_apple_devices_offline.ps1`；二进制放忽略的 `dist/windows/`，通过独立预发布 Release 交付。`0.6.13` 的 `-apple-devices-full` 主包也会从该目录复制经固定 SHA-256 校验的原始 MSIX 和微软依赖，并同时放入 Apple USB 538 驱动与四个根目录快捷入口；不再内置 iTunes。主包要求 Windows 10 22H2 / 19045 或更新 x64 系统；本机 Windows 11 / 26200 已有 VCLibs、USB 驱动和配对记录且保持联网，不能宣称全新或完全断网 Win10 首装通过。详情见 `docs/apple-devices-offline.md`。
- 离线助手只从本地安装并逐文件验证 SHA-256 和原始签名，检查与安装日志分开；回归覆盖缺文件、错误哈希、无效签名、未知文件名及继承 PowerShell 7 模块路径的中文路径环境。助手不卸载组件，但 Apple 官方首次设置可能调整旧 iTunes 组件，不保证传统 AMDS 与 Apple Devices 始终共存。

- `docs/windows-itunes-validation.md` 的“组件失效时的恢复方案”包含设备支持缺失、服务失效、USB 驱动异常/回退、信任失效、应用读取失败和安装失败七类排查。它们是按需人工恢复步骤，不代表已制造并通过全部故障测试；普通启动和依赖检查不得自动卸载组件、重装驱动、重置授权或重启电脑。

- 2026-09-09 用户明确要求卸载本机 Apple Devices 验证 iTunes 路径：已卸载当前用户的 Apple Devices；从已验签官方 iTunes 本地解压并安装 Apple Mobile Device Support 19.4.0.10，MSI 退出码 0，服务 Running/Automatic，27015 成功响应 usbmux ListDevices。未安装 iTunes 主程序，未恢复商店 Apple Devices。既有 USB 驱动 538.0.0.0 保留，不能将本次验证写成无驱动的新系统测试。
- 参考 NelloKudo/Apple-Mobile-Drivers-Installer 下载的微软目录 Apple USB 486.0.0.0 CAT 签名有效，但未覆盖较新驱动；没有重装无关的网络共享驱动。随后接入真实 iPhone，USB 绑定 538.0.0.0，AFC 连续读取最近 100 项（80 图/20 视频）；新磁盘缓存中的真实缩略图与 438,601 字节高清图片下载、大小校验和解码通过。0.6.10 正常窗口自动刷新为 100 项、30 个驻留缩略图、RSS 约 70.6 MiB、UI 队列 0–1、2 个线程，无文字请求。验证窗口正常退出；没有测试剪贴板写入、视频播放或热拔插。详情见 `docs/windows-itunes-validation.md`，安装日志在忽略的 `dist/windows/validation/apple-itunes-20260909/`。

- 启动入口通过 `launch_windows.ps1` 运行包内 `python.exe -I` 和 `launch_app.py`，在原生依赖导入前建立日志。禁止恢复无日志的直接 `pythonw.exe app.py` 启动。用户入口与构建验证必须走同一启动链路。
- 启动日志使用内存日志同目录：`launcher.log`（1 MiB + 1 份历史）、`startup.log`（1 MiB + 2 份历史）、启动前标准输出/错误（每次启动保留上一份）、`startup-native.log`（每次启动重建）。不可写时回退到系统 TEMP。只记录环境版本、状态、代码栈和启动错误；运行时异常消息可能包含媒体名或设备 ID，不能直接记录该消息，不自动上传日志。
- 所有含中文的 PowerShell 脚本必须保存为 UTF-8 BOM，以支持 Windows PowerShell 5.1；两种构建脚本均递归归一化包内 `.ps1` BOM 与 `.cmd` CRLF，Git 行尾规则写在 `.gitattributes`。构建暂存目录使用短名称，避免完整包深层路径触发旧 PowerShell Copy-Item 限制。
- `launch_windows.ps1` 只等待 Python 主进程，不使用 `Start-Process -Wait` 等待其整个后代树，避免共享 ADB 服务使启动器永久不退出；PS 5.1 保留 Process.Handle 后读取真实退出码。
- Apple Devices 原始 MSIX/依赖与 Apple USB 驱动二进制均放在忽略的 `dist/windows/`，完整构建前按固定清单逐文件校验 SHA-256；Windows 目标机仍需运行包内只读检查以验证 Authenticode 签名。
- 回归测试 `tests/test_windows_startup.py` 覆盖日志滚动、运行时日志隐私、日志失败防递归、缺少/损坏运行时、依赖导入错误、中文 PowerShell 路径、双击启动入口和外部 Python/Tcl 环境污染。此前原生验证宿主为 Windows 11，不能把其他宿主回归写成用户故障机器已验证成功。
- macOS/Linux 跨平台构建必须使用 pip 的 Windows CPython 3.12 x64 目标安装规则，禁止直接把 wheel 解压到 site-packages；`.data/platlib` 和 `.data/purelib` 必须重定位到实际导入目录。打包前按 wheel 校验每个可导入文件的位置和 SHA-256，文件缺失或不一致时中止构建。
- HEIC 依赖诊断与 Windows 原生构建验证必须调用 `pi_heif.register_heif_opener(thumbnails=False)`，不能只检查 `import pi_heif`，因为它会延迟抛出原生 DLL 加载错误。不要吞掉该错误或移除 HEIC 支持来绕过启动故障。
- 2026-09-07 用户提供的日志显示 Python 已启动，但 `app.py` 注册 HEIC 时 `_pi_heif` DLL 加载失败；对照本机跨平台构建的 `0.6.10` 包，确认 5 个 HEIC 依赖 DLL 错留在 wheel 的 `.data/platlib`。这不同于此前通过验证的 Windows 原生 `0.6.10` 包，不能混用两个同版本包的验证结论。
- `0.6.11` 在拉取 Apple Devices 离线助手与 Apple USB 538 驱动备份提交后，于 macOS 重新完整构建，ZIP 为 382,378,361 字节，SHA-256 为 `072c77ab451eb3cfc9ac7c3aaefec38aed66575e2dcf3f1534dc78b8acfb9986`。6 项 wheel 回归、2 项日志测试、语法、Smoke、shell 静态检查通过；6 项 Windows 启动测试因宿主非 Windows 跳过。最终 ZIP 的 1,251 个 wheel 文件按安装位置逐一校验内容，5 个 HEIC DLL 正确重定位，ZIP CRC、源码一致性、中文启动器编码及 Apple 安装包 SHA-256 均通过；PnPUtil `259` 已改为无立即匹配的非致命提示。新检查可拦截旧跨平台 `0.6.10` 包；新包仍待目标 Windows 实际启动与真机验证。
- 用户在 Windows 11 26200 的原始 PnPUtil 输出确认：Apple USB 538 包已存在为 `oem1.inf`，并显示两台设备已安装、一台已是最新版，但命令仍以 `87` 结束。`0.6.13` 据此将“`87` 且至少一项已绑定/最新版”改为不泄露设备实例 ID 的“部分完成”提示；没有任何已确认设备状态时 `87` 仍失败。该分支仅基于用户提供的真实输出和源码静态回归，尚待目标 Windows 运行新包确认。
- `0.6.13` 的 Apple Devices 完整包为 `phone-media-desktop-windows-x64-0.6.13-apple-devices-full.zip`，大小 431,856,781 字节，SHA-256 为 `28bab7c9dc486a897e8620bd6c00fdac5987451aed64e1c417a483ecdfd5eb54`。它复用逐目录字节比对的 0.6.11 Windows 运行时、iPhone DLL、ADB 和 FFmpeg，再替换 0.6.13 源码、启动/部署脚本、Apple Devices 三个原始文件及 Apple USB 538 驱动；包内 8 个 Apple 原始文件均与固定大小/SHA-256 清单一致，四个根目录入口、BOM/CRLF、ZIP CRC 和“无 iTunes 文件”检查通过；尚待目标 Windows 实际运行“检查依赖.cmd”、离线签名检查、安装和真机读取验证。
- `0.6.12` 的 Apple Devices 完整包为 `phone-media-desktop-windows-x64-0.6.12-apple-devices-full.zip`，大小 431,856,099 字节，SHA-256 为 `3be86c6edf8552929b9e3254d6f26c7cfffcd89ae61b620223090d533c0649eb`。因交叉构建下载 MSYS2 的 TLS 连接中断，本次复用并逐目录字节比对此前已校验的 0.6.11 Windows 运行时、iPhone DLL、ADB 和 FFmpeg，再替换 0.6.12 源码、启动/部署脚本、Apple Devices 三个原始文件及 Apple USB 538 驱动。包内 8 个 Apple 原始文件均与固定大小/SHA-256 清单一致，四个根目录入口、BOM/CRLF、ZIP CRC 和“无 iTunes 文件”检查通过；尚待目标 Windows 实际运行“检查依赖.cmd”、离线签名检查、安装和真机读取验证。
- `0.6.10` 完整包已通过 Windows PowerShell 5.1 原生构建、隔离依赖检查、迁移后启动检查和 ZIP CRC 校验；最终 ZIP 解压到中文带空格路径后，8 项启动回归全部通过，包内依赖诊断正常。ZIP SHA-256：`e95afa2f98c7159c720ae8c7fafdc49a220d2e9892eadd87b315e5765f379a9e`。检查时 iPhone/Android 均为 0 台，未进行真机媒体验证。
- 普通用户完整解压便携 ZIP 后双击“启动应用.cmd”，无需安装 Python/pip、HEIC、ADB 或 FFmpeg；这些运行时随包提供。
- 构建脚本默认生成不含 Apple 系统组件的标准包；使用 PowerShell 的 `-IncludeAppleSupport` 或 shell 的 `--include-apple-support` 可生成带 `-apple-devices-full` 后缀的完整包。旧的 `IncludeAppleInstaller` / `--include-apple-installer` 仅作为命令别名兼容，新包不再携带 iTunes。构建把 3 个 Apple Devices 原始文件、538 USB 驱动 5 个原件以及根目录检查/安装快捷入口放入包内；缺文件、大小或 SHA-256 不匹配必须中止。
- “首次使用.cmd”调用 UTF-8 BOM 编码的 `setup_windows.ps1`，兼容 Windows PowerShell 5.1。完整包菜单 2/3 分别只读检查和安装 Apple Devices，菜单 4/5 分别只读检查和以 UAC 安装 Apple USB 驱动，菜单 6 只读诊断 AMDS、usbmux、Apple USB 设备与枚举数量。菜单 3/5 都需用户输入 Y；子脚本会验证清单哈希和原始签名。驱动安装不卸载、强制降级或安装网络共享驱动；`259` 是无立即匹配的非致命提示。若 `87` 同时有至少一项设备已绑定或为最新版，助手仅记录无设备 ID 的计数，并标为“部分完成”；其他 `87` 仍失败。构建包根目录附带 `iPhone连接排查.md`，诊断不输出设备 ID，也不自动修改系统。
- 新离线菜单包含 6 个无副作用 PowerShell 分支用例（两种检查、两种安装确认/取消和三种诊断状态），当前 macOS 宿主未安装 PowerShell，动态用例仍待 Windows/PowerShell 执行。UTF-8 BOM/CRLF、菜单绑定、Python 语法已通过；未在 Windows 实际执行 `0.6.13` 的 UAC 或离线安装，新完整 ZIP 待目标 Windows 验证。
- 已安装 Apple Devices / iTunes 时优先复用，不自动卸载或安装另一套。商店 Apple Devices 可用独立进程托管，禁止仅凭缺少传统 `Apple Mobile Device Service` 就判定 Apple 依赖缺失。
- Apple Devices 原始离线文件与 Apple USB 驱动包只能放入忽略的 `dist/windows/` 或发布附件，不提交 Git；不得剥离 iTunes MSI 或混用不同版本的 INF/SYS/DLL 制作第三方驱动包。
- Apple 系统 USB 支持仍需安装到 Windows；本应用的 DLL 不代替系统驱动。HarmonyOS HDC 和个别 Android 厂商 USB 驱动仍需外部提供。
- `0.6.9` 在 Windows 修复了“传输文字”按钮 `pointinghand` 光标启动异常，以及空设备刷新时 `ctypes.CDLL(None)` 不兼容异常。平台内存整理只在 macOS/Linux 调用对应分配器。
- 源码语法、Smoke、8.5 秒真实 Tk 无设备自动刷新与退出检查通过：无 UI 回调错误，媒体/缩略图/子进程为 0，RSS 约 51 MiB，关闭后无应用线程和 Python/FFmpeg/ffplay 残留。
- 2026-09-06 已在 Windows PowerShell 5.1 实际构建 `phone-media-desktop-windows-x64-0.6.9.zip`，大小 174,261,364 字节（约 166.2 MiB），SHA-256 为 `34bc740fa0448a1873ec486e057fbbba2d213b0e23ac74a6ac7b776ad503e674`。包内 Python 为 3.12.13，包含 Pillow 12.3.0、pi-heif 1.4.0、OpenCV 5.0.0.93、numpy 2.5.2、tkinterdnd2 0.6.2；具体版本与下载来源也保存在包内 JSON。
- 2026-09-06 又在 macOS 交叉构建 `phone-media-desktop-windows-x64-0.6.9-iphone-full.zip`，大小 382,244,418 字节（约 364.5 MiB），SHA-256 为 `0eeb078eba20ba0b113995b6f05b86a88a1a01545dd82080f2dcaff23d15ba50`。ZIP CRC、20 个关键文件、中文文件名 UTF-8 标记均通过；内置 `iTunes64Setup.exe` 为 208,064,480 字节，SHA-256 与此前 Windows 验证 Apple Inc. 有效签名的 12.13.10.3 安装包一致。由于本轮构建主机是 macOS，完整 ZIP 仍需在 Windows 上再次运行依赖检查、验签和真机验证。
- 便携包通过隔离 Python / 最小 PATH 的 Tk/DnD、全部 iPhone DLL、ADB/FFmpeg/ffplay/idevice 工具检查，迁移后二次 Smoke 和 ZIP 全量 CRC 检查。最终从 ZIP 解压到中文、带空格路径，使用包内 `pythonw.exe` 完成 8.5 秒真实空设备自动刷新和退出，RSS 三次采样约 56.6 MiB，UI 队列为 0，退出后无应用线程、Python/FFmpeg/ffplay 子进程；“检查依赖.cmd”中文输出和退出码正常。
- 已准备官方 iTunes 12.13.10.3 x64 离线安装包，大小 208,064,480 字节；Apple Inc. 数字签名为 `Valid`，SHA-256 为 `cea2a74cae3f061eadc11358eeaae9b40cfdea9ec1ee037b47da54a64219e182`。重复下载复用、无效签名拒绝、缺少便携运行时返回失败均通过检查。本机已安装 Apple Devices 1.1540.23042.0，因此没有再安装 iTunes 或更改现有 Apple 驱动。
- 本轮 USB 检查未发现 iPhone 或 Android，本机没有可用 HDC；真机媒体读取、预览、复制、APK 安装及设备拔插未验证，不得把无设备检查描述为真机通过。

### Android 媒体与截图

- Android 屏幕镜像、鼠标控制、键盘注入和电脑剪贴板粘贴到手机的能力已移除，不得重新暴露对应按钮或子进程。
- 没有选中媒体时，`Command+C` / `Ctrl+C` 仍通过 `adb exec-out screencap -p` 获取当前 Android 屏幕并复制；这是一张按需截图，不是持续镜像。
- Android 截图、媒体读取和 APK 安装必须继续绑定当前选中的真实 Android 设备。

### Android APK 拖放安装

- 仅当前选中 Android 时显示“拖入 APK 安装到此设备”，iPhone 和 HarmonyOS 不暴露安装能力。
- 文件拖放由 `tkinterdnd2` 提供，依赖固定为 `0.6.2`；主窗口使用 `TkinterDnD.Tk`，依赖缺失时仍可退回普通 Tk 启动，但 APK 拖放不可用。
- 一次只接受一个本地 `.apk` 文件，后台通过 `adb -s <serial> install -r <path>` 安装，不把 APK 读入 Python 内存。
- 开始安装时必须固定当前设备 key，安装过程中切换设备不能改变目标。应用关闭或目标设备确认断开时，应终止仍在运行的安装子进程。
- 安装成功必须同时满足 ADB 返回码为 0 且输出含独立的 `Success` 行；失败时把最后一行有效 ADB 错误反馈给用户。

### 传输文字前端

- “传输文字”模块位于“最近项目”标题上方，提供单行输入框及“发送”“获取”按钮，只有存在当前真实设备 ID 时才启用。
- 获取使用 `GET http://hanshousang-charles_goods_data.test.net/msg/{device_id}`；发送使用同一路径的 `POST`，UTF-8 JSON 请求体固定为 `{"message":"..."}`。
- 设备 ID 必须作为 URL path segment 百分号编码；不得在查询参数、日志或 UI 错误中额外复制完整设备 ID。
- 网络请求必须在后台线程执行，超时 15 秒；单次文案上限 64 KB，响应上限 256 KB，不得让后端响应无界进入内存。
- 获取响应兼容 UTF-8 纯文本，以及带 `message`、`msg`、`text` 或字符串 `data` 字段的 JSON。后端未完成时只做模拟测试，不主动请求测试域名。
- 获取成功后自动把完整响应文案复制到系统剪贴板；剪贴板写入失败不能丢失已获取文案，应保留输入框内容并给出轻量提示。
- “传输文字”和媒体单选共用一条焦点链：输入框获得焦点时清除媒体单选；输入框内 `↑` 移到文字开头，`↓` 第一次移到文字末尾、连续第二次才选中第一张媒体；第一张媒体获得单选且画布聚焦时，`↑` 回到输入框末尾。文字变化、鼠标点击或其他按键必须重置连续 `↓` 状态。
- 文案草稿按设备保留；请求开始时固定设备 key 和 ID，安装/媒体切换类似地防止切换设备后把旧响应写进新设备输入框。
- 媒体仍不上传。“传输文字”功能会发送用户输入文字和当前手机 ID；当前域名为明文 HTTP，后端迁移到 HTTPS 前不得宣称传输加密或用于敏感文字。

### 最近验证结果

- 2026-10-09 `0.6.15` 修复 AFC 把 MP4/M4V 扩展名中的 `4` 当成媒体序号的问题；新排序回归 3 项通过，旧代码其中 2 项失败。全套 unittest 共 36 项，21 项通过、15 项因当前非 Windows/无 PowerShell 跳过；语法与 Smoke 检查通过。当前真实 iPhone 的 Tk 自动刷新连续两轮返回 100 项（80 图/20 视频），此前漏掉的 4 个新 MP4 位于列表前 4 项，4 张真实视频封面均可解码，100 张卡片且无 UI 回调错误；验证窗口正常关闭后仅剩主线程。macOS 后台标签 `com.phone-media-desktop` 已更新为单实例 `0.6.15`（PID `79715`），生产日志 `media_updated` 为 `error=false`，30 个驻留缩略图、2 个线程、UI 队列 0。未测试视频播放、剪贴板写入、热拔插或新 Windows 包；未清空媒体缓存。

- 已通过：

```bash
python3 -m py_compile app.py afc_backend.py memory_diagnostics.py
python3 app.py --smoke-test
```

- Android APK 拖放安装已通过本地针对性检查：带空格路径和 `file://` URI 解析、ADB `Success`/`Failure` 分支、拖入时固定目标设备，以及关闭时终止安装子进程。当前未提供真实 APK，因此仍需在真机上拖入一个实际安装包确认系统安装界面和设备策略。
- `0.4.3` 的 iPhone 公共有界缓存继承修复已通过真机验证：AFC 成功读取最近 100 项（80 张图片、20 个视频），`media_updated` 为 `error=false`，缩略图和最近图片磁盘预取继续运行。
- `0.4.4` 的设备文案前端已通过无网络模拟检查：GET/POST 方法、设备 ID path 编码、UTF-8 JSON 请求体、纯文本/JSON 响应解析、按钮启用条件和每设备草稿均符合约定；后端尚未开发，因此未请求真实域名。
- `0.4.4` 已重新提交当前 macOS 图形实例并通过真实 Android 非请求回归：只运行一个主实例，成功连接当前设备并读取最近 100 项（43 张图片、57 个视频），`media_updated` 为 `error=false`，设备文案请求保持未触发。
- `0.4.5` 的焦点修复已通过真实 Tk 针对性检查：输入框获得焦点后切换到媒体画布成功，卡片单击会立即触发焦点转移，发送和获取按钮均不参与焦点遍历，发送按钮不再绘制焦点环。
- `0.4.5` 已重新提交当前 macOS 图形实例并通过真实 iPhone 回归：仅运行一个主实例，AFC 成功读取最近 100 项（80 张图片、20 个视频），`media_updated` 为 `error=false`。
- `0.4.6` 的设备文案发送按钮样式已通过 Tk 属性检查：常态为白底黑字、灰色边框，按下态保持中性色，且不参与焦点遍历。
- `0.4.8` 的“传输文字”模块已通过 Tk 布局与剪贴板模拟检查：模块排在“最近项目”标题之前，获取响应继续写回输入框并自动复制，测试未改写真实系统剪贴板。
- `0.4.9` 的输入框上方向键已通过 Tk 针对性检查：光标从文本末尾移动到第 0 位，并清除原有选区；绑定仅存在于“传输文字”输入框。
- `0.5.0` 的 100 卡片合成对照中，修改前初次布局约 97.5 ms、同步调用 100 次缩略图渲染并驻留 100 个 PhotoImage；修改后初次布局约 69.5 ms、初始渲染为 0，每个 Tk 回调最多渲染 6 个，测试窗口完整预加载区最终驻留 8 个，滚到底部后旧窗口图片全部释放。
- `0.5.0` 的真实 Android 只读性能检查连续执行 4 次最近媒体查询，每次均返回 100 项；首次约 1.71 秒，后续三次平均约 1.33 秒，合计只有 2 次静态 `getprop`、4 次 MediaStore 查询、0 次重复 `adb devices`。同样流程旧实现会额外执行 4 次设备查询和 6 次重复 `getprop`。
- `0.5.0` 最终 macOS 实例真实 Android 回归读取 100 项（40 张图片、60 个视频），`media_updated` 为 `error=false`；当前窗口逐批从 18 增至 30 个 PhotoImage 后保持有界，线程数 2–3、UI 队列为 0，未记录内存告警。
- `0.5.1` 的 macOS 图片复制快路径只适用于无需 EXIF 转向的 JPEG/PNG；必须保留带方向图片、HEIC 及系统写入异常时的 Pillow 解码和 PNG 剪贴板回退，禁止为追求速度改变最终方向或降低画质。
- `0.5.1` 使用不会覆盖系统通用剪贴板的命名 `NSPasteboard` 对三张真实缓存 JPEG 做配对检查，旧链路完整耗时约 250/178/271 ms，原始编码直写约 73/108/81 ms，约提升 1.65–3.44 倍；一张 1200×2670 样本的主 Python 进程峰值 RSS 增量由约 43.3 MB 降至 2.6 MB。
- `0.5.1` 最终 macOS 单实例已重新连接真实 iPhone，连续媒体刷新均成功返回 100 项（80 张图片、20 个视频）；缓存预取结束后主进程 RSS 采样回落到约 107–134 MB，线程数为 2、UI 队列为 0，未记录内存告警。为避免覆盖用户剪贴板，本轮实际复制写入使用命名测试剪贴板验证；通用剪贴板需用户在界面按一次 `Command+C` 做最终主观确认。
- `0.5.2` 项目图标已基于用户提供的原图修整为边缘更圆滑的 macOS 风格透明 PNG，四角 alpha 为 0；可见主体约占画布 79%，通过内部透明留白匹配常见 macOS 图标的视觉尺寸，运行时缩放为 256×256 `PhotoImage`。图标加载、语法检查和 smoke test 均通过。最终 macOS 单实例启动版本为 `0.5.2`，真实设备媒体刷新成功返回 100 项且日志未出现图标加载错误。
- `0.6.0` 已移除 Android 镜像按钮、右侧面板、scrcpy 子进程及鼠标/键盘控制，删除 `mirror_worker.py` 和 `py-scrcpy-sdk` 依赖，同时保留 ADB 媒体、APK 覆盖安装和按需屏幕截图。语法、Smoke 与 Windows 构建脚本静态检查均通过；最终 macOS 单实例启动版本为 `0.6.0`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`，结构化状态不再包含镜像字段。当前没有已授权 Android 设备，因此本轮未执行 ADB 截图真机回归。
- `0.6.1` 将左上角手绘手机占位图替换为 `assets/app-icon.png`，页头单独使用最大 48×48 的 `PhotoImage`，窗口图标仍限制为最大 256×256；两者均持有单一 Tk 引用并在退出时释放。语法、Smoke 和 Windows 构建脚本静态检查通过；最终 macOS 单实例启动版本为 `0.6.1`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.2` 修复页头图标重复缩放造成的轻微模糊：直接从 1254×1254 原图的 alpha 可见区域生成 48×48 白底页头图标，主体限制在 44×44，并做轻量反锐化；系统窗口图标仍走独立的 256×256 缩放链路。语法、48×48 尺寸断言、Smoke 和 Windows 构建脚本静态检查均通过；最终 macOS 单实例启动版本为 `0.6.2`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.3` 将页头项目图标从 48×48 放大到 60×60（增加 25%），可见主体从 44×44 放大到 56×56；通过减少左侧间距保持标题起始位置不变，顶栏高度仍为 66。语法、60×60 尺寸断言、Smoke 和 Windows 构建脚本静态检查均通过；最终 macOS 单实例 PID 为 `45686`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.4` 删除左侧“媒体 / 最近项目 / 照片 / 视频”导航及底部重复说明，并移除对应的筛选控件、按设备筛选状态和切换逻辑；主区域固定展示按时间倒序排列的全部最近媒体。语法、控件缺失断言、Smoke 和 Windows 构建脚本静态检查均通过；最终 macOS 单实例 PID 为 `47963`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.5` 将传输文字的“获取 / 发送”改为无焦点环的专用 `ttk` 扁平按钮：白底黑字、单层细灰边框、紧凑内边距，并使用中性悬停、按下和禁用状态，避免原生 Tk 按钮的双层立体边框及蓝色焦点闪烁。语法、样式布局断言、Smoke 和 Windows 构建脚本静态检查均通过；最终 macOS 单实例 PID 为 `52019`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.6` 将媒体列表滚动条改为 10 像素的无箭头扁平样式：轨道与页面背景融合，灰色滑块在悬停和拖动时逐级加深，并与媒体卡片保留 8 像素间距；滚动命令和缩略图懒加载逻辑不变。语法、无箭头样式布局断言、Smoke 和 Windows 构建脚本静态检查均通过；最终 macOS 单实例 PID 为 `53684`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.7` 针对媒体列表滚动卡顿，将滚动条高频 `moveto` 合并为每 16 ms 最多一次画布更新，只保留最新目标位置；macOS 触控板改为合并后的像素级移动，不再把每个微小 delta 强制换成 24 像素阶梯。切换设备、断开和退出时必须取消待处理滚动回调。语法、121 次拖动合并断言、Smoke 和 Windows 构建脚本静态检查均通过；真实 iPhone 100 卡片、30 个驻留缩略图的 240 次自动往返拖动压力测试实际应用 61 帧，画布更新耗时平均 0.042 ms、P95 0.072 ms、最大 0.144 ms，测试回调间隔 P95 14.249 ms、最大 22.536 ms。最终 macOS 单实例 PID 为 `59097`，真实 iPhone 刷新成功返回 100 项（80 张图片、20 个视频），`error=false`。
- `0.6.8` 统一“传输文字”和媒体卡片焦点：输入框聚焦时不保留媒体单选，输入框 `↑` 到开头、`↓` 先到末尾再进入第一张媒体，第一张媒体 `↑` 回到输入框末尾；空文本或光标本来位于末尾时也必须连续按两次 `↓` 才能进入媒体。语法、绑定/光标 Smoke、滚动回归和 Windows 构建脚本静态检查均通过；不读取媒体内容的单卡片真实 Tk 事件测试覆盖并通过“输入框清选、`↑` 到开头、第一次 `↓` 到末尾、第二次 `↓` 选首项、首项 `↑` 回输入框末尾”五条路径。测试时 `idevice_id -l` 为空，无法执行真实 iPhone 媒体回归；最终 macOS 空设备单实例 PID 为 `70422`，版本 `0.6.8`。
- 2026-08-17 的结构化日志显示：连接一台 Android、加载最近 100 项、未打开预览时，主进程 RSS 约 59–60 MB，线程数 2–3、UI 队列为 0–1；本次运行记录的峰值 RSS 约 347 MB，未出现此前 7–12 GB 的无界增长。
- 2026-09-15 **Windows WPD 通道改为默认启用，并换成固定路径的提权启动器；普通用户身份下的完整读取链路已真机验证通过（`failures=[]`）。** 这条取代了下面 2026-09-14 那条里的"刻意未启用"和 TEMP 提权方案，其余实测结论仍然有效。做法：新增 `native/windows/WpdBridge.cs` → `bin/wpd/wpd-bridge.exe`，计划任务只指向它；`wpd_backend.py` 的 `SystemTaskRunner` 换成 `BridgeTaskRunner`（写 `request.txt`（token + 参数向量）→ `schtasks /run` → 读 `out/err/code-<token>.txt`，退出码文件最后写，读完在 `finally` 里删干净），`system_channel_status()` 在首次调用时按当前安装路径注册一次任务，注册不了就退回当前身份并把原因交给界面显示。启动器只接受 `argv[0]` 为 `wpd-helper.exe`，并拒绝把 `--out` / `--thumb-dir` 写进 Windows / Program Files / ProgramData / System 目录或盘符根（rc=66）。验证（目标机 Windows 11 26200 + 真实 iPhone，普通用户 `zhaoyechuan`）：先删掉任务再跑，应用自己注册成功；`list_media` 300 项（253 图 / 47 视频，8.5 s，含 48 张缩略图一并取回），`ensure_thumbnails` 14 ms / 48 张全部可被 PIL 解码，`provider.thumbnail()` 240×160，`preview_file` 6,369,601 B 与设备声明一致、1206×2622，`download` 1 项 0 错误，bridge 目录残留 0 文件；越界 `--out` 返回 `forbidden_target` 且目标文件确实没被创建；把启动器与 bridge 目录都换成含空格的路径重跑一遍同样全绿（`schtasks /tr` 存储后引号保留）。**残余风险（明确接受）**：计划任务指向安装目录，能改写安装目录的非管理员用户可替换启动器；放到 `ProgramData` 可关掉这个口子，权衡后未采用。**用户已在桌面上确认界面正常展示（`build_provider()` 自行挑到 WPD、300 项、缩略图 240×160 RGB 均已单独验证）。仍未验证**：打包产物端到端启动（桌面那轮用的是 0.6.9 运行时 + 当前源码，另有一个只为绕开该旧包 `pi_heif` 安装位置问题的临时启动垫片）、配对/信任弹窗、多设备并存。另记两个已知问题：设备上报的对象总数在会话间会变（见过 5236 与 2612，相册数恒为 12，可能是锁屏时 iOS 裁剪对象树——若如此则是正确性问题），冷启动首次枚举 146 s 而界面刷新间隔 3 s。详见 [Windows WPD 媒体通道](docs/windows-wpd-channel.md)。
- 2026-09-14 **（已由 2026-09-15 那条取代其中的"默认不启用"与 TEMP 提权部分，实测数据仍有效）** Windows WPD 后备媒体通道已实现并真机验证，但当时刻意未启用。代码已入库（`native/windows/WpdHelper.cs`、`scripts/build_windows_wpd_helper.ps1`、`wpd_backend.py`、`app.py` 的 `WpdMediaProvider`）。实测确认：设备节点未被 DACL 阻止，被拒的是 `IPortableDevice::Open`；`GetDevices` 在任何身份下都成功，而枚举和读取媒体**只有 SYSTEM 能做到**（`DESIRED_ACCESS = 0` 的句柄第一次 `EnumObjects` 也失败，对 SYSTEM 同样失败）。在真实 iPhone 上验证：当前身份 `list` 以 `access_denied`（rc=4）在约 90 ms 内失败；SYSTEM 身份返回 12 个相册，20/20 带 `persistent_id`，缩略图全部为有效 JPEG；`read` 图片（513,830 B，PNG）与视频（48,653,277 B，MP4）字节数均与 `WPD_OBJECT_SIZE` 一致、`is_original=true`；`resources` 返回 2 个资源且 `read` 选中 index 0（原图）；Python 客户端的异常映射、ISO 日期解析、SYSTEM 计划任务路径与真实退出码均通过。`list --limit 300` 约 1.4 s。
- 2026-09-14 同步修正两处与实现矛盾的表述：`UnsupportedProvider` 原先称"Windows WPD 适配器尚未接入"（已接入），改为按平台区分并说明 WPD 需要 SYSTEM 助手；`WpdTransfer.is_original` 原先只在 `thumbnail` 路径发出，`read` 的 JSON 里缺该字段导致调用方恒读到 `false`，现两条路径统一用"字节数与对象声明大小一致"这一个判据。

### 已知观察与后续注意事项

- `app.log` 中偶尔出现 `MallocStackLogging: can't turn off malloc stack logging because it was not enabled`，这是 macOS 子进程环境警告，不能单凭该行判定内存泄漏；以内存结构化日志的 RSS 趋势、对象数量、线程和子进程为准。

## 已确认的产品基线

### 设备与刷新

- 支持同时连接多台 iPhone、Android 和 HarmonyOS 设备，并在左侧同一个“设备”模块内展示和切换；不要再拆出独立的“切换设备”模块。
- 左侧栏只保留设备区域，不显示“媒体 / 最近项目 / 照片 / 视频”筛选导航或底部重复说明。
- 每台设备独立保留媒体列表、单选项、滚动位置、磁盘缓存和连接会话。
- 只刷新当前设备：macOS iPhone/Android 每 3 秒读取最近 100 项，HarmonyOS 每 9 秒读取最近 100 项；Windows WPD 最多返回 300 项，按上次扫描完成时间再间隔至少 15 秒，避免耗时扫描连续不断执行。
- 列表内容未变化时不得重建全部卡片或重解码缩略图。
- 当前设备短暂探测不到时保留约 15 秒重试窗口，避免 iPhone AFC/lockdown 瞬时抖动导致自动断开。
- 确认设备断开后及时停止预览及子进程，并释放卡片、图片、线程和设备会话。
- 列表有内容时默认单选第一项；左右方向键切换卡片单选并保证目标卡片滚动到可见区域。
- 不显示搜索栏、手动刷新按钮、“如何连接 iPhone”按钮、卡片勾选框和冗余导入/复制按钮。

### 媒体卡片

- 卡片采用紧凑、窄而偏长的矩形布局，宽度随可用区域响应式变化，一行尽量容纳更多卡片。
- 缩略图区域保持稳定比例；真实照片和视频封面必须完整可辨，避免不必要的大块空白、裁切或拉伸变形。
- 卡片只保留文件名、相对时间、大小；视频可额外显示时长/视频标识。
- 单击卡片执行单选，再次单击可取消；双击直接打开高清媒体详情。
- 视频卡片优先显示视频约 0.5 秒处的真实画面，不使用纯色播放图标代替封面。
- 缩略图按当前屏和下一屏懒加载，向下滚动后必须继续触发新一批读取。

### 高清预览与复制

- 图片详情只展示图片本身，按真实宽高比显示；预览窗口尽量匹配媒体尺寸，但必须限制在当前屏幕可用区域内。
- 图片支持双击或滚轮缩放，放大后支持鼠标拖动。
- 预览左右两侧保留半透明导航按钮，同时支持左右方向键。
- 详情导航以当前媒体在实时列表中的位置为准，与卡片当前单选状态无关。
- 位于边界继续切换时不循环，使用轻量 toast 提示；详情打开期间刷新出更近的新媒体后，应能继续向前切换到新媒体。
- 视频进入详情后默认暂停，播放速度默认严格为 1.0 倍。
- 视频控制条保持简洁一致，至少支持播放/暂停、进度拖动、静音和 0.5× 至 2× 倍速；倍速必须同时影响画面时钟和音频。
- `Command+C` / `Ctrl+C` 复制当前详情媒体或列表单选媒体，成功后显示小 toast。
- 图片复制高清图像；视频复制完整原文件并保留文件名，超过 150 MB 时明确拒绝并提示。
- Android 没有单选媒体时，复制快捷键改为复制当前手机屏幕截图；有单选媒体时仍优先复制媒体。
- 当前选中 Android 时允许把单个 `.apk` 文件拖入主窗口，并自动安装到拖入时固定的目标设备；不得把 APK 安装能力暴露给 iPhone 或 HarmonyOS。
- “最近项目”上方显示“传输文字”输入框和“发送”“获取”按钮；接口始终绑定当前选中的真实手机 ID，切换设备时保存各自草稿并隔离异步响应。

### Android 截图

- 产品不提供 Android 屏幕镜像、鼠标控制、键盘注入或电脑剪贴板粘贴到手机。
- 没有单选媒体时，复制快捷键通过 ADB 按需获取一张当前屏幕截图；有单选媒体时仍优先复制媒体。
- 截图必须绑定当前选中的真实 Android Provider，后台完成后再回到 Tk 主线程写入剪贴板和更新 UI。

### HarmonyOS 媒体

- 只实现图片/视频列表、缩略图、高清预览、复制和导出；不要给 HarmonyOS 增加投屏或控制能力。
- 设备发现使用官方 `hdc list targets -v`，多设备命令必须带 `-t <identifier>`；`Unauthorized` 只能提示用户在设备端授权，不能当作可读设备。
- HDC 查找顺序包含 `PHONE_MEDIA_HDC`、应用内工具目录、PATH、HarmonyOS SDK 环境变量和 DevEco Studio 常见目录。Windows 便携包当前不内置 HDC。
- 优先使用 API 21 起开放的 `/mnt/data/<uid>/media_fuse/Photo/` 及其子目录，只在设备端排序/截断候选并返回最近 100 项。当前 API 24 真机的 HDC shell 会错误解析 `find -exec ... \;`，已验证可用形式是 `find -print0 | xargs -0 stat ... | sort | head`，不要改回逐文件子命令或 `find -exec`。
- 若直接媒体路径不可用，回退到 `mediatool list all` 获取 URI；读取单个资源时执行 `mediatool recv` 导出到 `/data/local/tmp/phone-media-desktop-*`，随后 `hdc file recv`，并在 `finally` 中删除设备端临时文件。
- 鸿蒙读取必须保持只读：禁止调用 `mediatool delete`、`hdc file send` 或对相册路径执行 `rm`。唯一允许删除的是由本应用命名并创建的 `/data/local/tmp/phone-media-desktop-*` 临时导出文件。
- `mediatool` 可能在首次导出前不给出媒体大小。缩略图生成必须先在设备端 `stat` 并执行图片 30 MB、视频 60 MB 和批次 96 MB 上限，不能盲目把未知大小视频拉入内存。
- 鸿蒙缓存按设备隔离，缓存键以稳定媒体 URI/ID 为主，避免首次读取到文件大小后改变缓存键并重复下载。
- 鸿蒙稳定缓存文件旁必须保存来源大小和修改时间元数据；命中缓存前同时校验媒体 ID、来源版本和本地文件大小。同一 URI/路径内容变化时使旧缓存失效，但 `mediatool` 首次从未知大小补齐为已知大小时不得重复下载。
- `mediatool` 输出 `[FAIL]`、`query issue failed` 或其他执行错误时必须向 UI 报告读取失败，不能返回“受支持的空相册”。缩略图传输发生临时超时/断连时清除本次尝试标记，并由 UI 在 30 秒退避后重试。
- HarmonyOS Provider 只能继承通用媒体/有界磁盘缓存抽象，禁止继承 Android Provider；Android 截图与 ADB 能力必须通过真实 Android Provider 类型判断。
- HDC/媒体库扫描成本高于 ADB MediaStore，完整列表刷新间隔保持至少 9 秒；列表结果仍只保留 100 项，UI 未变化时不重建卡片。
- 2026-08-20 已在真实 HarmonyOS API 24 USB 设备上完成授权与验证：读取最近 100 项（当时为 89 张图片、11 个视频），文件大小均已取得；真实图片缩略图生成、高清预览拉取及大小校验通过。
- 同一真机连续执行 4 次最近媒体刷新，进程 RSS 采样为约 `43.8 -> 43.4 -> 36.2 -> 36.3 MB`，没有随刷新增长。首次/后续列表读取约 2.4/2.1 秒，完整媒体刷新仍保持 9 秒。
- 该 API 24 真机的 `mediatool list all` 返回 `query issue failed`，因此真机验证覆盖的是 API 21+ 直接媒体路径；`mediatool` 回退已做官方格式解析检查，但仍需在支持该命令的另一台真实设备上验证后才能宣称全链路通过。

## 缓存与性能硬约束

项目曾出现 Python 进程占用 7–12 GB 内存的问题。任何修改都必须把内存上界和及时释放视为正确性要求，而非可选优化。

- 最近前 5 张高频图片缓存在磁盘，不把高清原图长期保存在内存。
- 缩略图和高清媒体磁盘缓存必须按设备隔离，并同时设置容量、文件数和过期淘汰策略。
- 高清图片只在详情/复制真正需要时解码；关闭详情或切换媒体后释放 `PIL.Image`、`ImageTk.PhotoImage` 和相关引用。
- 快速切换详情时最多保留一个正在执行的读取和一个最新待处理请求，旧结果到达时必须丢弃。
- 视频封面优先交给短生命周期 FFmpeg 子进程生成，不为缩略图让 OpenCV 长期持有视频解码器。
- 视频播放结束、切换媒体、关闭详情或设备断开时，必须停止解码线程、释放 `VideoCapture` 并终止音频子进程。
- 视频线程、刷新线程和 UI 回调队列都必须有界，窗口关闭后不能继续持有 Tk 对象或大图。
- 不连接设备时不得预分配大图、启动视频解码器或持续创建后台线程。
- 不要依赖 Python GC 最终释放大对象；在生命周期结束点显式断开引用、关闭句柄和子进程。
- 新增缓存前优先使用有上限的磁盘缓存；只有渲染当前画面所需的对象可以短暂驻留内存。
- 保留 `memory_diagnostics.py` 的 5 秒采样和滚动日志。日志只记录大小、数量、线程和进程指标，不记录媒体文件名或内容。

内存日志默认路径：

- macOS：`~/Library/Logs/PhoneMediaDesktop/memory.jsonl`
- Windows：`%LOCALAPPDATA%\PhoneMediaDesktop\Logs\memory.jsonl`
- Linux：`~/.local/state/phone-media-desktop/memory.jsonl`

## 代码结构

- `app.py`：Tkinter UI、媒体模型、iPhone/Android/HarmonyOS/WPD Provider、多设备状态、预览、复制和缓存调度。
- `afc_backend.py`：只读的 iPhone AFC 封装、设备发现和设备名称读取。
- `native/windows/WpdHelper.cs` + `native/windows/WpdBridge.cs` + `scripts/build_windows_wpd_helper.ps1`：Windows WPD 通道的 C# 助手、固定路径提权启动器与其构建脚本，只用系统自带 .NET 工具链现场生成互操作程序集，输出到忽略的 `bin/wpd/`。
- `wpd_backend.py`：WPD 助手的 Python 客户端，含 `WpdHelper`（普通身份调用）与 `BridgeTaskRunner`（经固定路径 SYSTEM 计划任务提权，默认开启）。
- `memory_diagnostics.py`：跨平台主/子进程内存采样、告警与日志轮转。
- `requirements.txt`：Python 依赖。
- `scripts/build_windows_portable.sh`：在 macOS/Linux 构建 Windows x64 便携包；须先从 Windows 构建机取得 `bin/wpd/` 的助手、提权启动器及互操作程序集，缺失时提前失败。
- `scripts/build_windows_portable.ps1`：Windows 原生构建与运行时检查；`packaging/windows/` 提供启动、诊断和 Apple 依赖准备入口。

Provider 与 UI 之间保持抽象边界。设备相关操作通过 `MediaProvider`/具体 Provider 完成，不要在卡片或预览控件里直接拼 ADB、AFC 命令。跨线程结果统一投递回 Tk 主线程，后台线程不得直接操作 Tk 控件。

## iOS 能力边界与“虫洞投屏”调研结论

当前应用只实现 iPhone 最近媒体访问，没有实现 iPhone 投屏或远程控制。不要把 AFC 当作投屏/触控通道。

对 Wormhole（虫洞投屏）的公开资料调研表明：

- 它是闭源商业产品，公开支持 Windows/macOS 与 iOS/Android，具有文件传输、剪贴板、Android 键位映射和多设备连接；未发现可直接集成的公开 SDK。
- 官方更新记录明确出现过 iOS AirPlay、蓝牙配对和 AssistiveTouch；还写过跳过蓝牙后只能投屏、不能控制。
- 因此合理的技术判断是将 iOS 画面和控制拆成两条通道：AirPlay/有线投屏负责画面，蓝牙 HID 配合 AssistiveTouch 负责鼠标/触控。该结构是根据公开记录得出的推断，不是虫洞官方架构说明。
- GitHub 上 `wormhole-app/wormhole` 是另一款文件传输工具，与虫洞投屏无关。

如果后续增加 iPhone 能力，建议顺序是：

1. 先做“只投屏不控制”的独立原型，优先评估 AirPlay 接收端。
2. 再独立验证蓝牙 HID + AssistiveTouch 的点击、拖动、滚动和键盘输入。
3. 最后才与现有媒体、多设备和窗口布局合并。

不要未经单独技术验证，就承诺纯 Python、AFC 或 USB 一条连接可以完成 iPhone 投屏和控制。iPhone 剪贴板双向同步目前明确暂缓，不属于当前范围。

参考资料：

- Wormhole 官网：<https://er.run/>
- Wormhole 更新记录：<https://er.run/release>
- Apple 辅助触控与指针设备：<https://support.apple.com/zh-cn/111775>
- Apple AirPlay 屏幕镜像：<https://support.apple.com/zh-cn/102661>

## 开发、验证与发布

在项目根目录运行：

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

每次修改至少执行：

```bash
python3 -m py_compile app.py afc_backend.py memory_diagnostics.py
python3 app.py --smoke-test
```

涉及设备连接时再执行对应的真机检查：

```bash
idevice_id -l
adb devices -l
hdc list targets -v
```

验证 UI/缓存/资源生命周期时应覆盖：无设备空闲、设备接入、自动刷新、多设备切换、长列表滚动、快速切换高清预览、视频播放/倍速/关闭、Android 截图复制、APK 拖放安装及安装中切换/断开设备、设备突然断开和应用退出。

不要用长时间启动应用代替静态审查。内存问题优先通过代码生命周期、日志和短时间可控真机验证排查；若启动程序进行测试，结束后确认 Python、FFmpeg 和 ffplay 子进程均已退出。

Windows 本机使用 PowerShell 构建：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1
```

macOS/Linux 可通过以下脚本构建；先从 Windows 机器运行 `scripts/build_windows_wpd_helper.ps1`，将生成的 `bin/wpd/` 三个运行文件复制到本项目，脚本会在下载运行时之前检查它们：

```bash
./scripts/build_windows_portable.sh
```

Windows 的 iPhone 功能除了包内的 `libimobiledevice` 运行库，还依赖系统安装 Apple Devices 或 Apple 官方 iTunes 带来的 Apple Mobile Device Support 驱动；应用包无法完全替代该 USB 系统驱动。HarmonyOS 功能当前还要求用户安装 DevEco Studio/HarmonyOS SDK，或通过 `PHONE_MEDIA_HDC` 提供 `hdc.exe`。
