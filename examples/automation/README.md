# 自动化脚本示例

本目录存放“自动化脚本”功能的示例脚本。应用会通过环境变量把当前选中的目标设备告诉脚本，脚本可以使用真实的 adb 或 libimobiledevice 命令操作自己的设备。

## 在应用中使用

1. 用 USB 连接并授权一台 Android 或 iPhone；Windows 上通过 WPD 通道显示的 iPhone，以及 HarmonyOS 设备，不提供脚本执行。
2. 在设备列表中选中目标设备。
3. 点击顶栏的“自动化脚本”按钮，在控制台窗口选择本目录里的 `device_info.py`，然后点“运行”。
4. 应用会用自带的 Python 解释器运行脚本，工作目录是脚本所在目录，并以流式方式显示输出；运行开始时目标设备已固定，中途切换设备不会改变本次运行的环境变量。
5. 需要提前结束时点“停止”，应用会终止脚本及其子进程。

## 应用内运行验证（2026-10-23）

在 macOS 27.0.1 + 真实 Android 设备（Xiaomi 23127PN0CC，Android 16 / SDK 36）上，用本目录的 `verify_real_device.py` 通过真实 Tk 界面完成端到端验证：

```bash
python3 examples/automation/verify_real_device.py
```

脚本会真实打开应用与自动化控制台，共 42 项检查全部通过（约 8 秒）：

- 在控制台运行 `device_info.py`，状态“完成 · 退出码 0”，输出流式出现，型号 / Android 版本 / SDK 与独立 `adb shell getprop` 一致；
- 环境变量按“在终端手动运行”一节的约定注入，工作目录为脚本目录，解释器为应用解释器；
- 运行带子进程的脚本时点“停止”，状态变为“已停止”，根进程与子进程都退出且 `pgrep` 无残留，停止后可再次运行；
- 运行中关闭控制台（确认停止）或关闭应用，脚本都会被停止且无残留；
- 900+ 行输出后界面只保留 407 行并出现“已省略 502 行输出”，超过 4000 字符的单行被截断为 4000 字符加省略号；
- 尚未发现设备时“运行/停止”禁用、设备提示与后缀提示正确；无可用设备时的控件禁用状态同时由 `python3 app.py --smoke-test` 覆盖。

未验证：iPhone 真机（当前 `idevice_id -l` 为空）、Windows 主机与便携包。脚本使用的临时探测脚本会自动删除，结构化内存日志写入临时目录，不写用户正式日志。

## 在终端手动运行

应用注入的环境变量如下，手动运行时需要自己设置：

- 通用：`PHONE_DEVICE_PLATFORM`（`android` 或 `ios`）、`PHONE_DEVICE_ID`、`PHONE_DEVICE_NAME`、`PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`
- Android：`PHONE_DEVICE_SERIAL`、`ANDROID_SERIAL`
- iPhone：`PHONE_DEVICE_UDID`、`UDID`

macOS / Linux 终端（把尖括号里的值换成 `adb devices -l` 或 `idevice_id -l` 的真实结果）：

```bash
cd examples/automation
PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 device_info.py
```

```bash
PHONE_DEVICE_PLATFORM=ios \
PHONE_DEVICE_ID=<UDID> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_UDID=<UDID> \
UDID=<UDID> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 device_info.py
```

Windows PowerShell：

```powershell
cd examples\automation
$env:PHONE_DEVICE_PLATFORM = "android"
$env:PHONE_DEVICE_ID = "<SERIAL>"
$env:PHONE_DEVICE_NAME = "<设备名>"
$env:PHONE_DEVICE_SERIAL = "<SERIAL>"
$env:ANDROID_SERIAL = "<SERIAL>"
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONIOENCODING = "utf-8"
python device_info.py
```

终端里需要能直接执行 `adb`（Android）或 `idevice_id` / `ideviceinfo`（iPhone）。找不到 adb 时可设置 `PHONE_MEDIA_ADB` 指向 adb 的完整路径；iPhone 需要安装 libimobiledevice。

## device_info.py

- 只使用 Python 标准库，不依赖任何第三方包；
- Android：先执行 `adb devices -l` 确认目标序列号存在，再读取 `get-state` 和 `getprop` 的型号、厂商、品牌、Android 版本与 SDK 版本；
- iPhone：先执行 `idevice_id -l` 确认目标 UDID 存在，再用 `ideviceinfo -k` 读取设备名称、机型标识、iOS 版本与系统构建号；
- 设备未连接、未授权或工具缺失时打印真实错误并以非零退出码结束，不会返回模拟数据；
- 退出码：0 成功，1 工具或设备错误，2 环境变量缺失/平台值无效。

## 更多说明

完整功能说明、脚本类型、环境变量表、自定义虚拟环境、日志上限、停止行为和验证状态见 [`docs/automation-scripts.md`](../../docs/automation-scripts.md)。
