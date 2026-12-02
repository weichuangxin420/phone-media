# Phone Media

通过 USB 读取真实 iPhone、Android 或 HarmonyOS 设备中最近的图片和视频，并可在本机对当前选中的 Android 或 iPhone 运行本地自动化脚本。程序不使用演示数据，也不会上传媒体文件。“传输文字”由用户主动发送文字及当前手机 ID；桌面端另有用户主动的诊断日志/更新请求，以及单独确认后向 Apple 申请开发者镜像授权（ECID、芯片参数、nonce，不发送媒体）。

> 2026-10-25：产品显示名由「手机最近媒体」改为 **Phone Media**，macOS 应用包为 `Phone Media.app`，安装位置 `/Volumes/ExtSSD/Applications/Phone Media.app`；下文历史验证记录里的旧名称与旧路径是改名前的产物；验证证据见 [改名验证报告](desktop/artifacts/manual-test/rename-to-phone-media-20261025/report.md)。

- iPhone：通过 `libimobiledevice` 的 AFC/DCIM 通道读取，无需安装手机 App。macOS 走这条通道。Windows 上走系统自带的 WPD 接口：读取媒体需要 SYSTEM 身份，因此应用会在首次打开相册时注册一个固定路径的计划任务来提权（需要管理员权限；注册不了就退回当前身份，并把原因显示在设备详情里，不会静默失败）。设置 `WPD_SYSTEM_HELPER=0` 可以关掉这条路径。详见 [Windows WPD 媒体通道](docs/windows-wpd-channel.md)。
- Android：通过 ADB 查询系统 MediaStore 并读取共享媒体，无需安装手机 App。
- HarmonyOS：通过官方 HDC 与 Media Library/`mediatool` 只读访问媒体，无需安装手机 App；当前不做鸿蒙投屏。

## 当前功能

- 自动识别同时连接的多台 iPhone、Android 和 HarmonyOS 设备，并可在左侧切换当前设备；
- 主窗口使用项目自带的 PNG 图标，Windows 便携包会一并包含该图标；
- 每台设备独立保存媒体列表、选中项、滚动位置、会话和磁盘缓存；
- Windows WPD 相册会先显示电脑上的最近列表缓存，再从优先相册快速读取首屏，并在后台完成全量扫描和校正；
- 当前设备断开时保留 15 秒重试窗口，确认断开后释放卡片、预览和设备会话内存；多台手机同时连接时，若当前设备已被确认断开而另一台仍在线，会自动切到在线设备（重试窗口只用于单设备的抖动判定）；若当前设备仍被系统枚举但状态已经不可用（例如鸿蒙 `HDC Offline`、Android 未授权），连续 2 轮发现确认不可用且另有在线设备时同样会切到在线设备，掉线设备仍留在设备列表里，恢复后可手动切回；
- macOS iPhone、Android 和 HarmonyOS 返回最近 100 项，Windows WPD 最多返回 300 项；macOS iPhone/Android 每 3 秒刷新一次，HarmonyOS 每 9 秒一次，Windows WPD 在上次扫描完成后至少间隔 15 秒，避免长扫描无间断重复执行；
- iPhone AFC 通道优先为最近视频保留 20 个名额；MOV、MP4、M4V 均按不含扩展名的文件序号筛选候选，再按媒体时间倒序显示，避免扩展名中的数字干扰排序；
- 列表没有变化时不重新绘制页面；
- 显示真实文件名、时间、大小、图片尺寸和视频时长；
- 当前屏及下一屏的缩略图在后台按批加载；只有当前屏和预加载区保留已解码的 Tk 图片，滚出范围后及时释放；
- 视频使用约 0.5 秒处的真实画面作为封面；
- 视频封面优先由短生命周期的 FFmpeg 子进程生成，避免主界面常驻 OpenCV；
- 单击卡片单选，双击打开高清预览；
- 卡片列表默认选中第一项，可用左右方向键切换选中项；
- “最近项目”上方提供“传输文字”输入框和“发送”“获取”按钮，请求按当前手机 ID 隔离，获取成功后自动复制文字到系统剪贴板；
- 预览支持左右切换，自动刷新出新媒体后可继续切换；
- 快速切换预览时只保留最后一次请求，避免并发解码多张高清图片；
- 图片支持双击/滚轮放大和放大后拖动；
- `Command+C` / `Ctrl+C` 复制列表选中的高清媒体；
- macOS 复制方向正常的 JPEG/PNG 时直接写入原始编码数据，避免重复解码和 PNG 重编码；带 EXIF 旋转或其他格式仍走兼容解码路径；
- Android 未选中媒体时，`Command+C` / `Ctrl+C` 直接复制当前手机屏幕截图；
- 视频复制完整原文件并保留文件名，超过 150 MB 时拒绝复制；
- 视频支持播放/暂停、进度拖动、静音和 0.5×–2× 倍速；
- 当前选中 Android 设备时，可将单个 `.apk` 安装包拖入主窗口，通过 ADB 自动安装；安装开始时会固定目标设备，切换设备不会把 APK 装到另一台手机；
- 顶栏“自动化脚本”会打开本机脚本控制台：选择本地 `.py`/`.sh` 等脚本，运行时固定当前选中的 Android 或 iPhone，实时显示输出并支持停止；脚本以当前用户权限在本机执行，输出不写入内存诊断日志；
- HarmonyOS 支持最近媒体、缩略图、高清预览、复制和导出，不显示投屏按钮；
- HarmonyOS 会区分“真实空相册”和 HDC/`mediatool` 查询失败，读取失败不会伪装成空列表；
- Tk 主应用不提供 Android 屏幕镜像、鼠标控制或键盘注入；未选择媒体时仍可通过复制快捷键获取当前手机屏幕截图；TypeScript 桌面端另提供 Android / macOS iPhone 的 USB 有线投屏。macOS iPhone 可显式连接 CoreDevice 高级控制（当前要求 iOS 27+、开发者模式/镜像），支持持续触控、中文输入与纯文本剪贴板；保留蓝牙后备。详见 [iPhone USB 高级控制](desktop/docs/ios-coredevice-control.md)。
- macOS TypeScript 桌面端的「设置 → AI / MCP」可显式授权本机客户端对当前正在投屏的 Android 或 iPhone 截图、点击与滑动。iPhone 需正向竖屏、CoreDevice USB 控制已连接。默认关闭，不接入业务后端；详见 [手机投屏 MCP 使用说明](desktop/docs/android-mcp.md)。
- 本机安装 FFmpeg 时同步播放视频声音；
- 高清预览与缩略图缓存有容量和文件数上限，启动及运行中自动淘汰旧文件；鸿蒙缓存额外校验来源大小和修改时间，同路径媒体更新后不会继续展示旧内容；
- 默认每 5 秒记录一次进程、子进程和界面状态内存，日志自动轮转；
- Android 复用同一轮设备发现结果，并缓存机型与系统版本等静态属性，减少周期刷新中的重复 ADB 子进程；
- 全部媒体处理均在电脑本地完成；“传输文字”功能只发送用户输入的文字和当前手机 ID。

## 传输文字接口

选择任意已连接手机后，可在“最近项目”上方输入文字并点击“发送”，或点击“获取”读取该手机对应的后端文字。获取成功后文字会自动复制到系统剪贴板。输入框聚焦时会清除媒体单选；`↑` 把文字光标移到最前面，`↓` 先移到最后面，连续再按一次 `↓` 会选中第一张媒体；第一张媒体选中时按 `↑` 会回到输入框末尾。输入草稿按设备分别保留，网络请求进行时切换设备不会把响应写入另一台手机的输入框。

接口说明见 [`docs/device-message-api.md`](docs/device-message-api.md)。

当前前端约定如下，后端完成时需与此契约保持一致：

- 获取：`GET http://hanshousang-hss.test.net/msg/{device_id}`；
- 发送：`POST http://hanshousang-hss.test.net/msg/{device_id}`；
- 发送请求体：`{"message":"用户输入的文案"}`，编码为 UTF-8 JSON；
- 获取响应可为 UTF-8 纯文本，或包含 `message`、`msg`、`text`、`data` 字符串字段的 JSON；
- 单次发送文案上限为 64 KB，响应上限为 256 KB，请求超时为 15 秒。

当前域名使用明文 HTTP，不具备 TLS 传输加密；后端切换到 HTTPS 前，不应发送敏感文案。媒体文件、媒体文件名和媒体内容不会通过此接口上传。

## 内存诊断日志

程序默认写入 JSON Lines 格式的滚动日志，单个文件最多 5 MB，保留 4 个历史文件：

- macOS：`~/Library/Logs/PhoneMediaDesktop/memory.jsonl`
- Windows：`%LOCALAPPDATA%\PhoneMediaDesktop\Logs\memory.jsonl`
- Linux：`~/.local/state/phone-media-desktop/memory.jsonl`

日志每 5 秒记录主进程当前/峰值 RSS、音频子进程 RSS，以及媒体数量、卡片数量、当前驻留的缩略图 PhotoImage 数量、预览尺寸、线程数和 UI 队列长度。主进程或子进程达到 512 MB，或者一次增长超过 256 MB 时，会记录为 `memory_warning`。日志不记录图片文件名或媒体内容。

可通过环境变量 `PHONE_MEDIA_LOG_DIR` 指定其他日志目录。
ADB 不在系统 PATH 或标准 Android SDK 目录时，可通过 `PHONE_MEDIA_ADB` 指定 `adb` 可执行文件的完整路径。
HDC 不在系统 PATH 或 DevEco Studio 标准 SDK 目录时，可通过 `PHONE_MEDIA_HDC` 指定 `hdc`/`hdc.exe` 的完整路径。

## 运行

安装 Python 依赖：

```bash
cd /Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop
python3 -m pip install -r requirements.txt
```

### 连接 Android

1. 在手机“开发者选项”中打开“USB 调试”。
2. 使用数据线连接电脑并保持手机解锁。
3. 在手机上点击“允许 USB 调试”。
4. 安装 Android Platform Tools，确保终端能执行 `adb devices`。
5. 启动程序：

```bash
python3 app.py
```

程序会通过 MediaStore 精确读取最近 100 个图片和视频。首次显示某个缩略图或打开预览时，才会通过 ADB 将对应文件缓存到电脑；体积较大的视频不会为了生成卡片封面而自动下载。

连接 Android 后，有选中媒体时，`Command+C` 或 `Ctrl+C` 复制该媒体；没有选中媒体时，则通过 ADB 获取此刻的完整手机屏幕并复制。Tk 主应用不提供 Android 屏幕镜像、鼠标控制或键盘注入；TypeScript 桌面端（`desktop/`）另提供 USB 有线投屏及 Android 持续控制、文字剪贴板互通（默认关闭，中文注入兼容性仍在验证）；macOS iPhone 原生画面与 CoreDevice USB 控制、蓝牙后备分别使用独立通道。不提供无线投屏。

需要安装 Android 应用时，先在左侧选择目标 Android 设备，再把一个 `.apk` 文件拖入应用主窗口。程序会使用 `adb install -r` 在后台自动安装并保留已有应用数据；一次只接受一个 APK。拖入时选中的设备会被固定为本次安装目标，即使安装过程中切换到其他设备，也不会改变目标。安装失败时界面会显示 ADB 返回的失败原因。

### 连接 HarmonyOS

1. 安装 DevEco Studio 或 HarmonyOS SDK，确认终端可以执行 `hdc -v`。
2. 在设备“开发者选项”中开启 USB 调试。
3. 使用数据线连接并解锁设备，在设备上允许当前电脑的 USB 调试授权。
4. 执行 `hdc list targets -v`，状态应为 `Connected`/`Ready`，不能是 `Unauthorized`。
5. 启动 `python3 app.py`；设备会与 iPhone、Android 一起显示在左侧设备模块中。

程序优先使用 HarmonyOS API 21 起开放的 `/mnt/data/<uid>/media_fuse/Photo/` 只读媒体通道；系统不支持该通道时，会尝试通过设备内置 `mediatool` 导出单个媒体到临时目录，再由 HDC 拉取并立即清理临时文件。两条路径都只读取图片和视频，不删除或修改手机相册。鸿蒙媒体列表每 9 秒刷新一次，只保留最近 100 项；缩略图和高清文件仍按需写入有上限的电脑磁盘缓存。缓存路径以稳定媒体 ID 隔离，同时用旁路元数据校验来源大小和修改时间，首次导出补齐大小时不会重复下载，同路径内容变化时会自动失效。缩略图遇到临时断连或超时后会退避重试。

当前鸿蒙适配不包含投屏、鼠标控制、键盘注入或屏幕截图。

相关官方说明：[HarmonyOS HDC](https://developer.huawei.com/consumer/en/doc/harmonyos-guides/hdc)、[OpenHarmony mediatool](https://gitee.com/openharmony/docs/blob/master/en/application-dev/tools/mediatool.md)。

### 连接 iPhone

1. 安装 `libimobiledevice`。macOS 可执行 `brew install libimobiledevice`。
2. 使用数据线连接并解锁 iPhone。
3. 在手机上点击“信任此电脑”。
4. 执行 `python3 app.py`。

同时连接多台设备时，左侧会显示统一的设备列表。点击目标设备后，程序只高频刷新当前设备；切回之前的设备时会恢复其列表、选中项和滚动位置。Android 截图以及各平台的预览、复制和导入始终绑定当前选择的设备。

## 自动化脚本（Android / iPhone）

点击顶栏“自动化脚本”打开控制台，选择本地脚本后点“运行”。运行开始时会固定当前选中的 Android 手机或 iPhone；运行过程中切换到其他设备不会改变本次运行的目标。WPD 后备通道和 HarmonyOS 设备不提供脚本执行。脚本的工作目录是脚本所在目录，`.py` 使用应用自带的 Python 解释器运行；需要自己的虚拟环境或项目依赖时，请用 `.sh`（macOS/Linux）或 `.bat`/`.cmd`（Windows）包装后选择包装脚本。

应用为脚本注入以下环境变量，详细约定见 [自动化脚本说明](docs/automation-scripts.md)：

| 变量 | 说明 |
| --- | --- |
| `PHONE_DEVICE_PLATFORM` | `android` 或 `ios` |
| `PHONE_DEVICE_ID` | Android serial 或 iPhone UDID |
| `PHONE_DEVICE_NAME` | 当前设备显示名称 |
| `PHONE_DEVICE_SERIAL` / `ANDROID_SERIAL` | 仅 Android |
| `PHONE_DEVICE_UDID` / `UDID` | 仅 iPhone |

控制台实时显示脚本输出，界面最多保留最近 600 行（约 256 KB），超出部分会丢弃并提示；“停止”会终止脚本及其子进程组；关闭控制台窗口或应用时会先停止仍在运行的脚本。脚本以当前用户权限在本机运行，只应选择可信脚本。Windows 便携包自带 Python 只包含媒体功能依赖，需要 uiautomator2、tidevice 等第三方库时同样请用 `.bat` 包装并调用自己的 Python 环境。

## TypeScript 桌面前端（实验，desktop/）

macOS iPhone 媒体列表新增轻量目录变化检测：定时检查元数据，有变化才刷新列表，并保留 15 秒完整核对；顶栏区分“检查”和“扫描”时间。2026-11-17 已发布桌面端 0.1.19（协议 18，macOS arm64 / Windows x64），本机 Mac 也已安装，详见 [iPhone 媒体变化检测](desktop/docs/ios-media-refresh.md)。Windows 只包含共享的时间显示与缓存修正，Tk 主应用行为不变。

iPhone USB 投屏的 macOS 原生采集与首次授权说明见 [iPhone USB 投屏说明](desktop/docs/ios-usb-capture.md)。摄像头授权在 Mac 上完成，iPhone 不会弹出这项授权。Windows 另有 [QuickTime USB 原生 H.264 采集原型](desktop/docs/ios-windows-quicktime.md)：需要现成的可信设备级采集过滤驱动，只支持原生画质，不自动安装驱动或挂载镜像，尚待 Windows 真机验证。

仓库内另有独立的 TypeScript 桌面前端原型 `desktop/`：Electron 45 + React 19 + TypeScript 5.9，Electron 主进程通过 stdin/stdout JSON Lines 驱动 `desktop/python/sidecar.py`，sidecar 复用本文档描述的同一套真实设备 Provider（AFC/ADB/HDC/WPD）。它不改变 `app.py`/Tk 主应用的界面与行为，也不进入 Tk 的 Windows 便携包流程；它有自己的 macOS `.app` 与 Windows 安装器（见下文命令）。不要同时启动两个实例去抢同一台手机连接。

界面为 Claude Code 终端风格的浅色（白底）设备栏 + 媒体墙：真实设备列表、最近媒体卡片（4:3 缩略图、单行省略的文件名、相对时间/大小/时长）、懒加载缩略图、自动刷新、图片/视频大图预览（缩放、拖动、左右切换、视频倍速）、`⌘C`/`Ctrl+C` 复制图片与键盘操作。Android / macOS iPhone 的 USB 投屏使用独立窗口，分别经 MediaCodec / VideoToolbox 输出 H.264，在客户端直接解码；设置页提供原生尺寸、短边 1080p / 720p 三档，采集目标上限 60 fps（不是稳定帧率承诺）。详见 [Android 视频链路](desktop/docs/android-video.md) 与 [iPhone USB 采集](desktop/docs/ios-usb-capture.md)。窗口按画面比例自适应。不使用 mock 数据，渲染层拿不到本地文件路径，媒体只通过 `media-preview://` 令牌地址访问。

```bash
cd desktop
npm_config_cache=/tmp/npm-cache npm ci
npm run typecheck && npm run build
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --no-sandbox
python3 -m unittest discover -s desktop/tests
```

真实设备自检（会显示窗口，并写入 `desktop/artifacts/` 截图与报告）：

```bash
cd desktop
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-check --no-sandbox
```

构建 macOS 应用包（生成 `desktop/build/Phone Media.app`，可选安装到指定 Applications 目录）：

```bash
cd desktop
npm run package:macos
npm run package:macos -- /Volumes/ExtSSD/Applications   # 可选：安装
```

安装版复用本机已安装的 Python 3 + Pillow 与 adb / idevice / ffmpeg，打包时把解释器与工具目录写入 `runtime.json`；只做 ad-hoc 签名，不做 Developer ID 签名与公证，适合本机使用。

在 macOS 上交叉构建 Windows x64 安装器（复用 `dist/windows/` 的 Windows runtime / platform-tools / ffmpeg / idevice，需 `makensis`、`unzip`、带 Pillow 的 `python3`）：

```bash
cd desktop
npm run package:windows            # 先 build，再组装安装器
npm run package:windows -- --no-build
```

产物为 `desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.0.exe`（约 200 MB，NSIS per-user，安装到 `%LOCALAPPDATA%\Programs\Phone Media`，支持 `/S`）与同名 `.sha256`；安装器无数字签名。该安装器已在 Windows 11 Arm64 虚拟机内完成静默安装、启动、sidecar 协议 5、无设备界面与卸载验证；**未在 Windows 连接真实手机**，媒体读取、投屏、控制、APK 与自动化脚本的 Windows 真机路径仍未验证。详见 [Windows 交付报告](desktop/artifacts/windows-desktop-20261103/report.md)。

2026-10-23 修复安装版从 Finder 启动时的竞态：macOS 可能在 Electron `ready` 前派发 `activate`，旧代码提前读取 `session.defaultSession`，弹出「无法启动桌面界面。Session can only be received when app is ready」。现在启动逻辑先等待 `app.whenReady()`，`activate` 只在 `app.isReady()` 后启动，自检加入 ready 前 `activate` 回归；19:40 重新打包安装并独立复验 6/6 PASS（Finder 等价 `open -a`、启动后 121–122 ms 强制 `activate` ×3、连续冷启动 ×5、二次启动聚焦、安装版自检），详见 [复验报告](desktop/artifacts/manual-test/startup-race-fix/report.md)。

2026-10-23 完成两轮真机验证：开发版在 macOS + 真实 Android（Xiaomi 23127PN0CC，Android 16，最近 100 项）自检通过；随后把 `desktop/` 组装为 macOS `.app` 并安装到 `/Volumes/ExtSSD/Applications/手机最近媒体.app`，安装版在 macOS arm64 + 真实 iPhone 上自检 `DESKTOP_SELF_CHECK_OK`（`installed:true`、`python` 为 `runtime.json` 绝对路径、10 项 checks 全 true、100 项媒体 / 24 张缩略图，约 4 秒），`open` 启动后 sidecar 输出 `[sidecar] ready protocol=1`。两轮都覆盖网格与懒加载缩略图、真实图片预览、`media-preview://` 整文件 200 / Range 206 / 未知令牌 404、复制图片到系统剪贴板并恢复原剪贴板内容、`Esc` 关闭后释放预览令牌与临时文件。媒体网格改为 `minmax(124px, 1fr)`/gap 14px（默认 1280 宽窗口单行 6 张），预览图片修复 `width/height` 属性与 max 约束叠加导致的拉伸，保持真实宽高比。**未验证**：HarmonyOS/WPD 真机、视频播放与倍速（iPhone 有 20 个视频但未播放）、Developer ID 签名/公证与全新 macOS 机器、Windows 宿主；APK 拖放、传输文字、自动化控制台未移植。详见 [desktop/README.md](desktop/README.md)。

## 自动检查

检查 Python 页面：

```bash
python3 app.py --smoke-test
```

检查 Android 连接：

```bash
adb devices -l
```

检查 iPhone 连接：

```bash
idevice_id -l
```

检查 HarmonyOS 连接：

```bash
hdc list targets -v
```

## Windows 最简部署

1. 完整解压 `phone-media-desktop-windows-x64-<版本>.zip`；iPhone 离线完整包使用 `-apple-devices-full` 后缀。
2. 使用 iPhone 时，双击“首次使用.cmd”，先选 **2** 检查包内 Apple Devices 文件，再选 **3** 安装 Apple Devices。它为当前用户安装 Apple Devices 和所需微软运行库，不安装 iTunes。
3. 双击“启动应用.cmd”。不用安装 Python、pip、HEIC 插件、ADB 或 FFmpeg。

完整包根目录还提供“检查AppleDevices离线包.cmd”“安装AppleDevices.cmd”“检查USB驱动包.cmd”“安装USB驱动.cmd”，可不经菜单直接使用。Apple USB 驱动仅在缺失或异常时再选 **4** 检查、**5** 安装/修复；安装需要管理员权限。驱动安装不会卸载、强制降级或重置信任，Windows 会按驱动排名决定实际绑定版本；`259` 仅表示未立即匹配当前设备，不表示驱动包损坏。若 PnPUtil 返回 `87`，但同时确认已有设备绑定或为最新版，助手会标记为“部分完成”而非失败；菜单 **6** 是只读连接诊断。

Android 只需开启 USB 调试并授权当前电脑；个别品牌还需要厂商 USB 驱动。HarmonyOS 仍需另装 HDC。遇到问题先双击“检查依赖.cmd”，界面打不开时运行“诊断启动.cmd”。完整操作、依赖边界与构建步骤见 [Windows 部署说明](docs/windows-deployment.md)。

另提供 [Apple Devices x64 离线安装验证包](docs/apple-devices-offline.md)，包含原始 MSIXBundle 和两个微软运行库。最低要求 Windows 10 22H2 / 19045；已在 Windows 11 完成本地文件安装与真实 iPhone 读取，尚未覆盖全新、完全断网的 Windows 10 首次安装。

USB 驱动缺失或异常时，可使用 [本机导出的 Apple USB 538.0.0.0 x64 驱动备份](docs/apple-usb-driver-export.md)，包含完整原始驱动及校验/安装入口；仍需 Apple Devices 或 iTunes/AMDS 提供设备通信服务。

仍找不到 iPhone 时，还需检查 Apple Mobile Device Support 服务、USB 驱动绑定和手机信任；系统组件安装成功不等于相册通道已经可用。见 [iPhone 连接验证与排查](docs/windows-itunes-validation.md)，文末提供设备支持失效、USB 驱动失效/回退、信任失效和安装失败的分项恢复方案。

便携包的“首次使用.cmd”选项 **6** 可执行只读 iPhone 连接诊断：检查传统 AMDS 服务、其本地 usbmux 端口、当前 Apple/iPhone USB 设备的状态与驱动版本，以及包内工具枚举到的设备数量。诊断不显示设备 ID，不会自动安装/卸载组件、重装驱动、重置信任或重启；构建包会附带同一份排查文档 `iPhone连接排查.md`。

启动日志默认保存在 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\`：`launcher.log` 记录文件检查与进程退出码，`startup.log` 记录 Python/应用版本、导入错误、界面就绪与退出，`bootstrap-stderr.log` 捕获 Python 本身无法启动的错误。日志滚动保留；日志目录不可写时回退到 `%TEMP%\PhoneMediaDesktop\Logs\`。启动失败会提示日志位置；可把这三个日志提供给开发者定位问题。

`0.6.11` 修复 macOS/Linux 构建包中 HEIC 依赖 DLL 安装位置错误导致的 `_pi_heif` 启动失败。遇到该问题请将新版 ZIP 完整解压到新目录，不要覆盖旧目录；无需为此另装 HEIC 插件或重装 Apple 驱动。

开发者在 Windows PowerShell 5.1 或更高版本构建：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1
```

需要同时生成内置 Apple Devices 离线包和 USB 驱动的 iPhone 完整版时运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_windows_portable.ps1 -IncludeAppleSupport
```

macOS/Linux 也可构建，但须先在 Windows 运行 `scripts/build_windows_wpd_helper.ps1`，把生成的 `bin/wpd/` 三个运行文件复制到本项目对应目录；缺少 WPD 助手时构建会直接停止，不会生成无法启动的 ZIP：

```bash
./scripts/build_windows_portable.sh
```

macOS/Linux 构建 iPhone 完整版：

```bash
./scripts/build_windows_portable.sh --include-apple-support
```

输出位于 `dist/windows/`。标准包名为 `phone-media-desktop-windows-x64-<版本>.zip`，Apple Devices 完整包增加 `-apple-devices-full` 后缀，内置经固定 SHA-256 校验的 Apple Devices 原始 MSIX、两个微软依赖以及 Apple USB 538 驱动；不再包含 iTunes。版本从 `app.py` 读取，Windows 原生构建会检查 Python/Tk、HEIC 原生解码库、iPhone DLL、WPD 助手、FFmpeg 和界面启动。macOS/Linux 构建通过 pip 安装 Windows wheel，并逐文件校验安装位置与内容；不能在该宿主执行 Windows DLL 或 WPD 助手，交付前仍需 Windows 启动验证。构建不会自动安装或更改系统 Apple 驱动。

## 项目结构

```text
iphone-media-desktop/
├── assets/app-icon.png    # 应用窗口与页头图标
├── app.py                 # 桌面 UI、Android/HarmonyOS/自动设备适配器
├── afc_backend.py         # iPhone AFC 适配器
├── automation_backend.py  # 自动化脚本校验、设备环境变量与子进程执行
├── wpd_backend.py         # Windows WPD 助手客户端
├── desktop/               # 独立 TypeScript 桌面前端原型（Electron + React + sidecar；macOS 打包脚本在 scripts/）
└── requirements.txt
```

## 无法读取时

Android：

- 确认 USB 调试已打开；
- 在手机上撤销 USB 调试授权后重新连接并再次允许；
- 执行 `adb devices -l`，状态应为 `device`，不能是 `unauthorized`；
- 某些 USB 线只能充电，请更换支持数据传输的线。

iPhone：

- 确认手机已解锁并点击了“信任此电脑”；
- 拔出数据线后重新连接；
- 执行 `idevice_id -l` 检查设备是否可见。

HarmonyOS：

- 确认设备已开启开发者选项和 USB 调试；
- 执行 `hdc list targets -v`，若为 `Unauthorized`，请解锁设备并重新确认授权；
- 若提示未开放媒体库读取，请升级 HarmonyOS SDK/HDC，并确认系统具备 API 21 媒体库 HDC 通道或内置 `mediatool`；
- HDC 不在默认位置时设置 `PHONE_MEDIA_HDC` 为其完整路径。

Windows 发布版需要一并提供 ADB；iPhone 支持还需要对应的 `libimobiledevice` DLL 和 Apple USB 驱动。
