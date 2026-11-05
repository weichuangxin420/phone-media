# Phone Media · TypeScript 桌面前端（desktop/）

这是 Phone Media 的 **TypeScript 桌面前端 MVP**：Electron 主进程负责窗口、自定义预览协议与 IPC，React + TypeScript 渲染层负责界面，Python sidecar 复用仓库里已有的真实设备 Provider（AFC / ADB / HDC / WPD）读取媒体。

它和根目录基于 Python/Tkinter 的 `app.py` **互不影响**：主应用没有改动，两个前端可以同时安装在同一台机器上，但**不要同时启动两个实例去抢同一台手机的连接**（AFC 与部分品牌 ADB 会冲突）。

- 不使用 mock、演示媒体或随机设备数据，所有内容来自当前连接的真实手机；
- 媒体与缩略图仍在本机处理，不上传；渲染层永远拿不到本地文件路径，只拿到 `media-preview://preview/<token>` 令牌地址；
- 当前状态：**MVP 原型**，契约协议 **7**；已在本机 macOS + 真实 iPhone 上完成网格、预览、图片/视频复制、Android 截图复制、APK 拖放安装、传输文字与「自动化脚本控制台」的迁移，并新增 **Android / iPhone USB 有线投屏**（Android USB 控制；macOS iPhone 另接蓝牙控制，真机控制验证待配对）与 **设置页 / 实验功能开关**（默认隐藏投屏与自动化脚本入口）（功能实现与验证状态见下文，自动化控制台详见 [docs/automation-scripts.md](docs/automation-scripts.md)）；并已打包为 macOS `.app` 安装到 `/Volumes/ExtSSD/Applications/Phone Media.app`（ad-hoc 签名，未公证，仅本机使用）。

## 技术栈与结构

| 层 | 实现 |
| --- | --- |
| 桌面壳 | Electron 45（`BrowserWindow`、`protocol.handle` 注册 `media-preview://`、`ipcMain.handle` 网关） |
| 渲染层 | React 19.3 + TypeScript 5.9，Vite 8 构建；界面文案、时间/大小格式化全部为简体中文 |
| 数据通道 | 主进程 `spawn` `python/sidecar.py`，stdin/stdout JSON Lines，一请求一响应，错误码为中文可读文案 |
| 设备能力 | sidecar 导入仓库根目录的 `app.build_provider()` / `AutoMediaProvider`，与 Tk 主应用使用同一套 Provider |

```text
React 渲染层 (dist/, CSP 受限)
   │  window.desktop.*（preload contextBridge，通道集中定义在 contract.ts）
Electron 主进程 (src/electron/)
   │  JSON Lines（stdin/stdout）
Python sidecar (python/sidecar.py) ──> app.py 的 Provider ──> 真实手机
```

目录：

```text
desktop/
├── src/shared/contract.ts        # 冻结契约：协议版本、IPC 通道、sidecar 方法、类型
├── src/electron/
│   ├── main.ts                   # 窗口、IPC、sidecar 生命周期、--self-check 自检
│   ├── preload.ts                # contextBridge，只暴露 window.desktop.*
│   ├── sidecar.ts                # 子进程编排、逐行解析、超时与中文错误
│   └── preview-protocol.ts       # media-preview:// 令牌白名单、Range/206/416
├── native/macos/                 # iOS 屏幕采集与 Classic Bluetooth HID helper、权限声明
├── src/renderer/
│   ├── App.tsx                   # 设备栏、媒体网格、懒加载缩略图、预览层、键盘交互
│   ├── apk/                      # APK 拖放安装：拖放状态机、覆盖层与安装状态条
│   ├── text/                     # 传输文字：按设备草稿、发送/获取、焦点链面板
│   ├── automation/               # 自动化控制台：窗口根组件、会话状态机、有界日志、组件与样式
│   ├── mirror/                   # 投屏：独立窗口、真实设备画面、状态与重连
│   ├── styles/tokens.css         # 设计 token（浅色终端主题）、等宽字体栈、滚动条、reduced-motion
│   ├── styles/app.css            # 布局与组件样式（末尾为终端主题覆盖层）
│   └── styles/automation.css     # 控制台窗口样式（同一套浅色终端主题）
├── python/sidecar.py             # 真实设备 sidecar，不创建 Tk 窗口；含自动化、截图、APK 安装与投屏会话管理
├── python/mirror.py              # 投屏采集编排：JPEG 分帧、本地 MJPEG 服务、Android 命令 / iPhone helper 编排
├── python/mirror_control.py      # Android 投屏控制：tap/swipe/scroll/按键/旋转/文本转 adb input 命令
├── tests/                        # sidecar 测试（含自动化、投屏、iOS 原生采集、HID 控制、协议 7、CR F1–F11 回归）
├── scripts/package_macos_app.sh  # 组装 macOS .app、写 runtime.json、ad-hoc 签名与安装
├── scripts/package_windows_app.sh # 交叉组装 Windows x64 包并生成 NSIS per-user 安装器
├── scripts/windows/              # NSIS 安装器脚本与图标生成
├── docs/design-direction.md      # 设计方向与自检契约
├── docs/automation-scripts.md    # 自动化控制台：脚本类型/环境变量/日志上限/停止语义/验证状态
├── build/                        # 打包产物 Phone Media.app（git 忽略）
└── artifacts/                    # 自检截图、报告与运行日志（git 忽略）
```

## 视觉设计

设计方向见 [docs/design-direction.md](docs/design-direction.md)，代号 **Claude Code Terminal · Light**（2026-10-28 起；此前为深色 `Cinematic Dark Gallery`）：

- 白纸底 `#ffffff`，面板 `#faf9f6`/`#f2f0eb`，1px 实线边框 `#e2ded4`，近黑文字 `#1d1c19`，强调色只有一个 clay 色 `#b0532f`；主界面与面板无渐变、无 blur、无投影、无位移（仅骨架极低对比暖灰 shimmer、控制台关闭对话框一层弱投影、缩略图悬停 1.02 轻度推近）；
- 全界面单一等宽字体栈（SF Mono / Cascadia / Menlo 等，中文回退 PingFang SC），方角 4–6px、实边、终端语汇：eyebrow 前 `❯`、空态大标题 `// No device`、品牌名后闪烁块状光标；
- 左侧固定 296px 设备栏（真实设备类型图标 + 连接说明），右侧 52px 顶栏 + `❯ RECENT MEDIA` 标签开场的媒体墙（Hero 只保留标签与 Photos/Videos 统计，不显示媒体总数、设备名、排序方式与刷新间隔——2026-10-30 按用户要求删除重复文案）；
- 媒体网格为 `repeat(auto-fill, minmax(124px, 1fr))` + gap 10px，默认 1280 宽窗口单行 7 张卡片（窄窗自动降列）；卡片是 4:3 缩略图 + 单行省略的文件名（完整名悬停提示）+ 相对时间/大小/时长，视频卡片有真实封面、时长徽标和播放角标；悬停只改边框与底色、无位移；
- 预览图片保持真实宽高比（`width/height: auto` + `object-fit: contain`，不用 width/height 属性夹住宽高），竖版手机截图不会被拉成横图；浅色纸面遮罩（`rgba(250,249,245,.985)`）、2px 圆角、1px 实边；
- 预览层支持滚轮缩放 1–4×、拖拽平移、双击复位、左右键切换、`Esc` 关闭、`⌘C`/`Ctrl+C` 复制；预览是整窗模态，整个覆盖层声明 `-webkit-app-region: no-drag`（否则顶部「复制 / 关闭」按钮会被主顶栏的 window drag 区吞掉点击），打开期间窗口不可拖动，关闭后恢复；
- 预览覆盖层在打开期间保持同一节点：切换图片只替换内容，不重建覆盖层、不重播入场动画；缩放按每张图复位到 100%（与 Tk 版一致），切换瞬间禁用图片 transform 过渡，避免放大态切换时闪动；
- 尊重 `prefers-reduced-motion`，所有可交互控件（按钮、输入框、卡片、预览内控件）保留 `:focus-visible` 焦点环（1px accent）；媒体卡片例外：方向键移动单选时焦点跟随新卡片，选中卡片只显示 clay 边框 + 勾选角标、不再叠加焦点环，焦点落在未选中卡片时用中性灰虚线，避免出现第二个「选中态」。预览遮罩容器本身不显示 outline；预览层是 `role="dialog"` + `aria-modal`，打开时聚焦对话框、`Tab` 焦点圈限制在层内、关闭后焦点还给触发卡片。

视觉参考来源：

- top-design skill（MIT）：<https://github.com/wondelai/skills/blob/HEAD/top-design/SKILL.md>
- Vercel Web Interface Guidelines：<https://github.com/vercel-labs/web-interface-guidelines>
- 当前界面只用系统等宽字体栈（无网络字体、无 bundled webfont）；历史上 OFL 授权的 Space Grotesk 与 Instrument Serif 已停用并删除，仓库不再保留字体文件或许可证。

## 设置页与实验功能（2026-11-05）

顶栏「设置」打开一个整窗模态设置页（`src/renderer/settings/SettingsPage.tsx`），只读写渲染层 `localStorage`，不新增 IPC，也不影响主进程、契约或 Python sidecar：

- 常用设置：媒体刷新间隔（**自动** / 3 秒 / 5 秒 / 10 秒，默认自动；设备状态仍固定 2 秒）、网格密度（标准 / 紧凑）、视频预览默认静音（关闭时仍可在播放器控制条手动静音）；「恢复默认设置」一次写回默认值（含自动刷新）；
- **实验功能开关默认关闭**：关闭时顶栏只显示「设置」，不显示「投屏」和「自动化脚本」；打开后顶栏出现三项。关闭开关只隐藏入口，不会中断已经打开的投屏或自动化窗口；
- 偏好保存在 `phone-media.preferences.v1`（Electron userData 下的 localStorage）；缺失、损坏或字段非法时逐字段回退默认值，不阻塞启动；
- 设置页为 `role="dialog"` + `aria-modal`，打开时聚焦面板、`Tab` 焦点圈限制在页内、`Esc` 或点击遮罩关闭，关闭后焦点还给「设置」按钮；
- 安装版实测（macOS 安装版 + 真实 iPhone，2026-11-05）：面板 560×571.49，默认 3 秒 / 标准 / 两个开关关闭（当时默认 3 秒；2026-11-05 晚起默认改为自动，见下条）；打开实验开关后顶栏为「投屏 / 自动化脚本 / 设置」，关闭实验开关并恢复默认后回到只有「设置」；紧凑密度 8 列 × 110.75px、gap 6px、卡片 110.8×132；真实视频 `IMG_5610.MP4`（1206×2622）在默认不静音时 `muted=false` 且播放推进，开启静音后 `muted=true` 且播放推进；同一 `user-data-dir` 重启后实验开关仍为开启；全程 `Runtime.exceptionThrown` 0、console error 0。证据：`artifacts/manual-test/settings-page-20261105/`。
- 媒体刷新间隔自动档（2026-11-05）：默认自动，按「距上一次媒体列表变化」的空闲时长决定下一次轮询——内容刚变化时 3 秒，静置满 15 秒后 5 秒，静置满 60 秒后 10 秒；回到前台/窗口重新可见时重置为 3 秒。打开预览时任何档位都不低于 7 秒；窗口隐藏仍完全停止；设备状态仍固定 2 秒；失败退避仍为 3/6/12/24/30 秒。旧存储里显式选择 5 秒或 10 秒的用户保持手动固定，旧默认 3 秒迁移为自动；自动档仍把 `mediaPollIntervalMs` 作为后备值保存。安装版 + 真实 Android `a1b2c3d4` 实测 80 秒：前 15 秒相邻间隔 3.077–3.135 秒（4 次），15–60 秒 4.991–5.118 秒（9 次），60 秒后 10.093 秒（1 次），与阈值一致；设置页四段「自动 / 3 秒 / 5 秒 / 10 秒」的选中态、帮助文案与固定档持久化均通过，`Runtime.exceptionThrown` 0。单元测试 `npm run test:renderer` 25/25（粘贴 11 + 偏好 10 + 轮询策略 4）。证据：`artifacts/manual-test/media-auto-20261105/`。
- 限制：该页只在 macOS 安装版 + 真实 iPhone（设置页）与真实 Android（自动刷新节奏）上验证，Windows / HarmonyOS / Android 宿主与 Tk 主应用未回归；Tk 版没有这个设置页。

## 开发命令

```bash
cd desktop

# 安装依赖（沙箱/受限环境把 npm 缓存放到可写目录）
npm_config_cache=/tmp/npm-cache npm ci

# 类型检查（渲染层 + Electron 主进程）
npm run typecheck

# 渲染层纯函数单测（Node 内置 node --test，当前 25 项：粘贴 11 + 偏好 10 + 轮询策略 4）
npm run test:renderer

# 构建：dist/（渲染层）+ dist-electron/（主进程）
npm run build

# 启动开发版（先 build 再 electron .）
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --no-sandbox
```

`ELECTRON_RUN_AS_NODE=1` 环境下必须用 `env -u ELECTRON_RUN_AS_NODE` 启动，否则 Electron 会退化成 Node。当前 macOS 沙箱里还需要 `--no-sandbox`。

sidecar 单元测试（不需要手机、不会打开界面）：

```bash
python3 -m unittest discover -s desktop/tests
```

## 自动化脚本控制台

入口默认隐藏：先在顶栏「设置」→「实验功能」打开「显示实验入口」，顶栏才会出现「自动化脚本」，点击后打开独立控制台窗口，对当前选中的真实 Android / iPhone 运行本地脚本：

```text
渲染层自动化控制台（?panel=automation）
   │  window.desktop.startAutomation / stopAutomation / onAutomationEvent
Electron 主进程（窗口、状态机、close-request 确认）
   │  sidecar automation.run / automation.stop，事件 automation.log/state/error
sidecar ──> automation_backend.py ──> 脚本子进程（独立进程组 / 进程树）
```

- 脚本类型随宿主平台：macOS `.py/.sh/.command`、Linux `.py/.sh`、Windows `.py/.bat/.cmd/.ps1`；
- 注入 `PHONE_DEVICE_PLATFORM/ID/NAME`，iPhone 追加 `PHONE_DEVICE_UDID/UDID`，Android 追加 `PHONE_DEVICE_SERIAL/ANDROID_SERIAL`，并设置 `PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`；工作目录为脚本所在目录；
- 单行日志最多 4000 字符 + `…`，界面保留 600 行 / 256 KB，超出丢弃最早的行并提示；后端待取缓冲 2048 行；
- 停止为整组结束（POSIX `SIGTERM` → 3 秒 → `SIGKILL`；Windows `taskkill /T /F`），运行中关闭控制台需二次确认，关闭应用会兜底停止脚本；
- 与 Tk 主应用共用 `automation_backend.py` 的校验与停止语义；脚本类型、环境变量、错误文案、与 Tk 的差异和验证状态详见 [docs/automation-scripts.md](docs/automation-scripts.md)；
- 验证：sidecar 自动化测试 16 项通过（`desktop/tests` 全套 219 项 OK，2 项无 Android 跳过）；安装版在真实 iPhone 上经 CDP 驱动完成 B1–B5 端到端，16 项检查全过（截图与报告在 `artifacts/manual-test/automation-e2e/installed/`，`artifacts/` 被 git 忽略）。

## 传输文字

「最近项目」标题上方是「传输文字」面板：单行输入框 + 「获取」「发送」按钮，只有当前设备存在真实 ID 时启用；无设备、无 ID 时输入框与按钮禁用并显示原因。

- 获取：`GET http://hanshousang-charles_goods_data.test.net/msg/{device_id}`；发送：同一路径的 `POST`，UTF-8 JSON 请求体 `{"message":"..."}`；设备 ID 作为 path segment 百分号编码，不写进日志或错误文案；
- 主进程后台请求、15 秒超时、发送 ≤64 KB、响应 ≤256 KB；兼容纯文本与带 `message` / `msg` / `text` / 字符串 `data` 的 JSON；
- 获取成功后由主进程把完整文案写入系统剪贴板；剪贴板失败保留输入框内容并给中文提示；
- 草稿按设备保留（内存 Map，重启清空）；请求开始时固定设备 key 与 ID，切换设备后旧响应不会写进新设备；
- 焦点链与 Tk 0.6.8 一致：输入框聚焦清除媒体单选，输入框 `↑` 到开头、`↓` 先到末尾、连续第二次 `↓` 选中第一张媒体；第一张媒体 `↑` 回到输入框末尾；改字、鼠标或其他按键重置连续 `↓`；
- 粘贴行为（渲染层 `src/renderer/text/paste.ts`）：粘贴多行文本时**内部换行各被压成一个空格**，并**去掉输入框首尾空白**（末尾换行、首尾空格与 NBSP 都不再留下），中间的空格、制表符与 U+2028 原样保留（插入点在中段时，换行压平出的空格属于中间内容、不会被去掉；纯空白剪贴板不插入字符也不改变已有选区）。只对粘贴生效，普通键入不受影响。Chromium 单行输入框的原生语义（内部换行→空格、末尾换行丢弃）实测见 `artifacts/manual-test/text-paste-space-20261026/`，改后安装版真机矩阵（18 例值与光标全过）见 `artifacts/manual-test/text-paste-trim-20261026/`，`artifacts/` 被 git 忽略；单测入口 `npm run test:renderer`。
- 明文 HTTP，仅用于本机/内网，用户主动点击才发送。

## 复制媒体、Android 截图与 APK 安装

- 图片：`Command+C` / `Ctrl+C` 复制高清图片（预览内或列表单选），保持原有 150 MB 内剪贴板链路；
- 视频：复制完整原文件并保留文件名，超过 150 MB 明确中文拒绝；macOS 写入 `public.file-url` + 视频类型 + 文件数据并校验长度，Windows 走 PowerShell 文件剪贴板，Linux 走 `wl-copy` / `xclip` 的 `text/uri-list`；临时文件统一放在系统临时目录的 `clipboard-files/`，每次先清空旧文件；
- Android 无单选媒体时：`Command+C` 改走 `adb exec-out screencap -p` 获取一张当前屏幕（PNG，≤20 MB），写系统图片剪贴板；有单选时仍优先复制媒体；iPhone / HarmonyOS 无单选时提示「先选择一张媒体再复制。」；
- APK 拖放安装（仅当前选中的真实 Android）：拖入时显示「松开安装 APK 到 <设备名>」，一次一个 `.apk`；主进程校验绝对路径、后缀与 `PK` 文件头，sidecar 执行 `adb -s <serial> install -r`（600 秒超时），安装目标在开始前固定，切换设备不改变目标；安装期间显示状态条并通过 `apk.event` 推送 installing / succeeded / failed；关闭应用或目标设备断开时终止安装子进程；iPhone / HarmonyOS 不暴露安装能力；
- 以上能力均绑定真实设备 Provider，不读取整段视频进内存，状态事件不含设备 ID 或 APK 路径。

## 投屏（USB 画面，Android USB 控制 / macOS iPhone 蓝牙控制）

入口默认隐藏：先在顶栏「设置」→「实验功能」打开「显示实验入口」，顶栏才会出现「投屏」；点击后打开一个独立窗口（竖屏内容宽 480、横屏 720，高度按画面宽高比自适应；1200×2670 → 480×1013，2670×1200 → 720×407，并夹在当前显示器工作区内）。参考 `wormhole-reversed` 的投屏布局复刻了控制 Dock 与三档画质：

```text
渲染层投屏窗口（?panel=mirror）
   │  startMirror / stopMirror / getMirrorStatus / sendMirrorInput
   │  setMirrorAlwaysOnTop / setMirrorFullscreen / getMirrorWindowState
Electron 主进程（独立窗口、地址令牌校验、输入事件校验、切换设备/退出时停止）
   │  sidecar mirror.start / stop / status / input
sidecar ──> mirror.py ──> adb screenrecord | ffmpeg（Android）
        │                └─> pmd-ios-capture（CoreMediaIO / AVFoundation，iPhone）
        └──> mirror_control.py ──> adb shell input / cmd statusbar（Android 控制）
   │  本地 127.0.0.1 随机端口 + 随机令牌，multipart/x-mixed-replace
渲染层 <img> 直接显示 MJPEG 流；指针/滚轮/键盘映射成 0–1 坐标或按键事件
```

- Android 画面：`adb -s <serial> exec-out screenrecord --time-limit 0 --bit-rate 50000000 --output-format h264 -` 管道给 ffmpeg，`native` 档保持手机原生分辨率，编码为 MJPEG（`-q:v 3`，50 Mbps，不缩放、不锁 30），发送侧按 60Hz 平滑重定时；静态画面由 `screencap` 首帧兜底。不需要在手机安装 App，也不依赖 scrcpy；
- 三档画质：`native`（原生分辨率 + 60Hz 平滑发送/q3/50 Mbps）、`1080p`（1080/30/q4/20 Mbps）、`720p`（720/30/q5/10 Mbps）；切换时先停旧会话再起新的；
- Android 控制：`mirror_control.py`（纯标准库）把 tap / swipe / scroll / home / back / recent / 音量± / 电源 / 旋转 / 通知栏 / 快捷设置 / ASCII 键盘（1–256 字符）转成 `adb shell input` 或 `cmd statusbar`；坐标按 naturalWidth/Height 与 letterbox 还原，旋转后按 `wm size` + rotation 交换宽高；中文/非 ASCII 文本会拒绝并提示需要 ADBKeyboard（未内置）；
- iPhone（macOS）：原生 `pmd-ios-capture` 在**同一个进程**完成摄像头授权、CoreMediaIO muxed 屏幕发现、设备名唯一匹配、uniqueID 绑定与 `AVCaptureSession` 采集。显式调用 muxed 枚举，并通过主 RunLoop 等待连接通知；启动前不再另起 `--list` 进程，避免关闭并重建屏幕通道。JPEG 输出目标 30 fps，Windows iPhone 投屏仍未实现。
- iPhone 控制（macOS）：点击投屏窗口「连接控制」后，`iphone_control.py` 从当前受信任 USB 手机读取 `BluetoothAddress`，启动 `pmd-ios-hid` 发布 Classic Bluetooth HID 服务（PSM 0x11/0x13）。iPhone 需要开启蓝牙与辅助触控，并在「辅助触控 → 设备 → 蓝牙设备」中选择窗口显示的 Mac 名称完成配对；Mac 可打开系统设置的蓝牙面板以便被发现。只有所选手机地址匹配、已配对且两条通道均连通，才启用点击、连续拖动、长按及主页/音量键；没有蓝牙连接时仍可看画面。
- HID 报文与服务描述来自本地 Wormhole 逆向证据（`wormhole-reversed/recovered/protocols/HIDService.plist`、`MacHidManager` / `BluetoothKeyboard`）；iPhone 控制使用独立通道，不经 AFC。输入固定到 deviceKey/sessionId/代次，渲染层最多排队 8 条并合并移动，sidecar 最多 8 条、抬起优先；窗口失焦发送 cancel，停止、重连、切换设备和退出均释放输入、关闭所属通道并移除本应用 SDP 服务。不会修改蓝牙名称、电源或接管其他设备。
- 「断开控制」保留 USB 画面；切换画质会新建投屏会话，需要重新连接控制。iPhone 暂不提供文字、旋转命令、通知栏/快捷设置、剪贴板同步；Windows iPhone 控制与画面均未实现。当前已验证本机服务发布/移除、编译及单元回归，真实点击与滑动仍待完成手机配对，不能当作真机控制已通过。
- iPhone 首次授权发生在 **Mac** 的“摄像头”权限弹窗/系统设置中，不在 iPhone 上；手机侧只需按实际提示信任此电脑，并保持解锁亮屏。ad-hoc 重新签名可能使旧授权失配，需要在 Mac 为新版重新确认；无需重置其他应用的权限或授权整个终端。原生首帧预算 90 秒、外层启动 RPC 100 秒，覆盖首次授权；权限失败、组件失败与成功但无设备分别处理。
- iPhone 真机复验（2026-11-04）：原生采集 10 秒内收到 139 帧、1206×2622；安装版确认真实画面及帧数增长，键盘切到 720p（332×720）及鼠标恢复 native 通过，关闭后 helper 为 0，重开可连接。界面 30 fps 是目标节奏，不能据此宣称实测稳定独立 30 fps。实现与证据边界见 [iPhone USB 投屏说明](docs/ios-usb-capture.md)。辅助功能 AXPress 激活画质按钮存在 Electron 渲染崩溃，普通鼠标/键盘未复现，已单独记录。
- 窗口：顶栏 52px（品牌 + 设备名 + 状态「已连接 · 可控」/「已连接 · 只读」+ 画质选择 + 重连/关闭），右侧 44px 竖向 Dock（置顶、全屏、home/back/recent、音量±、电源、旋转、通知栏、快捷设置、截屏到电脑剪贴板、键盘、关闭）；短窗口 Dock 切 26px 紧凑并保留 4px 可见滚动条；全屏时 Dock 半透明浮动；
- Android 输入映射：指针位移 <8px 视为 tap，否则 swipe；滚轮 80ms 累积后发 scroll；所有 IPC 只接受投屏窗口 sender；截屏复用既有 `captureScreen`（Android 真实截图写系统图片剪贴板，E2E 因富剪贴板无法完整备份未真实点击）；
- 本地 HTTP 服务只绑定 `127.0.0.1`，路径为 `/stream/<随机 token>`，最多 4 个并发客户端；主进程只接受 `http://127.0.0.1:<port>/stream/<token>` 形式的地址；CSP 的 `img-src` 单独放行 `http://127.0.0.1:*`；
- 关闭投屏窗口、切换设备或退出应用都会停止采集并结束 adb/ffmpeg 子进程；窗口隐藏时暂停 2 秒状态/2.5 秒设备轮询（画面本身仍由浏览器解码）；
- 窗口几何：主进程按流宽高比计算内容尺寸（竖屏宽 480 / 横屏宽 720、舞台左右 padding 32、Dock 44、顶栏/底栏/上下留白合计 116、画面边框 2），超过当前屏幕工作区高度时先压高度再反算宽度（360–720、最小高 280），启动和每次状态刷新都会检查，手机旋转后跟随；相同尺寸幂等跳过，不覆盖用户手动缩放；画面层用 `width:100%; height:100%; object-fit:contain` 撑满舞台，不能只写 max-width/max-height（自动行轨道上会退化成 auto，图片按自然高度撑出窗口被裁掉）；
- 本轮验证（最终安装版 + 真实 Android `a1b2c3d4` / Xiaomi 14）：E2E **29/29 PASS**——竖屏 480×1013 / natural 1200×2670；横屏 720×407 / natural 2670×1200、图片盒 644×291、宽高比偏差 <0.06；回转竖屏、全屏 2560×1440 后恢复、重开 480×1013；Dock 14 项、720p 324×720 → native 恢复、Settings/WLAN/BACK/HOME/RECENTS、滑动、键盘 ASCII、置顶/全屏、关闭无 adb/ffmpeg 残留；异常 0；
- 卡顿修复：native 编码加 `-fps_mode passthrough` / `-flush_packets 1`，Python 侧 60Hz pacer 只发最新帧、静止 0.25 秒后停发；安装版 + 真实 Android 实测交付 56.62 fps、区间中位 59.52 fps、静止 1.603 秒增量 0；
- 已知上限：Android `screenrecord` 没有帧率参数，源本身约 24–50 fps 且会成簇/短暂停顿，60Hz 是把最新帧按固定节奏重发而不是提高源帧率；要稳定原生 60 fps 仍需 Wormhole 那种注入 APK / 直接 MediaCodec 的采集路径，当前未复刻；
- 证据在 `artifacts/manual-test/mirror-replica-20261103/`、`artifacts/manual-test/ios-mirror-20261104/`（`artifacts/` 被 git 忽略）。

## 2026-11-04 CR 修复（F1–F8）

按外部 CR 报告修复了 8 项正确性/安全问题，详细结论与证据见 [`artifacts/manual-test/cr-fixes-20261104/report.md`](artifacts/manual-test/cr-fixes-20261104/report.md)（`artifacts/` 被 git 忽略）：

- **F1** iPhone 采集必须按 identifier / DeviceName 唯一确认目标，单候选不再默认接受；**F7** JPEG 分帧在缓冲末尾保留 `0xFF`，避免 SOI 跨块丢帧；**F6** 投屏显式使用 Provider 解析出的 `adb`（`os.fspath` 接受 `Path`），不再只依赖 PATH。
- **F2** 投屏输入携带 `deviceKey`/`sessionId`/`seq`，sidecar 校验当前会话、seq 单调、8 条有界队列；滚动输入队列满时静默丢弃，停止/切换设备会清空队列。
- **F3** Windows 安装器固定 `%LOCALAPPDATA%\Programs\Phone Media`，用归属标记拒绝写入/卸载非归属目录，不再无条件 `RMDir /r`。
- **F4** APK 安装把取消令牌传入 Provider，在进程锁内原子完成检查/启动/登记，取消不会再把终态记成成功。
- **F5** 鸿蒙整库扫描用设备临时文件与 `PMD_SCAN_OK` / `PMD_SCAN_FAIL:<stage>` 显式状态，权限/IO 失败不再被管道退出码掩蔽成空相册。
- **F8** 文案后端非 2xx 的正文不再进入异常或日志，只显示状态码。

验证：根目录测试 **145 OK (skipped=17)**、`desktop/tests` **266 OK (skipped=2)**、渲染层 **11/11**、typecheck/build 通过；F2/F6 在安装版 + 真实 Android 上冒烟 11/11；F3 在 Windows VM 完成安装/覆盖安装/非归属目录拒绝/卸载/重装用例。仍有限制：iPhone 与 HarmonyOS 无真机，F1/F5 主要依赖单测与静态复核；Windows 未逐项验证投屏/控制/APK/自动化；未 git 提交。

## 2026-11-04 CR 修复（F9–F11）

按同日《PhoneMedia对齐复查-20261104》修复实时链路三项 P2，详细证据见 artifacts/manual-test/cr-fixes-20261104/report.md：

- **F9** 旧会话请求不再清空新会话输入队列：handle_mirror_input 在读取状态前固定 generation，最终只在锁内校验 generation/session/seq 并入队；控制器缓存按 (sessionId, deviceKey, generation) 绑定，创建后二次复核，切会话时新建的旧控制器会被关闭且不得污染新会话。
- **F10** 延迟旋转回调只在发起旋转的会话仍当前时重启采集（_schedule_mirror_capture_restart(session_id, generation, device_key)；MirrorManager.restart_capture(expected_session_id=…)）。
- **F11** 输入已入队但 ADB 执行失败时，sidecar 通过 mirror.input-error 事件回传 {deviceKey,sessionId,seq,message}，投屏窗口只处理当前会话并做 2 秒去重；协议升至 **6**（33 个 IPC：30 invoke + 3 事件）。失败提示只显示固定中文文案或 MirrorControlError 的安全摘要，不暴露命令输出。

验证：desktop/tests 枚举 **273 项**（历史计数；当前 285 项，见上方目录树）、根测试 **145 OK (skipped=17)**、typecheck、渲染层 11/11、build 通过；F9 新增跨会话控制器、最终 owner/generation 用例，F10 新增 manager 过期会话用例，判别实验去掉创建后复核、owner 检查或最终 generation 检查均会失败（最终 generation 分支加 drain 也已能被「队列非空」断言抓住）。安装版已更新（sidecar.py a00bd55c…、JS index-BwApGEKT.js 526b7755…、协议 6）。**限制**：本轮无 Android 真机，F9/F11 只有单测与静态复核；F11 未对真实 ADB 失败注入；iPhone 投屏未改变（当前 macOS AVFoundation 未暴露采集通道）；Windows 安装器尚未随协议 6 重建。未 git 提交。

## 打包与安装（macOS）

```bash
cd desktop
npm run package:macos                                   # 生成 desktop/build/Phone Media.app
npm run package:macos -- /Volumes/ExtSSD/Applications   # 可选：安装到指定 Applications 目录
```

- 脚本 `scripts/package_macos_app.sh` 直接复用 `node_modules/electron/dist/Electron.app`，把 `dist/`、`dist-electron/`、整个 `python/` 目录（`sidecar.py`、`mirror.py`、`mirror_control.py`）、`package.json` 和仓库根目录的 5 个 Provider `.py` 文件放进 `Contents/Resources/`，并从 `assets/app-icon.png` 生成 `AppIcon.icns`；打包脚本还会调用 `scripts/build_ios_capture.sh` 编译 `native/macos/pmd_ios_capture.swift`，把产物放到 `Contents/Resources/app/native/pmd-ios-capture`，写入 `NSCameraUsageDescription`，并对 app 与 helper 都用 `native/macos/pmd.entitlements` 签名（`com.apple.security.device.camera`）；
- 打包时写入 `Contents/Resources/app/runtime.json`：`pythonPath` 为当前系统 `python3` 的绝对路径，`pathDirs` 为 adb / idevice / ffmpeg 等命令所在目录。Finder 启动时 PATH 很短，主进程只在读到这个文件时才用它补全解释器与 PATH；开发模式（`electron .`）没有该文件，行为不变；
- 应用包内是打包那一刻的源码快照，**修改代码后必须重新执行打包脚本**；`build/` 与 `runtime.json` 都是构建产物，不提交；
- 依赖本机已安装的 Python 3 + Pillow 与 adb / idevice / ffmpeg，不把 Python 运行时打进包内；
- 只做 ad-hoc 签名（`codesign --sign -`），没有 Developer ID 签名与公证，`spctl` 会拒绝；本机或开发机本地拷贝可直接运行，不适合对外分发；
- 本机当前安装位置：`/Volumes/ExtSSD/Applications/Phone Media.app`（版本 0.1.0）。安装到 Applications 后应用包通常不可写，自检产物默认写到用户数据目录 `~/Library/Application Support/Phone Media/artifacts/`，可用 `PMD_ARTIFACTS_DIR` 覆盖。首次使用 iPhone 投屏时系统会弹相机权限，必须允许；ad-hoc 重新签名会改变 code requirement，重新打包后可能需要再允许一次。若从 DSH/终端外壳启动，TCC 的 responsible 会变成终端而不是 Phone Media，授权会被拒绝，请用 Finder/Dock 或 `open` 启动安装版。
- 2026-10-25 产品显示名由「手机最近媒体」改为 **Phone Media**，macOS 应用包与用户数据目录同步更名（旧 `手机最近媒体.app` 已从 Applications 移除）；改名验证（Info.plist、哈希一致性、安装版自检与 CDP 运行态）见 `artifacts/manual-test/rename-to-phone-media-20261025/report.md`，并由 3 名独立复验者复核（静态 `artifacts/static-review/rename-to-phone-media/`、运行态 `artifacts/manual-test/rename-to-phone-media-independent/`、只读交叉核对 `artifacts/visual-review/rename-to-phone-media/`）均 PASS。

## 打包与安装（Windows 交叉构建）

- 在 macOS 上使用 `scripts/package_windows_app.sh` 交叉组装 Windows x64 版，并生成 NSIS per-user 安装器；脚本默认不安装、不启动 Electron、不写 HKLM 或注册服务，安装器本身也没有数字签名。
- 默认输出目录是 `desktop/artifacts/windows-desktop-20261103/build/installer`，安装器名为 `Phone Media Setup <version>.exe`，同时生成同名 `.sha256`。**不要把安装器输出到 `desktop/dist/` 下**：`npm run build` 的 Vite 构建会先清空 `desktop/dist`，会把安装器一起删掉。脚本默认已避开 `dist`，并会对 `--out desktop/dist/...` 直接报错。
- 常见用法：

```bash
cd desktop
./scripts/package_windows_app.sh --no-build       # 复用已有 dist/dist-electron，只组装安装器
./scripts/package_windows_app.sh                 # 先 npm run build，再组装
./scripts/package_windows_app.sh --no-build \
  --dist-dir artifacts/windows-desktop-20261103/build/compiled/dist \
  --dist-electron-dir artifacts/windows-desktop-20261103/build/compiled/dist-electron
```

- `--no-build` 只跳过前端构建，仍需要 `npm`、`node`、`unzip`、`makensis` 和带 Pillow 的 `python3`；Electron Windows x64 压缩包会校验固定 SHA-256。此外，`--no-build` 会在组装前比较 `desktop/src` 与现有 `dist` / `dist-electron` 的 mtime，发现源码比产物新时直接失败并提示先 `npm run build`，避免把旧前端重新打进安装器。默认 runtime 复用 `dist/windows/phone-media-desktop-windows-x64-0.6.13-apple-devices-full`。
- staging 与 macOS 包保持同构：`Phone Media.exe`、`resources/app/`（`dist`、`dist-electron`、`python`、`package.json`、`icon.png`、`runtime.json`、Python/ADB/FFmpeg runtime）、`resources/bin/`（`libimobiledevice-1.0.dll`、`idevice_id.exe`、`ideviceinfo.exe` 等 AFC 依赖与 `bin/wpd/` 助手）和 `resources/` 根目录的 5 个 Provider `.py` 文件。Provider 用 `Path(__file__).parent/bin` 查找依赖，因此 AFC DLL 与 WPD 助手必须放在 `resources/bin`，不能放在 `resources/app/bin`；`runtime.json` 使用相对路径 `runtime/python.exe` 与 `runtime`、`ffmpeg/bin`、`platform-tools`（`bin` 由 Provider 相对自身解析）。
- 安装器默认安装到 `%LOCALAPPDATA%\Programs\Phone Media`，创建桌面与开始菜单快捷方式、HKCU 卸载项，支持 `/S` 静默安装；不写 HKLM、不注册服务。
- 2026-11-03 已在 Windows 11 IoT Enterprise LTSC 2024 Arm64（build 26100.1742，QEMU/HVF，x64 应用经 Prism 模拟）完成验证：安装器 `ca77c3ab…`（209,359,269 B，含在 Windows VM 内用 .NET Framework 真实编译的 WPD 助手、修正 AFC/WPD 的 `resources/bin` 布局）`/S` 退出码 0、快捷方式与卸载项创建、`runtime.json` 相对路径解析正常、安装目录 `.pyc` 为 0；`resources/bin` 的 AFC DLL、`ideviceinfo.exe` 与 `resources/bin/wpd/{wpd-helper.exe,wpd-bridge.exe,Interop.PortableDeviceApiLib.dll}` 均存在，`wpd-helper.exe version` 返回 `{"ok":true,"build":"wpd-helper-1","framework":"4.0.30319.42000"}`；启动后 `tasklist` 可见 4 个 `Phone Media` 进程（主进程 + 渲染/GPU 子进程），同一套渲染层与浅色终端主题（VM 800×600 只覆盖主窗可见区域），无设备时显示「还没有连接手机」。 **2026-11-04 F3 安装/卸载安全用例（11-03 CR 安装器）PASS**：clean install exit 0、marker/注册表/两处快捷方式正确、`DisplayIcon` 与 `UninstallString` 带引号；覆盖重装 exit 0；非归属目录 `/D` 安装 exit 2 且保留 `user-keep.txt`；错误 marker 安装 exit 2 且保留；卸载 exit 0 后注册表/快捷方式/默认目录消失、`Documents\f3-keep.txt` 与外部文件保留；卸载后重装 exit 0、`processes_after=[]`。注册表 `DisplayIcon` / `UninstallString` 均为带双引号的 REG_SZ；按 `UninstallString` 执行 `Uninstall.exe /S` 退出码 0，安装目录/卸载器/桌面快捷方式/卸载项均删除，`%APPDATA%\Phone Media\artifacts`（用户数据与日志）和 `%LOCALAPPDATA%\Phone Media\Logs\connection.log` 保留（卸载器按设计不删用户数据）。**没有在「设置 → 应用」界面点击卸载**；WPD 助手只验证了文件存在与 `version` 命令，未在真实 iPhone 上读取 WPD 媒体。2026-11-04 修复 F1–F8 后重建的最终安装器 `f6d413bd…`（209,349,254 B）未重跑本节 self-check，只重跑了 F3 安装/卸载安全用例（见下文）。**Windows 真机能力已补齐**：通过 virtio NIC + **ADB over TCP 隧道**（非 USB 透传）连接真实 Android（Xiaomi 14 / 23127PN0CC），最终安装版 `--self-check` 返回 `ok:true`、协议 5、1 设备、100 项、**8 张缩略图**、`durationMs=17981`、`previewDurationMs=1037`，预览协议 200/206/404、复制与剪贴板恢复、预览释放与临时文件清理全部通过；投屏、镜像控制、APK 安装与自动化脚本的 Windows 真机逐项操作仍未验证。报告与截图见 `artifacts/windows-desktop-20261103/report.md`、`artifacts/windows-desktop-20261103/http-final/uploads/`（最终 self-check）与 `artifacts/windows-desktop-20261103/vm-device/report.md`（较早安装器）。
- 2026-11-05 设置页同步重建与运行态 CR：按当前源码重新执行 `package_windows_app.sh --no-build`，安装器更新为 `7903998d…`（209,379,306 B），staging 内 `dist` 与 macOS 安装版/仓库逐字节一致（`index-D2t6mP0G.js` `7c6f4b22…`、`index-56icpZq7.css` `81f006cf…`），`sidecar.py` `cb40d5d0…`、`app.py` `035f08dd…`，bundle 含设置页与实验入口；makensis 无错误、`.pyc` 0。随后在 Windows 11 IoT Enterprise LTSC 2024 Arm64（QEMU/HVF，build 26100.1742，x64 经 Prism 模拟）VM 内完成静默安装/启动：设置页正常打开，实验功能默认关闭，打开「显示实验入口」后顶栏出现「投屏 / 自动化脚本 / 设置」，退出重启后仍保持开启；无设备时显示正常。本轮**未重跑真实设备 `--self-check`**（VM 无 Android USB 透传，也未重建 ADB TCP 隧道），因此设备结论仍属于旧包 `ca77c3ab…` / `f6d413bd…`。CR 报告与截图见 `artifacts/windows-desktop-20261103/cr-20261105/report.md`、`.../screenshots/`；`--no-build` 的 dist 新鲜度门禁已补并做负向验证。该安装器构建于同日冗余清理之前，不包含之后删除的死代码与未引用字体。
- 2026-11-05 晚自动刷新档同步重建与 Windows 运行态 CR：在冗余清理后用当前源码再次执行 `package_windows_app.sh --no-build`，安装器更新为 `d31f8dee…`（**209,356,273 B**，NSIS 0.1.0.0，`.pyc` 0），staging 与仓库逐字节一致（`index-qk30igdn.js` `d5744bed…`、`index-DdXJVIRA.css` `69e05d7e…`、`index.html` `847daad3…`、`app.py` `2403eb88…`、`sidecar.py` `cb40d5d0…`，未引用字体 0 个）。在 Windows 11 IoT Enterprise LTSC 2024 Arm64 VM 内静默安装（`COPY_EXIT=0`、`INSTALL_EXIT=0`、`INSTALLED=yes`）并启动：设置页显示「自动 / 3 秒 / 5 秒 / 10 秒」，默认自动档；切到「5 秒」帮助文案变为固定档，再切回「自动」恢复；guest 内实测安装文件 sha256 为 `D5744BED…`，与包内一致。本轮**未重跑真实设备 `--self-check`**，媒体网格/预览、交互式安装、Windows 10 与代码签名仍未验证。报告与截图见 `artifacts/windows-desktop-20261103/cr-auto-refresh-20261105/`（`report.md`、`screenshots/01-settings-auto.png`、`02-installed-hash.png`、`03-settings-fixed-5s.png`、`04-settings-auto-restored.png`）。提交前又用同一命令重建一次，产物为 `882dd587…`（**209,305,443 B**），staging 内容不变；VM 验证仍对应 `d31f8dee…`。
- Windows 版已知限制：**Windows 真机连接是 ADB over TCP 隧道，不是 USB 透传**；已用真实 Android 完成 self-check（1 设备 / 100 项 / 8 缩略图 / 预览与剪贴板全通过），但投屏、镜像控制、APK 安装与自动化脚本未在 Windows 真机逐项验证；WPD 助手已随安装器提供并在 VM 内通过 `version` 冒烟，但未在真实 iPhone 上验证 WPD 媒体读取；**WPD 会把 USB 大容量存储识别成设备（未修）**，真实用户插入 U 盘/移动硬盘时可能看到非手机设备；未安装 Apple Devices 时 `idevice_id -l` 每次约 5 秒才失败，设备轮询约 6.4–7.9 秒一次；只验证了 `/S` 静默安装，未走交互式安装向导、重复安装/升级/非默认目录；未验证单实例、开机自启、自动更新与代码签名/SmartScreen；未在 Windows 10 22H2 验证。iPhone 有线投屏依赖 macOS AVFoundation，Windows 版会返回明确中文错误；设置页与实验功能开关已在 Windows VM 操作验证（默认关闭、开启后入口出现、重启持久化），但真实设备 `--self-check` 未在新包重跑，刷新间隔自动档已在 Windows 设置页验证（默认自动、可切「5 秒」再切回），但固定档请求节奏、网格密度、视频默认静音未在 Windows 逐项操作。

## 真实设备自检（`--self-check`）

```bash
cd desktop
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-check --no-sandbox
```

自检会显示窗口，然后按顺序验证**真实链路**：

1. 渲染层 `reportReady` + `window.__PMD_STATE__`：设备数 ≥ 1、媒体 ≥ 1 项、缩略图 ≥ 8 张；
2. 截取媒体网格 → `artifacts/self-check.png`；
3. 双击首项打开真实预览：确认图片解码出真实像素（或视频至少有当前帧数据），预览地址必须是 `media-preview://preview/<token>`；
4. 从主进程直接请求该令牌地址：整文件 200、`Range: bytes=0-1023` 返回 206 且长度 1024、未知令牌返回 404（验证 Range 流式与白名单，不整文件读入内存）；
5. 截取预览层 → `artifacts/self-check-preview.png`；
6. 点击预览层「复制」，确认系统剪贴板出现真实图片；**自检会把改动前的剪贴板内容（文字 + 图片）物化后写回**，读不出既有内容时跳过复制检查，避免弄丢数据；
7. 发送 `Esc`：确认预览层关闭、主进程预览令牌登记表清空、预览临时目录文件数不超过自检前；
8. 启动阶段会先在 app ready 前主动派发一次 `activate`（模拟 Finder/LaunchServices 首次启动的竞态），确认启动逻辑不会提前访问 `session.defaultSession`；若提前启动会直接以自检失败退出；
9. 写 `artifacts/self-check.json`，输出 `DESKTOP_SELF_CHECK_OK <json>` / `DESKTOP_SELF_CHECK_FAIL <json>`，退出码 0/1。

报告中的 `checks` 逐项记录上面每条链路；`null` 表示当前设备形态不适用（例如首项是视频时不做图片复制检查）。自检日志在 `artifacts/logs/sidecar.log`，不包含设备序列号与媒体文件名。报告里的 `packaged` 是 Electron 的 `app.isPackaged`，`installed` 表示读到了应用包内的 `runtime.json`（安装版）；直接运行 `.app` 内的 Electron 二进制时 `packaged` 可能为 false，判断安装版以 `installed` 为准。

### 已验证（2026-11-05，macOS 安装版 + 真实 iPhone：设置页与实验功能）

- 安装版（P2 修复后为 `index-D2t6mP0G.js` / `index-56icpZq7.css`，协议 7）默认顶栏只有「设置」；打开实验开关后出现「投屏 / 自动化脚本 / 设置」，关闭并恢复默认后回到只有「设置」；
- 设置页实测默认值、刷新间隔 3/5/10 秒切换、标准/紧凑密度（8 列 × 110.75px、gap 6px、卡片 110.8×132）、真实视频 `IMG_5610.MP4` 默认不静音与开启静音两态均能播放；同一 `user-data-dir` 重启后实验开关保持开启；
- 设置页键盘行为：`Esc` 关闭、`Tab` 焦点圈限制在页内、点击遮罩关闭、关闭后焦点还给触发按钮；全程 `Runtime.exceptionThrown` 0、console error 0；
- 安装一致性：P2 修复后重新构建安装，仓库 `dist` 与安装版 JS/CSS 逐字节一致（JS `index-D2t6mP0G.js` sha256 `7c6f4b22…`、CSS `81f006cf…`），`app.py` `035f08dd…`、`sidecar.py` `cb40d5d0…`，`codesign --verify --deep --strict` 通过、安装包 `.pyc` 0；
- 两项复核 P2 已修复并回归：设置页初始 `Shift+Tab` 不再逃到遮罩后的媒体卡（首焦点落在面板，「完成」按钮与关闭按钮/分段控件形成完整循环）；视频 A 手动取消静音后切到下一条视频，`<video>` 节点随 token 重建并按偏好恢复 `muted=true`。安装版 CDP 回归 20/20（含实验开关稳定 on 态截图），异常与 console error 均为 0；
- 独立复核：静态 task-82 CONDITIONAL PASS（P0/P1=0、P2=2 即上述两项，均已修复；P3=8）、运行态 task-83 PASS（58 项 57 PASS，W02 按 macOS 原生窗口标题改判；旧构建真实复现两项 P2）、视觉 task-84 PASS（P0/P1=0、P2=2 均为截图证据缺口；P3=5）；
- 证据：`artifacts/manual-test/settings-page-20261105/`（`results-installed*.json`、`screenshots-installed/`、`screenshots-real-device/`、`final-p2fix/results/p2-regression.json`、`final-p2fix/screenshots/01-settings-experimental-on-stable.png`），独立复核报告见 `artifacts/static-review/settings-page-20261105/`、`artifacts/manual-test/settings-page-independent-20261105/`、`artifacts/visual-review/settings-page-20261105/`。

### 已验证（2026-11-05，冗余代码清理后重新构建安装）

- 清理范围：删除 3 个未使用帧类型、LockGlyph、AFC 重复 thumbnail 覆盖、mirror.py 的 struct 与 pick_iphone_device、app.css / mirror.css 的失效规则与 keyframes、4 个未引用字体（215,588 B）；CSS 三层合并未做。
- 验证：typecheck 通过、test:renderer 19/19、desktop/tests 301 OK (skipped=2)、根 tests 145 OK (skipped=17)、build 通过。
- 安装版：仓库 dist 与安装版逐字节一致（JS index-BtHE3vjH.js 320,900 B / sha256 7c6f4b22…；CSS index-DdXJVIRA.css 65,380 B / sha256 69e05d7e…；index.html 89e7aeb8…），app.py 2403eb88…、sidecar.py cb40d5d0…、协议 7，codesign 通过、.pyc 0。
- 运行态 DOM 冒烟：真实 iPhone 00008150-0000000000000000 在线，2 个设备卡、100 张媒体卡、28 张已加载缩略图、默认顶栏只有「设置」、Runtime.exceptionThrown 0、console error 0；采样时应用不在前台（document.hidden=true），未做可见性截图结论。
- 未做：CSS 三层合并、独立复核、Windows 安装器重建；Windows 安装器当时仍为 7903998d…（209,379,306 B，构建于本轮清理之前）；已于 2026-11-05 晚重建为 d31f8dee…（209,356,273 B），见上方自动刷新档同步条目与 `artifacts/windows-desktop-20261103/cr-auto-refresh-20261105/report.md`。
- 证据：artifacts/manual-test/redundant-cleanup-20261105/、artifacts/static-review/redundant-code-20261105/report.md §7。

### 已验证（2026-10-23，macOS arm64 + 真实 iPhone）

- 设备：iPhone（`idevice_id -l` 可用，adb 无设备），最近 100 项媒体（80 图 / 20 视频）；
- 安装位置 `/Volumes/ExtSSD/Applications/手机最近媒体.app`（0.1.0，约 254 MB，协议 4 快照）；`codesign --verify --deep --strict` 通过，`spctl` 按预期拒绝（ad-hoc 签名、未公证）；运行后 `Contents/Resources` 下无 `*.pyc`；
- 安装版真实设备自检（协议 3 快照，2026-10-23 14:22）：`DESKTOP_SELF_CHECK_OK`、`installed:true`、10 项 checks 全 true、100 项媒体 / 24 张懒加载缩略图，约 4 秒，结束后无残留 Electron / sidecar；
- 自动化脚本控制台：sidecar 测试 16 项通过，安装版真实 iPhone E2E（B1–B5）16 项检查全过；
- 传输文字：主进程真实后端 GET 已验证（真实设备 ID 返回 200 JSON 文案；未知 ID 返回 404 中文错误），渲染层 37 项焦点链/草稿/错误路径断言通过（headless + mock bridge，未连真机）；
- 视频复制：sidecar `media.copy-source` 在真实 iPhone 上取最小视频 2,667,298 B，与真实文件一致且令牌可释放；macOS 文件剪贴板 JXA 逻辑用命名 pasteboard 验证写入/回读长度一致；
- 新增能力单测：`desktop/tests` 共 57 项用例；接入 iPhone 时 57 项执行、2 项 Android 设备专属跳过（`OK (skipped=2)`），无手机时 44 项执行、3 个真实设备类整类跳过；覆盖协议 4 契约、截图错误路径、APK 安装/取消生命周期、进程清理；
- 协议 4 安装版最终真机回归（2026-10-23 15:13–15:41，iPhone 恢复连接后补跑）：
  - 自检 `DESKTOP_SELF_CHECK_OK`：`installed:true`、`sidecarProtocol:4`、10 项 checks 全 true、100 项媒体 / 15 张懒加载缩略图、约 6.4 秒，结束后无残留 Electron / sidecar；
  - 自动化控制台 E2E（安装版协议 4）16/16 全过，`sidecar 协议版本 4`，产物在 `artifacts/manual-test/automation-e2e/installed-protocol4/`；
  - 安装版手动回归（CDP + 真实 iPhone）8 项：7 项 PASS + 1 项 PARTIAL（APK 拖放因 CDP 无法注入原生文件 drop，覆盖层/拒绝文案为合成 DragEvent 验证），覆盖传输文字真实 GET（3,497 ms，输入框与系统剪贴板同文案，未发送 POST）、焦点链、视频复制（`public.file-url` + `public.mpeg-4` 37,858,514 B、临时目录恰 1 文件）、图片复制、无选中复制与 APK 拒绝提示、175% 双击复位/导航/150% 拖动/1100 宽 5 列单行 meta/视频 0.5×–2×、退出清理；报告与 23 张截图在 `artifacts/manual-test/final/`。
- 视觉复核与修复（2026-10-23 15:48–16:19，同一安装版 + 真实 iPhone）：
  - v2 视觉复核 PASS：18 张整屏 + 16 份 metrics，1280/1100/980 三档均 meta 单行、无横向滚动，传输面板/网格/预览/控制台风格一致；报告在 `artifacts/visual-review/final-report-v2.md`；
  - 按复核意见修复：预览内 toast 抬到距窗口底部 96px（实测与 `.preview-bottom` overlap 0、间隙 38.9px）；视频加 `controlsList="nodownload noplaybackrate"` 与 `disablePictureInPicture`，原生控制条只剩播放/时间/静音/全屏；控制台底栏与日志序号改用 `--text-3`（实测 4.55:1），空态标签由英文改为「无输出」；
  - 16:12 重新打包并安装，自检 `DESKTOP_SELF_CHECK_OK` 10/10 checks、100 项媒体；窄复验 30/30 断言 PASS（`artifacts/visual-review/v2-fix/report.md`）；该最终包复跑自动化 E2E 16/16 通过（`artifacts/manual-test/automation-e2e/installed-protocol4-final/`），sidecar 测试 57 项执行 / 2 项 Android 专属跳过；
  - 已知 P3 残留：视频预览内出现 toast 时可能短暂盖住 video 内部原生控制条中部（自定义底部条不受影响，不阻断操作）。
- Finder 启动竞态修复（2026-10-23 19:40 重新打包，19:52–20:01 独立复验）：
  - 用户从 Finder 启动安装版时出现「无法启动桌面界面。Session can only be received when app is ready」；根因是 macOS 在 Electron `ready` 前派发 `activate`，旧代码在 `startApplication()` 中立即访问 `session.defaultSession`。修复：`startApplication()` 先 `await app.whenReady()` 再置位 `appStarted`；`activate` 只在 `app.isReady()` 后启动；自检新增 ready 前 `app.emit("activate")` 回归；
  - 独立复验 6/6 PASS：`open -a`（无参数，Finder 等价路径）3 s 内无错误框，进程树 1 main + 1 renderer + `sidecar.py`，主窗 1280×820；CDP 1 设备 / 100 项 / `previewOpen=false` / `lastError=null`；启动后 121–122 ms 强制 `activate` ×3 均正常；连续冷启动 5/5（sidecar ready 460–1311 ms，renderer/100 项 1239–2527 ms）；运行中二次 `open` 只聚焦原窗（PID 不变）；安装版自检 EXIT=0、`DESKTOP_SELF_CHECK_OK`、协议 4、10/10 checks；
  - 证据：`artifacts/manual-test/startup-race-fix/report.md`、`results.json`、11 张 CDP 截图、进程树/清理/自检产物；TCC 拒绝屏幕录制，故“无错误框”由窗口清单 + CDP 状态 + 进程 + sidecar 日志交叉判定；另有替换 bundle 后首次启动约 16 s 慢启动一次（未复现，原始数据在 `harness/results-firstlaunch-slow.json`）。
- 预览放大切换闪烁修复（2026-10-25，安装版 + 真实 Android `a1b2c3d4`）：
  - 用户反馈“放大模式时切换图片会闪烁”。根因：`<PreviewOverlay key={preview.payload.token}>` 每次切换都重建覆盖层，260ms `overlay-in` 淡入、180ms transform 过渡和缩放复位全部重播；修复为同一覆盖层内按 `preview.token` 在 `useLayoutEffect` 中绘制前复位状态，并用 `is-switching` 在切换瞬间禁用 transform 过渡；缩放复位到 100% 属 Tk 既有设计，保留；
  - 安装版证据：切换 3 次 screencast 12 帧中覆盖层 removed=0 / added=0、opacity 无下降、新图未完成帧 0，逐帧中心亮度只有旧图 200% 的 206.22 与新图 100% 的 112.46–113.53 两档（无暗帧/空白帧）；另做 70 帧连拍（shot0=206.26，shot1–69 恒 113.51，无 25–240 中间带）；每次切换后 0/35/90ms 截图 switch-1/2 的 MD5 全同，switch-3 仅极小像素差（Lead 侧最大差 1；独立复验另测到 376 px ±1 或右侧按钮悬停高亮区 88×88 px），均无位移形状、无预览内容差异；
  - 安装版交互回归 20 项 19 PASS / 1 FAIL：唯一失败为 `has_video_item`，因当前 Android 设备 100 项全是截图、没有视频；视频倍速/切换复位由渲染层 mock 回归 7/7 覆盖；
  - 独立复验 3 人 / 3 个方向，均 PASS：desktop-ui（task-25，自写 verify.mjs，200% 切换 4 次走 01→04 再 ArrowLeft 回 03；rAF 323 帧 opacity 下降 0、覆盖层 removed=0/added=0、节点 323/323 未重建、打开动画只播一次；screencast 35 帧暗帧/空白帧 0；唯一告警是 1 帧新 `<img>` 的 complete 标志滞后，naturalWidth/opacity/亮度均正常）；visual-reviewer（task-26，未启动应用，基于已抓帧独立复算：修复前 31 帧 remount + opacity 0.587→1 复现缺陷，修复后安装版 253 帧/开发 263 帧 opacity 恒 1，70 帧连拍仅两档，安装版 bundle 与 desktop/dist md5 相同，并纠正报告 3 处措辞）；static-regression-checker（task-27，纯静态 PASS：无 key、token 唯一复位、is-switching 单帧禁用过渡、入场动画不重播，typecheck/build/tsc/py_compile/57 项测试全绿，dist 与安装版逐字节一致）；
  - 报告与逐帧证据：`artifacts/manual-test/flicker-repro/report.md`（`installed-after/`、`before/`、`after-dev/`、`installed-blank/`）；独立复验证据：`artifacts/manual-test/flicker-fix-verify/report.md`、`artifacts/visual-review/flicker-fix/report.md`、`artifacts/static-review/flicker-fix/report.md`；`npm run typecheck`、`npm run build`、`tsc --noEmit`、`py_compile` 与 sidecar 57 项测试（`OK (skipped=2)`）通过；独立复验见 `artifacts/manual-test/flicker-fix-verify/`、`artifacts/visual-review/flicker-fix/`、`artifacts/static-review/flicker-fix/`；
  - 已知 P3（静态审查发现，非阻断）：覆盖层持久挂载后导航不再自动聚焦覆盖层，边界处点击变 disabled 的导航按钮时焦点可能落到 body（Esc/方向键仍全局生效）；视频→视频且倍速非 1× 时 `playbackRate` 被动 effect 理论有单帧窗口。
- 缩略图全灰与间歇加载失败修复（2026-10-25，安装版 + 真实 Android `a1b2c3d4`，100 项截图）：
  - 用户反馈安装版 100 张卡片全部显示灰色通用占位图。根因 1：sidecar 的 `media.thumbnail` 直接调 `provider.thumbnail()`，跳过了 Tk 刷新线程里那一步 `ensure_thumbnails`，Android 在缓存缺失时只能命中 `make_fallback_thumbnail`；修复：`_prepare_thumbnail` 先调用 `ensure_thumbnails([item])`，失败只记录异常类型、不阻断缩略图；
  - 复现过程中发现第二个独立缺陷：sidecar 可达子进程都只设 `capture_output=True`，继承 fd 0（JSONL 请求管道），`adb shell` 默认把本机 stdin 转发给设备端，执行期间会读走属于其他请求的字节 → Electron 等满 60 s 超时、渲染层 3 个并发槽位被挂住、出现数十秒停顿与零星加载失败；修复：sidecar 启动时 `os.dup(0)` 得到不可继承的私有 fd、`os.dup2(devnull, 0)` 把 fd 0 换成 `/dev/null`，`main()` 在打印 ready 之前完成隔离，`_read_request_chunk` 全部改用 `_PROTOCOL_FD`，失败安全降级；
  - 安装版证据：热缓存与清空缓存两种条件下均 100/100 真实缩略图（`bgNearMax` 0.1548、fallback 0、`thumbnailsFailed` 0、缓存重建 100 文件/2.6 MB）；`PHONE_MEDIA_SIDECAR_DEBUG=1` 下 sidecar submit id 1–169 / 1–176 连续无缺口，`launch.log`「设备服务响应超时」= 0（修复前同一 harness 运行中快照为 10 处缺口/17 个缺失 id、7–10 次超时，留档终值 11 组/19 缺失、19 条超时）；
  - `desktop/tests` 61 项（`OK (skipped=2)`），本轮新增 4 项：2 项 ensure 顺序、2 项协议 fd 隔离（含孙子进程偷 stdin 的判别用例）；`npm run typecheck`、`npm run build`、`py_compile` 通过；安装版 `sidecar.py` 源码/构建产物/安装版三处 SHA-256 一致（`68606c0bd0c0b35c9ab258fcb93deec8718a05310b432a163212814ab8e5a275`）、`codesign --verify --deep --strict` 通过、无 `.pyc`、自检 `DESKTOP_SELF_CHECK_OK` 10/10 checks、100 项媒体/18 缩略图/0 失败；
  - 报告与证据：`artifacts/manual-test/thumbnail-loading-fix/report.md`（热缓存 `installed-fd-fix/`、冷缓存 `installed-fd-cold/`、像素验证脚本与 id 连续性分析）；独立复验：desktop-ui 重装后单轮冷启动 34/34 检查 PASS（submit id 1–636 连续 / missing 0 / `launch.log` 超时 0 / 100 真实缩略图 / 状态采样最大间隔 5,949 ms，`artifacts/manual-test/thumbnail-fix-independent/desktop-ui/`），static-regression-checker 两修复合并复核 PASS（`artifacts/static-review/thumbnail-fix/report.md`「十」）。

### 未验证（不要当成已完成）

- APK 真实 Finder 拖放（CDP 无法投递原生文件 drop，已用合成 DragEvent 验证拒绝路径与无覆盖层；Android 安装仅单测/错误路径）与原生 `Cmd+Q`/Finder 拖拽的人工复核；
- 安装版原生标题栏/红绿灯的屏幕截图：本会话 macOS TCC 屏幕录制权限被拒（`screencapture` 失败），视觉复核使用 Page 截图；红绿灯间距沿用 2026-10-23 早期全屏检查结论且相关 CSS 未改动；
- Android 真机路径：截图复制、APK 安装/安装中断开、APK 事件时序；当前无 Android 设备，仅对错误路径与假 Provider 生命周期做了单测；
- 缩略图两处修复只在 macOS + 真实 Android 上验证：iPhone / HarmonyOS / Windows WPD 的同路径未重新回归；本轮设备 100 项全为截图，真实视频缩略图未覆盖；sidecar fd 隔离未注入 `dup`/`dup2` 失败，`app.py` 侧子进程仍继承 Tk 自己的 stdin（Tk 不走 JSONL 管道，刻意未改）；
- HarmonyOS、Windows WPD 设备：前端复用 Tk 主应用同一套 Provider，但本轮没有这些真机，未在此前端验证；
- Windows / Linux 宿主与打包、Windows 文件剪贴板与 APK 停止路径：只在 macOS 上运行过；
- Developer ID 签名 / 公证 / 对外分发：只做本机 ad-hoc 签名，`spctl` 会拒绝；安装版依赖本机 Python 3 + Pillow + adb / idevice / ffmpeg，换机器或升级 Python 后需要重新打包。
- 设置页与实验功能只在 macOS 安装版 + 真实 iPhone 上验证：Windows / HarmonyOS / Android 宿主、Tk 主应用与其他 iPhone/HarmonyOS 机型未回归；关闭实验开关不会停止已打开的投屏/自动化窗口（属于设计），未做窗口运行中关闭开关的专项验证；设置页偏好的 localStorage 损坏回退只有单测，没有真实写坏注入。


## 刷新与缓存策略（2026-10-25 优化）

- 渲染层统一调度：窗口可见时设备固定 2 秒；媒体默认自动档（按距上次列表变化的空闲时长 3 → 5 → 10 秒：<15 秒 3 秒、15–60 秒 5 秒、≥60 秒 10 秒），也可在设置页固定为 3/5/10 秒；打开预览时媒体刷新间隔不低于 7 秒；窗口隐藏（macOS 下为最小化或全遮挡，按 `document.hidden` 判定）时**完全停止**轮询，`visibilitychange` / `window.focus` 回来后立即补刷并做 1 秒节流；同一轮询同一时刻只允许一个在飞请求，避免慢查询叠加。
- 失败退避：设备 2/4/8/16 秒、媒体 3/6/12/24/30 秒，任一成功即重置；单轮失败不会中断后续刷新。
- 列表去重：媒体列表逐项比较（id / 文件名 / 类型 / 创建时间 / 大小 / 宽高 / 时长），完全一致时不再 `setMedia`，不重建卡片、不重选第一项；因此再次单击取消单选后不会被下一轮轮询自动重选。设备切换、首次加载、增删项仍会完整更新。
- sidecar 列表缓存：以「设备 key + 媒体目录 mtime 指纹」为缓存键复用完整 100 项列表。每次请求都先探测目录指纹（约 57–90 毫秒），**只有指纹与缓存一致、且距上一次全量查询不足 15 秒时才复用缓存**；一旦距上次全量查询满 15 秒，即使指纹未变也强制执行一次全量查询（15 秒上限用于兜住未跟踪目录或只改元数据的变化，指纹本身发现不了）。切换设备立即失效；指纹探测失败时降级为每次全量查询并写 stderr。
- 成本对比（真实 Android `a1b2c3d4`，多次独立采样）：一次完整 MediaStore 查询约 1.2–1.5 秒（冷样本 1.52 秒，受设备端 `content` CLI/ART 启动支配），媒体目录指纹约 57–90 毫秒；安装版实测热缓存 `media.list` 约 52–92 毫秒。70 秒逐秒采样（desktop-ui-b attempt1/attempt3）观察到全量刷新实际间隔为 17–19 秒而不是整 15 秒：因为 `fullAt` 在整次查询完成后才写入，再加 3 秒轮询粒度；单次全量端到端 1.32–1.51 秒，手动采样与自动轮询并发时偶发 2.40 秒（测量伪影，产品单一来源轮询不会出现）。**媒体列表部分**的手机端查询时间从每分钟约 26 秒降到约 6 秒（约 −76%）；但设备列表仍按 2 秒轮询（`devices.refresh` 单次 0.456–0.692 秒 ≈ 每分钟 14–21 秒），**全部手机端查询合计约从 40–47 秒/分钟降到 20–27 秒/分钟（约 −50%，端点约 −42%~−52%）**；窗口隐藏时全部降为 0。
- 可观测延迟（按实现推算，本轮未做增删文件的真机实测）：已跟踪目录（DCIM/Screenshots、DCIM/Camera、Pictures、Movies、Download 等）新增文件端到端典型 3–4.5 秒（下一次 3 秒轮询触发全量查询 + 查询 1.2–1.5 秒；预览打开时媒体轮询不低于 7 秒，约 8 秒）；未跟踪目录新增文件或只改元数据约 17–19 秒（指纹不变，只能等 15 秒上限后的强制全量，再加查询与轮询粒度）。
- 鸿蒙指纹（2026-10-26 补齐，同日二次优化）：`HarmonyMediaProvider.media_revision()` 用一次 `hdc shell` 执行 `stat -c '%Y %n' '<media_root>'/*/ | sort | head -n 32`（一级 glob，覆盖**全部**相册目录，真机 7 个目录 0.09–0.15 秒），**不含媒体库根目录**——真机 media_fuse 视图的根目录 mtime 每次 stat 都等于当前时间（9 次采样每秒 +1 秒），纳入会让指纹每次都变、缓存永不命中；相册目录 mtime 稳定（连续 5 次探测哈希完全一致），其中「截图」「屏幕录制」的目录 mtime 等于该目录最新文件 mtime，新增截图/录屏会立即改变指纹。二级 glob（`<root>/*/*/`）会让手机端 shell 为每个子目录反查目录项，真机实测 3.1–5.1 秒，因此只做一级，二级相册变化交给 15 秒兜底。`media_root` 未知的 mediatool 回退路径下退回「已缓存媒体所在目录」（原有行为）。
- 鸿蒙整库扫描快路径（2026-10-26，2026-11-04 补失败语义）：完整列表先走 `find <root> -type f -printf '%T@|%s|%p\n'` 写入设备临时文件，再 `sort`/`head -n 400`，真机 3109 个文件从 6.6 秒降到 4.5 秒（−32%，省掉每个文件各起一次 `stat` 进程）；`-printf` 是 GNU/busybox 扩展，失败或没有条目时自动回退 `find -print0 | xargs -0 stat`（多花约 2 秒，所有机型可用）。两条命令成功时在 stdout 末尾输出 `PMD_SCAN_OK`，失败输出 `PMD_SCAN_FAIL:<stage>`；HDC 客户端不传远端退出码，缺少成功标记即按失败处理，不再把权限/IO 失败当成空相册。两条路径的 mtime 统一归一化为整秒，缩略图缓存键（用 mtime）不会因切换路径整库失效。
- 15 秒兜底不再阻塞渲染层（2026-10-26）：sidecar 的兜底全量改为**后台核对**——轮询先拿旧列表，后台线程单飞执行一次整库查询并刷新缓存；同时整库查询互斥（并发未命中只跑一次；修复前真机上两个并发未命中的请求会把 6.6 秒叠加成约 14 秒），有整库查询在飞时轮询不探测指纹、直接返回同一设备上一次结果。指纹变化（手机侧出现新内容）仍然同步刷新，保证新截图/录屏尽快出现。sidecar stderr 新增 `media full scan start/done ms=… items=…`、`media blocking rebuild`、`media reconcile start/done` 便于排查。
- 在线设备优先（2026-10-26）：当前设备仍被枚举但状态不可用（鸿蒙 `HDC Offline`、Android `unauthorized` 等）时，`AutoMediaProvider` 连续 2 轮发现（桌面端约 4 秒）确认且另有在线设备就自动切到在线设备；单轮抖动不切，用户手动点选会重置计数，掉线设备仍留在列表里、恢复后可再切回。真机验证：iPhone 在线 + 鸿蒙 Offline 时把 active 手工停在掉线鸿蒙，第 1 轮保留、第 2 轮切到 iPhone，`list_media` 返回 100 项；安装版启动即为 iPhone active、100 张卡片、无错误横幅。
- 本轮安装版证据：窗口可见 9 秒内 `media.list` 3 次、`devices.refresh` 4 次；隐藏 12 秒内两项均 0 次；恢复可见 2 秒内各补 1 次；`document.hidden` 测试替身隐藏与 `window.focus` 补刷均生效（模拟隐藏已明确标注，非真实最小化）。干净无人值守复跑（`installed-runtime-v6`，无任何外部输入，`EXITCODE exitCode=0`、退出后无残留、0 超时、`media revision probe failed` 0 次）生成网格截图 `runtime-v6-grid.png`；该轮 100 张卡片、首屏 18 张真实缩略图、0 fallback；另有 82 张 `thumb-skeleton` 是首屏外的懒加载占位（尚未进入加载区，属预期，不是加载失败）。真实最小化因本机 TCC 拒绝辅助功能无法驱动；desktop-ui-b 运行中偶发 macOS 全遮挡（`document.hidden=true`）10 秒窗口 0/0，可作真实隐藏暂停的旁证。

## 连接诊断日志（2026-10-30）

- 用途：排查「设备忽隐忽现 / 连接不稳定」。日志**常开**，不需要先复现再开开关；只在设备集合或 active 变化、走慢路径、报错、以及每 60 秒的心跳时写，正常快路径不写，避免刷屏。
- 位置优先级：`PMD_CONNECTION_LOG`（显式路径）> `PMD_ARTIFACTS_DIR/logs/connection.log`（证据/调试目录）> 平台默认 `~/Library/Logs/Phone Media/connection.log`（Windows 为 `%LOCALAPPDATA%\Phone Media\logs\connection.log`，Linux 为 `$XDG_STATE_HOME/phone-media/connection.log` 回退 `~/.local/state/...`）。文件超过 1 MiB 轮转为 `connection.log.1`，同一行同时镜像到 sidecar 的 stderr 日志；日志目录不可写时静默降级，不影响设备功能。
- 内容与字段：
  - `sidecar start protocol=4 python=3.14.2 platform=Darwin-27.0.0 log=…`：sidecar 启动一次；
  - `devices changed ms=128 total=2 iphone=1 android=1 active=iphone#6e006adf`：设备集合或当前设备变化，`ms` 为本轮 `devices.refresh` 耗时；
  - `devices steady ms=22 total=2 …`：无变化时每 60 秒一条心跳；
  - `devices.select ok|failed|mismatch …`：用户/自动切换设备的结果；
  - `media.list failed|slow|items changed …`：媒体列表失败、慢查询（≥2 秒）或条目数变化；
  - `afc …`：AFC 层的 `idevice_id` / `ideviceinfo` 返回码、耗时、超时与异常（正常快速成功不写）。
- 隐私：设备 ID 只以 `kind#sha256(设备ID) 前 8 位` 的 tag 出现，不含完整 UDID/序列号；错误文本在写入前统一脱敏——已登记的设备标识（UDID、Android 8 位序列号、鸿蒙 16 位字母数字序列号）整串替换，adb / hdc 的 `device '<标识>' not found`、`device <标识> USB Offline` 按 `device` 关键字后的 token 替换（`device offline` 这类状态词保留原样），AFC 层 UDID 与媒体文件名分别替换为 `<device>`、`<media>`；日志不含媒体内容与路径。
- 读数示例（真实安装版 + 真实 iPhone）：`devices changed ms=128 total=2 iphone=1 android=1 active=iphone#6e006adf` 之后每分钟一条 `devices steady ms=21–29`；切换设备时出现 `devices.select ok active=android#fb916a85 …` 与紧随的 `devices changed`。
- 2026-10-30 用该日志 + macOS 系统 USB 日志定位到一次「iOS 不稳定」：14:57–15:07 与 15:47–15:53 两个窗口里 iPhone USB 链路每约 2 秒掉线重枚举一次（4 小时内 `hardware connection lost` 461 次、3 小时内 `transaction error` 2961 次），同时本机 adb server、hdc 守护进程、Chrome（含 headless 调试实例）与 ego lite 反复以独占方式打开 iPhone；应用 2 秒轮询只是如实反映链路抖动，不是应用代码问题。证据与建议见 `desktop/artifacts/manual-test/ios-connection-logging-20261030/report.md`。

## 隐私与资源边界

- 渲染层 CSP：`default-src 'self'`，图片允许 `data:`、`media-preview:` 与投屏专用的 `http://127.0.0.1:*`（只连本机随机端口），无远程脚本、无其他网络请求；
- 预览令牌 `secrets.token_urlsafe(18)`，主进程只接受 `^[A-Za-z0-9_-]{16,128}$`，未知/过期令牌一律 404，不接受 URL 里的任意路径；
- 缩略图按 384×288 请求并由 sidecar 限制在 96×64–640×480；渲染层最多缓存 400 张 data URL，超出按插入顺序淘汰；同一时刻最多 3 个缩略图请求，滚动出屏后不再请求；
- 详情图片在 sidecar 内 EXIF 旋转 + 长边 ≤2560 后转 JPEG（质量 88）写入临时文件，最多同时保留 4 份，关闭预览即释放；
- 设备列表 2 秒轮询；媒体列表按设置轮询（默认自动档，按空闲时长 3→5→10 秒；也可固定 3/5/10 秒；打开预览时不低于 7 秒）；投屏窗口另有 2 秒状态轮询与 2.5 秒设备轮询；窗口隐藏时完全暂停（按 `document.hidden` 判定，macOS 全遮挡也计入），回前台立即补刷并有 1 秒节流；媒体列表按「设备 key + 目录 mtime 指纹」在 sidecar 缓存，每次请求探测指纹、距上次全量满 15 秒强制全量；列表未变化时不重建卡片。
- 设备切换（iPhone ↔ Android 等）：当前设备被拔掉后，`app.py` 的 `AutoMediaProvider._discover_devices()` 会释放旧 Provider 并自动改选仍在连接的第一台设备（保留「AFC 持久会话仍有效时先保留一轮」的抖动窗口）；桌面端收到 `activeKey` 变化后清空当前媒体并重拉新设备列表，不再停在已拔掉的设备上持续报错。

## 非目标（本阶段）

- 不替换 Tk 主应用，不修改 `app.py` 的产品行为与打包流程；例外：只有桌面端暴露出来的共享 Provider 缺陷才允许在 `app.py` 做小而可验证的修复（例如 2026-10-25 的设备自动切换修复，Tk 同样受益），并在 `AGENTS.md`「最近验证结果」记录；
- 不在渲染层直接调用 adb/hdc/ffmpeg；
- 不引入 mock 数据或「演示模式」；
- 不做 Web 版本（这是桌面端 Electron 应用）；
- 不做 Developer ID 签名、公证、自动更新与对外分发（只生成本机可运行的 ad-hoc 签名应用包）。