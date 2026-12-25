# 自动化脚本（Android / iPhone）

本应用可以在本机运行用户自己的自动化脚本，并把当前选中的手机作为目标设备传给脚本。本文档说明功能边界、脚本类型、环境变量、自定义 Python 环境、日志与停止行为、安全边界和当前真实验证状态。

> 前端差异：本文档主体描述 Tk 主应用（`app.py`）的自动化控制台。`desktop/`（Electron）控制台已改为从预设目录 `examples/automation` 的**下拉列表**选择脚本（安装版读取应用包内 `examples/automation`），**不再弹出系统原生文件选择框，也没有手动路径输入框**；只列出顶层、当前平台后缀、非隐藏的普通文件（忽略子目录/符号链接，按名称排序，最多 200 项），启动时再用 realpath 校验脚本位于预设目录内、非符号链接、长度 ≤4096；空列表/读取失败/选择不在列表有中文状态与刷新/重试；选中 `pdd_goods_ocr_search.py` 时另有「商品 goodsId」「OCR 目标」输入框（留空使用配置），面板已精简去掉重复脚本文件卡片与说明文案。详见 [`desktop/docs/automation-scripts.md`](../desktop/docs/automation-scripts.md)。下文“选择…”按钮、路径输入框及原生选择框的说明属于 Tk 主应用。

相关文件：

- 示例脚本：[examples/automation/pdd_goods_ocr_search.py](../examples/automation/pdd_goods_ocr_search.py)（本目录仅保留的示例；仅支持真实 Android，使用 adb、`uiautomator dump`、macOS 的 `pmd-ocr` helper 与应用自带的只读控制剪贴板组件粘贴链接（不切换输入法）；脚本逻辑用 Python 标准库，Windows 未验证）
- 拼多多示例配置：[examples/automation/pdd_goods_ocr_search.config.json](../examples/automation/pdd_goods_ocr_search.config.json)
- 示例说明：[examples/automation/README.md](../examples/automation/README.md)
- 实现模块：`automation_backend.py`（脚本校验、环境变量与子进程执行，不含界面代码）；桌面端预设目录列表与启动路径校验在 `desktop/src/shared/automation-scripts.ts`（主进程 IPC `automationListScripts`）

## 功能说明

1. 连接并选中一台 Android 手机或 iPhone。
2. 点击主窗口顶栏右侧的“自动化脚本”按钮（或投屏窗口右侧 44px Dock 底部的“自动化脚本”按钮）：投屏窗口存在时，脚本控制台嵌入投屏窗口右侧 420px 面板，投屏画面保留在左侧，不另开窗口；无投屏时回退独立的脚本控制台窗口（不阻塞主窗口）。
3. 点击“选择…”选择本地脚本（也可以直接在输入框输入或粘贴脚本绝对路径），然后点“运行”。桌面端（`desktop/`）无“选择…”与路径输入框，改为从“选择脚本”下拉列表中选择预设目录 `examples/automation` 中的脚本（见上及桌面端文档）。
4. 运行开始时，应用把当前选中的设备固定为本次目标；运行期间在设备列表切换设备不会改变已注入的目标设备。控制台右上角会显示“运行目标：Android · 设备名”。
5. 脚本的输出以流式方式显示在“运行日志”里；窗口同时显示“运行中 · N 秒”、“完成 · 退出码 0 · 耗时”、“失败 · 退出码 N”、“已停止”等状态。
6. 同一时间只运行一个脚本；运行期间“选择…”、路径输入框和“运行”按钮不可用，只保留“停止”。
7. “停止”会终止脚本进程（macOS / Linux 下连同脚本所在的进程组，Windows 的差异见“输出、日志上限与停止行为”）；关闭控制台窗口时如果脚本仍在运行，会先询问是否停止（投屏共窗模式下关闭投屏窗口同样会先询问，确认后先停止脚本再关闭窗口），退出应用时会强制停止。
8. 脚本输出只显示在控制台窗口，不写入应用的内存诊断日志（`memory.jsonl`）。与自动化脚本相关的事件只记录平台、脚本后缀、成功/停止、退出码、耗时和子进程 PID，不记录脚本输出和设备 ID。

投屏共窗模式的行为边界：打开投屏时，只有从未运行过脚本（`idle`）的独立控制台会并入投屏窗口并初始展开；运行中或已有结束结果（`succeeded`/`failed`/`stopped`）的独立控制台不会强制关闭，避免丢失日志与结果。收起面板不中断脚本；全屏时面板是右侧覆盖抽屉；面板内 `Esc` 只收起面板，不发送 Android 返回键。实验功能开关只控制入口显隐，关闭不会关闭已展开的面板或已打开的控制台，也不会中断脚本。

控制台没有脚本参数输入框；需要把配置传给脚本时，请让脚本读取自己的配置文件、环境变量或固定的相对路径。

桌面端脚本来源与安全限制：仅允许预设目录 `examples/automation`（开发态仓库根目录；安装版为 `Resources/app/examples/automation`）内的普通文件。控制台脚本列表读取该目录顶层文件（忽略 `.` 开头隐藏文件、子目录与符号链接，后缀按宿主平台过滤且不区分大小写，按文件名排序，最多 200 项；空目录、目录缺失或不可读给出中文错误）。启动脚本时主进程再次校验：必须为绝对路径、长度不超过 4096、无 NUL、后缀受支持、`lstat` 为普通文件且不是符号链接、`realpath` 位于预设目录内（拒绝 `..` 穿越及同前缀兄弟目录）。自动发现或外部路径无法绕过该限制；启动后 sidecar 仍复用 `automation_backend` 的后缀/脚本校验。

## 支持边界

| 设备类型 / 通道 | 是否支持脚本执行 | 说明 |
| --- | --- | --- |
| Android（ADB，macOS / Windows） | 支持 | 需要 ADB 已识别设备并完成 USB 调试授权 |
| iPhone（libimobiledevice / AFC，macOS） | 支持 | 需要手机解锁并信任本电脑，且已安装 libimobiledevice |
| iPhone（Windows WPD 后备通道） | 不支持 | WPD 通道只用于媒体读取；设备显示为 WPD 设备，控制台会提示当前设备不支持脚本执行 |
| HarmonyOS（HDC） | 不支持 | 不提供脚本执行能力 |

补充说明：

- 桌面版产品面向 Windows 与 macOS；脚本执行功能不包含其他平台的支持承诺。
- 设备未选中、已断开或未授权时，“运行”按钮不可用，或脚本中的真实设备命令会如实报错退出。
- 运行中设备被拔出时，应用不会把运行目标改到其他设备；脚本内的 adb / libimobiledevice 命令会按真实连接状态失败，控制台显示失败退出码。
- WPD 与 HarmonyOS 属于产品能力边界，不是“工具没装好”；即使本机安装了 adb 或 HDC，也不会为这两类设备提供脚本执行入口。

## 脚本类型

应用按当前运行平台支持以下后缀，选择或运行前后缀不匹配的脚本会被拒绝并给出中文错误：

| 后缀 | 平台 | 执行方式 |
| --- | --- | --- |
| `.py` | macOS / Windows（其他系统的回退类型） | `<应用解释器> <脚本>`，即用应用自带的 Python 运行 |
| `.sh` | macOS / Linux | `/bin/sh <脚本>`，包装脚本 |
| `.command` | macOS | `/bin/sh <脚本>`，包装脚本（macOS 习惯的双击脚本） |
| `.bat` / `.cmd` | Windows | `cmd.exe /c <脚本>`，包装脚本 |
| `.ps1` | Windows | `powershell -NoProfile -ExecutionPolicy Bypass -File <脚本>`，包装脚本 |

- 控制台“脚本”输入框下方的提示会列出当前平台实际支持的后缀（与后端 `supported_script_suffixes()` 一致）。
- `.py` 不需要 shebang 或可执行权限；`.sh` / `.command` 由 `/bin/sh` 解释执行，应用内运行不依赖 shebang 或可执行位，但手动在终端直接运行 `.sh` 时通常仍需要正确的 shebang 与 `chmod +x`。
- 包装脚本（`.sh` / `.command` / `.bat` / `.cmd` / `.ps1`）适合激活自定义虚拟环境、设置临时环境变量后再调用真正的 Python 脚本。

## 工作目录与解释器

- 脚本的工作目录固定为**脚本所在目录**。脚本中的相对路径（配置文件、日志、虚拟环境）按脚本目录解析。
- `.py` 使用**运行应用的同一个 Python 解释器**（`sys.executable`）：
  - macOS：当前机器为 `/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`（应用由该解释器启动）；
  - Windows 便携包：包内的 `runtime\python.exe`，不依赖系统安装的 Python。
- 包装脚本由系统 shell / `cmd.exe` / PowerShell 解释执行，包装脚本里可以调用任意自己的解释器，例如 `.venv/bin/python` 或 `.venv\Scripts\python.exe`。
- 应用会继承自己进程的环境变量（PATH、ANDROID_HOME、PHONE_MEDIA_ADB 等）并追加下列注入变量。脚本应通过环境变量读取目标设备，不要假设应用会把设备 ID 拼进命令行参数。
- 脚本不会收到命令行参数；标准输入（stdin）被关闭，脚本不能交互式读取输入。需要参数时请让脚本读配置文件或环境变量。

## 环境变量

应用在启动脚本时注入以下变量：

| 变量 | 平台 | 值 / 说明 |
| --- | --- | --- |
| `PHONE_DEVICE_PLATFORM` | 全部 | `android` 或 `ios` |
| `PHONE_DEVICE_ID` | 全部 | 应用内稳定设备 ID：Android 为 ADB 序列号，iPhone 为 UDID |
| `PHONE_DEVICE_NAME` | 全部 | 设备在当前设备列表中的显示名 |
| `PYTHONUNBUFFERED` | 全部 | 固定为 `1`，保证管道输出逐行及时到达控制台 |
| `PYTHONIOENCODING` | 全部 | 固定为 `utf-8`，避免中文输出乱码 |
| `PHONE_DEVICE_SERIAL` | Android | ADB 序列号，通常与 `PHONE_DEVICE_ID` 相同 |
| `ANDROID_SERIAL` | Android | 与 ADB 工具链约定一致的序列号变量，便于 `adb` 命令自动选中设备 |
| `PHONE_DEVICE_UDID` | iPhone | 设备 UDID |
| `UDID` | iPhone | 与 `PHONE_DEVICE_UDID` 相同的 UDID，方便兼容部分工具 |
| `PHONE_MEDIA_OCR` | macOS（helper 可用时） | 指向 `pmd-ocr` helper 的绝对路径；非 macOS 或 helper 不可用时不会设置 |

读取示例（Python）：

```python
import os

platform = os.environ["PHONE_DEVICE_PLATFORM"]          # "android" 或 "ios"
device_id = os.environ["PHONE_DEVICE_ID"]
device_name = os.environ.get("PHONE_DEVICE_NAME", "")
if platform == "android":
    serial = os.environ.get("PHONE_DEVICE_SERIAL") or os.environ["ANDROID_SERIAL"]
else:
    udid = os.environ.get("PHONE_DEVICE_UDID") or os.environ["UDID"]
```

- 环境变量只对本次脚本进程（及其子进程）可见，不会写入应用日志。
- 手动在终端运行时需要自己设置这些变量；完整命令见 [examples/automation/README.md](../examples/automation/README.md)。

### 工具路径提示

- **adb**：应用自己通过 `PHONE_MEDIA_ADB`、应用目录 / 便携包根目录的 `platform-tools` 目录、PATH 和 Android SDK 环境变量查找 adb。脚本不一定会继承到“应用找到的 adb 路径”，需要自己调用 adb 时，请按同样的顺序查找，或在启动应用前设置 `PHONE_MEDIA_ADB`（该变量会继承给脚本）。
- **libimobiledevice**：iPhone 脚本需要 `idevice_id` / `ideviceinfo` 等真实工具。macOS 上通常位于 `/opt/homebrew/bin` 并在 PATH 中；从应用内运行时，也应检查运行解释器所在便携目录的 `bin` 目录。Windows 便携包内同样带有这些工具，但 Windows 上的 iPhone 通过 WPD 通道显示，当前不提供脚本执行。
- **macOS OCR helper**：`PHONE_MEDIA_OCR` 只在 macOS 且 helper 可用时注入，指向安装版 `Contents/Resources/app/native/pmd-ocr` 或开发态 `desktop/native/pmd-ocr`。helper 支持从 stdin 或 `--image <png>` 读取截图，输出包含 `items` 的 JSON；未注入时脚本不应伪造 OCR 结果。Windows 当前不会注入该变量。示例脚本 `pdd_goods_ocr_search.py` 也会按 `PHONE_MEDIA_OCR`、仓库 `desktop/native/pmd-ocr`、PATH 与安装版应用路径查找 helper。

## 自定义虚拟环境与第三方库

应用自带的 Python 环境不保证安装自动化第三方库，尤其是 **Windows 便携包**：它的 Python 只安装了媒体功能所需的依赖（`requirements.txt`：Pillow、pi-heif、opencv-python、tkinterdnd2），不包含 uiautomator2、tidevice、Appium-Python-Client、facebook-wda 等。需要这些库时，请自建虚拟环境，并用包装脚本选择它。

当前 macOS 验证环境的应用解释器碰巧已安装 uiautomator2、tidevice、Appium-Python-Client、facebook-wda 等（见“本机工具链现状”），但这是开发机环境，不是随应用发布的保证；换一台机器或使用 Windows 便携包时不要依赖它。

### macOS：`.sh` / `.command` 包装示例

```sh
#!/bin/sh
# my_android_automation.sh —— 用自建虚拟环境运行脚本
set -eu
cd "$(dirname "$0")"
exec ./.venv/bin/python ./my_android_automation.py "$@"
```

要点：

- `cd "$(dirname "$0")` 只是显式对齐应用设定的工作目录，便于手动运行时行为一致；
- `"$@"` 在应用内运行时通常为空，保留它方便手动加参数；
- 虚拟环境中的 Python 路径必须写对（`.venv/bin/python`），不要写死系统 Python；
- 把 `my_android_automation.sh` 和它的 `.venv` 放在同一目录，在应用里选择这个 `.sh` 即可。

### Windows：`.bat` / `.ps1` 包装示例

```bat
@echo off
rem my_android_automation.bat —— 用自建虚拟环境运行脚本
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" "my_android_automation.py" %*
```

```powershell
# my_android_automation.ps1 —— 用自建虚拟环境运行脚本
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\my_android_automation.py" @args
```

`chcp 65001` 用于让 `cmd.exe` 以 UTF-8 显示中文输出；脚本输出本身由应用以 UTF-8 读取，但包装脚本里其他命令的中文输出同样需要 UTF-8 代码页。

### 创建虚拟环境

macOS / Linux：

```bash
cd examples/automation
python3 -m venv .venv
./.venv/bin/python -m pip install uiautomator2
```

Windows：

```bat
cd examples\automation
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install uiautomator2
```

安装第三方库后，用上面的包装脚本运行真正的自动化脚本，而不要直接选择 `.py`（直接选择 `.py` 会使用应用自带解释器，缺少这些库）。

## 输出、日志上限与停止行为

- 脚本的标准输出和标准错误合并为同一路流（`stderr` 重定向到 `stdout`），后端按行读取；控制台以约 150 ms 的间隔轮询并增量显示，输出会尽快出现。
- 后端对单行输出最多保留 4000 字符（超出会截断并补省略号），内部待取缓冲最多保留 400 行；控制台界面最多保留最近 **600 行**，且总字符数不超过 **256 KB**。超过任一上限时从最早的内容开始丢弃；当输出速度超过界面显示速度、后端内部缓冲丢弃了行时，日志里会出现“已省略 N 行输出”的提示。
- 日志区域默认跟随最新输出滚动；如果手动向上滚动查看历史，不会被强制拉回底部。“清空”只清空窗口里的日志显示，不影响脚本自身写入的文件。
- 脚本的退出码会显示在状态栏和日志分隔行中：`0` 为成功，非零为失败；被“停止”终止时显示“已停止”，而不是当作成功。
- “停止”的行为按平台不同：
  - macOS / Linux：应用为脚本建立独立进程组，先向整个进程组发送 `SIGTERM`，约 3 秒后仍未退出则发送 `SIGKILL`；脚本启动的子进程通常会被一起结束。
  - Windows：应用先尝试用 `taskkill /T /F` 结束脚本整棵进程树，失败时回落到终止根进程，约 3 秒后仍未退出则强制结束。该路径尚未在真实 Windows 主机上验证；由包装脚本启动的孙进程（例如包装脚本再启动的 Python 进程）是否总能被清理仍需实测，建议脚本自行管理子进程。
  - 任何平台上，脚本如果把子进程 daemon 化或使其脱离进程组，应用都无法保证一并清理。
- 强制停止时脚本可能来不及执行 `finally` 清理逻辑、flush 文件或删除设备端临时文件；需要可靠清理的脚本应尽量快速响应终止，或把临时文件放在有上限的目录里。
- 关闭控制台窗口时，如果脚本仍在运行，会弹出确认框；确认后停止并关闭。退出应用时会强制停止仍在运行的脚本。

## 安全边界

- 脚本以**当前登录用户的权限**在本机运行，不是沙箱：它可以读写该用户能访问的本地文件、启动其他进程、访问网络，也可以调用设备上的命令。应用不会隔离或限制脚本行为。
- 应用只校验脚本后缀和路径（桌面端还限制脚本必须位于预设目录内且不能是符号链接），不审查脚本内容。请只运行自己编写或完全信任的脚本；来源不明的脚本请先阅读再运行。
- 脚本不会获得管理员 / SYSTEM 权限，也不会复用 Windows WPD 通道的系统计划任务。应用本身没有提权运行脚本的入口。
- 脚本输出只进入控制台窗口，不写入 `memory.jsonl`；应用也不会把脚本或输出上传到网络。脚本自己产生的文件、日志和网络请求由脚本作者负责。
- 设备 ID 等目标信息通过进程环境变量注入（而不是命令行参数），其他用户通常无法从进程列表直接读到；脚本自身如何打印或保存这些信息由脚本作者决定。
- 停止是强制终止，不保证脚本完成清理；关闭应用前应确认没有需要保留的脚本任务。

## 本机工具链现状（2026-10-23 调研）

以下是在当前开发机（macOS 27.0.1 / arm64，Python 3.14.2，应用解释器为 `/Library/Frameworks/Python.framework/Versions/3.14/bin/python3`）上只读执行真实命令得到的结果。调研过程没有安装、卸载或修改任何系统组件。

| 检查项 | 实际结果 | 结论 |
| --- | --- | --- |
| `adb version` | Android Debug Bridge 1.0.41，Version 36.0.0-13206524，位于 `/Volumes/ExtSSD/dev/AndroidStudio/platform-tools/adb` | 已具备 |
| `adb devices -l` | 1 台真实设备：`<SERIAL> ... product:houji model:23127PN0CC`，状态 `device` | Android 真机可用 |
| `idevice_id -l` | 输出为空 | 当前无 iPhone 连接 |
| `ideviceinfo --version` | `ideviceinfo 1.4.0` | libimobiledevice 已安装 |
| `tidevice list` | 只输出表头，无设备行（tidevice 0.12.11） | 工具可用，无 iOS 真机 |
| `xcodebuild -version` | 失败：`requires Xcode`，当前 `xcode-select` 指向 Command Line Tools | 无完整 Xcode，无法构建/运行 WebDriverAgent |
| `appium --version` | `3.5.2`（全局 npm 安装） | Appium CLI 已安装 |
| Appium 驱动（只读检查 `~/.appium`） | 已安装 `appium-uiautomator2-driver 8.1.0`；未见 XCUITest driver | Android UI 自动化驱动就绪；iOS 驱动缺失 |
| `appium driver list --installed` | 本受限会话中因 `~/.appium` 访问返回 `EPERM` 而失败 | 属于当前执行环境的权限限制，不代表用户系统故障 |
| `python3 -m pip list` | `uiautomator2 3.5.0`、`tidevice 0.12.11`、`Appium-Python-Client 0.48`、`facebook-wda 1.5.4`、`adbutils 2.12.0`、`selenium 3.141.0`、`wdapy 0.2.4` | macOS 应用解释器环境内已有这些库 |
| `hdc` | 未找到 | HarmonyOS 工具链未安装；本功能也不支持 HarmonyOS |

版本兼容性提醒：

- `Appium-Python-Client 0.48` 与 `selenium 3.141.0` 是较旧的组合。Windows 便携包没有这些库，macOS 上的旧版本能否与 Appium 3.x server 正常协作，需要按实际项目自行验证。
- `facebook-wda` 依赖 WebDriverAgent 与完整 Xcode；当前机器只有 Command Line Tools，且未连接 iPhone，因此不能用于本轮验证。
- 以上只是工具链现状，不代表已经完成 iOS 自动化脚本的真机验证。

## 示例脚本 pdd_goods_ocr_search.py（拼多多商品链接 + OCR）

[examples/automation/pdd_goods_ocr_search.py](../examples/automation/pdd_goods_ocr_search.py) 与同目录 [pdd_goods_ocr_search.config.json](../examples/automation/pdd_goods_ocr_search.config.json) 按 goodsId 列表在拼多多 App 中逐个搜索商品链接，并用 OCR 匹配商品页文案；仅支持真实 Android，需要拼多多 App、可用的 ADB、macOS 的 `pmd-ocr` helper，以及 Phone Media 自带的 Android 只读控制剪贴板组件（`python/android_clipboard_watch.py` 与 `native/scrcpy-server.jar`，用系统剪贴板粘贴链接、不切换输入法，会把当前链接写入手机剪贴板；不依赖 Appium/Selenium）。

- 输入：`goods_ids` 支持中英文逗号、空格、换行分隔的文本、单个整数或由数字字符串/整数组成的数组（只接受纯数字，去重保序）；`expected_text` 是预期文案。匹配前统一全半角并去掉空白和零宽字符，支持单行或相邻 OCR 行拼接。
- 在控制台运行默认读取同目录配置；桌面端控制台选中本脚本后会显示「商品 goodsId」与「OCR 目标」两个输入框（留空使用配置，填写后分别经 `PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT` 覆盖配置里的 `goods_ids` / `expected_text`）。覆盖优先级：命令行（`--goods-ids` / `--expected-text` / `--config`）> 环境变量（`PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT` / `PDD_GOODS_OCR_CONFIG`）> 配置文件（控制台输入相当于环境变量）。其他参数：`--serial`、`--timeout`（默认 15 秒）、`--poll-interval`（默认 0.8 秒）、`--verbose`。
- 流程：运行前手机必须解锁并停在拼多多搜索页（搜索框可见）。脚本清空搜索框旧内容，通过控制-only 剪贴板通道粘贴并校验 `https://mobile.yangkeduo.com/goods.html?goods_id=<id>`（不切换输入法，避免中文输入法改写链接），点击顶部「搜索」，等待商品页后截图并调用 OCR。命中立即停止并留在该商品页，后续 goodsId 不再检查；未命中按返回键回搜索页（最多 3 次）再检查下一条；全部未命中则停在搜索页并返回退出码 3。
- 退出码：`0` 命中，`1` 运行/设备/界面/OCR 错误，`2` 输入/配置/平台错误，`3` 全部未命中，`130` 被中断。启动时不再单独预热 OCR（省去一次额外截图与 OCR 调用）；每个商品页直接截图 OCR，首次 OCR 可能稍慢。
- 限制：只识别当前可见屏，不滚动页面；仅处理 Android 上的拼多多搜索页；OCR 可能漏识别；商品页发货文案会随商品和时间变化（同一条商品曾出现「本店近期1.8万人下单后次日送达」「本店近期4万人下单后隔日送达」「本店近期2.1万单仅2小时发货」），应选择稳定出现的预期文案。Windows 未验证。
- 自动化测试：`tests/test_pdd_goods_ocr_search.py` **37 项**（输入/配置、OCR 匹配与提示、界面结构判定、剪贴板粘贴/降级/错误与组件目录查找等；不连接真实设备）。2026-12-25 精简控制台、新增 OCR 目标输入、修复搜索框剪贴板粘贴并移除 OCR 预热后，根测试为 **289 OK (skipped=17)**（已删除历史 `pdd_product_browser` 单测）。

**真实设备验证（2026-12-21，macOS 0.1.52 安装版 + Xiaomi 14 / Android 16，1200×2670）**：

- 命令行两组各 2 个 goodsId：预期「本店近期」时第 1 条 OCR 第 1 次命中即停止（退出码 0）；预期「预计7小时内发货」时第 1 条 7 次 OCR 未命中后返回搜索页，第 2 条命中并停止（退出码 0）；预期「隔日送达」时均未命中并回到搜索页（退出码 3）；非法 goodsId 输入返回退出码 2。
- 隔离安装版控制台：默认配置 3 个示例 goodsId +「后天达」全部未命中，逐条返回搜索页，控制台显示「失败 · 退出码 3 · 耗时 1 分 25 秒」；用 `PDD_GOODS_OCR_CONFIG` 指向 2 个 goodsId +「本店近期」的配置，第 1 条命中，控制台显示「完成 · 退出码 0 · 耗时 18 秒」。两次 console error/warning 均为 0。控制台通过 `window.desktop.startAutomation` IPC 启动（当时版本尚未改下拉选择器）；2026-12-25 已按用户要求只保留本脚本并精简控制台，新增 OCR 目标输入，隔离安装版 CDP 冒烟验证字段与布局，但未重跑真机 OCR 完整流程。
- 3 个示例 goodsId 在验证时均未出现「后天达」，示例配置以全部未命中（退出码 3）结束；命中路径由页面实际出现的其他文案验证。测试后手机已回到拼多多搜索页。证据：`desktop/artifacts/manual-test/pdd-goods-ocr-20261221/report.md`（ignored，不提交）。

**真实设备验证（2026-12-25，剪贴板粘贴与移除 OCR 预热；Xiaomi 14 / Android 16，1200×2670，搜狗中文九宫格输入法保持默认未切换）**：

- 旧实现经 `adb shell input text` 输入链接时被中文输入法改写；改为 `AndroidClipboardWatch` 控制-only 剪贴板通道（`set_clipboard(url, paste=True)`）后，搜索框内容与 `https://mobile.yangkeduo.com/goods.html?goods_id=991759644807` 完全一致；清空旧内容后粘贴另一条 goodsId 也原样保留。
- 移除启动阶段的 OCR 预热截图与辅助 OCR 调用后，命令行实跑 1 个 goodsId + 预期「发货」：商品页打开后第 1 次 OCR 命中「未发货秒退」，退出码 0，点击搜索后 6.6 秒；输出无「OCR 预热」步骤，剪贴板通道停止后输入法仍为原搜狗输入法。打包后的隔离安装版控制台也以同一 goodsId/预期文案运行并退出码 0（无预热日志，日志确认经剪贴板粘贴链接，商品页首次 OCR 命中「未发货秒退」），见 [desktop/docs/automation-scripts.md](../desktop/docs/automation-scripts.md) G 层。
- 限制：本轮仅用真实 Xiaomi 14 / Android 16 验证单个 goodsId 的输入、搜索与首次 OCR 命中及默认配置链路未重测全部 20 个 goodsId；未验证 Windows、其他机型与 iPhone；已打包入本机 0.1.52 构建，线上发布包未更新。

## 应用内端到端验证（历史）

2026-10-23 曾在 macOS + 真实 Android（Xiaomi 23127PN0CC / Android 16）上用当时的 `verify_real_device.py` 完成 Tk 控制台 42 项检查（真实设备发现、环境变量注入、流式输出/退出码、停止/关闭清理、日志上限、控件禁用与内存日志），其中运行的是当时的 `device_info.py`；这两个示例/验证脚本已于 2026-12-25 按用户要求删除，历史证据仍见 `desktop/artifacts/` 与 Git 历史。本轮保留的 `pdd_goods_ocr_search.py` 与桌面端下拉控制台的验证状态见下表。

## 验证状态

| 验证项 | 状态 | 说明 |
| --- | --- | --- |
| 示例脚本 PDD 商品搜索 + OCR（真实 Android / 隔离安装版控制台） | 已通过（2026-12-21；2026-12-25 控制台改版后未重跑真机） | 真实 Xiaomi 14 / Android 16：命中即停、未命中返回搜索页继续、全部未命中退出码 3、非法输入退出码 2；默认配置 3 个示例 ID 全未命中，`PDD_GOODS_OCR_CONFIG` 覆盖配置首条命中；Windows 及其它机型未验证。2026-12-25 只保留本脚本、精简控制台并新增 OCR 目标输入，离线测试与隔离安装版 CDP 冒烟通过，未重跑真机完整流程 |
| 环境变量缺失 / 平台值非法 | 已通过（2026-10-23） | 返回退出码 2 并输出中文错误，不执行设备命令 |
| 应用内运行、环境变量注入、流式输出、退出码、重复运行 | 已通过（2026-10-23，真实 Android，历史脚本） | 当时的 `verify_real_device.py` 42 项检查全通过；脚本已于 2026-12-25 删除，输出与独立 adb 对照一致 |
| 停止语义（根进程 + 子进程进程组清理） | 已通过（2026-10-23，macOS） | 运行中点“停止”后状态为“已停止”，根进程与子进程均退出、无残留；Windows 停止语义未验证 |
| 运行中关闭控制台 / 关闭应用 | 已通过（2026-10-23，macOS） | 两种关闭路径都会停止脚本且无进程残留 |
| 日志上限（600 行 / 256 KB / 丢弃提示 / 单行 4000 字符截断） | 已通过（2026-10-23，macOS） | 900+ 行输出实测 407 行、10,502 字符、丢弃 502 行、超长行 4001 字符带省略号 |
| 无设备控件状态 | 已通过（2026-10-23） | 历史验证脚本与 `python3 app.py --smoke-test` 均覆盖：无可用设备时运行/停止按钮禁用、提示文案正确 |
| Windows 便携包 + 真实 Windows 主机 | 未验证 | 当前验证主机为 macOS；Windows 包内 Python、工具链与 `taskkill /T /F` 停止路径尚未实测 |
| iOS 真机自动化（Appium XCUITest、facebook-wda 等） | 未验证 | 无 iPhone、无完整 Xcode/WDA，工具链也不完整 |
| WPD / HarmonyOS 脚本执行 | 不适用 | 产品不提供该能力 |

结论：**2026-12-25 起示例目录只保留 `pdd_goods_ocr_search.py`，桌面端控制台精简为单一脚本 + goodsId/OCR 目标输入（已移除重复脚本卡片与说明文案）。** OCR 脚本已于 2026-12-21 在真实 Xiaomi 14 安装版验证过搜索/返回/命中/退出码；2026-12-25 改版后的离线测试与隔离安装版界面冒烟通过，但未重跑真机 OCR 完整流程。历史 Tk 端到端验证（2026-10-23）仍有效，相关旧示例脚本已删除。尚未验证：iPhone 真机自动化、Windows 主机与便携包（含 Windows 停止子树路径）、Appium/XCUITest 等 UI 自动化链路。

## 常见问题

- **“当前设备不支持脚本执行（仅 Android / iPhone）”**：当前选中的是 HarmonyOS 或 Windows WPD 通道的 iPhone，或者还没有选中设备。请改选真实的 Android / iPhone（iPhone 需在 macOS 上通过 libimobiledevice 通道连接）。
- **“未找到 adb”**：确认 `adb devices -l` 能列出设备；把 adb 所在目录加入 PATH，或在启动应用前设置 `PHONE_MEDIA_ADB`。Windows 便携包的 adb 在包的 `platform-tools` 目录，脚本可参考示例的查找逻辑。
- **iPhone 脚本失败 / 找不到 ideviceinfo**：确认手机解锁、已信任本电脑，`idevice_id -l` 能看到 UDID；确认已安装 libimobiledevice。
- **pdd_goods_ocr_search.py 找不到 OCR helper / 未找到拼多多搜索输入框**：前者确认在 macOS 运行且 `PHONE_MEDIA_OCR` 指向可执行的 `pmd-ocr`（应用内运行时通常自动注入）；后者确认手机已解锁、拼多多在前台且停在带搜索框的搜索页。脚本只识别当前可见屏，不会滚动页面。
- **直接选 `.py` 报 `ModuleNotFoundError`**：应用的 Python 环境没有该第三方库（Windows 便携包尤其如此）。请用自建虚拟环境 + 包装脚本运行。
- **中文乱码**：应用内运行会注入 `PYTHONIOENCODING=utf-8`；手动运行时请自行设置该变量，Windows 终端还需要 UTF-8 代码页。
- **脚本输出被截断**：后端单行最多保留 4000 字符、内部缓冲最多 400 行，控制台只保留最近 600 行 / 256 KB，较早内容会被丢弃；需要完整日志时请让脚本自己写文件。
- **停止后仍有子进程**：macOS 上脚本把子进程 daemon 化或脱离进程组时应用无法一并终止；Windows 上应用会尝试 `taskkill /T /F` 结束整棵进程树，但该路径尚未在 Windows 真机验证，包装脚本（`.bat` / `.cmd` / `.ps1`）再启动的孙进程仍可能残留。请让脚本管理好自己的子进程，或优先直接运行 `.py`。
- **`.sh` 无法执行**：应用内由 `/bin/sh` 解释脚本，不依赖可执行位；手动在终端运行时要检查 shebang 并执行 `chmod +x`。
