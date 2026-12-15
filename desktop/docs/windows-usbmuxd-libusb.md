# Windows 手工 usbmuxd / libusb-win32 驱动栈（真机验证记录）

2026-12-15 在 Windows 11 目标机 + 真实 iPhone（iOS 27.2.1）上，`Phone Media` 0.1.49 安装版经**手工替换的 USB 驱动栈**跑通了 CoreDevice USB 投屏画面与触控。这是排障与验证记录，**不是**应用的自动功能：应用不会安装驱动、替换 Apple Devices、改 USB 绑定或要求管理员权限。

## 背景与授权范围

- 目标机原先安装 Apple Devices 1.1540.24087.0，但照片只走 WPD，Apple Mobile Device 服务没有给出可用的 usbmux 设备；`idevice_id -l` 始终为空，Windows 侧 iPhone 投屏无法进入 CoreDevice。
- 用户转述 IT 默许（m68530）尝试 **WinUSB + usbmuxd** 路线。实际执行结果是：先试 WinUSB，usbmuxd 1.1.1 无法切换配置；改为 libusb-win32 后仍崩溃；最终使用第三方 qvh 构建的用户态 usbmuxd，在端口 37015 枚举成功，再用系统 `portproxy` 转发到 27015 供应用已有的 usbmux 客户端使用。
- 没有停用、删除或修改 PDD_ACCESS 及其 NAC/Sysmon 等服务，没有离线改 HKLM 注册表或动 `AppleKmdFilter`；只停止了 Apple Devices / Apple Mobile Device 的三个用户态进程，让 usbmuxd 占用本机回环端口。
- **结果只覆盖本机这一次手工配置**：Libre/imobiledevice 的 WPD 媒体读取、Apple Devices 应用本身、设备备份/同步、iTunes 均未在该驱动栈下验证，且很可能因 Apple USB 绑定被替换而不可用。生产用户不应直接照做。

## 已验证结果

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

这些二进制都没有进入 Git 或发布包，仅保留在 `desktop/artifacts/manual-test/windows-ios-mirror-20261215/tools/`。第三方二进制未经本仓库审计，qvh usbmuxd 在测试机以 SYSTEM 计划任务运行；不应把该做法当作长期方案。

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
- 本次真机测试是**手工**把 `pytun_pmd3` 解压到目标机已安装的 `resources/app/native/coredevice-runtime/site-packages`（未改安装版 manifest）；0.1.49 安装包本身尚未带上该修复，需要后续重新打包发布。
- 另修复 `desktop/python/h264_transport.py` 的 `status()` 在 Windows 粗粒度时钟下首帧统计跨度为 0 时的除零（`span > 0` 才计算 fps，否则 0.0）；新增 `desktop/tests/test_h264_status_fps.py` 与 `desktop/tests/test_coredevice_runtime_profile.py`。

## 如何恢复普通 Apple 驱动栈（未在本机执行）

1. 退出 Phone Media；以管理员停止并取消注册 `PMD_Usbmuxd_Qvh`（`Stop-ScheduledTask` / `Unregister-ScheduledTask`），结束残留 `usbmuxd.exe`。
2. 删除端口转发：`netsh interface portproxy delete v4tov4 listenport=27015 listenaddress=127.0.0.1`。
3. 在设备管理器中找到「libusb-win32 devices → Apple iPhone (libusb-win32)」，右键卸载设备并**不**删除驱动包，然后扫描硬件改动；或将设备插到另一 USB 口触发重新枚举。若仍绑定 libusb-win32，可用 `pnputil /enum-drivers` 找 `oem4.inf`，`pnputil /delete-driver oem4.inf /uninstall /force` 后重新插线，让 Windows 重新选择 Apple USB 驱动（本机 `oem118.inf appleusb.inf` 538.0.0.0 仍在驱动存储）。
4. 重新启动 Apple Devices / Apple Mobile Device 服务，确认侧栏能看到 iPhone、`idevice_id -l` 可用；应用设置「iPhone 连接通道」恢复 WPD 时检查媒体读取。

**本机当前状态（2026-12-15 收尾时）**：USB 父设备仍绑定 libusb-win32；`PMD_Usbmuxd_Qvh` 与 portproxy 保留以便继续验证；Apple Devices 三进程保持停止；PDD 服务未改。临时提权/E2E 计划任务用后删除，应用以无 CDP 的干净实例重启。完整操作记录、截图、日志、harness 与结果见 [证据报告](../../artifacts/manual-test/windows-ios-mirror-20261215/report.md)。
