# Windows x64 的 iPhone USB 连接（0.1.53）

## 安装与使用

首次交互安装默认勾选「安装 iPhone USB 连接驱动」和「登录 Windows 时启动 iPhone 连接服务」。取消驱动选项不改现有绑定，取消登录启动后可由启动 Phone Media 按需拉起服务。交互升级记住此前选择。使用系统相册导入、Apple 设备或 iTunes 同步的用户请保留原通道。安装器未签名，请只运行来源可信、已核对哈希的版本。

1. 退出 Apple 设备和 iTunes。仅接入一台正常模式的 `VID_05AC&PID_12A8` iPhone，解锁并按提示确认信任。投屏仍需开发者模式、开发者镜像和 HEVC 解码支持。
2. 在安装器允许管理员操作。已有成功绑定记录时，升级无需接回手机，也不会为其他手机创建任务。首次安装未接手机时先安装组件，由 `PMD_iPhone_Bind` 计划任务每分钟检查一次。仅有一台匹配手机时继续绑定并取消该任务。此时接入的第一台匹配手机会被选中。多机、端口冲突、不同的已记录设备不会强行替换。
3. 打开设置，点击「检查 iPhone 驱动」。此操作调用内置只读脚本和 `idevice_id -l`，只返回中文状态，不上传或显示序列号。正常只代表 USB 识别，解锁、信任、AFC 或开发者镜像问题需要分别处理。
4. 如果安装中断，退出冲突程序并接回原手机，重新运行安装器。卸载会停用任务，按记录的实例恢复 USB 并核实 `usbccgp`。未插原手机或恢复未确认时会保留卸载入口，重连后重试。不会批量删除驱动包。需要 Apple 设备时，恢复后重新打开该应用。

## 实现与构建

- 交互安装通过 UAC 执行系统操作。静默更新不改驱动。需要部署时，在已登录的目标用户的管理员上下文运行 `"Phone Media Setup 0.1.53.exe" /S /EnableIosUsbStack`，按需加 `/NoIosUsbLogin`。非交互 SYSTEM 账号不作为普通登录用户。无手机的内部状态码 10 在安装器显示为等待连接，安装成功退出。已有绑定且原手机离线时保留原记录和服务，内部状态码 14 也映射为安装成功，不会为另一台手机创建等待任务。2 表示设备选择有误，3 表示端口或进程冲突，4 表示绑定失败，6 表示未能验证 USB，7 表示恢复待完成，11/12 为权限问题，13 为组件校验或路径异常。
- 驱动与通信进程分离。受保护的 `%ProgramFiles%\Phone Media USB` 存放组件，state 仅管理员和 SYSTEM 可读写。驱动助手使用 libwdi 提取 libusb-win32。登录任务 `PMD_Netmuxd` 以交互用户的普通权限启动 `netmuxd.exe --libusbk --disable-mdns --host 127.0.0.1 --port 27015`，不需要端口转发。迁移旧版时先通过原有记录清理 qvh 任务与精确的本地 27015→37015 映射。
- 构建机在独立目录放入 [wdi-simple x64](https://github.com/Timocop/libwdi-wdi-releases/releases/tag/v1.0) 和 [netmuxd v0.4.4 x64](https://github.com/jkcoxson/netmuxd/releases/download/v0.4.4/netmuxd-x86_64-pc-windows-msvc.zip) 解压出的 `netmuxd.exe`、`libusbK.dll`、`libusb0.dll`。后者 ZIP 的 SHA-256 为 `22ce6170c066a626a8c6fa008d515067562760182a6e21d2533ff4b78fc2422b`。通过 `PMD_IOS_USB_STACK_DIR` 指向该目录。单文件校验值见 `packaging/windows/ios-usb-stack/binaries.json`。构建时将引导脚本哈希编入 NSIS，提权后核对组件字节再写入受保护目录。这样缩小了旧版执行用户可写脚本的风险，但不能替代安装包签名。随包保留第三方许可及上游地址，正式分发前应核对对应版本的源码提供方式。

## 2026-12-26 验证范围

- **真实 iPhone，分步验证**。在 Windows 11 x64 和已配对的 iOS 27.3 手机上，现有 0.1.50 的 sidecar 经 libusb0 + netmuxd 读取 100 项 AFC 媒体及 JPEG 缩略图。CoreDevice 视频为 1216×2656，约 30 fps，FFmpeg 成功解码 90 帧 HEVC。控制通道已连接，未实际发送触控。单独运行驱动安装助手完成绑定和 USB 身份校验，再用卸载助手恢复同一设备的 `usbccgp`，重装后保留 `libusb0`。
- **最终安装包，无手机升级**。`Phone Media Setup 0.1.53.exe` 为 178,664,187 字节，SHA-256 为 `f13d7946aa20be8499a93e4632e2cf0f1ad73e8e4333eff0e8d4a791a1e3b6f3`。安装向导两项默认勾选，取消驱动后登录选项禁用。在上述机器执行 `/S /EnableIosUsbStack`，从 0.1.50 升到 0.1.53，退出码 0。原用户与原设备记录保留，Windows 记录的驱动仍是 libusb0，未创建等待绑定任务。普通用户的登录任务已启动 netmuxd，仅监听 `127.0.0.1:27015`。
- **安装版界面**。使用独立数据目录启动 Windows 安装版，sidecar 协议 21 就绪。实际点击「检查 iPhone 驱动」提示「未检测到支持的 iPhone。请检查数据线并解锁手机后重试。」无恢复按钮，渲染进程无报错。退出后调试端口已关闭，netmuxd 继续运行。

最终 0.1.53 安装版的媒体、投屏和带手机的完整安装流程**未真机验证**。本次也未覆盖无配对记录的全新系统、首次安装后延迟绑定、多台手机、重新登录、旧版 qvh 自动迁移、其他型号或 ARM64。

---

## 历史记录（0.1.50–0.1.52）

2026-12-15 在 Windows 11 目标机 + 真实 iPhone（iOS 27.2.1）上，`Phone Media` 0.1.49 安装版经**手工替换的 USB 驱动栈**跑通了 CoreDevice USB 投屏画面与触控。随后 0.1.50 把同一驱动栈做成 Windows 安装器的可选实验组件：默认不安装、应用本身不自动改驱动，只有用户勾选或显式传 `/EnableIosUsbStack` 且确认 UAC 时才替换 Apple USB 绑定并安装用户态 usbmuxd。

## 背景与授权范围

- 目标机原先安装 Apple Devices 1.1540.24087.0，但照片只走 WPD，Apple Mobile Device 服务没有给出可用的 usbmux 设备；`idevice_id -l` 始终为空，Windows 侧 iPhone 投屏无法进入 CoreDevice。
- 用户转述 IT 默许（m68530）尝试 **WinUSB + usbmuxd** 路线。实际执行结果是：先试 WinUSB，usbmuxd 1.1.1 无法切换配置；改为 libusb-win32 后仍崩溃；最终使用第三方 qvh 构建的用户态 usbmuxd，在端口 37015 枚举成功，再用系统 `portproxy` 转发到 27015 供应用已有的 usbmux 客户端使用。
- 没有停用、删除或修改 PDD_ACCESS 及其 NAC/Sysmon 等服务，没有离线改 HKLM 注册表或动 `AppleKmdFilter`；只停止了 Apple Devices / Apple Mobile Device 的三个用户态进程，让 usbmuxd 占用本机回环端口。
- **结果最初只覆盖本机这一次手工配置**：libimobiledevice 的 WPD 媒体读取、Apple Devices 应用本身、设备备份/同步、iTunes 均未在该驱动栈下验证，且很可能因 Apple USB 绑定被替换而不可用。0.1.50 安装器集成使流程可重复，但仍是需要管理员、会改 USB 绑定的实验能力，只应在了解并接受这些影响的机器上启用。

## 0.1.50 安装器集成

2026-12-15 起，上述驱动栈作为 **Windows 安装器的可选实验组件** 集成（默认不勾选）：

- 交互安装：附加任务页勾选「安装 iPhone USB 替代驱动栈（实验，需要管理员权限）」；静默安装附加 `/EnableIosUsbStack`，且必须在已经提升的管理员上下文中运行（静默分支传 `-NoElevate`，不会弹 UAC；权限不足则脚本以 12 退出）。未勾选/未传参时，安装器只更新应用，不会改动驱动绑定、计划任务或 27015 端口转发（已有的替代栈保持原样）。
- 组件文件在 `resources/app/native/ios-usb-stack/`：`wdi-simple.exe`、`usbmuxd.exe`、安装/卸载 PowerShell 脚本、`.cmd` 双击入口、说明与第三方许可证。二进制源在构建机 `desktop/artifacts/toolchains/ios-usb-stack/`，不进 Git；哈希清单在 `packaging/windows/ios-usb-stack/binaries.json`，构建脚本的 stage/verify 与 PowerShell 脚本中的 SHA-256 常量保持一致。`desktop/scripts/prepare_windows_ios_usb_stack.py` 负责校验和组装；macOS 交叉脚本用 `--ios-usb-stack-dir`，Windows 原生脚本用 `-IosUsbStackDir`（或 `PMD_IOS_USB_STACK_DIR`），默认读取 `desktop/artifacts/toolchains/ios-usb-stack`。stage/verify 还会逐个计算复制文件（含脚本、README、许可证）的 SHA-256，并与 `packaging/windows/ios-usb-stack/` 中的源文件比对，不一致即拒绝。
- 勾选后，安装器在文件复制完成后调用安装目录的 PowerShell 脚本；脚本用 UAC 自行提权（安装器本身仍是 `RequestExecutionLevel user` 的 per-user 安装器）。脚本只在恰好检测到一个 `USB\VID_05AC&PID_12A8\<serial>` iPhone 复合设备时继续；需要 iPhone 已连接、解锁并已有信任配对记录。脚本停 AppleDevices / AppleMobileDeviceLauncher / AppleMobileDeviceProcess（以及存在时的 Apple Mobile Device Service），把设备绑定到 libusb-win32，随后把 `usbmuxd.exe` 复制到 `C:\ProgramData\Phone Media\ios-usb-stack\`，以 SYSTEM 计划任务 `PMD_Usbmuxd_Qvh` 启动（37015），再加 `netsh interface portproxy` 127.0.0.1:27015→37015，最后调用安装目录的 `resources\bin\idevice_id.exe -l` 验证能读到 UDID。脚本不改动 PDD/NAC/Sysmon 等安全组件。 wdi-simple 的驱动提取目录固定为 `-d $stateDir\wdi-work`，绑定完成后删除，避免在应用安装目录遗留 `usb_driver\`；UDID 校验在 20 秒内轮询最多 40 次，覆盖驱动重新绑定后的短暂空结果。
- 权限与清理：安装器和卸载器从 NSIS 调用 PowerShell 时优先使用 `%WINDIR%\Sysnative\WindowsPowerShell\v1.0\powershell.exe`（64 位），仅在不存在时回退 `$SYSDIR` 路径。脚本先校验内置工具哈希，并只在确认恰好一台 iPhone 后才创建/收紧 `C:\ProgramData\Phone Media\ios-usb-stack`（校验现有目录所有者只能是 Administrators/SYSTEM、拒绝 reparse point，再用 `icacls` 设为仅这两者可写）；未连接或检测到多台 iPhone 时在创建目录前以 2 退出，27015 端口冲突也在创建目录前以 3 退出；这些早退只输出控制台信息，不写 ProgramData 日志。`installed.json` 在停止 Apple 进程或改绑驱动前写入（`complete=false`）；只有 `idevice_id` 实际读到 UDID 后才更新为 `complete=true`，失败退出 6 时仍保持 `complete=false`。安装中途失败不会自动回滚已停用的 Apple 进程、已改绑的驱动、计划任务或部分端口转发；脚本以非 0 退出，保留 `installed.json` 与 `remove-stack.ps1`，需要重新运行安装器或卸载清理。
- 端口与任务：`PMD_Usbmuxd_Qvh` 带 AtStartup 触发器与失败自动重启（允许电池供电时启动）；脚本只放行精确的 `127.0.0.1:27015 → 127.0.0.1:37015` 已有 portproxy 规则，对 27015 的其他监听者/规则以冲突退出，不删除无关映射；启动后核对 37015 的监听进程路径就是刚复制到 ProgramData 的 `usbmuxd.exe`，检查 `netsh` 退出码，并再次核对精确映射。 任务参数固定为 `-f -t -p -l <日志>`，不启用 `-v`/`-w`，避免 libusb 逐包日志在数分钟内写出超过 1 GB 的 `usbmuxd.log`。
- 卸载：卸载器在 `C:\ProgramData\Phone Media\ios-usb-stack\installed.json` 存在时调用 `uninstall-ios-usb-stack.ps1`（安装目录脚本缺失时回退 ProgramData 的 `remove-stack.ps1`）。脚本只删除精确的 27015→37015 portproxy 规则、停止并删除 `PMD_Usbmuxd_Qvh`，然后只针对 `installed.json` 记录的 `instanceId` 尝试恢复 Apple USB 驱动绑定：用 `pnputil /remove-device` + `/scan-devices` 重新枚举，仍为 libusb0 时再尝试删除对应 `oemN.inf` 驱动包并重扫。只有设备重新出现且 `DEVPKEY_Device_Service` 回到 `usbccgp` 才算恢复成功；手机不在、超时、服务为空/仍为 libusb0/其他值都会保留 `remove-stack.ps1` 与 `driver-restore-pending.txt` 并返回 7。`installed.json` 缺失、损坏或实例格式无效时不会回退到任意 iPhone，而是不猜测设备、保留恢复入口并返回 7。任务注销、usbmuxd 进程停止、精确 portproxy 删除与栈目录删除均逐项核对；任一清理失败或未确认时保留栈目录、`remove-stack.ps1` 和 `cleanup-pending.txt` 并返回 7，不再打印“已移除”。静默卸载传 `-NoElevate`、不弹 UAC，必须在管理员上下文执行；非管理员时脚本返回 12，NSIS 仍会删除 Phone Media 应用文件但保留替代栈清理，卸载器最终返回 12。交互卸载会由脚本请求 UAC。脚本不会自动重新启动 Apple Devices 或其服务。
- 因为 usbmuxd 运行在 ProgramData 的副本上，安装器升级覆盖 `%LOCALAPPDATA%\Programs\Phone Media` 时不会锁定正在运行的它。若手机没连接、UAC 被拒绝、驱动绑定失败或验证不到 UDID，安装脚本以非零退出，安装器仍完成 Phone Media 的安装，但会以脚本的同一非零退出码结束（交互弹窗说明并提示日志；静默模式只写 DetailPrint，不再固定返回 0）。失败可能已经停用了 Apple 进程、改绑了驱动或留下计划任务/portproxy，脚本不做自动回滚；用户可接好手机后重新运行安装器并再次勾选，或卸载 Phone Media 让卸载器根据提前写入的 `installed.json` 清理已做的改动（未连接手机的 exit 2 在创建目录前返回，无残留）。脚本日志在 `C:\ProgramData\Phone Media\ios-usb-stack\logs\`；退出码见同目录 `README.txt`。
- 仍是实验能力：只支持已连接、解锁并已信任的单台 `VID_05AC&PID_12A8` iPhone（不支持 iPad/恢复模式/其他 PID）；会替换 iPhone 的 USB 驱动绑定，停用 Apple 设备进程；在替代栈启用期间 Apple Devices/iTunes 的 USB 连接、备份、同步可能不可用；不自动安装 Apple 设备、不自动建立信任、不保证 Windows 10 或非管理员令牌。带 `/S` 的静默卸载传 `-NoElevate`，不会弹 UAC，需要在管理员上下文执行，否则脚本返回 12 且替代栈清理保留。**尚未修复的 P1**：自提权脚本位于当前用户可写的安装目录，UAC 提权前无法校验其完整性，同用户低权限进程可在 UAC 前替换脚本。在引入签名 helper 或可信管理员执行入口前，仅应在受信用户和受控机器上使用，不应把 0.1.50 作为不受信环境的分发版本。安装/卸载不会重启被停止的 Apple 进程/服务；应用自身用 Wintun 建立 CoreDevice 隧道仍需管理员令牌，普通非提升双击启动未验证。脚本在 UAC 提权前不对安装目录内的脚本做哈希/签名校验，且 `pnputil /delete-driver ... /force` 回退会强制卸载对应 OEM 驱动包；只应在可信的当前用户环境中使用。第三方工具许可与来源见同目录 `THIRD-PARTY-NOTICES.txt` 和上述来源表。

## 已验证结果

- **0.1.50 安装器 final2 真机验证（2026-12-15，Windows 11 + 真实 iPhone iOS 27.2.1）**：final2 安装器 `Phone Media Setup 0.1.50.exe` 228,370,924 B，SHA-256 `fde390a601255fee9eeb7ca5ad89e221dcc76e051f243bf4a503cb57064a8e25`。先保留手工栈运行 `/S /EnableIosUsbStack`：exit 0；helper 日志把任务从 `C:\Windows\Temp` 手工路径迁到 `C:\ProgramData\Phone Media\ios-usb-stack\usbmuxd.exe`，使用 SYSTEM 计划任务（AtStartup、失败重试 3 次/1min），37015/27015 监听和精确 portproxy，`idevice_id` SUCCESS，`installed.json complete=true`；驱动当时已为 libusb0，因此跳过重新绑定。0.1.50 安装版显示真实 iPhone 与 100 项媒体；投屏 UI harness 两轮 5/5（1216×2656 H.264，控制 connected）；真实画布滑动记录到 8/8 输入命令成功，但背景在播放视频，截图差异不能单独归因于手势，不把生效写成已证实；投屏后续出现 `stream_stalled` 和 `TimeoutError`，原因未查清。卸载 `Uninstall.exe /S` exit 0，设备父/子恢复 `usbccgp` + `WUDFWpdMtp`，任务、端口转发、栈目录与应用目录移除。无手机分支（helper `admin=True; ps64=True` → `NO_IPHONE` exit 2，旧栈/端口保持、ACL 收紧）仍如早前实测保持有效。
- **0.1.50 安装器 final3 真机复测（2026-12-16，Windows 11 + 真实 iPhone iOS 27.2.1）**：final3 安装器 `Phone Media Setup 0.1.50.exe` 228,386,444 B，SHA-256 `bf3c93b1f454398ad7f491657a716f3dc5c4df2f3afb1ce5260aa507aec00241`。iPhone 重新稳定后执行 `/S /EnableIosUsbStack`：外层 exit 0（88,337 ms）；helper 10:49:04 开始，10:49:05 找到 usbccgp 复合设备，10:49:50 `wdi-simple exit=0` / `driver binding OK: service=libusb0`，10:49:52 注册并启动 ProgramData 计划任务，10:49:53 portproxy add exit 0，10:49:56 `SUCCESS: iPhone UDID visible through 27015 -> 37015`，`installed.json complete=true`；任务参数为 `-f -t -p -l`（无 `-v`/`-w`）、监听 37015 为 ProgramData 的 `usbmuxd.exe`，`idevice_id.exe -l` 返回 UDID；`wdi-work` 已清理且安装目录无 `usb_driver\`。`usbmuxd.log` 10:51:02 为 1,649 B，10:51:26–10:52:21 的 12 次采样恒为 1,649 B，卸载前 1,689 B。卸载 `Uninstall.exe /S` exit 0（21,294 ms），任务/端口/portproxy/栈目录/安装目录/installed.json 移除，PnP 恢复 `usbccgp` + `WUDFWpdMtp`，10:55:53 复查仍为 `APPLE_PRESENT=2` 且无 WPD 重连循环。首次 10:37 真机尝试遇 iPhone WPD/MTP 约 1 秒重连（`NO_IPHONE`，未改驱动/无 installed.json），重连稳定后重跑成功；详见证据报告。
- **2026-12-16 深度 CR、源码修复与新构建（未真机复测）**：独立静态 CR 报告（`desktop/artifacts/windows-deep-cr-20261216/report.md`）列出 P1 2 项、P2 4 项、P3 5 项；lead 复核后修复 P1-2、P2-1～P2-4（P2-4 采用报告允许的“明确部分状态 + 非零退出”，未实现自动回滚）、P3-1～P3-4；P3-5 按支持 Windows WPD Apple 设备（含 iPad）文档化，iPad 未真机验证。卸载现在只有观察到记录实例回到 `usbccgp` 且任务/进程/portproxy/目录清理全部确认才 exit 0；记录缺失/损坏、服务未知、清理失败或超时均保留恢复入口并 exit 7。静默安装/卸载传 `-NoElevate` 并传播非零退出码；无手机/多手机/端口冲突在创建 ProgramData 目录前早退。**未修复 P1-1**：UAC 自提权前脚本位于用户可写安装目录，仍须签名 helper 或可信执行入口后才可作为不受信环境的分发版本。CR 修复版安装器 `Phone Media Setup 0.1.50.exe` **229,184,630 B，SHA-256 `79a00deeb1f58b85c4b828dfe169a8517fb7f8865ae2158aaf65dad1d30dfd34`**（构建 202 秒，NSIS 0.1.50.0，staging 790M/809,372 KiB、`.pyc` 0；`install-ios-usb-stack.ps1` sha256 `d8059e358a22be5e83b09f1db5d3794c544bc47ed1ae46c0c8a1b57ba0c3c2ba`，`uninstall-ios-usb-stack.ps1` sha256 `d3b1c43356378be816f07c547ef1db3f3a9090e1d903b451dd050c27dc231c8e3`）。2026-12-16 在 Windows 11 目标机无手机实测（旧版已卸载、无 Apple USB 设备、无任务/端口）：`/S` **exit 0，35,758 ms**，安装版 0.1.50，不创建栈目录/任务/监听；`/S /EnableIosUsbStack` **exit 2，34,313 ms**（`NO_IPHONE`），不创建 ProgramData 栈目录或 `installed.json`，应用保留 0.1.50；`/S` 卸载 **exit 0，5,103 ms**，应用目录、卸载注册表项、任务、端口、栈目录均无残留；随后复查仍为干净卸载态（无 Phone Media 进程、无任务/监听，Apple USB 仍走 `usbccgp` / `WUDFWpdMtp`，APPLE_COUNT=0）。离线回归：typecheck rc=0、renderer **335/335**、MCP **24/24**、desktop **849 OK (skipped=12)**、root **229 OK (skipped=17)**、`test_windows_ios_usb_stack` + `test_coredevice_runtime_profile` 定向 **19/19 OK**；Windows PowerShell 5.1 AST 解析两个脚本 ERRORS=0。**CR 修复版没有再次在真实 iPhone 上绑定/投屏复测；上面的 final3 真机结果属于 CR 前构建。** 证据：`desktop/artifacts/manual-test/final-0150-20261216/`（`results/win-verify-no-phone.txt`、`win-pre-state.txt`、`win-post-state.txt`、`logs/`）与 `desktop/artifacts/windows-deep-cr-20261216/report.md`。最终 0.1.50 发布构建（229,199,802 B，SHA-256 `852fac3dee3d453ffc4c5587f8c7a33e6700ec0058598175ee6f211f488e1618`，构建 285 秒，staging 790M/809,356 KiB、`.pyc` 0）在冗余清理后基于当前源码重新交叉构建，已发布线上；staging 的 Python/renderer 与仓库逐文件一致，install/uninstall 脚本哈希仍为 `d8059e35…` / `d3b1c433…`。CR 后发布构建仅做无手机 staging/构建校验，未再真机复测。
- **final2 重新绑定复测发现的问题与 final3 修复（2026-12-15）**：卸载恢复 usbccgp 后再次运行 final2 的 `/S /EnableIosUsbStack`，wdi-simple 成功把服务从 usbccgp 绑到 libusb0（exit 0）并启动任务；但发现：① `-v -v -w` 使 `usbmuxd.log` 在约 17 分钟内增长到 1.04 GB，重新绑定后约 3 分钟已达 0.73 GB；② 安装脚本在启动任务后立即校验 `idevice_id`，早于设备重新枚举约 2 秒，误报 `IDEVICE_ID_EMPTY`（退出码 6，外层安装器仍 exit 0，手机随后约 2 秒即出现）；③ `wdi-simple` 未指定 `-d`，在应用安装目录留下 `usb_driver\`（libusb-win32 驱动文件，卸载器不会删除未知目录）。源码已修复：任务参数改为 `-f -t -p -l`（无 -v/-w）；UDID 最多轮询 40×500ms（20 秒）；wdi-simple 以 `-d $stateDir\wdi-work` 指定提取目录并在绑定后清理；`install-ios-usb-stack.ps1` sha256 `93b19b67d541e996e48d9926eac903b349083240d433b2ed704cc6ed0f065b07`。**final3 修复版安装器 228,386,444 B，SHA-256 `bf3c93b1f454398ad7f491657a716f3dc5c4df2f3afb1ce5260aa507aec00241`（NSIS 0.1.50.0）在 2026-12-16 真机复测通过（见上一条）**。非真机回归：typecheck rc=0、renderer 323/323、MCP 24/24、desktop 831 OK (skipped=13)、root 229 OK (skipped=17)、stack 测试 12/12。下文的手工栈真机结果是 0.1.49 的记录。

- iPhone 接入后，`libimobiledevice` 兼容的 `idevice_id -l`（应用包内 `resources/bin/idevice_id.exe` 与 qvh 工具）返回带连字符的 40 位 UDID；`idevicepair validate` 通过，`ideviceinfo` 返回 `ProductVersion=27.2.1`。
- 使用应用自带 `resources/app/runtime/python.exe` 在安装目录运行探测：`media.list` 返回 100 项；`mirror.start` 成功（`transport=h264`，1216×2656，fps 60，`audioSupported=false` / `audioReason=audio_disabled`），首个关键帧约 234–344 ms，首帧约 1.6–1.8 s；3 秒状态帧数 171–173，sourceFps 约 56.5。
- 安装版主页面显示设备为 iPhone、状态「USB 已信任」，可见 80 张照片 / 20 个视频（100 项）；投屏 UI harness 5/5 PASS：`openMirrorWindow({hideHome:false})` 后 canvas 为 1216×2656 H.264，3 秒 157 帧（约 59.5 fps），控制 `connected`（buttons、clipboard、rotate、textInput、nativeScroll 均可用）。
- 真实触控：在锁屏上通过渲染层投屏 canvas 发送一次从底部 (0.5, 0.94) 到 (0.5, 0.38) 的竖向滑动，前后截图哈希变化，画面从时钟锁屏变为带锁图标与 Face ID 指示的界面，harness 判定 PASS。
- 未验证：音频（测试中未开启）、文字输入、剪贴板、滚轮/多指、MCP、OCR、QuickTime 后备、长时间稳定性、普通非管理员运行（该机计划任务实际仍是 High Mandatory Level 令牌）以及当前驱动栈下 WPD/AFC 媒体读取。

## 组成与来源

| 组成 | 说明 | SHA-256（证据目录内工具） |
| --- | --- | --- |
| wdi-simple | [Timocop/libwdi-wdi-releases](https://github.com/Timocop/libwdi-wdi-releases) v1.0 x64 内工具，用于绑定 WinUSB / libusb-win32 | `27b6d9847d874674b7c412af124acf64b0b1efa397e3bbea8eab9950a6a08ee0`（3,976,704 B） |
| usbmuxd（qvh） | [chotgpt/quicktime_video_hack_windows](https://github.com/chotgpt/quicktime_video_hack_windows) 仓库 `tool/usbmuxd.exe`（HEAD `9e67447`，2026-03-05；`-h` 显示 build `<usbmuxd_jd>` / `Feb 2 2024`）。固定监听 37015，会自动把设备切到配置 5（QuickTime/调试接口）。 | `9d8253830bebddafd0444e1e8a04a9a35615a9666070ed20619aa379d1c60707`（2,757,632 B） |
| libimobiledevice-win32 1.1.1 构建 | imobiledevice-net v1.3.17 的 win-x64 包中的 `usbmuxd.exe`（仅尝试，已弃用） | 证据目录 `tools/usbmuxd-win64/` |
| libusb-win32 1.2.6.0 | 经 wdi-simple 绑定的驱动包（libwdi 生成 `oem4.inf`，service `libusb0`，class `libusb-win32 devices`） | 由 wdi-simple 从内置包安装 |

这些二进制不进入 Git；0.1.50 起由构建脚本从 `desktop/artifacts/toolchains/ios-usb-stack/` 校验并打包进 Windows 安装器的可选组件（原手工验证用的副本保留在 `desktop/artifacts/manual-test/windows-ios-mirror-20261215/tools/`）。第三方二进制未经本仓库审计，qvh usbmuxd 会以 SYSTEM 计划任务运行；不应把该做法当作无风险的长期方案。

## 实际步骤（复现参考）

1. **记录并停止占用设备的进程**：保存 `Get-PnpDevice`（含隐藏设备）快照；停止 `AppleDevices.exe`、`AppleMobileDeviceLauncher.exe`、`AppleMobileDeviceProcess.exe`（结束前确认没有备份/同步任务）。保留 PDD 安全组件不动。
2. **第一次绑定 WinUSB（失败分支）**：目标父设备为 `USB\VID_05AC&PID_12A8\<序列号>`（Apple Mobile Device USB Composite Device）。`wdi-simple.exe -n "Apple iPhone (WinUSB)" -m "Apple Inc." -v 0x05ac -p 0x12a8 -t 0 -s -l 2` 成功绑定后，imobiledevice-net 的 usbmuxd 能打开设备并尝试 config 1→4，但它还需要 libusb-win32 的 `set_configuration`，随后报找不到设备、0 devices。
3. **改绑 libusb-win32**：`wdi-simple.exe -n "Apple iPhone (libusb-win32)" -m "Apple Inc." -v 0x05ac -p 0x12a8 -t 1 -s -l 2`。此时设备父节点变为 `libusb-win32 devices` / service `libusb0`，原 WPD `MI_00` 子接口消失。imobiledevice-net 1.1.1 构建仍先后以 `0xC0000374`（堆损坏）、`0xC0000005`（`libusb-1.0.dll` 偏移 `0x7726`）崩溃，弃用。
4. **启动 qvh usbmuxd**：将其 `tool/` 目录复制到 `C:\Windows\Temp\pmd-winusb-20261215\qvh-tool`；在管理员 PowerShell 注册并启动 SYSTEM 计划任务（`PMD_Usbmuxd_Qvh`）：

   ```powershell
   $a = New-ScheduledTaskAction -Execute 'C:\Windows\Temp\pmd-winusb-20261215\qvh-tool\usbmuxd.exe' `
     -Argument '-f -t -v -v -w -p -l C:\Windows\Temp\pmd-winusb-20261215\qvh-usbmuxd.log' `
     -WorkingDirectory 'C:\Windows\Temp\pmd-winusb-20261215\qvh-tool'
   $p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
   $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
   Register-ScheduledTask -TaskName 'PMD_Usbmuxd_Qvh' -Action $a -Principal $p -Settings $s
   Start-ScheduledTask -TaskName 'PMD_Usbmuxd_Qvh'
   ```

   日志应出现 `Found interface 1`、`endpoints 04/85`、`Connected to v2.0 device 1`，`usbmuxd.exe` 进程存活且 37015 在监听。
5. **端口转发**：管理员 `cmd` 执行 `netsh interface portproxy add v4tov4 listenport=27015 listenaddress=127.0.0.1 connectport=37015 connectaddress=127.0.0.1`。应用及 `afc_backend.py` 只认标准 27015。验证 `qvh-tool/idevice_id.exe -l` 返回 UDID，且 `%LOCALAPPDATA%\Programs\Phone Media\resources\bin\idevice_id.exe -l` 也返回同一 UDID。
6. **手机解锁并信任**：首次 `ideviceinfo` 报 `Password protected (-17)` 属手机锁定正常表现；在手机上确认信任后 `idevicepair validate` 返回 `SUCCESS: Validated pairing`，设备出现在 Phone Media。
7. **补 `pytun-pmd3`（见下文运行时缺陷）**，然后启动安装版验证媒体列表、投屏与触控。

## 运行时缺陷与修复

- **现象**：安装版进入 CoreDevice 连接时报 `ModuleNotFoundError: pytun_pmd3`。`desktop/scripts/prepare_coredevice_runtime.py` 的 `MACOS_ONLY_PACKAGES` 错误地把 `pytun-pmd3` 列为 macOS 专用，实际它提供 Windows Wintun 支持。
- **修复**：`MACOS_ONLY_PACKAGES` 只保留 `ioregistry`；交叉准备 win32 运行时后额外检查 `site-packages/pytun_pmd3/wintun.py` 和 `wintun/bin/amd64/wintun.dll` 是否存在（缺失报 `staged win32 runtime missing pytun-pmd3 Wintun support`）。`pytun-pmd3 3.0.3` 的 wheel `pytun_pmd3-3.0.3-py3-none-any.whl`（766,465 B，sha256 `d3e884bb907d6050ba4f9e680392a67d8590dbee47c7ae0b638b13105ae562e1`）包含 `wintun.dll` 427,552 B；隧道用 `WintunCreateAdapter`，**需要管理员权限**。
- 重新生成 `desktop/artifacts/coredevice-runtime-win32`：`desktop/artifacts/coredevice-prep-venv/bin/python desktop/scripts/prepare_coredevice_runtime.py desktop/artifacts/coredevice-runtime-win32 --target-platform win32 --python-version 3.12`（系统 python 缺 truststore；用准备 venv 的 3.14.2）。结果为 41 packages / 2,459 files / 48.6 MiB + sources。
- 0.1.49 的真机测试是**手工**把 `pytun_pmd3` 解压到目标机已安装的 `resources/app/native/coredevice-runtime/site-packages`（未改安装版 manifest）；0.1.49 安装包本身没有带上该修复。0.1.50 重建已把 `pytun_pmd3` 与 `wintun.dll` 打入安装包，并在打包的 stage/verify 中强制检查这两个文件。
- 另修复 `desktop/python/h264_transport.py` 的 `status()` 在 Windows 粗粒度时钟下首帧统计跨度为 0 时的除零（`span > 0` 才计算 fps，否则 0.0）；新增 `desktop/tests/test_h264_status_fps.py` 与 `desktop/tests/test_coredevice_runtime_profile.py`。

## 如何恢复普通 Apple 驱动栈

0.1.50 安装器集成的卸载器会自动调用 `uninstall-ios-usb-stack.ps1` 执行下面的 1–3 步；下面的手工步骤用于没有走安装器组件、或清理脚本失败/手机当时未连接的情况。

1. 退出 Phone Media；以管理员停止并取消注册 `PMD_Usbmuxd_Qvh`（`Stop-ScheduledTask` / `Unregister-ScheduledTask`），结束残留 `usbmuxd.exe`。
2. 删除端口转发：`netsh interface portproxy delete v4tov4 listenport=27015 listenaddress=127.0.0.1`。
3. 在设备管理器中找到「libusb-win32 devices → Apple iPhone (libusb-win32)」，右键卸载设备并**不**删除驱动包，然后扫描硬件改动；或将设备插到另一 USB 口触发重新枚举。若仍绑定 libusb-win32，可用 `pnputil /enum-drivers` 找 `oem4.inf`，`pnputil /delete-driver oem4.inf /uninstall /force` 后重新插线，让 Windows 重新选择 Apple USB 驱动（本机 `oem118.inf appleusb.inf` 538.0.0.0 仍在驱动存储）。
4. 重新启动 Apple Devices / Apple Mobile Device 服务，确认侧栏能看到 iPhone、`idevice_id -l` 可用；应用设置「iPhone 连接通道」恢复 WPD 时检查媒体读取。

**本机当前状态（2026-12-16 10:56 收尾时）**：0.1.50 已卸载，USB 父/子设备恢复为 `usbccgp` + `WUDFWpdMtp`，`PMD_Usbmuxd_Qvh` 与 portproxy 已移除、栈目录已清理；iPhone 在线且稳定（APPLE_PRESENT=2），10:55:53 复查无 WPD 重连循环；Apple Devices 进程保持停止，PDD 服务未改。final3 安装器仍在 `C:\Windows\Temp\pmd-ios-usb-installer-0150-final3.exe`。完整操作记录、截图、日志、harness 与结果见 [证据报告](../../artifacts/manual-test/windows-ios-usb-installer-20261215/report.md)。
