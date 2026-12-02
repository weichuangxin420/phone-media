# Phone Media · TypeScript 桌面前端（desktop/）

这是 Phone Media 的 **TypeScript 桌面前端 MVP**：Electron 主进程负责窗口、自定义预览协议与 IPC，React + TypeScript 渲染层负责界面，Python sidecar 复用仓库里已有的真实设备 Provider（AFC / ADB / HDC / WPD）读取媒体。

它和根目录基于 Python/Tkinter 的 `app.py` **互不影响**：主应用没有改动，两个前端可以同时安装在同一台机器上，但**不要同时启动两个实例去抢同一台手机的连接**（AFC 与部分品牌 ADB 会冲突）。

- 不使用 mock、演示媒体或随机设备数据，所有内容来自当前连接的真实手机；
- 媒体与缩略图仍在本机处理，不上传；渲染层永远拿不到本地文件路径，只拿到 `media-preview://preview/<token>` 令牌地址；
- 当前状态：**MVP 原型**，契约协议 **20**；已在本机 macOS + 真实 iPhone 上完成网格、预览、图片/视频复制、Android 截图复制、APK 拖放安装、传输文字与「自动化脚本控制台」的迁移，并新增 **Android / iPhone USB 有线投屏**（Android USB 控制；iPhone 在 macOS 与 Windows 上支持 USB 控制，Windows 使用 CoreDevice 纯 USB 通道并可回退 QuickTime）、**投屏录屏（MP4）**、**设置页 / 实验功能开关**（默认隐藏自动化脚本入口）与 **软件更新检查/下载**（清单接口与下载校验，见 [docs/update-api.md](docs/update-api.md)）（功能实现与验证状态见下文，自动化控制台详见 [docs/automation-scripts.md](docs/automation-scripts.md)）；并已打包为 macOS `.app` 安装到 `/Volumes/ExtSSD/Applications/Phone Media.app`（ad-hoc 签名，未公证，仅本机使用）。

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
├── python/android_video.py       # Android MediaCodec/H.264、PTS 与有界视频转发；客户端 WebCodecs 直接解码
├── python/mirror_control.py      # Android 投屏控制：tap/swipe/scroll/按键/旋转/文本转 adb input 命令
├── python/audio_transport.py     # 投屏声音：Android scrcpy / iPhone USB 的 raw PCM 有界广播与本地 /audio/<token> 输出
├── tests/                        # sidecar 测试（含自动化、投屏、音频、iOS 原生采集、HID 控制、协议 10、CR F1–F11 回归）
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
- 预览图片支持**标注编辑**（2026-11-24）：图片预览顶部「标注」进入编辑态，工具为箭头与画框（拖拽绘制，画框可任一方向拖），颜色 6 个基础色（红 `#e5484d`、橙 `#f59e0b`、绿 `#16a34a`、蓝 `#2563eb`、黑 `#1d1c19`、白 `#ffffff`），支持撤销与清空；标注以归一化坐标保存并随图片缩放/平移一起变换，编辑态禁用滚轮缩放、拖动与左右切换；点「完成」退出编辑并**自动把当前结果复制到剪贴板**（有标注合成标注图，无标注为原图），编辑态不再单设「复制」按钮、顶栏「复制」也在编辑态隐藏（复制动作统一由「完成」触发），`Esc` 只退出编辑、不写剪贴板。标注编辑态按 `⌘C` / `Ctrl+C` 等同「完成」：**先复制当前结果（有标注合成标注图、无标注为原图）并退出编辑、回到放大模式**，不会停在标注画布；普通预览的 `⌘C` 仍只复制、不改变界面。普通预览仍可用顶栏「复制」或 `⌘C`：若有标注，用 canvas 按原图自然尺寸（最长边超过 8192 等比缩小）合成 PNG，经 `pmd:copy-annotated-image` 写入系统剪贴板；无标注或合成失败回退原来的高清图片复制。预览协议公共响应头增加 `Access-Control-Allow-Origin: *`，否则把令牌图片画进 canvas 会污染画布导致导出失败（令牌随机一次性、只走本地白名单）。纯函数在 `src/renderer/preview/annotate.ts`、绘制组件在 `src/renderer/preview/PreviewAnnotation.tsx`，新增 14 项单测（`test:renderer` 共 268 项）。
- 预览覆盖层在打开期间保持同一节点：切换图片只替换内容，不重建覆盖层、不重播入场动画；缩放按每张图复位到 100%（与 Tk 版一致），切换瞬间禁用图片 transform 过渡，避免放大态切换时闪动；
- 尊重 `prefers-reduced-motion`，所有可交互控件（按钮、输入框、卡片、预览内控件）保留 `:focus-visible` 焦点环（1px accent）；媒体卡片例外：方向键移动单选时焦点跟随新卡片，选中卡片只显示 clay 边框 + 勾选角标、不再叠加焦点环，焦点落在未选中卡片时用中性灰虚线，避免出现第二个「选中态」。预览遮罩容器本身不显示 outline；预览层是 `role="dialog"` + `aria-modal`，打开时聚焦对话框、`Tab` 焦点圈限制在层内、关闭后焦点还给触发卡片。

视觉参考来源：

- top-design skill（MIT）：<https://github.com/wondelai/skills/blob/HEAD/top-design/SKILL.md>
- Vercel Web Interface Guidelines：<https://github.com/vercel-labs/web-interface-guidelines>
- 顶栏品牌标记与安装包图标统一使用 `assets/app-icon.png` 的狗狗图形（2026-11-09 本地试验）：macOS `.icns`、Windows `.ico` 与 Tk 窗口图标都由该 1024×1024 透明 PNG 生成；顶栏 `.brand-mark` 使用 `src/renderer/assets/brand-icon.png` 的 128×128 派生图，26×26、透明底、6px 方角。该图形来自 Bruno 官方仓库，仅作本地试验，正式对外分发前需替换为自有或已授权图标。
- 当前界面只用系统等宽字体栈（无网络字体、无 bundled webfont）；历史上 OFL 授权的 Space Grotesk 与 Instrument Serif 已停用并删除，仓库不再保留字体文件或许可证。

## 设置页与实验功能（2026-11-05）

顶栏「设置」打开一个整窗模态设置页（`src/renderer/settings/SettingsPage.tsx`）。媒体刷新、密度、静音与实验开关只读写渲染层 `localStorage`；「文案后端域名」「上传诊断日志」「软件更新」与 Windows 的「iPhone 连接通道」通过主进程 IPC，契约协议因此升到 **10**：

- 常用设置：媒体刷新间隔（**自动** / 3 秒 / 5 秒 / 10 秒，默认自动；设备状态仍固定 2 秒）、网格密度（标准 / 紧凑）、视频预览默认静音（关闭时仍可在播放器控制条手动静音）、适配触控板（默认开启，仅 macOS 显示；Android H.264 与已开启控制的 iPhone 使用原生精确输入，按实际采样速度调节位移、松手丢弃待发位移；普通滚轮与旧 MJPEG/ADB 继续走兼容路径）、iPhone 投屏控制（默认开启，仅 macOS 显示：关闭后 iPhone 投屏窗口只显示画面、不再接受鼠标/键盘/剪贴板输入，USB 控制通道本身仍会在投屏时自动连接）、投屏时隐藏首页（默认开启：打开投屏时首页隐藏、只留投屏窗口；关闭后打开投屏时首页保持可见，投屏窗口单独显示。修改后下次打开投屏生效）；「恢复默认设置」一次写回默认值（含自动刷新、触控板适配、iPhone 投屏控制与投屏时隐藏首页）；
- 投屏时隐藏首页（2026-12-02 新增并验收）：默认开启；关闭后打开投屏时首页保持可见，投屏窗口单独显示。实现：偏好 `mirrorHideHome`（默认 true，非法值回退 true）、设置页「屏幕投屏」区新增 `role="switch"` 开关、`openMirrorWindow({ hideHome })`、主进程仅在确实隐藏首页时记录并在投屏窗口关闭时向首页发 `pmd:mirror-window-closed`、首页据此复位顶栏开关并只在本次隐藏过时把首页重新可见当作结束。运行验收发现并修复 2 个真实缺陷：① 关闭「投屏时隐藏首页」后窗口短暂遮挡再恢复会误复位顶栏开关；② 首页顶栏开关此前无法关闭投屏窗口（`pmd:mirror-close-window` 只允许投屏窗口 sender，日志「投屏窗口尚未打开」），现同时允许首页与投屏窗口，其他窗口仍拒绝。验证：`npm run typecheck` rc=0、`npm run test:renderer` **268/268 PASS**、`npm run build`、`npm run package:macos -- --no-build`；安装版 0.1.26 + 真实 Android `d490e50d` CDP **13/13 PASS**（默认开/关与持久化、关闭后首页保持可见、从首页关闭投屏、投屏 target 销毁、无参默认隐藏、显式 true/false、关窗恢复首页；`exceptions=0`、`consoleErrors=0`），投屏真实 start/stop 3 次、`sidecar.log` 0 Traceback/0 error。安装包与仓库逐字节一致：renderer `index-CRVz21O1.js`（sha256 `9770ce75…`，405,053 B）/ `index-BKLyism6.css`（`79722c43…`，72,154 B）、`main.js` `5142e9a4…`、`app.py` `a99e4367…`、`sidecar.py` `b500d7db…`、协议 20、`codesign` 通过、`.pyc` 0。证据：`artifacts/manual-test/mirror-hide-home-20261202/`（`results/mirror-hide-home-cdp.json`、`screenshots/settings-default-on.png` / `settings-mirror-hide-home-off.png` / `mirror-open-home-visible.png` / `mirror-window-open-home-visible.png` / `mirror-closed-home-visible.png`、`logs/`）。**未验证**：只在 macOS 安装版 + 真实 Android 上验证，Windows / iPhone / HarmonyOS / WPD 与 Tk 未回归；真实鼠标点击未做（CDP 触发同一个 React handler），未测设置修改对正在进行的投屏是否立即生效（按文案只对下次打开生效）。
- **iPhone 连接通道（仅 Windows 显示）**：默认 `WPD`，可切 `AFC`（需要 Apple Mobile Device 支持）。切换经主进程 `pmd:set-iphone-channel` 交给 sidecar，sidecar 会递增设备代次并清空媒体缓存，约 2 秒后的下一轮设备轮询生效；偏好写入 `phone-media.preferences.v1` 的 `iphoneChannel`，重启后保留。macOS 不显示这一行、也不会调用该通道；Tk 主应用不读该偏好，仍是 AFC 优先。
- **Apple USB 驱动包（仅 Windows 安装版显示）**：安装包把 Apple USB 538.0.0.0 原始驱动包放在 `resources/apple-usb-driver`（`driver/` 五个文件 + `driver-manifest.json`、`使用说明.txt`、`安装USB驱动.cmd`、`检查USB驱动包.cmd`、`install.ps1`）。设置页只用 `<code>` 展示这个绝对路径（等宽、可点击全选，方便复制到资源管理器地址栏），**不会自动安装、不弹 UAC、不写注册表**；用户自己右键「安装USB驱动.cmd」以管理员身份运行即可。路径由主进程 `resolveAppleUsbDriverPath()` 从 `process.resourcesPath` 计算，开发态或未打包时为 `null` 并显示「未找到内置驱动包（仅安装版提供）」。macOS 不显示这一行。
- **实验功能开关默认关闭**：关闭时顶栏只显示「设置」和「投屏」，不显示「自动化脚本」；打开后顶栏出现「自动化脚本」。关闭开关只隐藏入口，不会中断已经打开的投屏或自动化窗口。2026-11-27 起「投屏」入口始终显示，不再受该开关控制；
- 文案后端域名：默认 `http://hanshousang-hss.test.net`，可在设置页改成其它 `http`/`https` 域名（可带端口）。只接受 origin，拒绝账号密码、查询串、片段和 `/msg` 以外的路径；非法输入不写入偏好，存储值非法时回退默认域名。「传输文字」的获取/发送与诊断日志上传都使用这个域名，路径分别为 `/msg/{device_id}` 与 `/logs`。
- 软件更新：只读当前版本；点击「检查更新」向 `{文案后端域名}/update/desktop/latest` 发送 `platform`、`arch`、`currentVersion`、`channel=stable`，不发送设备 ID/设备名/媒体名。清单最多 64 KiB、超时 10 秒；发现新版本时显示版本号与纯文本更新说明，点击「下载更新」由主进程重新拉取清单、流式下载到临时目录、校验精确字节数与 SHA-256，再自动覆盖安装：macOS 挂载 dmg、校验 bundle id 与版本后把 `.app` 复制到当前应用旁，应用退出后由脚本换包并重启；Windows 由隐藏的 `cmd` 脚本等待应用退出后以 `/S` 静默覆盖安装并重启应用。自动安装无法启动时回退为打开安装包手动安装。下载上限 1 GiB、超时 15 分钟；同一时间只允许一个下载。接口与后端验收见 [docs/update-api.md](docs/update-api.md)。当前默认域名是明文 HTTP，SHA-256 只保证完整性，不能替代 HTTPS 与代码签名；macOS 安装包仍是 ad-hoc 签名。
- 上传诊断日志：只在用户点击「上传日志」时执行；主进程读取 `sidecar.log` 与连接日志（单文件最多 1 MiB，取尾部），先脱敏设备 ID、设备名与媒体文件名，再以 `schema: 1` JSON `POST /logs`（超时 30 秒、总上限 2 MiB）；成功显示上传字节数，失败显示中文原因。不读取媒体文件，不自动上传，也不在后台定时上传；日志仍可能包含本机路径和运行环境信息，只发送到用户配置的域名。 接口协议见 [docs/log-upload-api.md](docs/log-upload-api.md)（含 [JSON Schema](docs/log-upload-api.schema.json)）。
- 偏好保存在 `phone-media.preferences.v1`（Electron userData 下的 localStorage）；缺失、损坏或字段非法时逐字段回退默认值（域名也回退默认值），不阻塞启动；
- 设置页为 `role="dialog"` + `aria-modal`，打开时聚焦面板、`Tab` 焦点圈限制在页内、`Esc` 或点击遮罩关闭，关闭后焦点还给「设置」按钮；
- 安装版实测（macOS 安装版 + 真实 iPhone，2026-11-05）：面板 560×571.49，默认 3 秒 / 标准 / 两个开关关闭（当时默认 3 秒；2026-11-05 晚起默认改为自动，见下条）；打开实验开关后顶栏为「投屏 / 自动化脚本 / 设置」，关闭实验开关并恢复默认后回到只有「设置」；紧凑密度 8 列 × 110.75px、gap 6px、卡片 110.8×132；真实视频 `IMG_5610.MP4`（1206×2622）在默认不静音时 `muted=false` 且播放推进，开启静音后 `muted=true` 且播放推进；同一 `user-data-dir` 重启后实验开关仍为开启；全程 `Runtime.exceptionThrown` 0、console error 0。证据：`artifacts/manual-test/settings-page-20261105/`。
- 媒体刷新间隔自动档（2026-11-05）：默认自动，按「距上一次媒体列表变化」的空闲时长决定下一次轮询——内容刚变化时 3 秒，静置满 15 秒后 5 秒，静置满 60 秒后 10 秒；回到前台/窗口重新可见时重置为 3 秒。预览打开不改变刷新节奏（2026-11-23 起；此前预览时任何档位都不低于 7 秒）；窗口隐藏仍完全停止；设备状态仍固定 2 秒；失败退避仍为 3/6/12/24/30 秒。旧存储里显式选择 5 秒或 10 秒的用户保持手动固定，旧默认 3 秒迁移为自动；自动档仍把 `mediaPollIntervalMs` 作为后备值保存。安装版 + 真实 Android `a1b2c3d4` 实测 80 秒：前 15 秒相邻间隔 3.077–3.135 秒（4 次），15–60 秒 4.991–5.118 秒（9 次），60 秒后 10.093 秒（1 次），与阈值一致；设置页四段「自动 / 3 秒 / 5 秒 / 10 秒」的选中态、帮助文案与固定档持久化均通过，`Runtime.exceptionThrown` 0。单元测试 `npm run test:renderer` 25/25（粘贴 11 + 偏好 10 + 轮询策略 4）。证据：`artifacts/manual-test/media-auto-20261105/`。
- 限制：该页只在 macOS 安装版 + 真实 iPhone（设置页）与真实 Android（自动刷新节奏）上验证，Windows / HarmonyOS / Android 宿主与 Tk 主应用未回归；软件更新已用本地 mock 后端验证 21/21，并已在 macOS 安装版上完成真实后端 0.1.0 → 0.1.1 的检查、下载、SHA-256 校验与安装（见下方「真实更新」小节）；Windows 客户端的下载/安装链路仍未端到端验证；Tk 版没有这个设置页。

## 手机投屏 AI / MCP（仅 macOS）

选中真实 Android 或 iPhone 并开启高清 USB 投屏后，在「设置 → AI / MCP」开启开关，复制配置给支持 Streamable HTTP 和 Bearer 请求头的本机客户端。iPhone 只复用已连接的 CoreDevice USB 控制和原始截图服务，首版只接受可确认的正向竖屏。只开放截图和手势两个工具，不提供 shell、选设备或剪贴板能力。开关默认关闭，只在设置页显示；从仅 Android 的旧版升级后需重新开启和复制令牌。详见 [手机投屏 MCP 使用说明](docs/android-mcp.md)。

## 开发命令

```bash
cd desktop

# 安装依赖（沙箱/受限环境把 npm 缓存放到可写目录）
npm_config_cache=/tmp/npm-cache npm ci

# 类型检查（渲染层 + Electron 主进程）
npm run typecheck

# 渲染层纯函数单测（Node 内置 node --test，当前 38 项：粘贴 11 + 偏好 11 + 轮询策略 4 + 域名 7 + 诊断脱敏 5）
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

- 获取：`GET {文案后端域名}/msg/{device_id}`；发送：同一路径的 `POST`，UTF-8 JSON 请求体 `{"message":"..."}`；域名在设置页配置，默认 `http://hanshousang-hss.test.net`；设备 ID 作为 path segment 百分号编码，不写进日志或错误文案；
- 主进程后台请求、15 秒超时、发送 ≤64 KB、响应 ≤256 KB；兼容纯文本与带 `message` / `msg` / `text` / 字符串 `data` 的 JSON；
- 获取成功后由主进程把完整文案写入系统剪贴板；剪贴板失败保留输入框内容并给中文提示；
- 草稿按设备保留（内存 Map，重启清空）；请求开始时固定设备 key 与 ID，切换设备后旧响应不会写进新设备；
- 焦点链与 Tk 0.6.8 一致：输入框聚焦清除媒体单选，输入框 `↑` 到开头、`↓` 先到末尾、连续第二次 `↓` 选中第一张媒体；第一张媒体 `↑` 回到输入框末尾；改字、鼠标或其他按键重置连续 `↓`；
- 粘贴行为（渲染层 `src/renderer/text/paste.ts`）：粘贴多行文本时**内部换行各被压成一个空格**，并**去掉输入框首尾空白**（末尾换行、首尾空格与 NBSP 都不再留下），中间的空格、制表符与 U+2028 原样保留（插入点在中段时，换行压平出的空格属于中间内容、不会被去掉；纯空白剪贴板不插入字符也不改变已有选区）。只对粘贴生效，普通键入不受影响。Chromium 单行输入框的原生语义（内部换行→空格、末尾换行丢弃）实测见 `artifacts/manual-test/text-paste-space-20261026/`，改后安装版真机矩阵（18 例值与光标全过）见 `artifacts/manual-test/text-paste-trim-20261026/`，`artifacts/` 被 git 忽略；单测入口 `npm run test:renderer`。
- 默认后端是明文 HTTP；只有用户主动点击「获取」「发送」或「上传日志」才发出请求。改成 `https` 域名不会自动校验后端是否已迁移 HTTPS；Tk 主应用没有域名设置和日志上传，仍使用代码里的固定地址。

## 复制媒体、Android 截图与 APK 安装

- 图片：`Command+C` / `Ctrl+C` 复制高清图片（预览内或列表单选），保持原有 150 MB 内剪贴板链路；
- 视频：复制完整原文件并保留文件名，超过 150 MB 明确中文拒绝；macOS 写入 `public.file-url` + 视频类型 + 文件数据并校验长度，Windows 走 PowerShell 文件剪贴板，Linux 走 `wl-copy` / `xclip` 的 `text/uri-list`；临时文件统一放在系统临时目录的 `clipboard-files/`，每次先清空旧文件；
- Android 无单选媒体时：`Command+C` 改走 `adb exec-out screencap -p` 获取一张当前屏幕（PNG，≤20 MB），写系统图片剪贴板；有单选时仍优先复制媒体；iPhone / HarmonyOS 无单选时提示「先选择一张媒体再复制。」；
- APK 拖放安装（仅当前选中的真实 Android）：拖入时显示「松开安装 APK 到 <设备名>」，一次一个 `.apk`；主进程校验绝对路径、后缀与 `PK` 文件头，sidecar 执行 `adb -s <serial> install -r`（600 秒超时），安装目标在开始前固定，切换设备不改变目标；安装期间显示状态条并通过 `apk.event` 推送 installing / succeeded / failed；关闭应用或目标设备断开时终止安装子进程；iPhone / HarmonyOS 不暴露安装能力；
- 以上能力均绑定真实设备 Provider，不读取整段视频进内存，状态事件不含设备 ID 或 APK 路径。

## 投屏（USB 画面，Android USB 控制 / iPhone 独立控制）

2026-11-16：Windows 新增 [QuickTime USB / 原生 H.264 采集原型](docs/ios-windows-quicktime.md)，通过独立 worker 复用现有投屏窗口。2026-11-27 安装包内置 Windows x64 `coredevice-runtime` 后，iOS 27 及以上优先走纯 USB CoreDevice 通道（HEVC 硬件解码 + 触控/滚轮/按键/中文输入/剪贴板，无需 libusb0 过滤驱动或管理员提权）；iOS 26 及以下或未内置运行时时自动回退 QuickTime USB H.264。两条 Windows 通道均尚无真实 Windows 主机 + iPhone 真机的端到端验证，下方历史 Mac 验证不能视为 Windows 通过；详见 [iPhone 纯 USB 投屏与高级控制](docs/ios-coredevice-control.md)。

投屏入口始终显示（2026-11-27 起不再受实验功能开关控制）。它是一个开关（`role="switch"`）：打开后默认让首页让位给投屏窗口（首页窗口隐藏，侧栏/网格都不可见；设置页关闭「投屏时隐藏首页」后，打开投屏时首页保持可见、投屏窗口单独显示），再点顶栏开关、投屏窗口顶栏的关闭按钮或按 `Esc` 都会结束投屏并恢复首页（2026-11-12 起删除了 Dock 最底部的投屏开关）。投屏窗口的内容宽 = 舞台 + 右侧 Dock：Android 1200×2664 竖屏实测 560×1182（2026-11-26 起默认内容宽 560；iPhone 1206×2622 实测 560×1158，底部不再有任何信息栏），收起 Dock 后舞台占满整宽，高度随流宽高比自适应并夹在当前显示器工作区内。参考 `wormhole-reversed` 的投屏布局复刻了控制 Dock；画质只有设置页「投屏画质」一处入口（2026-11-12 起删除 Dock 底部「使用功能」画质菜单与底部画质徽标，写同一个 `mirrorQuality` 偏好，默认原生画质，修改后重开投屏或重新连接生效）。投屏窗口顶栏 36px 只留品牌、折叠按钮与关闭（2026-11-11 起不再显示设备信息）；画面与舞台之间不留白；底部不展示任何信息（连接信息栏 2026-11-12 删除）；`F3` 截屏写入系统剪贴板（Android 与 iPhone）；支持把单个 `.apk` 拖进窗口安装：

```text
渲染层投屏窗口（?panel=mirror）
   │  startMirror / stopMirror / getMirrorStatus / sendMirrorInput
   │  setMirrorAlwaysOnTop / setMirrorFullscreen / getMirrorWindowState
Electron 主进程（独立窗口、地址令牌校验、输入事件校验、切换设备/退出时停止）
   │  sidecar mirror.start / stop / status / input
sidecar ──> mirror.py ──> android_video.py → ADB → MediaCodec（Android H.264）
        │                └─> pmd-ios-capture（CoreMediaIO / AVFoundation，iPhone）
        ├──> mirror_control.py ──> adb shell input / cmd statusbar（Android 控制）
        └──> audio_transport.py ──> 原始 PCM（48 kHz / 双声道 / s16le）→ /audio/<token>（Android scrcpy / iPhone helper）
   │  本地 127.0.0.1 随机端口 + 随机令牌，带 PTS 的 H.264 帧包
渲染层 WebCodecs → canvas（Android / macOS iPhone）；<img>（旧兼容通道）；Web Audio 播放 PCM（Android / iPhone）
```

- 投屏录屏（2026-11-27，协议仍 20）：H.264 通道（Android / iPhone）可随时开始/停止录屏；结束后可在主窗口把视频复制到剪贴板或另存为 MP4，直接封装原始编码帧、不做二次编码。单段上限 500 MB / 30 分钟，画面旋转或超限自动结束；超过 150 MB 时不走剪贴板、只能保存。旧 MJPEG 兼容通道为兜底重编码。实现 `desktop/python/mirror_recorder.py` 与 IPC `mirrorRecord*`，证据见 `artifacts/manual-test/mirror-record-20261126/`。
- Android 画面：内置经固定 SHA-256 校验的 Apache-2.0 scrcpy server 3.3.4（约 89 KiB），临时推送到当前手机的 `/data/local/tmp/pmd-video-<随机值>.jar` 并经 `app_process` 运行，使用 MediaCodec 编码 H.264。画面和设备 PTS 经 USB/ADB 转发到本机，Electron 的 WebCodecs 直接解码到 canvas，省掉 FFmpeg 解码/JPEG 重编码/再次 JPEG 解码；手机无需安装 App。Android / iPhone 声音随投屏输出（Android 走 scrcpy raw PCM，iPhone 走原生 helper 的 `AVCaptureAudioDataOutput`；两者都经 `audio_transport.py` 的 `/audio/<token>` 发给同一投屏窗口，用 Web Audio 播放；iPhone 手机主动剪贴板监听仍关闭）；新 H.264 会话另开同一 server 的持久控制 socket，旧兼容通道保留 ADB 输入。关闭后删除本会话临时 JAR、移除专属 ADB forward 并停止进程；
- 投屏声音（Android / iPhone，2026-11-30）：Android 复用 H.264 会话的 scrcpy 原始 PCM 输出，手机侧不安装 App、不落盘；iPhone 在同一个 `AVCaptureSession` 里给 muxed 屏幕设备增加 `AVCaptureAudioDataOutput`（48 kHz / 双声道 / 16-bit little-endian / interleaved），helper 经独立回环 TCP（`--audio-port` + 随机 token，16 字节 `PMDA` 头）把 PCM 交给 Python，视频 stdout 帧协议不变；iPhone 侧只在收到首个 PCM 后才向渲染层下发 `audioUrl`（2 秒窗口内没有 PCM 就保持无声，握手成功但无 PCM 不会再出现“显示有声实际无声”）；音频 accept 期限与首帧预算对齐（90 秒），首次摄像头/麦克风授权弹窗停留期间不会提前放弃，首帧后仍无 PCM 会立即释放监听线程；播放中音频断开/失败会在投屏窗口用 toast 提示（画面不受影响），helper 的固定音频诊断行会脱敏后写入日志；音频只是附加通道，helper 音频输出添加失败、格式不符或握手失败都只让声音不可用，不影响画面；`audio_transport.py` 按客户端做 400 ms 有界缓冲（溢出丢最旧），经回环 HTTP `http://127.0.0.1:<端口>/audio/<token>` 输出 16 字节头（`PMDA` / 版本 / 格式 / 采样率 / 声道）+ 连续 s16le PCM，渲染层 `src/renderer/mirror/audio.ts` 用 AudioContext 排队播放，投屏 Dock 新增「静音手机声音 / 打开手机声音」切换。音频只是画面附加通道；音频读取线程启动失败会关闭音频并降级为无声投屏。**音频握手失败（connect 被拒/超时）不能静默跳过**：scrcpy server 固定按 video → audio → control 顺序 accept，跳过音频会让控制通道错位并卡到启动超时，因此该路径会快速失败并提示「手机声音通道握手失败，请重新连接手机后重试」，由 `test_android_audio.py` 的失败边界用例覆盖；真正的「无声降级」需停掉 server 以 `audio=false` 重启，尚未实现；服务端对客户端 socket 设 `TCP_NODELAY`，16 字节头按 `PMDA | 版本 | 格式 | 采样率 | 声道` 打包（此前字段错序会报「音频流头不合法」），主进程 `normalizeMirrorSession` 只接受 127.0.0.1 的 `/audio/<16–128 位 token>`、`pcm_s16le`、8000–192000 Hz、1–2 声道，非法时静默按无音频处理。验证：2026-12-01 CR 修复后 Android 在线口径 `desktop/tests` **619 项 OK (skipped=5)**（`test_ios_audio.py` 13 项、`test_audio_transport.py` 5 项、`test_android_audio.py` 7 项）、`npm run test:renderer` **264 项**全过、`npm run typecheck` 通过；完整重跑 `npm run build` 并重新打包安装（renderer 变为 `index-BCXmPbQi.js`，安装版与仓库逐字节一致）；dev 构建与安装版各跑一轮真实 Android（Xiaomi 14，`23127PN0CC` / `d490e50d`）E2E 均 11/11，覆盖按钮出现、`mirror.audio start sampleRate=48000 channels=2`、PCM 统计推进、静音/恢复、窗口只有一个声音按钮、关窗后停止且无采集残留；可见窗口 `leadMs` 约 0.22–0.38 秒、`droppedBytes=0`。**未验证/限制**：iPhone 声音尚未在真实 iPhone 上验证（本轮设备离线）；只在 macOS 安装版 + 真实 Android 验证，Windows / HarmonyOS 宿主与通话/游戏等音频模式未回归；音频相对画面约有 0.2–0.4 秒延迟（窗口隐藏/卡顿时更高），未做音画同步或低延迟通道。证据：`artifacts/manual-test/mirror-audio-20261130/`、`artifacts/manual-test/mirror-audio-installed-20261130/`。
- Android 三档均以 60 fps 为采集上限：`native`（设备原生尺寸，编码器按 8 像素对齐，50 Mbps 上限）、`1080p`（短边最多 1080，20 Mbps）、`720p`（短边最多 720，10 Mbps）。不放大小屏、不在电脑端二次缩放编码；在设置页「投屏画质」修改后，重开投屏或重新连接生效；iPhone 同样提供短边三档，由 Mac 原生 helper 缩放与编码。
- Android 控制：H.264 会话通过 `android_control.py` 持久 socket 发送 down / move / up / cancel，按编码画面尺寸映射触点；支持按键、旋转和 Unicode 剪贴板写入。**手机→电脑剪贴板在投屏会话期间自动同步**（主进程每 500 ms 轮询，窗口可见即可、不要求前台；会话开始只建基线不覆盖，电脑侧同时在变或当前为图片/文件剪贴板时不覆盖），电脑→手机仍是手动「粘贴电脑文字到手机」，或开启投屏窗口前台的双向互通（默认关闭、只建基线、失焦停止）。旧 ADB 兼容通道仍只支持 ASCII 输入。真机已确认持续触点与完整 Unicode 剪贴板读回，但当前手机搜狗输入法 / 浏览器对注入粘贴存在丢字，中文输入整体兼容性尚未通过，不宣称四项能力已全部对齐。手机→电脑自动同步已完成真实 Android 端到端验证（2026-11-19，Xiaomi 14 / Android 16：文字同步 28–315 ms、电脑侧图片/文件剪贴板不被覆盖、关闭投屏即停止轮询、CJK/UTF-8 逐字符一致），并修复了「电脑剪贴板曾为图片/文件后手机→电脑同步永久失效」的基线缺陷（修复前后两个安装包同场景判别实验：6,095 ms 不生效 vs 28 ms 生效）；`mirror-clipboard` 单测 20 项、渲染层单测共 210 项，证据与验收步骤见 `artifacts/manual-test/mirror-clipboard-auto-20261119/report.md`。**没有投屏会话时也自动同步**（2026-11-23 起，协议 20）：主进程按当前在线 Android 设备起一个只读控制通道（scrcpy server `video=false control=true`，不录屏、不装 APK），每 500 ms 读取手机剪贴板纯文本写入电脑；启动投屏、切换设备或退出应用即停止该通道，投屏会话期间由投屏内的同步接管；电脑剪贴板为空字符串时允许写入，图片/文件剪贴板不覆盖。真实 Android（Xiaomi 14 / Android 16）受控 E2E：手机 SET 新文本后电脑侧端到端 0.19–0.73 s（3 次），手机/电脑基线一致、结束还原手机与电脑剪贴板；证据见 `artifacts/manual-test/android-clipboard-20261123/report.md`。
- iPhone（macOS）：`ios_video.py` 启动原生 `pmd-ios-capture`，在**同一个进程**完成 Mac 摄像头授权、CoreMediaIO muxed 屏幕发现、设备名唯一匹配、uniqueID 绑定与采集；VideoToolbox H.264 带采集 PTS 交给 WebCodecs，不再转 JPEG。原生 / 短边 1080p / 720p，目标上限 60 fps，不重复静态帧。同一采集会话可选输出 48 kHz / 双声道 PCM 手机声音（`--audio-port` + 随机 token 回环 TCP），未启用或失败时只无声。无需开发者模式或开发者镜像。Windows 采集使用上方独立原型，不复用 AVFoundation，也不因此获准挂载镜像。详见 [iPhone USB 采集](docs/ios-usb-capture.md)。
- iPhone 高级控制（macOS / Windows，实验功能）：画面进入 streaming 后**自动连接**一次独立 CoreDevice 子进程（当前需 iOS 27+、开发者模式/镜像），每个会话最多自动试一次，失败后可在右侧 Dock 手动「连接 USB 控制」；普通连接与自动连接都不挂镜像，只有 Dock 的「准备 USB 控制（开发者镜像）」经主进程原生确认后，才可用本机 Xcode 镜像向 Apple HTTPS 端点申请 ECID/芯片/nonce 个性化授权。**控制输入默认开启（2026-11-26 起；此前默认关闭）**：设置页「iPhone 投屏控制」关闭后只能查看画面（USB 通道仍可连接）；打开/关闭开关只影响本机输入，不会撤销或重启投屏。投屏窗口顶部的控制横幅已删除（2026-11-26），手动重连与准备开发者镜像改到右侧 Dock 的条件按钮。支持连续触点、中文/表情输入及纯文本剪贴板。详见 [iPhone USB 高级控制与构建](docs/ios-coredevice-control.md)。
- iPhone 蓝牙后备（macOS，界面入口已于 2026-11-26 删除，通道代码仍保留）：`iphone_control.py` 从当前受信任 USB 手机读取 `BluetoothAddress`，启动 `pmd-ios-hid` 发布 Classic Bluetooth HID 服务（PSM 0x11/0x13）。仍需要在 iPhone 辅助触控中完成与本机的真实配对，才可发送触点及主页/音量键；蓝牙不提供中文输入或剪贴板，当前真实配对与输入尚未验证。没有控制连接时仍可看画面。
- HID 报文与服务描述来自本地 Wormhole 逆向证据（`wormhole-reversed/recovered/protocols/HIDService.plist`、`MacHidManager` / `BluetoothKeyboard`）；iPhone 控制使用独立通道，不经 AFC。输入固定到 deviceKey/sessionId/代次，渲染层最多排队 8 条并合并移动，sidecar 最多 8 条、抬起优先；窗口失焦发送 cancel，停止、重连、切换设备和退出均释放输入、关闭所属通道并移除本应用 SDP 服务。不会修改蓝牙名称、电源或接管其他设备。
- 关闭控制输入或控制通道断开都不关闭 USB 画面；切换画质会新建投屏会话，渲染层会按默认规则再自动连接一次控制通道（每个新会话最多一次），设置页里「iPhone 投屏控制」的开关状态保持不变。iPhone 的返回/任务列表/旋转命令/通知栏/快捷设置仍禁用；Windows iPhone 的 CoreDevice 控制已实现，但尚未在真实 Windows 主机 + iPhone 真机上做端到端验证（见上方的验证边界）。CoreDevice 与蓝牙的验证状态分开记录，不把 USB 的点击/中文验证写成蓝牙配对已通过。辅助媒体会话没有明确本应用 token 时仅关自身接收端，可能需约 20 秒由手机回收，绝不全局 stopAll。
- iPhone 首次授权发生在 **Mac** 的“摄像头”权限弹窗/系统设置中，不在 iPhone 上；手机侧只需按实际提示信任此电脑，并保持解锁亮屏。2026-11-30 起采集手机声音时，macOS 可能再请求一次“麦克风/音频采集”权限：拒绝或 10 秒内未响应只会无声，画面仍继续；授权状态可在 Mac“系统设置 → 隐私与安全性 → 麦克风”中修改。ad-hoc 重新签名可能使旧授权失配，需要在 Mac 为新版重新确认；无需重置其他应用的权限或授权整个终端。原生首帧预算 90 秒、外层启动 RPC 100 秒，覆盖首次授权；权限失败、组件失败与成功但无设备分别处理。
- iPhone 真机复验（2026-11-04）：原生采集 10 秒内收到 139 帧、1206×2622；安装版确认真实画面及帧数增长，键盘切到 720p（332×720）及鼠标恢复 native 通过，关闭后 helper 为 0，重开可连接。界面 30 fps 是目标节奏，不能据此宣称实测稳定独立 30 fps。实现与证据边界见 [iPhone USB 投屏说明](docs/ios-usb-capture.md)。辅助功能 AXPress 激活画质按钮存在 Electron 渲染崩溃，普通鼠标/键盘未复现，已单独记录。
- 窗口：顶栏 **36px**（2026-11-11 由 46px 收窄）——左侧品牌方块 + 「投屏」，右侧依次是「收起操作栏」折叠按钮、「全屏」按钮（2026-11-19 从 Dock 移入顶栏）与 24px 关闭按钮（顺序：收起操作栏 / 全屏 / 关闭，三个按钮各 24×24），macOS 交通灯位置随顶栏收到 y=12；设备 chip 已删除（不再显示设备名/状态），顶栏也不再有画质控件；底部不再展示任何东西（26px 连接信息栏与画质徽标已于 2026-11-12 删除，舞台直接到底；2026-11-26 起默认窗口内容 560×1182（Android）/560×1158（iPhone））；右侧 44px 竖向 Dock（顶栏下方为可滚动的 `.mirror-dock-scroll`：置顶、重新连接、home/back/recent、音量±、电源、旋转、通知栏、快捷设置、截屏、录屏、键盘、手机声音（Android / iPhone，静音/取消静音；2026-11-30 新增）、「立即复制手机文字到电脑」、「开启电脑文字自动到手机」；最底部是独立的 `.mirror-dock-footer`（`border-top` 分隔、`flex:none`），固定「投屏设置」按钮，不随按钮滚动滑走；2026-11-12 起没有投屏开关按钮，也没有「使用功能」画质入口；2026-11-19 起「全屏」也不再占 Dock 按钮位，改为顶栏按钮）；「投屏设置」在剪贴板按钮下方，打开与主窗口完全相同的设置页（写同一个 `phone-media.preferences.v1`，画质改动重开投屏生效），打开时窗口临时撑到 608（560 面板 + 两侧 12 留白）与首页同宽，并沿用首页版式（2026-11-19 修正：此前 ≤620px 的紧凑媒体查询会把投屏内设置页切成纵向行布局、面板拉到 948 高、右上角拥挤），遮罩顶部留 44px 让开原生交通灯；顶栏折叠按钮把整列 Dock 收掉（没有边缘展开把手）、舞台占满整宽，再点一次恢复；短窗口 Dock 切 26px 紧凑并保留 4px 可见滚动条；全屏时 Dock 半透明浮动；
- 投屏窗口细节（2026-11-12）：画面区底色为主题底色 `--bg`（2026-11-19 由纯黑改为浅色：竖屏流在宽窗口/全屏时两侧 letterbox 不再是大黑块，`.mirror-image` 内底透明、透出舞台底色），`.mirror-stage` 与 `.mirror-image` 的 padding / margin / border 全为 0，实测两者 rect 完全重合（436×968，视口 480×1004）；`Esc` 先关设置页、再关窗口；拖入单个 `.apk` 时覆盖层按合法/非法文件显示不同文案（`data-acceptable`），复用主窗口的 `installApk` 通道；`F3` 触发截屏（2026-11-26 起 Android 走 `captureScreen`，iPhone 复制当前投屏画布，`capturingRef` 防并发），其他设备类型提示一次不支持。真实 Android（Xiaomi 14 / `d490e50d`）实测：画面 436×968 贴边、Dock 无投屏开关、最底部固定「投屏设置」（footer 34×34，贴底可见）、无信息栏、`F3` 后剪贴板为真实 1200×2670 PNG、异常与 console error 均为 0；点「投屏设置」打开 560×948 设置页（窗口临时 608 宽）并正常关闭；`test:renderer` 176/176。证据：`desktop/artifacts/manual-test/mirror-dock-cleanup-20261112/report.md`。**未验证**：真实有效 APK 的完整安装、Finder 真实鼠标拖入、iPhone / Windows 宿主回归、用户手动缩放窗口后的重新适配。
- 投屏窗口 UI 四项修正（2026-11-19，安装版 0.1.21 同版本重建；`dist/assets/index-DqUCipQk.js` 368,451 B sha256 `375c776e8966ab6ea72ebd25e478adc9f235608bd87887e0bc7b360c6bec792c`、`index-D3f2-63A.css` 70,104 B `80dfdd0e261fdf20fc6cb273c04c736426e963ef5b3f247ef5cf5a25e1d875e7`）：① 投屏内设置页与首页统一版式——把 ≤620px 的窄窗紧凑规则限定到 `.app-shell`，实测投屏内 panel 560×948 @(24,44)、header/body 内边距 20/22/16 与 2/22/16、行内 `row` 布局、关闭按钮 28×28 @(533,65) 不再与标题拥挤（首页 panel 560×760 @(360,30) 作对照）；② 主窗口与自动化控制台的 macOS 交通灯位置 y 22→19，原生窗口截图像素扫描圆心 ≈25.75px、52px 顶栏中线 26px，改前为 28.75（偏低约 2.75px）；③「全屏」从 Dock 移到投屏顶栏、位于关闭按钮左边（顺序：收起操作栏 / 全屏 / 关闭），Dock 按钮由 18 个减为 17 个；④ 画面区与图片内底由纯黑改为主题底色 `--bg`，全屏/放大时两侧 letterbox 不再是黑块（模拟 2560×1440 全屏布局：舞台铺满、手机画面居中含主题色留白、右上浮动按钮组 82×30 可见）。验证：`npm run typecheck` rc=0、`test:renderer` **210/210**、`npm run build`；安装版与仓库 `dist` 逐字节一致、`codesign --verify --deep --strict` 通过、`.pyc` 0、版本 0.1.21。**未验证**：真实 macOS 全屏切换因本机锁屏（`CGSessionCopyCurrentDictionary` 的 `CGSSessionScreenIsLocked=1`）本次无法进入，只做了布局级模拟，不声称全屏切换已回归。证据：`artifacts/manual-test/ui-feedback-20261119/`（`screenshots/round2-*`、`native/round2-*`、`results/round2-verify.json`）。
- 断连与状态卡片（2026-11-15）：投屏会话进行中，若设备从设备列表消失或 `activeKey` 被切走，渲染层连续 2 轮（`DEVICE_POLL_MS = 2500`，约 5 秒）确认后自动停会话并关窗、回到首页；状态轮询发现会话结束且设备确实丢失时同样关窗，其他失败（编码器退出等）仍停在错误页可以「重新连接」。画面区的占位 / 载入遮罩 / 失败提示三块都自带浅色卡片（`--surface-1` 底、1px 描边、danger 标题），不依赖正文墨色：纯黑舞台上正文与底色对比度由 **1.23:1** 提升到 **6.72:1**（卡片对舞台 19.95:1；这两个数字是纯黑舞台时期的记录，2026-11-19 起舞台底色改回主题底色，卡片自带的 `--surface-1` 底与 1px 描边仍保留）。**未完成**：真机「正在投屏时拔线」的端到端证据（Android 与已授权相机的 iPhone 当时均离线），详见 `desktop/artifacts/manual-test/mirror-device-loss-20261115/report.md` §5.3。2026-11-23 补齐**画面通道中断**这一路：MJPEG `<img>` 与 H.264 canvas 共用 `handleStreamFailure`，`streaming` 阶段通道中断（h264 解码/采集结束、图片加载失败）连续确认后直接关窗回首页，不再停在「视频通道已结束，请重新连接」错误页；`connecting` 阶段仍保留错误页可重试。真实 Android 实测（安装版 0.1.24，kill 掉本机 adb 采集子进程）：投屏窗口 **844 ms** 自动关闭、未出现错误卡片、`Runtime.exceptionThrown` 0，`mirror.log` 记录 `mirror.device-lost reason=stream-ended` → `mirror-window-close ms=101`；证据见 `artifacts/manual-test/android-clipboard-20261123/report.md`。
- macOS 原生触控板：仅处理投屏画面内带手势阶段的精确滚动。慢滑保留小位移，快扫按采样速度平滑增益（最多 20%）；渐进限幅，反向或松手不再补播待发位移，位移在本机整条输入链路共享 32ms 时效。屏蔽 macOS 的惯性滚轮；手机 App 自己的列表惯性或分页吸附仍取决于系统和控件。原生模块不可用时回退 DOM 滚轮。普通滚轮、Windows、Tk、旧 MJPEG/ADB（140ms 单飞）不加这套速度曲线。详情见 [触控板优化与验证边界](docs/mirror-trackpad-evaluation.md)。
- Android H.264：光标所指位置起手，按 CSS 像素锁定主轴，原生位移按 16ms 合并；手机侧常驻 socket 每步最多移动 4.5% 屏，原生精确输入按最小 4ms 间隔拆步。纵向松手发送 CANCEL + UP；有效横滑正常 UP，以保留轮播吸附。失焦、接管、切换和断开清理待发。截屏和剪贴板逻辑不变。

- iPhone：控制就绪时，用连续 HID 触摸模拟滚动。移动按约 16ms 节拍，优先用原生松手信号，80ms 空闲仅作兜底。原生滚动不单独排队按下；同一帧提交起手和首段位移，来不及起手就整帧丢弃。触点碰边时先抬手，用下一帧新位移从中心续滑；松手只释放实际位置，不补旧轨迹。普通鼠标指针手势仍保留原先的终点与插值规则。物理触控板手感和不同手机 App 的实际表现另行真机验收。
- 本地 HTTP 服务只绑定 `127.0.0.1`，路径为 `/stream/<随机 token>`，最多 4 个并发客户端；主进程只接受 `http://127.0.0.1:<port>/stream/<token>` 形式的地址；CSP 的 `img-src` / `connect-src` 仅放行该 loopback 地址族。H.264 每包最多 8 MiB、GOP 缓存最多 12 MiB/120 包、每客户端队列最多 8 包/12 MiB；慢客户端丢弃旧依赖并等下个关键帧。渲染层解码队列最多 4 个在途包，仅保留一个待绘制 VideoFrame，并逐帧 close；
- 投屏日志（2026-11-12 起）：sidecar 按阶段输出结构化行——`mirror.start attempt device=invalid|stale|missing|blocked|unsupported|ready quality=…`，会话 `phase prepare|bind|spawn|firstFrame ms=…`、`started totalMs=…`，每 5 秒窗口统计（frames / captured / sent / dropped / bytes / capMs / writeMs / intervalMs / stalled），以及 `stopped reason=user|device|error|rotate|quality-change frames= totalMs= avgFps= avgKbps=`、`failed phase= class= msg=`（设备 ID 统一脱敏成 `<device>`）；2026-11-17 Android H.264 另增 `capture stage=push|forward|screen-size|server-start|video-connect|control-connect|codec-header`、`capture adb stage=… rc=… output=…` 与 `capture diagnostic stage=… class=… error=… serverRc=… server=…`，失败时 `phase=android-<stage>`，用于定位首帧前断开；ADB/scrcpy 输出同样脱敏。`mirror.stop` 的 reason 由渲染层请求透传。渲染层每 5 秒经 `IPC.mirrorLog`（协议 14，总 42 个通道：39 invoke + 3 事件）上报 `mirror.renderer fps= first_frame_ms= decode_p50_ms= decode_p95_ms= drops= size=WxH transport=`，主进程校验字段后写进 `performance.log`；主进程另记 `mirror-window-open/ready/close`、`mirror-fit`、`mirror-start`（sidecar 建连耗时）与首帧事件。日志与证据都在被 Git 忽略的 `desktop/artifacts/logs/`，不含设备 ID。
- 投屏性能日志聚合（2026-11-12 晚，`src/electron/mirror-trace.ts`、`src/electron/stderr-lines.ts`）：新增独立 `mirror.log`（1 MiB 滚动，目录同 `sidecar.log`——macOS `~/Library/Logs/Phone Media/mirror.log`、Windows `%LOCALAPPDATA%\Phone Media\Logs`，设置 `PMD_ARTIFACTS_DIR` 时落在其 `logs/` 下），把三类来源合并进一个文件：① 主进程所有以 `mirror` 开头的 performance 事件（`mirror-window-create/open/ready/close/closed`、`mirror-fit`、`mirror-start`、`mirror-first-frame`、`mirror.renderer`、`mirror-stop`、`mirror-control`）；② sidecar stderr 里 `[mirror]` 与 `[sidecar] mirror` 开头的行（跨 chunk 的半行会先拼行，单行截 500 字符）；③ 投屏窗口 console 里 `mirror.` 开头的行（渲染层 `mirror.render stats …` 原本只在 DevTools 可见，现在同样落盘）。会话结束（`stop` / `replaced` / `lost`）时追加一行汇总 `mirror-summary reason= stop|replaced|lost totalMs= firstFrameMs= frames= sourceFps= transport= quality= renderSamples= minFps= maxDecodeP95Ms= drops=`，缺失值写 `-`；`sourceFps` 只取源采集帧率，交付帧率仍看渲染层统计。H.264 与 MJPEG 两条通道都补了客户端进出日志（`client joined|left|rejected reason=busy|unavailable|not-ready clients= frames= totalMs=`，只记数量，不含地址与设备 ID）。「上传诊断日志」现在同时读取 `mirror.log`（同样只取尾部 1 MiB 并脱敏）。安装版 + 真实 Android（Xiaomi 14 / `d490e50d` / h264 / native 1200×2664）实测：12.6 秒会话 22 行，含 `mirror.start done ms=562`、`mirror-first-frame ms=1937`、`client joined clients=1 transport=h264`、`client left … frames=300 totalMs=12493`、5 秒渲染行 `fps≈24.9 sourceFps≈24.9 decode_p95≈2.2ms`、`mirror-summary totalMs=12612 frames=294`、`mirror-stop ok=1`；设备序列号/机型/文件名/本机路径泄漏扫描 0 命中。**未验证**：诊断上传未在真实服务端跑通、`mirror.log` 无历史滚动文件、iPhone 通道本轮无真机。证据：`desktop/artifacts/manual-test/mirror-perf-logs-20261112/report.md`。
- 关闭投屏窗口、切换设备或退出应用都会停止采集并结束 adb/ffmpeg 子进程；窗口隐藏时暂停 2 秒状态/2.5 秒设备轮询（画面本身仍由浏览器解码）；
- 设备切换与投屏启动（2026-11-16 修复）：`MirrorManager.start()` 不再在持锁期间完成整个启动（`session.start()` 移出锁），`sidecar.py` 把 `mirror.start` 单独放进 1 线程的 `_MIRROR_EXECUTOR`；因此投屏启动慢（实测曾卡 88.8 秒）时，主窗口点另一台设备产生的 `devices.select` 不会再排在 2 线程控制池后面被 30 秒请求超时拒绝（此前表现为点设备没反应、只弹一条超时提示）。启动期间再次点「投屏」会立即得到「投屏正在启动，请稍候再试。」；启动期间关闭窗口只登记取消，由启动线程收尾（`投屏已取消。`）。协议仍 16，未改主进程 / 渲染层 / 契约。安装版 0.1.17 已覆盖安装（`sidecar.py` `e7fb30ea…`、`mirror.py` `baa6c841…`）；新增 5 项后端回归，`desktop/tests` **521 项 OK (skipped=3)**。独立静态复核 **CONDITIONAL PASS**（P0 / P1 = 0、P2 = 2、P3 = 7）：P2 为「启动中取消最长约 90 秒才生效、且单线程镜像池会把下一次 `mirror.start` 排队在旧启动之后（不影响 `devices.select`）」与「`devices.select` 仍可能等待设备发现的 `discovery_lock`（既有问题）」；复核指出的饥饿回归用例判别力不足已按事故现场加强（先让 `mirror.status` 占住 1 个控制线程再阻塞 `mirror.start`，回退路由即失败）。**未真机复现**：修复时两台设备均离线，只有单测与独立静态复核；详见 `artifacts/manual-test/device-switch-20261116/lead-fix.md` 与同目录 `results/review-and-discrimination-20261116.txt`。已发布 0.1.17（macOS dmg `bfeb2ef3…` 156,803,642 B / Windows exe `2116adeb…` 210,779,626 B，publishedAt `2026-11-16T12:39:31Z` / `12:39:58Z`）；发布就绪 CR 见 `artifacts/code-review-20261116/report-release.md`（唯一 P2 为文档表述，已修）与 `report-python.md`（P0/P1/P2=0）。
- 窗口几何：主进程按流宽高比计算内容尺寸（舞台 = 按高度算出的宽，右侧加 44px Dock；设置页打开时再加宽到至少 608），没有舞台左右留白和上下 chrome，画面用 `width:100%; height:100%; object-fit:contain` 与舞台完全重合（不能只写 max-width/max-height，自动行轨道上会退化成 auto 被裁掉）；超过当前屏幕工作区高度时先压高度再反算宽度（360–720、最小高 280），启动、每次状态刷新、Dock 折叠/展开与设置页开关都会重算，幂等 key 为 `流宽 x 高 : Dock 宽 : 是否设置页`，不覆盖用户手动缩放；
- 本轮验证（最终安装版 + 真实 Android `a1b2c3d4` / Xiaomi 14）：E2E **29/29 PASS**——竖屏 480×1013 / natural 1200×2670；横屏 720×407 / natural 2670×1200、图片盒 644×291、宽高比偏差 <0.06；回转竖屏、全屏 2560×1440 后恢复、重开 480×1013；Dock 14 项、720p 324×720 → native 恢复、Settings/WLAN/BACK/HOME/RECENTS、滑动、键盘 ASCII、置顶/全屏、关闭无 adb/ffmpeg 残留；异常 0；
- 旧 screenrecord/MJPEG 通道只作为开发环境缺少固定版采集组件时的兼容回退；其 60Hz pacer 会重复最新帧，所以旧 `sentFrames` 不代表独立采集或显示帧率。安装包始终内置固定组件及许可证，不要求另装 scrcpy。组件准备入口：`python3 scripts/prepare_android_video.py <输出目录>`；
- 当前仍需验证 Windows 真机、不同品牌编码器、长时间温控降帧与 USB 拔插；60 fps 是采集上限，实际帧率取决于手机画面变化、编码器和宿主负载。详见 [Android 视频链路](docs/android-video.md)。

- 投屏默认值与 F3 双端（2026-11-26）：① 设置页「iPhone 投屏控制」默认开启（此前默认关闭），关闭后只查看画面，USB 控制通道仍自动连接；投屏窗口顶部的控制横幅已删除，手动「连接 USB 控制」与「准备 USB 控制（开发者镜像）」改为右侧 Dock 条件按钮，蓝牙后备入口不再渲染（通道代码保留）。② 默认内容宽由 480 调到 560：真实 Android 1200×2664 实测 560×1182、真实 iPhone 1206×2622 实测 560×1158，均无控制横幅（`controlStripCount=0`）、Dock 17 个按钮。③ F3 截屏支持 iPhone：iPhone 复制投屏 canvas 当前帧经 `copyMirrorFrame` 写剪贴板（实测 toast 443.7 ms、`encodeMs` 43–77 / `ipcMs` 295–332），Android 仍走 `captureScreen`（可见窗口 toast 635.6 ms、遮挡窗口 756.2 ms）；两端剪贴板均为 1200×2670 PNG（339,470 B / 339,075 B），截屏前不再刷新设备列表。④ 安卓截屏到剪贴板去掉三处等待：sidecar PNG 保存去掉 `optimize=True`（约 150 ms）、主进程用 PNG 签名 + IHDR 校验代替 `nativeImage` 解码（约 25 ms）、校验后直接读文件字节跳过解码重编码（约 60 ms）；最终 `captureScreen` 实测 516–578 ms（冷启动 761 ms），因未保留优化前同口径基准，不给出百分比。验证：`npm run typecheck` rc=0、`test:renderer` 242/242、`desktop/tests` 561 OK (skipped=5)、安装版与仓库 bundle 逐字节一致（JS `index-CvN29spK.js` sha256 `2c28f125…`、CSS `index-BJE3mRi7.css` `334b8ab7…`）、`sidecar.py` `de82eec2…`、`app.py` `a99e4367…`、codesign 通过、`.pyc` 0。**未验证**：iPhone 在验证后掉线，F3 的 PNG 字节未归档；只在 macOS 安装版 + Xiaomi 14 上验证，Windows / HarmonyOS / WPD 与真实 APK 拖放未回归。证据：`artifacts/manual-test/ios-mirror-control-f3-20261126/report.md`。
- 证据在 `artifacts/manual-test/mirror-replica-20261103/`、`artifacts/manual-test/ios-mirror-20261104/`（`artifacts/` 被 git 忽略）。
- 2026-11-11 投屏窗口 UI 刷新（同日后续轮次已把画质移入设置页并删除底栏读数，见下方 0.1.14 条目）：设备 chip 改两行避免 480px 竖屏截成「Xia…」、画质三段贴合分组、Dock 按钮 34px、底栏分出提示/读数两层、舞台留白收到 10px，并补 479/470/420/400px 断点（360–720px 无横向溢出）。只改了 `src/renderer/styles/mirror.css` 与 `MirrorWindow.tsx` 的状态文本位置，未动契约/IPC/sidecar。**仅用静态分镜（headless Chrome，480×1013 / 720×407 / 360×800）核对**，未做运行态截图；≤420px 时设备名仍会省略（有意降级）。证据：`artifacts/manual-test/mirror-ui-20261111/`（含 `lead-review.md`）。
- 2026-11-11 投屏窗口交互调整（7 项，同日后续轮次已删除顶栏画质下拉与底栏读数，见下方 0.1.14 条目）：画质默认原生并收成顶栏「原生画质 ▾」下拉（原生画质 / 1080p / 720p，外点关闭），删除原三段贴合选择栏；连接信息留在顶栏（两行设备 chip + 「已连接 · 可控 / 只读」），画面读数移到 34px 底栏左侧（宽×高 · 帧率 · 帧数，H.264 帧率 <0.5 显示「画面静止」、≥10 取整），右侧 F3 截屏；「重新连接」从底栏移入右侧 Dock，同时删除右下角关闭按钮（关闭只保留顶栏 X）；舞台 padding / 边框 / 圆角归零，画面与舞台完全重合贴边；投屏窗口支持拖入 .apk 安装（覆盖层 + 真实路径经 IPC 交给 sidecar 校验，非 APK 提示「这个文件不是有效的 APK 安装包。」）；F3 把当前画面截图写进系统剪贴板。改动 `src/renderer/mirror/MirrorWindow.tsx`、`src/renderer/styles/mirror.css`、`src/electron/main.ts`（APK 事件同时广播到投屏窗口）。验证（真实 Android `d490e50d`，仓库构建与安装版各一遍）：视口 480×1011、stage/media rect 均为 (0,46,436,931) 且 gaps 全 0、下拉 3 项、Dock 无关闭、拖拽覆盖层与非法 APK toast、F3 后剪贴板从空文本变 PNG（3,052,412 B）再还原；安装版底栏实测 `1200×2664 · 画面静止 · 10 帧`。未验证：真实有效 APK 完整安装、Finder 真实鼠标拖入、iPhone / Windows 宿主投屏回归。证据：`artifacts/manual-test/mirror-ux-20261111/`。
- 2026-11-11 投屏画质移入设置页 + 精简窗口（0.1.14）：按用户要求删除顶栏「原生画质 ▾」下拉与底栏读数（`宽×高 · 目标 30 fps · 帧数` 与 F3 提示一律不显示），画质改为设置页「投屏画质」三段（原生画质 / 1080p / 720p，默认原生画质），偏好写入 `phone-media.preferences.v1` 的 `mirrorQuality`，投屏启动时读取，重开投屏或重新连接生效；投屏窗口顶栏设备信息从左侧移到右侧关闭按钮左边，字号缩到 9.5px / 8.5px、最宽 148px 后省略，实测 480px 视口下 chip 85px、与关闭按钮间距 12px、`documentElement.scrollWidth == innerWidth`（无横向溢出）。改动 `src/renderer/settings/preferences.ts`、`src/renderer/settings/SettingsPage.tsx`、`src/renderer/mirror/MirrorWindow.tsx`、`src/renderer/styles/mirror.css`、`tests-renderer/preferences.test.ts`（新增 1 项，共 122）。验证：`npm run typecheck` rc=0、`npm run build`、`npm run test:renderer` **122/122**；安装版 0.1.14 设置页显示「投屏画质」行且默认选中原生画质；iPhone 连接失败态实测设备 chip 在右侧、状态「连接失败」、无底栏、无画质控件、无横向溢出。**未验证**：Android 真机在 720p / 1080p 下的实际采集尺寸与画质差异（本轮 Android 已离线，只在 sidecar 日志确认 `mirror.start ... quality=720p` 参数已透传）；iPhone 真机画面仍被 macOS 相机权限拦截（安装版报 `[ios-capture] 相机/屏幕采集权限被拒绝，请在 Mac 系统设置中允许 Phone Media 后重试。`）。证据：`artifacts/manual-test/mirror-quality-settings-20261111/`。
- 2026-11-11 投屏性能日志：后端 `mirror.py` 增加 `started ... spawnMs/attachMs/firstFrameMs`、`stopped ... totalMs`、`capture restarted ... restartMs` 与 5 秒窗口 `stats ... captured/encoded/sent/dropped/rejected/bytes/avgFps/srcFps/bitrateKbps/queueMax/capMsP50/P95/writeMsP50/P95`；`sidecar.py` 给 `mirror.start/stop/input` 补 `ms=` 与输入 5 秒窗 `p50/p95/max/cmds`（`PHONE_MEDIA_SIDECAR_DEBUG=1` 时另有逐条 ADB `label/ms/rc`）；Electron `performance.log` 新增 `mirror-window-open/start/first-frame/stop/window-close`；渲染层新增自包含采样器 `src/renderer/mirror/perf.ts`（5 秒窗口、输入样本上限 300、历史 60 条、`window.__PMD_MIRROR_PERF__`）并由 `MirrorWindow.tsx` 接入（H.264 按 `stats.displayed` 增量计帧、MJPEG 记 `onLoad` 首帧、三处 `sendMirrorInput` 计时）。**只做了静态与单测验证**（`tests/mirror-logging` 20 项、`tests/mirror-perf.test.ts` 6 项，已并入 `npm run test:renderer`；H.264 子类不经过 MJPEG 的 `_publish/_pacer/_write_frame`，因此不会有 MJPEG `stats` 窗口行），所有真实耗时/分位/首帧数值待真机运行确认。证据：`artifacts/manual-test/mirror-logs-20261111/report.md`（含每行日志字段与 file:line）。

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

## 2026-11-11 CR 修复（2 P1 / 9 P2 / P3）

按同日 CR 报告（[`artifacts/code-review-20261111/report.md`](artifacts/code-review-20261111/report.md)）修复了全部 2 项 P1、9 项 P2 与可安全落地的 P3；分项改动说明见同目录 `fixes-renderer.md` / `fixes-python.md` / `fixes-packaging.md`。

- **P1-1 更新链信任根（部分修复）**：清单里的安装包地址必须与更新服务同源，否则拒绝（`src/electron/main.ts`）；Ed25519 清单验签模块 `src/electron/update-signature.ts` 与 8 项测试已就绪但**未接线**——私钥部署被会话安全策略拦截、线上清单也没有签名，强开会让所有用户更新失败，因此这一项仍未闭环。
- **P1-2 Windows WPD 非管理员**：WPD 枚举到 iPhone 却读不到媒体时自动回退 AFC（`app.py` + `python/sidecar.py` 的 `_retry_after_wpd_fallback`，缩略图回退返回占位图），Tk 共享同一 Provider。
- **P2**：IME composition 期间不发消息（`text/composition.ts`）；设备快照代际 + `pendingDeviceKey` 防乱序（`snapshotGuards.ts`）；`retryMedia` 固定 deviceKey；Windows 更新改 GO 文件两段握手（不再双开安装器）；更新脚本纯 ASCII + 路径走环境变量（中文用户名）；34 个 IPC 统一 `handleIpc` + sender 白名单；三个窗口 `sandbox: true` 并用单文件 preload（新 `vite.preload.config.ts`）；AFC 空探测 60 秒节流；macOS 打包补 `--no-build` 新鲜度门禁。
- **P3**：activeKey 为空 9 秒兜底、设置页更新状态拆模块、更新中锁定域名输入、诊断脱敏补强、整包 `.pyc` 清理与断言、Windows 卸载清理 shortcuts/注册表并加 `RMDir /REBOOTOK` 兜底。

**Windows 安装器卸载残留修复**（本 CR 期间新发现）：卸载前结束安装目录内的残留进程（hdc 守护进程等）现在由编译进安装器的 [`scripts/windows/pmd-stop-resident.ps1`](scripts/windows/pmd-stop-resident.ps1) 完成——同时按安装目录的长/短（8.3）两种路径前缀匹配，**CIM 优先、Get-Process 兜底**（卸载器上下文里 `Get-Process` 的 `.Path` 基本读不到），日志写 `%LOCALAPPDATA%\pmd-uninstall-resident.log`。VM 回归：`hdc.exe` 运行时卸载，`RESOURCES_REMAINS=no`、`DIR_REMAINS=no`、`APPDATA_KEPT=yes`。

验证：`npm run typecheck` rc=0、`npm run test:renderer` **95/95**、`npm run build` 通过；根 `tests` **180 OK (skipped=17)**、`desktop/tests` **338 OK (skipped=2)**、`py_compile` 通过；打包版 `--self-check` 10/10；安装版 + 真实 Android（Xiaomi 14）E2E 通过（实验入口门控、生产环境「已是最新版本」、异源清单被拒、投屏启动、异常 0）。Windows 安装器最终为 **210,656,010 B**，sha256 `38d6bab960094b0971333a29853ff73d6489ba0ba5ee9a2af96e0fdc1235aa9e`。**仍未闭环/未验证**：P1-1 签名未接线；中文用户名 Windows、真实中文 IME、IPC 越权测试未做；Windows 版未重跑真实设备 `--self-check`；未 git 提交。

**2026-11-11 18:50 重建与复验**：CR 修复 + 投屏 UI/日志 + 并行 H.264 改动一起重新构建并安装（renderer `index-BJEnVC5X.js` `ee6081a0…` / `index-NMcMeLbS.css` `84bbdaa1…`，`sidecar.py` `96770e2f…`、`mirror.py` `2fe0f642…`、`app.py` `fbe0dcc0…`）。`npm run typecheck` rc=0、`test:renderer` **121/121**、根 `tests` **180 OK (skipped=17)**、`desktop/tests` **379 OK (skipped=2)**（顺带修掉 `desktop/tests/test_sidecar_automation.py:283` 一处协议 11 断言的多余缩进，该语法错误曾让两个测试模块整体 import 失败；注意 `desktop/tests` 要在仓库根目录用 `python3 -m unittest discover -s desktop/tests` 运行）。安装版 + 真实 Android（Xiaomi 14 / `d490e50d`）`--self-check` **PASS**（10/10、1 设备 / 100 项 / 28 缩略图 0 失败、`durationMs=6490`、协议 11）；投屏窗口在安装版内实测新 UI（顶栏 46px、设备 chip 两行、Dock 34px、横向溢出 0）并输出首个性能窗口 `fps=28.8 firstFrameMs=993.1 decodeFps=27.0 displayFps=27.0`（H.264 传输），异常 0。Windows 安装器同步重建为 **210,798,399 B** sha256 **`9cc31788ff5625fd4b5e236fdfe639da7d9b9f1c673a6f24b630fb4de8c17e10`**（staging 与仓库逐字节一致、`.pyc` 0），Windows 11 Arm64 VM 内静默安装（`COPY_EXIT=0` / `INSTALL_EXIT=0` / `INSTALLED=yes`）并启动成功；VM 无 USB 透传，未重跑真实设备 self-check。证据 `artifacts/manual-test/mirror-cr-final-20261111/`（`self-check.*`、`runtime/results/mirror-480x1013.png`、`windows/`），报告见 CR 报告 §10.6。

## 打包与安装（macOS）

2026-11-23 晚本地构建并覆盖安装 **0.1.24**（协议 20，当时未发布到更新服务（0.1.24 已于 2026-11-26 发布，见下方发布记录））：renderer `index-D7XsSRE4.js`（sha256 `1db393d701142537b2075b49713f026fe0e994ec6ef8b8132225afb0bc74823d`，368.65 kB）/ `index-D3f2-63A.css`（`80dfdd0e261fdf20fc6cb273c04c736426e963ef5b3f247ef5cf5a25e1d875e7`）、`app.py` `a99e4367…`、`sidecar.py` `c0614c8f…`、`codesign` 通过、`.pyc` 0；新增无投屏剪贴板后台同步与投屏断开自动退出，`test:renderer` 216/216、`desktop/tests` 561 项 OK(skipped=5)，详见 `artifacts/manual-test/android-clipboard-20261123/report.md`。收尾核对发现并修了一处「watch 启动 / 投屏启动」竞态导致的只读控制通道泄漏（`desktop/src/electron/main.ts` 的 `stopClipboardWatch(force = false)`，`npm run typecheck` rc=0、`test:renderer` 216/216）；**当时 0.1.24 安装包是修复前构建、仍含该竞态**，为不打断用户当时正在使用的投屏当场未重建/重装，泄漏的 adb 进程、设备残留 JAR、转发与 `launchctl` 环境变量已清理。2026-11-23 深夜按「iPhone 投屏 USB 控制默认自动连接 + 控制开关默认关闭」重建并覆盖安装 **0.1.24**（同版本号，含上述竞态修复，未发布更新服务）：renderer `index-CoZfbfN2.js`（sha256 `404fbec37587ffa5fdefd6e561ffa5d90790899bd0cedad79105097d84922565`，371.75 kB）/ `index-D3f2-63A.css`（`80dfdd0e…`）、`app.py` `a99e4367…`、`sidecar.py` `c0614c8f…`、`codesign --verify --deep --strict` 通过、`.pyc` 0；`test:renderer` 219/219；设置页新增仅 macOS 的「iPhone 投屏控制」开关（默认关闭），证据见 `artifacts/manual-test/iphone-mirror-control-20261123/`。此前本机安装版为 0.1.23（协议 19，2026-11-23 通过应用内「检查更新」从 0.1.22 下载并覆盖安装；renderer `index-BaOtGddr.js`（sha256 `458d8731…`，368.36 kB）/ `index-D3f2-63A.css`（`80dfdd0e…`）、`app.py` `a99e4367…`、`sidecar.py` `d195fa03…`、`codesign` 通过、`.pyc` 0），在 0.1.19 的 iPhone 目录指纹与检查/扫描时间区分之上，叠加了投屏 Dock/设置页改造、Android H.264 剪贴板自动同步与 2026-11-19 的投屏窗口四项 UI 修正（构建哈希见下方投屏段）；旧 0.1.17 已备份，应用数据与偏好保留。安装版已目视确认真实 Android 100 项媒体与新的顶栏时间，当次验收未连接 iPhone，未重复安装版 iOS 截图验收。0.1.19 已发布 macOS arm64 / Windows x64，见 [变化检测验证](docs/ios-media-refresh.md) 与 [发布记录](docs/update-release-runbook.md)。2026-11-23 已发布桌面端 0.1.23（macOS arm64 dmg `89db1a47…` 157,089,430 B / Windows x64 exe `b2f8aa10…` 210,946,276 B），本机安装版即由线上更新从 0.1.22 升级；详见 [0.1.23 发布记录](docs/update-release-runbook.md#18-2026-11-23-0123-发布记录已执行)。下方 0.1.18 发布及历史安装记录不代表当前本机版本。 2026-11-24 又为 iOS 触控板适配重建 0.1.24（同版本号、未发布）：renderer `index-zirzWYlu.js`（sha256 `8652c7df0ddd8bb40bb2d7b1f0fc5516f9825c0abe0aaa04579a8c89dabef872`，375.88 kB）/ `index-D3f2-63A.css`（`80dfdd0e…` 未变）、`app.py` `a99e4367…`、`sidecar.py` `c0614c8f…`；typecheck rc=0、`test:renderer` 228/228、codesign 通过、`.pyc` 0，详见 `artifacts/manual-test/ios-trackpad-20261124/report.md`。 2026-11-24 按用户要求新增图片预览标注（箭头/画框 + 6 个基础色，可把标注合成进图片再复制）后再次重建并覆盖安装 0.1.24（同版本号、未发布）：renderer `index-C5EoHOfw.js`（sha256 `4c86aad8ae4391c5d9ec3534ad774e5240c5e55d274952685aca8c47929319fe`，383.04 kB）/ `index-CXMSxjSB.css`（sha256 `5528e1e43505e99571c790801492fe0cf04366a65fa301fe99d69dafcd97c74c`，71.76 kB）、`app.py` `a99e4367…`、`sidecar.py` `c0614c8f…`，`codesign --verify --deep --strict` 通过、`.pyc` 0，`test:renderer` 242/242，详见 `artifacts/manual-test/preview-annotate-20261124/report.md`。

2026-11-17 已发布桌面端 0.1.18（macOS arm64 / Windows x64，协议 17）；安装包与线上下载已校验，详见 [0.1.18 发布记录](docs/update-release-runbook.md#16-2026-11-17-0118-发布记录已执行)。这次发布未覆盖安装或重启本机现用应用；下方安装位置与旧版验证记录不代表本轮已安装 0.1.18。

```bash
cd desktop
npm run package:macos                                   # 生成 desktop/build/Phone Media.app
npm run package:macos -- /Volumes/ExtSSD/Applications   # 可选：安装到指定 Applications 目录
```

- 脚本 `scripts/package_macos_app.sh` 直接复用 `node_modules/electron/dist/Electron.app`，把 `dist/`、`dist-electron/`、整个 `python/` 目录（`sidecar.py`、`mirror.py`、`mirror_control.py`）、`package.json` 和仓库根目录的 5 个 Provider `.py` 文件放进 `Contents/Resources/`，并从 `assets/app-icon.png` 生成 `AppIcon.icns`；打包脚本还用 `--hdc-dir`（或 `PHONE_MEDIA_HDC_DIR`）把 `hdc`、`libusb_shared.dylib` 与 `NOTICE.txt` 复制到 `Contents/Resources/hdc/`（默认自动探测 DevEco Studio toolchains，并校验可执行文件架构）；打包脚本还会调用 `scripts/build_ios_capture.sh` 编译 `native/macos/pmd_ios_capture.swift`，把产物放到 `Contents/Resources/app/native/pmd-ios-capture`，写入 `NSCameraUsageDescription`，并对 app 与 helper 都用 `native/macos/pmd.entitlements` 签名（`com.apple.security.device.camera`）；
- 打包时写入 `Contents/Resources/app/runtime.json`：`pythonPath` 为当前系统 `python3` 的绝对路径，`pathDirs` 为 adb / idevice / ffmpeg 等命令所在目录。Finder 启动时 PATH 很短，主进程只在读到这个文件时才用它补全解释器与 PATH；开发模式（`electron .`）没有该文件，行为不变；
- 应用包内是打包那一刻的源码快照，**修改代码后必须重新执行打包脚本**；`build/` 与 `runtime.json` 都是构建产物，不提交；
- 依赖本机已安装的 Python 3 + Pillow 与 adb / idevice / ffmpeg，不把 Python 运行时打进包内；
- 只做 ad-hoc 签名（`codesign --sign -`），没有 Developer ID 签名与公证，`spctl` 会拒绝；本机或开发机本地拷贝可直接运行，不适合对外分发；
- 本机当前安装位置：`/Volumes/ExtSSD/Applications/Phone Media.app`（版本 0.1.17；2026-11-10 覆盖安装 E2E 后重新打包安装 0.1.6，随后修复 Windows WPD 无指纹缓存导致每轮整库扫描后重新打包安装 0.1.7，再为 WPD 冷启动增加磁盘列表缓存首屏后重新打包安装 0.1.8（sidecar.py 2fd45794…、app.py 66acc426…），随后按 CR 修复设备切换与冷启动读盘竞态后重新打包安装 0.1.9（sidecar.py `d6bf77ca…`、app.py 仍 `66acc426…`、renderer 未变），随后新增 Windows「iPhone 连接通道」设置后重新打包安装 0.1.10（app.py `a19bbfa9…`、sidecar.py `87efbf0e…`（协议 10）、renderer `index-DUF2i8Mb.js` `706d73d1…`）。旧 0.1.6 / 0.1.7 / 0.1.8 / 0.1.9 安装包已备份到 /tmp/Phone Media-0.1.6-before-017-20261110.app、/tmp/Phone Media-0.1.7-before-018-20261110.app 、/tmp/Phone Media-0.1.8-before-019-20261110.app 与 /tmp/Phone Media-0.1.9-before-0110-20261110.app，随后内置 HarmonyOS hdc 并修复 Windows「幻影鸿蒙设备」后重新打包安装 0.1.11（`Contents/Resources/hdc/hdc` `f32ffc6c…`、`app.py` `7674a398…`、`hdc -v` = 3.2.0b、`codesign` 通过、`.pyc` 0；旧 0.1.10 备份 `/tmp/Phone Media-0.1.10-before-0111-20261110.app`），随后加入 Windows 内置 Apple USB 驱动包与设置页路径展示后重新打包安装 0.1.12（`dist/assets/index-BCUSeziS.js` `c4298efd…`、`app.py` 仍 `7674a398…`、`sidecar.py` 仍 `87efbf0e…`、协议 10、`codesign` 通过、`.pyc` 0；旧 0.1.11 备份 `/tmp/Phone Media-0.1.11-before-0112-20261110.app`）。随后把 CR 修复、投屏窗口 UI/性能日志与并行的 Android H.264 改动一起重建并覆盖安装 0.1.12（`dist/assets/index-BJEnVC5X.js` `ee6081a0…`、`index-NMcMeLbS.css` `84bbdaa1…`、`sidecar.py` `96770e2f…`、`mirror.py` `2fe0f642…`、`app.py` `fbe0dcc0…`、`main.js` `e8dcf40b…`、协议 11、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.12-before-mirror-ui-20261111.app`），随后按上述 7 项投屏交互调整重建并覆盖安装 0.1.13（`dist/assets/index-75BvMkGq.js` `f8b6a47b…`、`index-BdPRmK-U.css` `69321339…`、`sidecar.py` 仍 `96770e2f…`、`mirror.py` 仍 `2fe0f642…`、`app.py` 仍 `fbe0dcc0…`、协议 11、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.12-before-0113-20261111.app`），并发布 0.1.13 到更新服务（macOS arm64 dmg `d023ca2a…`、Windows x64 exe `5a6decda…`，publishedAt 2026-11-11T12:30:35Z），随后按「投屏画质移入设置页 + 精简窗口」重建并覆盖安装 0.1.14（`dist/assets/index-CSoCtFsD.js` `27af25d3…`、`index-kBo7UUT8.css` `7bc2d14b…`、`sidecar.py` 仍 `96770e2f…`、`mirror.py` 仍 `2fe0f642…`、协议 11、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.13-backup-20261111.app`），随后按「投屏设置进 Dock + 收起操作栏 + 顶栏 36px」重建并覆盖安装 0.1.15（`dist/assets/index-bTe6Wmzm.js` `18dedea3…` 351.53 kB、`index-Cg4LioXi.css` `bc962e41…` 68.20 kB、`sidecar.py` `c3ce5cbb…`、`mirror.py` `50bcedac…`、`app.py` `fbe0dcc0…`、协议 12、`codesign` 通过、`.pyc` 0；随后按「投屏详细日志（连接 + 性能）+ 设置页让开交通灯 + Dock 内投屏开关」重建并覆盖安装 0.1.15（`dist/assets/index-BKtB29LN.js` `abd85ac3…` 358.26 kB、`index-DSR1hhiG.css` `d0149313…` 69.44 kB、`sidecar.py` `24d0bcbf…`、`mirror.py` `7cee1759…`、`app.py` 仍 `fbe0dcc0…`、协议 14、`codesign` 通过、`.pyc` 0；随后按「设置页新增可选的触控板适配」重建并覆盖安装 0.1.15（`dist/assets/index-C-h2sXwA.js` `ab0bfde5…` 361,558 B、`index-DSR1hhiG.css` 仍 `d0149313…` 69,436 B、`sidecar.py`/`mirror.py`/`app.py` 未变、协议 14、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.15-trackpad-*.app`），随后按「投屏六项 UI 改造」重建并覆盖安装 0.1.16（`dist/assets/index-CUVaoUVF.js` `cdbc972c…` 367.64 kB、`index-U2h8NWAo.css` `26a7da7a…` 71.83 kB、`sidecar.py` / `mirror.py` / `app.py` 未变、协议 14、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.16-mirror-ui-old-*.app`）。安装到 Applications 后应用包通常不可写，自检产物默认写到用户数据目录 `~/Library/Application Support/Phone Media/artifacts/`，可用 `PMD_ARTIFACTS_DIR` 覆盖。首次使用 iPhone 投屏时系统会弹相机权限，必须允许；ad-hoc 重新签名会改变 code requirement，重新打包后可能需要再允许一次。若从 DSH/终端外壳启动，TCC 的 responsible 会变成终端而不是 Phone Media，授权会被拒绝，请用 Finder/Dock 或 `open` 启动安装版。；2026-11-12 发布 0.1.16 后从该 dmg 重新安装 0.1.16（`dist/assets/index-BRW6MIWk.js` `9f8fcfd2…`、`index-B6jD6htY.css` `94b1da81…`、`sidecar.py` `08b618a5…`、`mirror.py` `4d7428e6…`、协议 14、`codesign` 通过、`.pyc` 0；旧包备份 `/tmp/Phone Media-0.1.16-before-publish-20261112.app`）；2026-11-16 修复「点击切换设备无效」后重建并覆盖安装 0.1.17（`dist/assets/index-sXcDEVky.js` `b21cbc5f…`、`index-CZofBhrq.css` `7916f1e7…`、`sidecar.py` `e7fb30ea…`、`mirror.py` `baa6c841…`、协议 16、`codesign` 通过、`.pyc` 0），并把 0.1.17 发布到线上更新服务（macOS dmg `bfeb2ef3…` 156,803,642 B、Windows exe `2116adeb…` 210,779,626 B）。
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
  --hdc-dir artifacts/toolchains/hdc-windows        # 内置 hdc.exe（也可用 PHONE_MEDIA_HDC_DIR；目录缺失会直接失败）
./scripts/package_windows_app.sh --no-build \
  --apple-usb-driver-dir dist/windows/apple-usb-driver-x64-538.0.0.0   # 默认就是该路径；先按 driver-manifest.json 逐文件校验 SHA-256
./scripts/package_windows_app.sh --no-build \
  --dist-dir artifacts/windows-desktop-20261103/build/compiled/dist \
  --dist-electron-dir artifacts/windows-desktop-20261103/build/compiled/dist-electron
```

- `--no-build` 只跳过前端构建，仍需要 `npm`、`node`、`unzip`、`makensis` 和带 Pillow 的 `python3`；Electron Windows x64 压缩包会校验固定 SHA-256。此外，`--no-build` 会在组装前比较 `desktop/src` 与现有 `dist` / `dist-electron` 的 mtime，发现源码比产物新时直接失败并提示先 `npm run build`，避免把旧前端重新打进安装器。默认 runtime 复用 `dist/windows/phone-media-desktop-windows-x64-0.6.13-apple-devices-full`。
- staging 与 macOS 包保持同构：`Phone Media.exe`、`resources/app/`（`dist`、`dist-electron`、`python`、`package.json`、`icon.png`、`runtime.json`、Python/ADB/FFmpeg runtime）、`resources/bin/`（`libimobiledevice-1.0.dll`、`idevice_id.exe`、`ideviceinfo.exe` 等 AFC 依赖与 `bin/wpd/` 助手）、`resources/hdc/`（`hdc.exe`、`libusb_shared.dll`、`NOTICE.txt`，以及 `--hdc-dir` 目录里的其它 DLL）、`resources/apple-usb-driver/`（Apple USB 538.0.0.0 原始驱动包与手动安装脚本，设置页只展示该目录路径）和 `resources/` 根目录的 5 个 Provider `.py` 文件。Provider 用 `Path(__file__).parent/bin` 查找依赖，因此 AFC DLL 与 WPD 助手必须放在 `resources/bin`，不能放在 `resources/app/bin`；`runtime.json` 使用相对路径 `runtime/python.exe` 与 `runtime`、`ffmpeg/bin`、`platform-tools`（`bin` 由 Provider 相对自身解析）。
- 安装器默认安装到 `%LOCALAPPDATA%\Programs\Phone Media`；安装向导提供目录页，可选择其它路径（升级时默认沿用上次安装目录，显式 `/D=` 仍优先）；附加任务页的「在桌面创建快捷方式」默认勾选、可取消，开始菜单快捷方式始终创建；写入 HKCU 卸载项，支持 `/S` 静默安装（静默安装沿用默认勾选状态建桌面快捷方式）；不写 HKLM、不注册服务。
- 2026-11-03 已在 Windows 11 IoT Enterprise LTSC 2024 Arm64（build 26100.1742，QEMU/HVF，x64 应用经 Prism 模拟）完成验证：安装器 `ca77c3ab…`（209,359,269 B，含在 Windows VM 内用 .NET Framework 真实编译的 WPD 助手、修正 AFC/WPD 的 `resources/bin` 布局）`/S` 退出码 0、快捷方式与卸载项创建、`runtime.json` 相对路径解析正常、安装目录 `.pyc` 为 0；`resources/bin` 的 AFC DLL、`ideviceinfo.exe` 与 `resources/bin/wpd/{wpd-helper.exe,wpd-bridge.exe,Interop.PortableDeviceApiLib.dll}` 均存在，`wpd-helper.exe version` 返回 `{"ok":true,"build":"wpd-helper-1","framework":"4.0.30319.42000"}`；启动后 `tasklist` 可见 4 个 `Phone Media` 进程（主进程 + 渲染/GPU 子进程），同一套渲染层与浅色终端主题（VM 800×600 只覆盖主窗可见区域），无设备时显示「还没有连接手机」。 **2026-11-04 F3 安装/卸载安全用例（11-03 CR 安装器）PASS**：clean install exit 0、marker/注册表/两处快捷方式正确、`DisplayIcon` 与 `UninstallString` 带引号；覆盖重装 exit 0；非归属目录 `/D` 安装 exit 2 且保留 `user-keep.txt`；错误 marker 安装 exit 2 且保留；卸载 exit 0 后注册表/快捷方式/默认目录消失、`Documents\f3-keep.txt` 与外部文件保留；卸载后重装 exit 0、`processes_after=[]`。注册表 `DisplayIcon` / `UninstallString` 均为带双引号的 REG_SZ；按 `UninstallString` 执行 `Uninstall.exe /S` 退出码 0，安装目录/卸载器/桌面快捷方式/卸载项均删除，`%APPDATA%\Phone Media\artifacts`（用户数据与日志）和 `%LOCALAPPDATA%\Phone Media\Logs\connection.log` 保留（卸载器按设计不删用户数据）。**没有在「设置 → 应用」界面点击卸载**；WPD 助手只验证了文件存在与 `version` 命令，未在真实 iPhone 上读取 WPD 媒体。2026-11-04 修复 F1–F8 后重建的最终安装器 `f6d413bd…`（209,349,254 B）未重跑本节 self-check，只重跑了 F3 安装/卸载安全用例（见下文）。**Windows 真机能力已补齐**：通过 virtio NIC + **ADB over TCP 隧道**（非 USB 透传）连接真实 Android（Xiaomi 14 / 23127PN0CC），最终安装版 `--self-check` 返回 `ok:true`、协议 5、1 设备、100 项、**8 张缩略图**、`durationMs=17981`、`previewDurationMs=1037`，预览协议 200/206/404、复制与剪贴板恢复、预览释放与临时文件清理全部通过；投屏、镜像控制、APK 安装与自动化脚本的 Windows 真机逐项操作仍未验证。报告与截图见 `artifacts/windows-desktop-20261103/report.md`、`artifacts/windows-desktop-20261103/http-final/uploads/`（最终 self-check）与 `artifacts/windows-desktop-20261103/vm-device/report.md`（较早安装器）。
- 2026-11-05 设置页同步重建与运行态 CR：按当前源码重新执行 `package_windows_app.sh --no-build`，安装器更新为 `7903998d…`（209,379,306 B），staging 内 `dist` 与 macOS 安装版/仓库逐字节一致（`index-D2t6mP0G.js` `7c6f4b22…`、`index-56icpZq7.css` `81f006cf…`），`sidecar.py` `cb40d5d0…`、`app.py` `035f08dd…`，bundle 含设置页与实验入口；makensis 无错误、`.pyc` 0。随后在 Windows 11 IoT Enterprise LTSC 2024 Arm64（QEMU/HVF，build 26100.1742，x64 经 Prism 模拟）VM 内完成静默安装/启动：设置页正常打开，实验功能默认关闭，打开「显示实验入口」后顶栏出现「投屏 / 自动化脚本 / 设置」，退出重启后仍保持开启；无设备时显示正常。本轮**未重跑真实设备 `--self-check`**（VM 无 Android USB 透传，也未重建 ADB TCP 隧道），因此设备结论仍属于旧包 `ca77c3ab…` / `f6d413bd…`。CR 报告与截图见 `artifacts/windows-desktop-20261103/cr-20261105/report.md`、`.../screenshots/`；`--no-build` 的 dist 新鲜度门禁已补并做负向验证。该安装器构建于同日冗余清理之前，不包含之后删除的死代码与未引用字体。
- 2026-11-05 晚自动刷新档同步重建与 Windows 运行态 CR：在冗余清理后用当前源码再次执行 `package_windows_app.sh --no-build`，安装器更新为 `d31f8dee…`（**209,356,273 B**，NSIS 0.1.0.0，`.pyc` 0），staging 与仓库逐字节一致（`index-qk30igdn.js` `d5744bed…`、`index-DdXJVIRA.css` `69e05d7e…`、`index.html` `847daad3…`、`app.py` `2403eb88…`、`sidecar.py` `cb40d5d0…`，未引用字体 0 个）。在 Windows 11 IoT Enterprise LTSC 2024 Arm64 VM 内静默安装（`COPY_EXIT=0`、`INSTALL_EXIT=0`、`INSTALLED=yes`）并启动：设置页显示「自动 / 3 秒 / 5 秒 / 10 秒」，默认自动档；切到「5 秒」帮助文案变为固定档，再切回「自动」恢复；guest 内实测安装文件 sha256 为 `D5744BED…`，与包内一致。本轮**未重跑真实设备 `--self-check`**，媒体网格/预览、交互式安装、Windows 10 与代码签名仍未验证。报告与截图见 `artifacts/windows-desktop-20261103/cr-auto-refresh-20261105/`（`report.md`、`screenshots/01-settings-auto.png`、`02-installed-hash.png`、`03-settings-fixed-5s.png`、`04-settings-auto-restored.png`）。提交前又用同一命令重建一次，产物为 `882dd587…`（**209,305,443 B**），staging 内容不变；VM 验证仍对应 `d31f8dee…`。
- 2026-11-06 安装器选项（自定义路径 + 桌面快捷方式）重建与 VM 实测：NSIS 增加目录页与附加任务页后重新执行 `package_windows_app.sh --no-build`（229 秒，exit 0），安装器更新为 **`686f0615…`（209,348,932 B）**，staging 733,848 KiB、`.pyc` 0；场景 A 交互安装到 `C:\Users\pmd\PhoneMediaCustom` 并取消桌面快捷方式（开始菜单新建、桌面旧 `.lnk` 未被重写，注册表 `InstallDir` / 带引号 `DisplayIcon` 与 `UninstallString` 正确），`Uninstall.exe /S` 后目录/快捷方式/HKCU 项全部删除；场景 B `/S` 默认安装到 `%LOCALAPPDATA%\Programs\Phone Media` 并创建 2,213 B 桌面快捷方式，卸载后主程序与快捷方式消失。未签名，未在 Windows 10 验证；**本轮已用该安装器在 VM 内重跑真实设备 `--self-check` 并通过**（ADB over TCP 隧道，协议 8，1 设备 / 100 项 / 12 缩略图、10/10 检查项、15,672 ms；安装后立即自检的首次冷启动尝试曾超时，不重装、等设备就绪后第二次通过），详见 `artifacts/windows-desktop-20261103/vm-real-device-20261106/report.md`；未覆盖重复安装/升级/更多路径组合，安装器证据见 `artifacts/windows-desktop-20261103/installer-options-20261106/`。**2026-11-06 同一安装器还通过 usbmuxd over TCP 中继（非 USB 透传）连接真实 iPhone（iPhone18,1 / iOS 27.2）完成 --self-check**：ok:true、1 设备、100 项（80 照片 + 20 视频）、12 缩略图、10/10 检查、6,783 ms、preview 1,333 ms；验证收尾时宿主 USB 已看不到该 iPhone，需重新插拔/解锁后确认。
- 2026-11-09 耗时日志重建：macOS / Windows 共用 desktop 代码加入 `performance.log` 与 `connection.log` 的启动、首次连接、首次媒体、60 秒刷新窗口统计；Tk `app.py` 同步写入 `memory.jsonl` 的启动/刷新指标。Windows 安装器重建为 `Phone Media Setup 0.1.1.exe`（**209,148,774 B**，sha256 `cd4e3a910c3b25f1aa87b6abb2eb118927e8838b1fd352ed5831a9baad5aabf6`），staging 与仓库逐字节一致（`sidecar.py` `91ff0bbc…`、`app.py` `255f00b7…`、`main.js` `e692ea63…`、JS `2428c605…`、CSS `d1e34376…`），`.pyc` 0。在 Windows 11 IoT Enterprise LTSC 2024 Arm64 VM 内静默安装（`INSTALL_EXIT=0`）并启动 60 秒采集：`performance.log` 记录 `app-ready +392ms` 到 `first-media +48169ms`，`connection.log` 记录 `sidecar ready ms=2156`、`startup first devices ms=24156`、`startup first media ms=39859`。该轮共享盘被 WPD 枚举成 `wpd#63bbe610` 假设备（QEMU HARDDISK，60 项），**不是真实手机**；未重跑真实设备 `--self-check`，60 秒 metrics 窗口未满。报告与日志见 `artifacts/manual-test/metrics-log-20261109/report.md` 与同目录 `windows-logs/`。
- 2026-12-02 发布 0.1.26 到线上更新服务（iPhone 投屏手机声音、设备列表隐藏离线设备、iPhone 投屏声音授权/异常修复、设置 → AI / MCP 支持 iPhone）：macOS dmg **157,132,799 B** sha256 `4181603b2433ea00748439206cc3fb964bc41b4dfd3240239fff0ff720296066`，Windows 安装器 **224,069,819 B** sha256 `050571e15728746eba688603e9a3afe29b7058fe1c890263329ccd8f3a85f8c3`；本机已覆盖安装 0.1.26（`app.py` `a99e4367…`、`sidecar.py` `b500d7db…`、renderer `index-BvovepSy.js` `b184e257…` / `index-BKLyism6.css` `79722c43…`、协议 20、`codesign` 通过、`.pyc` 0），并删除所有旧版本构建，只保留 0.1.26 安装包；本轮按用户要求「不用测试」，未做客户端升级 E2E / Windows VM / 真机自检。
  代码已提交并推送到 GitHub `main`（提交 `3cbb291`）。
- 2026-11-27 发布 0.1.25 到线上更新服务（投屏录屏 MP4、Windows 版 iPhone 纯 USB CoreDevice 通道、「投屏」入口不再受实验开关控制）：macOS dmg **157,098,677 B** sha256 `12945ab1a1c78e34c6e0e6eb272008bae08da1cce10c0f766e31e3edbeab8566`，Windows 安装器 **224,008,805 B** sha256 `5d99c26e6913c0c4338924a42aaabf8a2c536602d7dd840de801b6f65bced0fb`（NSIS 0.1.25.0，内置 win32 CoreDevice 运行时 55 MB / 2451 个文件）；两平台 `publishedAt` 为 `2026-11-27T09:02:16Z`（windows）/ `2026-11-27T09:02:17Z`（macOS）；接口 `currentVersion=0.1.24` 返回 0.1.25 且 size/sha256 正确、`currentVersion=0.1.25` 返回 `asset=null`、linux→400、macos&arch=x64→404、POST→405、两个 asset HEAD 200 且 Content-Length 正确。按用户「不用回归」的要求，本轮未做客户端下载覆盖 E2E、Windows VM 重装与真机 self-check；**本机安装版仍是 0.1.24，未重装 0.1.25**；仍为明文 HTTP、两平台未签名。构建中首次因打包脚本把上游合法的 0 字节 `pymobiledevice3/__init__.py` 当缺文件而失败，已改为只判存在后重建。证据 `artifacts/manual-test/publish-0125-20261127/`。
- 2026-11-26 发布 0.1.24 到线上更新服务（图片标注完成自动复制、iPhone 投屏触控板滚动 / F3 截屏 / 默认开启 USB 控制、无投屏剪贴板自动同步、投屏断开自动退出）：macOS dmg **157,074,264 B** sha256 `0cbdc2bc531f1a887f61d39c9464e803dcfd18a935124f5a65e5df6c01496695`，Windows 安装器 **210,976,156 B** sha256 `fceeb432e47e5d398f03126e75d2b5a971fb1b14780ef3e10c332ccc303a30ae`（NSIS 0.1.24.0）；两平台 `publishedAt` 为 `2026-11-26T09:54:15Z` / `2026-11-26T09:54:28Z`；接口 `currentVersion=0.1.23` 返回 0.1.24 且 size/sha256 正确、`currentVersion=0.1.24` 返回 `asset=null`、linux→400、macos&arch=x64→404、POST→405、两个 asset HEAD 200 且 Content-Length 正确。按用户要求本轮未做客户端下载覆盖 E2E 与 Windows VM 重装；仍为明文 HTTP、两平台未签名。证据 `artifacts/manual-test/publish-0124-20261126/`。
- 2026-11-23 发布 0.1.23 到线上更新服务（修复「点开图片详情后媒体列表刷新变慢」：预览不再把刷新间隔放慢到 7 秒）：macOS dmg **157,089,430 B** sha256 `89db1a47a3dc2a02474acebd81e6063511df9b2a34d0642772a99163835fe966`，Windows 安装器 **210,946,276 B** sha256 `b2f8aa10c700af62d53f8a02215e886eaa07d1640719e4bf48cdcff4cba41639`（NSIS 0.1.23.0）；两平台 `publishedAt` 均为 `2026-11-23T03:23:32Z`。接口两平台 `currentVersion=0.1.22` 返回 0.1.23 且 size/sha256 与产物一致、`currentVersion=0.1.23` 返回 `asset=null`、linux→400、POST→405，两个 asset 真实下载 sha256 一致；本机安装版 0.1.22 检查到 0.1.23 并「下载并安装」，6.0 秒下载校验通过后自动退出、覆盖安装并重开 0.1.23（安装版与 build/仓库逐字节一致、`codesign` 通过、`.pyc` 0）。**本机限制**：Clash 为 GLOBAL 模式，系统代理会把内网域名按公网 DNS 解析返回 404，客户端 E2E 用 Chromium `--no-proxy-server` 直连生产服务，服务端 `[update-access]` 日志确认请求到达并 200。本次还恢复了新主机 `10.89.36.28` 上被覆盖丢失的 update 路由。证据 `artifacts/manual-test/update-push-20261123/`。
- 2026-11-12 发布 0.1.16 到线上更新服务（投屏性能日志 `mirror.log` + 投屏页 Dock 清理）：macOS dmg **156,797,739 B** sha256 `1f29bd8a…`，Windows 安装器 **210,788,966 B** sha256 `8f2b7f12…`（NSIS 0.1.16.0）；两平台包内 renderer/Python 与仓库逐字节一致（`index-BRW6MIWk.js` `9f8fcfd2…`、`index-B6jD6htY.css` `94b1da81…`、`main.js` `6e467ea7…`、`mirror.py` `4d7428e6…`、协议 14）。发布 `publishedAt` 为 `2026-11-12T14:16:08Z`（Windows）/ `2026-11-12T14:16:17Z`（macOS），`currentVersion=0.1.15` 两平台均返回 0.1.16 且 size/sha256 正确、`currentVersion=0.1.16` 返回 `asset=null`，直链下载校验一致；从该 dmg 覆盖安装的安装版在设置页检查更新显示「已是最新版本 v0.1.16。」。**限制**：未做 0.1.15 下载覆盖 E2E、Windows 安装器未在 VM 重装、未签名、明文 HTTP。证据 `artifacts/manual-test/publish-0116-20261112/report.md`。

- 2026-11-12 发布 0.1.15 到线上更新服务（投屏详细日志、投屏窗口改版、设置页让开窗口按钮、Dock 内投屏开关）：macOS dmg **156,782,525 B** sha256 `36d7f7f4…`，Windows 安装器 **210,704,573 B** sha256 `026af1bb…`（NSIS 0.1.15.0）；两端包内 renderer/Python 与仓库逐字节一致（`index-BKtB29LN.js` `abd85ac3…`、`index-DSR1hhiG.css` `d0149313…`、`sidecar.py` `24d0bcbf…`、`mirror.py` `7cee1759…`，协议 14）。发布 `publishedAt` 为 `2026-11-12T07:26:46Z`（Windows）/ `2026-11-12T07:26:59Z`（macOS），`currentVersion=0.1.13` 两平台均返回 0.1.15 且 size/sha256 正确、`currentVersion=0.1.15` 返回 `asset=null`，直链下载校验一致；安装版 0.1.15 在设置页检查更新显示「已是最新版本 v0.1.15。」。**限制**：未重跑旧版本下载覆盖安装、未在 Windows VM 重装本轮安装器、未签名、明文 HTTP。证据 `artifacts/manual-test/publish-0115-20261112/report.md`。

- 2026-11-10 推送 0.1.2 更新：桌面端版本升到 0.1.2（`npm version 0.1.2`），renderer 仍为 `index-0KL9eR5T.js` `2428c605…` / `index-Bp2pWvsH.css` `d1e34376…`，`app.py` `255f00b7…`、`sidecar.py` `91ff0bbc…`；macOS dmg **129,518,154 B** sha256 `e430be21…`，Windows 安装器 **209,137,618 B** sha256 `82cff1e0…`（NSIS 0.1.2.0）。两个产物已发布到线上更新服务（windows/x64 `publishedAt=2026-11-10T02:50:23Z`、macos/arm64 `2026-11-10T02:50:43Z`，release notes「新增应用图标与顶栏品牌图标；补充启动、刷新、连接耗时日志。」），`currentVersion=0.1.1` 时均返回 0.1.2 且 size/sha256 正确，`currentVersion=0.1.2` 时 `asset=null`，两个 asset 直链下载的大小与 sha256 与清单一致。macOS 安装版 0.1.1 在设置页真实检查到 v0.1.2 并显示更新说明，安装后 0.1.2 显示「已是最新版本 v0.1.2。」；Windows 安装器在 Windows 11 Arm64 VM 内静默安装（`INSTALL_EXIT=0`、`INSTALLED=yes`）、启动后设置页显示「当前版本 v0.1.2」。**限制**：两平台仍未签名，更新通道仍是明文 HTTP；Windows 未在新安装器上重跑真实设备 `--self-check`，也未跑 Windows 客户端更新下载链路。报告与截图见 `artifacts/manual-test/update-push-20261110/`。
- 2026-11-10 发布 0.1.6 到线上更新服务：macOS dmg **129,574,119 B** sha256 `37e4d6d4…`，Windows 安装器 **209,177,794 B** sha256 `4d3a79f4…`，`publishedAt` 为 `2026-11-10T07:30:06Z`（Windows）与 `2026-11-10T07:30:12Z`（macOS），release notes 为「修复 Windows 自动覆盖安装：下载后静默覆盖并自动重启；新增媒体刷新间隔自动档；补充启动、刷新、连接耗时日志。」。两平台 `currentVersion=0.1.5` 均返回 0.1.6，`currentVersion=0.1.6` 返回 `asset=null`，直链下载的 size/sha256 与清单一致；安装版 0.1.6 检查更新显示「已是最新版本 v0.1.6。」。证据 `artifacts/manual-test/publish-016-20261110/`。
- 2026-11-10 发布 0.1.8 到线上更新服务：macOS `Phone-Media-0.1.8-arm64.dmg` **129,584,961 B** sha256 `1d6f81d295e82495c22812a5c099cbe3dac536311becc5fb4dc7005ffc53cf31`，Windows `Phone Media Setup 0.1.8.exe` **209,120,746 B** sha256 `77af144a621270d4c9c0aa40c6b6845706ca6c214b19f3336fb93d2a96d0139c`（NSIS 0.1.8.0）；release notes「修复 Windows 端 iPhone（WPD）首次启动媒体列表要等数分钟：新增本地列表缓存首屏，启动先展示上次结果，再在后台核对最新媒体。」，两平台 `publishedAt` 均为 `2026-11-10T09:34:13Z`；接口两平台 `currentVersion=0.1.7` 返回 0.1.8 且 size/sha256 与产物一致、`currentVersion=0.1.8` 返回 `asset=null`；0.1.7 安装版显示「发现新版本 v0.1.8（当前 v0.1.7）」与更新说明，0.1.8 安装版显示「已是最新版本 v0.1.8。」。证据 `artifacts/manual-test/publish-018-20261110/`。

- 2026-11-10 对 0.1.8 的 WPD 冷启动磁盘缓存做 CR 并修复设备切换竞态（0.1.9，已发布 2026-11-10T10:35:14Z）：`sidecar._bootstrap_media_cache()` 读盘前取设备 epoch、读盘后复核 active key、写缓存前复核 epoch；新增 3 项回归用例。压力实验（4 线程每 4ms 切换）0.1.8 525,430 次响应 30,604 次跨设备错配 → 修复版 508,749 次 0 错配；`desktop/tests` 308 OK (skipped=3)、根 tests 146 OK (skipped=17)、typecheck rc=0、renderer 59/59。0.1.9：macOS `Phone-Media-0.1.9-arm64.dmg` 129,585,225 B sha256 `a499229d…`；Windows `Phone Media Setup 0.1.9.exe` 209,067,386 B sha256 `ea24d9a0…`（VM 静默安装/启动、设置页 v0.1.9）。独立静态复核 `artifacts/static-review/wpd-cache-20261110/report.md` 对修复版 PASS（P2=0、P3=9）；Lead 报告 `artifacts/static-review/wpd-cache-20261110-lead/report.md`。已发布并完成 0.1.8→0.1.9 客户端验收（证据 `artifacts/manual-test/publish-019-20261110/report.md`），未 git 提交。
- 2026-11-10 新增 Windows「iPhone 连接通道」设置（0.1.10，协议 10，已发布）：`AutoMediaProvider` 支持 `auto` / `wpd` / `afc` 三种优先级并新增 `set_iphone_channel()`；`auto` 保持历史 AFC 优先（Tk 不传偏好，行为不变），Windows sidecar 建好 Provider 后默认 `wpd`，渲染层再用偏好覆盖。`wpd` 模式先枚举 WPD，只有枚举结果里认出 Apple 设备才不回落 AFC（避免把 U 盘/共享盘当真机），并把 Apple 设备排在前面但保留 helper 原始序号；`afc` 模式先 AFC，空结果再 WPD。设置页只在 Windows 显示该行（默认 WPD，可切 AFC，约 2 秒生效），macOS 不显示也不调用。测试：`test:renderer` **60/60**（偏好新增通道用例）、根 `tests` **155 OK (skipped=17)**（新增 `tests/test_iphone_channel.py` 10 项）、`desktop/tests` **311 OK (skipped=3)**（sidecar 新增 3 项）、`npm run typecheck` rc=0。构建：`index-DUF2i8Mb.js` 330,819 B sha256 `706d73d1bf771938bfdfacf21eddc9f27f58e8d9506a69b9047d5a97c1c8b3b6`、CSS 未变；`app.py` `a19bbfa9…`、`sidecar.py` `87efbf0e…`（仓库与安装版逐字节一致）、`codesign` 通过、`.pyc` 0。macOS 安装版 CDP 探针：协议 10、`appVersion 0.1.10`、设置页无通道行、`window.desktop.setIphoneChannel("afc")` 返回成功、异常 0（无真实手机在线）。Windows 安装器 `Phone Media Setup 0.1.10.exe` **209,171,454 B** sha256 `c736b56ad8761df9484be8b6dce1d8fa7b0d6129db4e36d27ba87f6fa5f08623`（NSIS 0.1.10.0），VM 静默安装后设置页出现「iPhone 连接通道」行且默认 WPD，点 AFC 立即选中，关闭并重启应用后仍为 AFC（截图 `vm/01`–`03`）。**限制**：WPD 真机读取与实际通道切换效果未在真实 iPhone 上验证（VM 无 USB 透传）；设置行只在 Windows 显示；安装器未签名；0.1.10 已于 2026-11-10 发布到线上更新服务（windows/x64 `2026-11-10T11:51:11Z`、macos/arm64 `2026-11-10T11:51:19Z`），接口 0.1.9→0.1.10 返回正确 size/sha256、0.1.10 返回 `asset=null`，两个直链下载校验一致，macOS 0.1.9 客户端检出 0.1.10、0.1.10 显示已最新。证据 `artifacts/manual-test/iphone-channel-20261110/` 与 `artifacts/manual-test/publish-0110-20261110/`。未 git 提交。
- 2026-11-10 发布 0.1.7 到线上更新服务：macOS `Phone-Media-0.1.7-arm64.dmg` **129,574,376 B** sha256 `9e354a32…`，Windows `Phone Media Setup 0.1.7.exe` **209,035,667 B** sha256 `e59afbe1…`（NSIS 0.1.7.0）；release notes「修复 Windows 端 iPhone（WPD）媒体列表加载慢与超时：无变更指纹的通道复用缓存，不再每轮触发整库扫描。」，`publishedAt` 为 `2026-11-10T08:33:45Z`（Windows）与 `2026-11-10T08:33:46Z`（macOS）。两平台 `currentVersion=0.1.6` 均返回 0.1.7 且 size/sha256 与产物一致，`currentVersion=0.1.7` 返回 `asset=null`，直链下载的 size/sha256 与清单一致；0.1.6 安装版检查更新显示「发现新版本 v0.1.7（当前 v0.1.6）」与更新说明，安装版 0.1.7 显示「已是最新版本 v0.1.7。」。证据 `artifacts/manual-test/publish-017-20261110/`（report.md、api、downloads、results、screenshots、harness）。
- 2026-11-10 覆盖安装 E2E（Windows 0.1.5→0.1.6）：把 Windows 自动覆盖安装从 PowerShell 脚本改为 `cmd.exe` 脚本 + `wscript` 隐藏启动器（`ready` 文件握手；固定等待约 11 秒 → `taskkill` 兜底 → 安装器 `/S` 静默安装 → 重启应用；20 秒未就绪则回退手动安装）。Windows 安装器 **209,177,794 B** sha256 `4d3a79f4e63ceca5cf79f8f4541922cddc9e290fea22f447af44f92bbe89fa3e`（NSIS 0.1.6.0）；在 Windows 11 IoT Enterprise LTSC 2024 Arm64 VM 内，0.1.5 检查到 0.1.6、点击「下载并安装」后应用自动退出、**没有交互向导残留**、约 45 秒后自动重开并显示「当前版本 v0.1.6」。`npm run typecheck` 通过、渲染层测试 **59/59**。macOS 安装版同步升到 0.1.6。限制：未取到 Windows `update.log`（日志目录名与预期不一致，控制台 OCR 受限），以版本号与自动重启为功能证据；最新 0.1.6 安装器未重跑真实设备 `--self-check`；更新通道仍为明文 HTTP、两平台仍未签名。报告见 `artifacts/manual-test/overwrite-install-20261110/report.md` §7，截图在同目录 `windows-cmd-vbs/screenshots/`。
- Windows 版已知限制：**Windows 真机连接是 TCP 中继（Android 用 ADB over TCP、iPhone 用 usbmuxd over TCP），不是 USB 透传**；已用真实 Android 完成 self-check（2026-11-06 安装器：1 设备 / 100 项 / 12 缩略图；11-03 旧包为 8 缩略图；预览与剪贴板全通过），但投屏、镜像控制、APK 安装与自动化脚本未在 Windows 真机逐项验证；WPD 助手已随安装器提供并在 VM 内通过 `version` 冒烟，但未在真实 iPhone 上验证 WPD 媒体读取；**WPD 会把 USB 大容量存储识别成设备（未修）**，真实用户插入 U 盘/移动硬盘时可能看到非手机设备；未安装 Apple Devices 时 `idevice_id -l` 每次约 5 秒才失败，设备轮询约 6.4–7.9 秒一次；交互式安装向导已在 Windows VM 验证（自定义路径 + 取消桌面快捷方式，见 2026-11-06 条目），但重复安装/升级/更多非默认路径组合未验证；未验证单实例、开机自启、自动更新与代码签名/SmartScreen；未在 Windows 10 22H2 验证。iPhone 有线投屏依赖 macOS AVFoundation，Windows 版会返回明确中文错误；设置页与实验功能开关已在 Windows VM 操作验证（默认关闭、开启后入口出现、重启持久化）；2026-11-10 的 0.1.10 又在 VM 内验证新增「iPhone 连接通道」行：默认 WPD、点 AFC 立即选中、重启应用后仍是 AFC（VM 无 iPhone USB 透传，实际通道效果与 WPD 真机读取未验证），2026-11-06 安装器已重跑真实设备 `--self-check` 并通过（TCP 隧道），刷新间隔自动档已在 Windows 设置页验证（默认自动、可切「5 秒」再切回），但固定档请求节奏、网格密度、视频默认静音未在 Windows 逐项操作。 iPhone 已通过 usbmuxd over TCP 中继完成 self-check（1 设备 / 100 项 / 12 缩略图、10/10），但验证收尾时宿主 USB 已看不到该 iPhone，需重新插拔/解锁后确认。**2026-11-10 已用 0.1.5→0.1.6 在 Windows 11 Arm64 VM 端到端验证 Windows 客户端的检查更新、下载、自动退出、静默覆盖安装与自动重启；最新 0.1.6 安装器未重跑真实设备 self-check，Windows 客户端更新也未在 Windows 10 或签名/联网受限环境验证。** 0.1.2 安装器当时只做了 VM 静默安装/启动/设置页版本验证。Windows 安装包 0.1.11 起内置 hdc（3.1.0b，`resources/hdc`），打包脚本因此要求提供 hdc 目录；macOS 包同样内置 hdc（3.2.0b）。0.1.12 起 Windows 安装包还内置 Apple USB 538.0.0.0 驱动原始包（`resources/apple-usb-driver`），设置页只展示路径、由用户手动管理员运行安装脚本；**驱动安装本身、Apple 设备枚举与 iOS 连接效果未在 Windows VM 验证**（VM 无 iPhone USB 透传），驱动包也未在 Windows 10 或未签名环境下重新验签。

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

### 已验证（2026-11-10，内置 Apple USB 驱动包 + 设置页路径展示：macOS 安装版 0.1.12 与 Windows VM 0.1.12）

- 需求：把 Apple USB 驱动原始包放进安装包，设置页只展示该目录路径，由用户自己手动安装；应用不自动安装、不弹 UAC、不写注册表。
- 实现（桌面端 5 个文件 + 打包脚本）：`src/shared/contract.ts` 的 `EnvironmentInfo` 新增 `appleUsbDriverPath: string | null`；`src/electron/main.ts` 新增 `resolveAppleUsbDriverPath()`（`app.isPackaged` 才返回，路径为 `path.join(process.resourcesPath, "apple-usb-driver")`，目录不存在返回 `null`），并加入 `buildEnvironmentInfo()`；`src/renderer/settings/SettingsPage.tsx` 只在 `environment.platform === "win32"` 时渲染「Apple USB 驱动包」一行，路径用 `<code class="settings-driver-path">` 展示（`user-select: all`，可点击全选），下面提示复制到资源管理器地址栏，路径为 `null` 时显示「未找到内置驱动包（仅安装版提供）」；`styles/app.css` 新增 `.settings-field-driver` 与 `.settings-driver-path`；`scripts/package_windows_app.sh` 新增 `--apple-usb-driver-dir`（默认 `dist/windows/apple-usb-driver-x64-538.0.0.0`，也可 `PHONE_MEDIA_APPLE_USB_DRIVER_DIR`），组装前按 `packaging/windows/apple-usb-driver/driver-manifest.json` 逐文件校验 size + SHA-256（失败直接中止），组装时复制到 `resources/apple-usb-driver/`（`driver/` 五个文件 + `driver-manifest.json`、`使用说明.txt`、`安装USB驱动.cmd`、`检查USB驱动包.cmd`、`install.ps1`），并对这 10 个文件做 `check_required`。
- 驱动来源：538.0.0.0 x64，2026-09-11 用 `pnputil /export-driver oem42.inf` 导出，CAT 签名为 Microsoft Windows Hardware Compatibility Publisher；`appleusb.inf` `71ef7dbe…`、`AppleUSB.cat` `775e4329…`、`AppleLowerFilter.sys` `ac3469ac…`、`AppleKmdfFilter.sys` `72fe475d…`、`AppleUsbFilter.dll` `17fa26ea…`。staging 内五个文件与仓库 `dist/windows/apple-usb-driver-x64-538.0.0.0/driver/` 逐字节一致。
- 测试：`npx tsc -p tsconfig.json --noEmit && npx tsc -p tsconfig.electron.json --noEmit` rc=0、`npm run test:renderer` **60/60**、`npm run build` 成功；`bash -n scripts/package_windows_app.sh` 通过。
- macOS 安装版 0.1.12：`dist/assets/index-BCUSeziS.js` 331.78 kB sha256 `c4298efd98d4111adb19654d437f75a47ee0284ac9a1496c08c7e7c347d24f5f`（与仓库 `dist` 逐字节一致）、`index-CNB_Nlr4.css` 68.69 kB、`app.py` `7674a398…`、`sidecar.py` `87efbf0e…`、`codesign --verify --deep --strict` 通过、`.pyc` 0；旧 0.1.11 备份 `/tmp/Phone Media-0.1.11-before-0112-20261110.app`。macOS 不显示驱动行（`platform === "win32"` 才渲染），安装包里也没有 `resources/apple-usb-driver`。
- Windows 安装器 `Phone Media Setup 0.1.12.exe`：**210,578,538 B** sha256 **`3898c53e59724773ed5df40f5ba996850ada174c03ad6ed7653faa1d26d20120`**（NSIS 0.1.12.0，构建 333 秒，staging 722M / 739,392 KiB，`.pyc` 0）。在 Windows 11 IoT Enterprise LTSC 2024 Arm64（QEMU/HVF，build 26100.1742）VM 内静默安装：`COPY_EXIT=0`、`INSTALL_EXIT=0`，guest 内 `resources\apple-usb-driver\` 含 `driver\` 五个文件与四个脚本/说明，`appleusb.inf` 的 `certutil` SHA-256 = `71ef7dbe…`（与仓库一致）。
- Windows 运行态：无共享盘启动安装版后打开设置页，「Apple USB 驱动包」行完整可见，路径框显示 `C:\Users\pmd\AppData\Local\Programs\Phone Media\resources\apple-usb-driver`，下方提示可见，版本 `v0.1.12`；截取 `vm/01-settings-driver-row.png`、`vm/02-app-launched-0112.png`、`vm/03-driver-row-crop.png`（裁剪放大复核路径文字）。
- 限制：VM 内没有 iPhone USB 透传，**没有在 Windows 上真的执行驱动安装、也没有验证 Apple 设备枚举/iOS 连接效果**；驱动包未在 Windows 10 与未签名安装器下重新验签；macOS 端只是普通重新打包安装（驱动行按设计不显示）。证据 `artifacts/manual-test/apple-usb-driver-20261110/`。**0.1.12 已于 2026-11-11 发布到线上更新服务**（windows/x64 `2026-11-11T02:14:35Z`、macos/arm64 `2026-11-11T02:14:36Z`）：macOS dmg `132,070,019 B` sha256 `f4c48d36…`，Windows 安装器沿用上面 `210,578,538 B` / `3898c53e…`；接口 0.1.11→0.1.12 返回正确 asset、0.1.12 返回 `asset=null`，两个直链下载 size/sha256 与清单一致；macOS 0.1.11 客户端检出「发现新版本 v0.1.12（当前 v0.1.11），发布于 2026/11/11。」、0.1.12 客户端显示「已是最新版本 v0.1.12。」（未点「下载并安装」）。证据 `artifacts/manual-test/publish-0112-20261111/`，发布记录见 `docs/update-release-runbook.md` §13。未 git 提交。

### 已验证（2026-11-10，hdc 内置 + 幻影鸿蒙设备修复：macOS 安装版 0.1.11 与 Windows VM 0.1.11）

- 需求（用户 m21755「先内置hdc」）：把 HarmonyOS 的 `hdc` 内置进桌面端安装包，避免用户再装 DevEco Studio；明确**不内置 Apple USB 驱动**。
- 打包：`scripts/package_macos_app.sh` 新增 `--hdc-dir` / `PHONE_MEDIA_HDC_DIR`（不传时自动探测 DevEco Studio toolchains），把 `hdc`、`libusb_shared.dylib` 与 `NOTICE.txt` 复制到 `Contents/Resources/hdc/`，并校验可执行文件架构；`scripts/package_windows_app.sh` 新增 `--hdc-dir`（默认 `artifacts/toolchains/hdc-windows`），把 `hdc.exe` 与同目录 DLL/NOTICE 复制到 `resources/hdc/` 并对 PE 做断言，目录缺失时直接失败并提示来源。`app.py` 的 `HarmonyMediaProvider._find_hdc()` 本来就会先查「应用目录/hdc/<hdc>」，查找顺序未改。
- Windows 侧 hdc 取自 OpenHarmony 5.0.0 SDK 的 `toolchains-windows-x64-5.0.0.71-Release.zip`（`hdc.exe` 4,664,320 B `10eb3023…`、`libusb_shared.dll` 196,608 B `7c526136…`、`NOTICE.txt` `69ab1275…`），放在被 git 忽略的 `artifacts/toolchains/hdc-windows/`。
- 回归（内置 hdc 后才暴露）：Windows VM 无任何手机时主窗出现一张 HARMONYOS 卡片，标题是 hdc 报错文本、媒体读取失败（`鸿蒙媒体库查询失败：[Fail]…`）。根因是无设备时 Windows 版 `hdc list targets -v` 输出两行 `[Empty]` 与缩进的 `hdc`（certutil 原始字节 `5b 45 6d 70 74 79 5d 0d 0a 09 68 64 63 0d 0a`），旧 `_parse_devices()` 只跳过 `[` 开头的行，把单 token 的 `hdc` 当成一台 connected 设备；`_read_device_property()` 又把 hdc 写到 stdout 的报错文本当成型号，经 `self.name = market_name or device.name or "HarmonyOS 设备"` 变成卡片标题。修复只改 `app.py`：`_parse_devices()` 增加 `noise_markers` 与 `noise_identifiers`，单列输出要求标识含数字或 `:`；`_read_device_property()` 对空值、超长值与报错文本返回空串。新增 `tests/test_harmony_device_parse.py` 9 项。
- 测试：`python3 -m py_compile app.py desktop/python/sidecar.py` 通过、根 `tests` **164 OK (skipped=17)**、`desktop/tests` **324 OK (skipped=2)**；渲染层本轮未改，沿用 0.1.10 的 `index-DUF2i8Mb.js` / `index-Bp2pWvsH.css`。
- macOS 安装版 0.1.11：`Contents/Resources/app.py` `7674a398…`、`Contents/Resources/hdc/hdc` `f32ffc6c…`（6,099,568 B，`hdc -v` = `Ver: 3.2.0b`，`hdc list targets` = `[Empty]` rc 0），`codesign --verify --deep --strict` 通过、`.pyc` 0。用干净环境（`env -u PHONE_MEDIA_HDC -u HARMONYOS_SDK_HOME -u OHOS_SDK_HOME`）确认 `_find_hdc()` 解析到安装包内的 hdc，不依赖 PATH 上的 DevEco。旧 0.1.10 备份 `/tmp/Phone Media-0.1.10-before-0111-20261110.app`。
- Windows 安装器 `Phone Media Setup 0.1.11.exe`：**210,472,714 B** sha256 **`82292833aaeaa5e07bfca219344e5d41c8b527cf757a4b1ccd12b8e3fa97d2eb`**（NSIS 0.1.11.0，staging `resources/app.py` 同为 `7674a398…`、`resources/hdc/` 三个文件、`.pyc` 0）。在 Windows 11 IoT Enterprise LTSC 2024 Arm64（QEMU/HVF，build 26100.1742）VM 内静默安装（`COPY_EXIT=0`、`INSTALL_EXIT=0`，guest 内 `resources/app.py` SHA256 = `7674a398…`）后无共享盘启动：幻影卡片消失，10 秒后仍显示「还没有连接手机」与 `// No device`；`hdc.exe -v` = `Ver: 3.1.0b`、`hdc list targets` = `[Empty]`、`_find_hdc()` 解析为 `C:\Users\pmd\AppData\Local\Programs\Phone Media\resources\hdc\hdc.exe`。
- 限制：VM 内没有真实鸿蒙手机，内置 hdc 未在真机读取媒体；Windows 内置 hdc 为 3.1.0b、macOS 为 3.2.0b；`package_windows_app.sh` 现在必须提供 hdc 目录才能打包；两端安装包仍未签名；0.1.11 未发布到线上更新服务。
- 证据：`artifacts/manual-test/hdc-bundled-20261110/`（`report.md`、`vm/01-before-fix-phantom-harmony-card.png`、`vm/02-hdc-empty-banner-certutil.png`、`vm/03-fixed-initial-no-phantom.png`、`vm/04-fixed-settled-no-device.png`、`vm/install0111b.log`）。

### 已验证（2026-11-09，macOS 安装版 0.1.0 → 0.1.1：真实更新服务端到端）

- 线上入口 `http://hanshousang-hss.test.net/update/desktop/latest`（与设置页文案后端同 origin）；本机 shell 的 `curl` 需 `--noproxy '*'`，系统代理本身关闭，Electron 主进程直连内网地址。
- 线上清单返回 200 + `Cache-Control: no-store`，`latestVersion=0.1.1`、`releaseNotes`「修复设备切换后的媒体列表刷新问题。」，asset 为 `macos/arm64`、`kind=dmg`、`size=130774941`、`sha256=e3dd0820…`；直链 `HEAD` 的 `Content-Length` 与大小一致。
- 安装版 0.1.0 真实流程：设置页检查到 v0.1.1 → 下载 `Phone-Media-0.1.1-arm64.dmg` → 精确 130,774,941 字节、SHA-256 与清单一致、无 `.part` 残留 → `shell.openPath` 挂载 DMG → 安装为 0.1.1 → 设置页显示「v0.1.1 · Electron 45.0.0 · 协议 9」→ 再次检查「已是最新版本 v0.1.1。」且不再显示下载按钮。
- 安装后 `CFBundleShortVersionString=0.1.1`、`codesign --verify --deep --strict` 通过、`.pyc` 0；renderer 仍为 `index-Dt41tPxh.js`（`eb6d89b0…`）、`app.py` `c83e91ef…`、`sidecar.py` `d44685b4…`。干净实例主进程 91492 / sidecar 91506，无调试端口；真实 Android `d490e50d` 在线、100 项媒体。
- 断言：升级前 `results/e2e.json` 15/15、升级后 `results/after-upgrade.json` 8/8，`Runtime.exceptionThrown` 均为 0。说明：更新请求由主进程 `net.fetch` 发出，渲染层 CDP 的 Network 域看不到；以下载文件的精确大小与 SHA-256 作为等价证据。
- 限制：macOS 包仍 ad-hoc 签名、`spctl` 拒绝，未走 Gatekeeper 正常双击与公证；更新通道仍是明文 HTTP，SHA 只证明完整性；Windows 客户端端到端、断网/限流/维护/磁盘不足等异常路径未测。
- 证据：`artifacts/manual-test/update-e2e-20261109/`（`report.md`、`harness/e2e.mjs`、`harness/after-upgrade.mjs`、`results/e2e.json`、`results/after-upgrade.json`、`screenshots/01-update-available.png`、`02-update-ready.png`、`03-after-upgrade-latest.png`）。

### 已验证（2026-11-09，macOS 安装版 + 真实 Android：软件更新本地 mock）

- 构建与测试：`npm run typecheck` rc=0；`npm run test:renderer` **52/52**（粘贴 11 + 偏好 11 + 轮询策略 4 + 域名 7 + 诊断脱敏 5 + 更新 14）；`python3 -m unittest discover -s desktop/tests` **306 OK (skipped=2)**；`npm run build` 通过，`dist/assets/index-Dt41tPxh.js` 329.93 kB / sha256 `eb6d89b0…`、`index-CXIgAt76.css` 68.18 kB / sha256 `f8cf7fc0…`、`index.html` 0.72 kB；
- 安装：仓库 `dist` 与安装版逐字节一致（JS `index-Dt41tPxh.js`、CSS `index-CXIgAt76.css`），`app.py` `c83e91ef…`、`sidecar.py` `d44685b4…`（协议 9），`codesign --verify --deep --strict` 通过、安装包 `.pyc` 0；
- 本地 mock 后端端到端 **21/21 PASS**（`127.0.0.1`，只接本机 mock，不请求生产域名）：清单请求参数 `platform=macos&arch=arm64&currentVersion=0.1.0&channel=stable`；发现 `v0.1.1` 后显示版本号与更新说明；坏 SHA 下载提示「更新包校验失败，已删除下载文件。」且不留 `.part`/目标文件；正常下载 16,745 B、sha256 `0f2422a2…` 一致、无残留；`shell.openPath` 实际把 mock `.dmg` 挂载到 `/Volumes/PMDUpdateTest`；全程 `Runtime.exceptionThrown` 0；
- 布局修复：设置页加入「软件更新」后，`.settings-body` 作为 flex 子项无法收缩导致内容被 footer 覆盖、更新说明滚不到；改为 `flex: 1 1 auto; min-height: 0; overflow: auto; overscroll-behavior: contain`。安装版实测面板 560×760、body 595（scrollHeight 771）、footer 54 固定在底部，内容可滚动；
- 设置页（安装版 CDP）：默认域名 `http://hanshousang-hss.test.net`、软件更新组显示当前版本与「检查更新」、版本行 `v0.1.0 · Electron 45.0.0 · 协议 9`；真实 Android `d490e50d` 在线，100 项媒体、`lastError=null`、异常 0；
- 安全边界：更新清单与安装包 SHA 走同一条默认明文 HTTP 通道，SHA 只证明完整性、不证明来源；macOS 安装包仍 ad-hoc 签名、Windows 未签名。正式对外分发前必须改为 HTTPS 并补代码签名/公证，客户端也应校验安装包签名。
- 独立静态复核 CONDITIONAL PASS（P0/P1=0、P2=1 即上述发布安全边界、P3=8）：独立重跑 typecheck rc=0、renderer 52/52、desktop/tests 306 OK (skipped=2)、py_compile；仓库/安装版 JS/CSS 与 Python 哈希逐字节一致、协议 9、38 IPC、codesign 通过、`.pyc` 0；判别实验（字符串版本比较、去掉大小上限、允许缺包、允许 ftp）各被 1 项测试抓到。报告 `artifacts/static-review/update-20261109/report.md`（sha256 `a5b9c537…`）。P3 记录：IPC 无 sender 校验、主进程下载无单测、无 cache no-store、无取消/旧目录清理、忽略 bytesWritten、无魔数校验、解析器比文档宽松、重定向 URL 未复查账号密码。
- 证据：`artifacts/manual-test/update-20261109/`（`report.md`、`harness/pmd_update_probe.mjs`、`results/update-integration.json`、`screenshots/01-update-available.png`、`02-update-sha-error.png`、`03-update-ready.png`、`installed/probe.mjs`、`installed/settings-installed.png`）。本轮只与本机 mock 联调，不代表真实更新服务、真实发布包或代码签名/公证已验证。

### 已验证（2026-11-06，macOS 安装版 + 真实 Android：后端域名与诊断日志）

- 构建与测试：`npm run typecheck` rc=0；`npm run test:renderer` **36/36**（粘贴 11 + 偏好 10 + 轮询策略 4 + 域名 6 + 诊断脱敏 5）；`python3 -m unittest discover -s desktop/tests` **301 OK (skipped=2)**；`npm run build` 通过，`dist/assets/index-D2zwXzqe.js` 326.41 kB / sha256 `6a871859…`、`index-BtWZAFrx.css` 67.03 kB / sha256 `6fd3470d…`、`index.html` 0.72 kB；
- 安装：仓库 `dist` 与安装版逐字节一致（JS `index-D2zwXzqe.js`、CSS `index-BtWZAFrx.css`），`app.py` `2403eb88…`、`sidecar.py` `d0f232f3…`（协议 8），`codesign --verify --deep --strict` 通过、安装包 `.pyc` 0；
- 本机回环后端（`harness/local_backend.py`，`127.0.0.1:18123`，只记录请求，不接生产环境）实测 12/12：设置页默认显示原默认域名；改成 `http://127.0.0.1:18123` 后偏好持久化为该值、无校验错误；真实 Android `a1b2c3d4`（Xiaomi 14）在线时「获取」经 `GET /msg/a1b2c3d4` 返回本地文案并复制剪贴板，「发送」经 `POST /msg/a1b2c3d4` 提交 `{"message":"设置域名后的发送测试"}` 且输入框保留原文；「上传日志」经 `POST /logs` 上传 **10,304 B**，界面显示「已上传 10.1 KB 诊断日志」；「恢复默认设置」把域名写回默认值；全程 `Runtime.exceptionThrown` 0；
- 上传体复核：`schema: 1`，仅含 `sidecar.log`（8,514 B）与 `connection.log`（1,153 B），不含真实 Android 序列号、iPhone UDID、鸿蒙序列号、设备名或 `Screenshot_2026…` 媒体文件名；
- 证据：`artifacts/manual-test/settings-api-logs-20261106/`（`harness/cdp_verify.mjs`、`harness/local_backend.py`、`results/cdp-verify.json`、`harness/results/logs-upload.json`、`screenshots/01-settings-domain.png`、`02-logs-uploaded.png`、`logs/`）。本轮对回环后端验证的是请求路径、请求体、设置持久化与脱敏，不代表生产域名或真实日志服务器已联调。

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
- 后端域名与日志上传只在 macOS 安装版 + 真实 Android 上、对本机回环后端（`127.0.0.1:18123`）验证，未连接真实生产后端；域名只支持 http/https origin，不支持自定义路径、鉴权头或代理；上传日志未做限速/重试/断点续传，也未在日志体积接近 2 MiB 时做真机演练；Tk 主应用未同步这两项能力。


## 刷新与缓存策略（2026-10-25 优化）

- 渲染层统一调度：窗口可见时设备固定 2 秒；媒体默认自动档（按距上次列表变化的空闲时长 3 → 5 → 10 秒：<15 秒 3 秒、15–60 秒 5 秒、≥60 秒 10 秒），也可在设置页固定为 3/5/10 秒；预览打开不改变刷新节奏；窗口隐藏（macOS 下为最小化或全遮挡，按 `document.hidden` 判定）时**完全停止**轮询，`visibilitychange` / `window.focus` 回来后立即补刷并做 1 秒节流；同一轮询同一时刻只允许一个在飞请求，避免慢查询叠加。
- 失败退避：设备 2/4/8/16 秒、媒体 3/6/12/24/30 秒，任一成功即重置；单轮失败不会中断后续刷新。
- 列表去重：媒体列表逐项比较（id / 文件名 / 类型 / 创建时间 / 大小 / 宽高 / 时长），完全一致时不再 `setMedia`，不重建卡片、不重选第一项；因此再次单击取消单选后不会被下一轮轮询自动重选。设备切换、首次加载、增删项仍会完整更新。
- sidecar 列表缓存：以「设备 key + 媒体目录 mtime 指纹」为缓存键复用完整 100 项列表。指纹一致且距上一次全量查询不足 15 秒时复用缓存；满 15 秒即使指纹未变也后台完整核对，以兜住未跟踪目录或只改元数据的变化。切换设备立即失效。WPD、非 macOS AFC 及探测失败时指纹为 `None`，按设备 key 复用上一次列表，仍受 15 秒兜底约束；不能把 `None` 当成「无缓存」而每轮整库扫描。
- macOS iPhone（2026-11-17，0.1.19 已本地安装并发布线上）：AFC 只读取 `DCIM` 根目录及一级相册的元数据，最多 128 个相册、512 个根目录项，不遍历照片或下载图片。指纹变化触发刷新；缺少有效 mtime、超限或传输失败退回现有兜底。协议 18 新增媒体快照 `scannedAt`，只在完整扫描成功后更新；磁盘首屏为 `null`，缓存检查保留旧值。顶栏分别显示检查/扫描时间，扫描期间再次变化不会被扫描后的指纹掩盖。自动档 3/5/10 秒、预览不改变节奏、窗口隐藏暂停、设备隔离和 15 秒上限均不变。真机验收见 [iPhone 媒体变化检测](docs/ios-media-refresh.md)。
- Android（2026-11-19，0.1.22 已本地安装）：`AndroidMediaProvider.media_revision()` 从「已缓存媒体所在目录 + 10 个固定目录、整数秒 mtime」改为一次 `adb shell` 读取「全部媒体根目录 + 每个根目录下的一级相册目录（手机端 `*` glob 展开）+ 已缓存媒体所在目录」的 `stat -c '%Y %s %n'`（目录 mtime + size），`sed` 去掉尾斜杠、`sort -u` 去重、`head -n 256` 限流；`/storage/emulated/0` 与 `/sdcard` 归一避免重复；超过 128 个目录直接返回 `None`（与 iPhone 一致，不把截断集合当完整指纹），探测失败或空输出退回 15 秒兜底。真机（Xiaomi 14）覆盖目录 12 → 60 个（手机共 46+ 个相册目录），单次探测 88.5–129 ms（旧 74–94 ms）；A/B 数字见下方「可观测延迟」。`tests/test_android_media_revision.py` 9 项单测覆盖命令形状、空闲稳定、未监控相册新增、同秒 directory size 判别、路径归一、含空格目录、超限 fail-closed、失败回退、哈希全文。
- 成本对比（真实 Android `a1b2c3d4`，多次独立采样）：一次完整 MediaStore 查询约 1.2–1.5 秒（冷样本 1.52 秒，受设备端 `content` CLI/ART 启动支配），媒体目录指纹约 57–90 毫秒（2026-11-19 起 Android 覆盖全部相册后约 89–129 毫秒）；安装版实测热缓存 `media.list` 约 52–92 毫秒。70 秒逐秒采样（desktop-ui-b attempt1/attempt3）观察到全量刷新实际间隔为 17–19 秒而不是整 15 秒：因为 `fullAt` 在整次查询完成后才写入，再加 3 秒轮询粒度；单次全量端到端 1.32–1.51 秒，手动采样与自动轮询并发时偶发 2.40 秒（测量伪影，产品单一来源轮询不会出现）。**媒体列表部分**的手机端查询时间从每分钟约 26 秒降到约 6 秒（约 −76%）；但设备列表仍按 2 秒轮询（`devices.refresh` 单次 0.456–0.692 秒 ≈ 每分钟 14–21 秒），**全部手机端查询合计约从 40–47 秒/分钟降到 20–27 秒/分钟（约 −50%，端点约 −42%~−52%）**；窗口隐藏时全部降为 0。
- 可观测延迟（2026-11-19 用真实 Android 实测，替换此前按实现的推算）：用 `window.desktop.listMedia()` 每 250 ms 采样，测 sidecar 侧「新增/删除文件 → 新列表返回」的延迟（绕开窗口隐藏时渲染层暂停轮询的影响，测的是变化检测本身）。向此前未监控的相册 `/sdcard/Pictures/Twitter` 复制真实截图：旧指纹（只 stat 已缓存目录 + 固定根目录，真机只覆盖 12 个目录）3 次分别 **16.9 / 17.6 / 17.8 秒**才出现，期间 `scannedAt` 不变，只能等 15 秒后台核对；新指纹（覆盖全部相册）3 次分别 **2.7 / 1.5 / 1.5 秒**（`media blocking rebuild` + 整库扫描 1.18–1.20 秒），接近「一次探测 + 一次扫描」的理论值。删除同一文件旧代码 1.2–1.4 秒、新代码 1.3–1.4 秒——新增后该目录已进入已缓存记录，旧代码也会监控它。用户可见端到端延迟还要叠加渲染层轮询（自动档 3/5/10 秒），与 iPhone 相同；已跟踪目录新增仍是 3 秒轮询 + 1.2 秒扫描的典型 4 秒级。手机曾于 22:06 断开，22:14:37 重连后在**安装版 0.1.22** 上用同一 harness 复测：新增 3 次 **1.4 / 1.9 / 1.4 秒**、删除 3 次 **1.35 / 1.33 / 1.30 秒**，与 dev 实例一致。
- 鸿蒙指纹（2026-10-26 补齐，同日二次优化）：`HarmonyMediaProvider.media_revision()` 用一次 `hdc shell` 执行 `stat -c '%Y %n' '<media_root>'/*/ | sort | head -n 32`（一级 glob，覆盖**全部**相册目录，真机 7 个目录 0.09–0.15 秒），**不含媒体库根目录**——真机 media_fuse 视图的根目录 mtime 每次 stat 都等于当前时间（9 次采样每秒 +1 秒），纳入会让指纹每次都变、缓存永不命中；相册目录 mtime 稳定（连续 5 次探测哈希完全一致），其中「截图」「屏幕录制」的目录 mtime 等于该目录最新文件 mtime，新增截图/录屏会立即改变指纹。二级 glob（`<root>/*/*/`）会让手机端 shell 为每个子目录反查目录项，真机实测 3.1–5.1 秒，因此只做一级，二级相册变化交给 15 秒兜底。`media_root` 未知的 mediatool 回退路径下退回「已缓存媒体所在目录」（原有行为）。
- 鸿蒙整库扫描快路径（2026-10-26，2026-11-04 补失败语义）：完整列表先走 `find <root> -type f -printf '%T@|%s|%p\n'` 写入设备临时文件，再 `sort`/`head -n 400`，真机 3109 个文件从 6.6 秒降到 4.5 秒（−32%，省掉每个文件各起一次 `stat` 进程）；`-printf` 是 GNU/busybox 扩展，失败或没有条目时自动回退 `find -print0 | xargs -0 stat`（多花约 2 秒，所有机型可用）。两条命令成功时在 stdout 末尾输出 `PMD_SCAN_OK`，失败输出 `PMD_SCAN_FAIL:<stage>`；HDC 客户端不传远端退出码，缺少成功标记即按失败处理，不再把权限/IO 失败当成空相册。两条路径的 mtime 统一归一化为整秒，缩略图缓存键（用 mtime）不会因切换路径整库失效。
- 15 秒兜底不再阻塞渲染层（2026-10-26）：sidecar 的兜底全量改为**后台核对**——轮询先拿旧列表，后台线程单飞执行一次整库查询并刷新缓存；同时整库查询互斥（并发未命中只跑一次；修复前真机上两个并发未命中的请求会把 6.6 秒叠加成约 14 秒），有整库查询在飞时轮询不探测指纹、直接返回同一设备上一次结果。指纹变化（手机侧出现新内容）仍然同步刷新，保证新截图/录屏尽快出现。sidecar stderr 新增 `media full scan start/done ms=… items=…`、`media blocking rebuild`、`media reconcile start/done` 便于排查。
- WPD / AFC 无指纹缓存（2026-11-10）：Windows 端 iPhone（WPD 后备通道）`media_revision()` 返回 `None`，此前被当作「不可缓存」——查缓存直接未命中、整库查询后也不写缓存，于是每 3 秒轮询都执行一次约 6.5 秒的整库扫描并串行排队（用户日志单次 `media.list` 最长 218,219 ms、45 秒超时 4 次）。现在无指纹时按设备 key 复用上一次列表，满 15 秒仍走后台核对，整库互斥/单飞不变；`app.py` 只更新了 `MediaProvider.media_revision` 的 docstring。A/B（6.5 秒假 Provider、6 并发）：6 次扫描 / 39.025 秒 → 1 次 / 6.515 秒。详见 `artifacts/manual-test/windows-iphone-slow-20261110/report.md`。
- WPD 冷启动磁盘缓存首屏（2026-11-10，0.1.8）：sidecar 内存缓存冷启动时是空的，仍要等一次完整 WPD 枚举（用户日志 214.8 秒）。现在某设备 key 首次且无内存缓存时，先调用 Provider 的 `load_cached_media()`（目前只有 `WpdMediaProvider` 按 pnp_id 在 `%TEMP%/iphone-media-desktop/wpd-listings/` 落盘列表）恢复上次列表并立即返回，`fullAt=0` 让 15 秒兜底立刻在后台核对；同一设备只读一次，切设备后允许再读。实测（真实 `load_cached_media` + 真实 `_media_list_impl`，fake `list_media` 模拟扫描）：首屏 0.14 ms / 2 条 vs 无缓存 205.11 ms；限制：必须在「上次成功扫描之后」，全新设备或清空缓存仍等首次枚举，AFC / Android / 鸿蒙没有该缓存。报告 `artifacts/manual-test/windows-slow-017-20261110/report.md`。
- 在线设备优先（2026-10-26）：当前设备仍被枚举但状态不可用（鸿蒙 `HDC Offline`、Android `unauthorized` 等）时，`AutoMediaProvider` 连续 2 轮发现（桌面端约 4 秒）确认且另有在线设备就自动切到在线设备；单轮抖动不切，用户手动点选会重置计数，掉线设备仍留在列表里、恢复后可再切回。真机验证：iPhone 在线 + 鸿蒙 Offline 时把 active 手工停在掉线鸿蒙，第 1 轮保留、第 2 轮切到 iPhone，`list_media` 返回 100 项；安装版启动即为 iPhone active、100 张卡片、无错误横幅。
- 设备列表隐藏离线设备（2026-12-01 实现，0.1.26 发布）：`desktop/src/renderer/deviceVisibility.ts` 的 `isOfflineDevice()` 只读 `DeviceInfo.detail`（小写匹配 `offline` / `离线`），`visibleDevices()` 过滤后用于侧栏；**未授权 / 等待授权仍显示**（方便用户处理），只隐藏已离线设备。离线设备仍留在 sidecar 快照里（`window.desktop.listDevices()` 仍返回 `HarmonyOS · HDC offline`），只是不渲染成卡片。全部可见设备为 0 而原始列表非空时，侧栏与媒体区显示「已连接的设备当前离线，等待手机重新上线」，不再伪装成「还没有连接手机」；当前 `activeKey` 恰好是离线设备时，状态区显示「正在切换设备…」或「设备离线，等待重新连接」，不显示该设备的绿色在线名；`shouldShowDevicePending` 的 `deviceCount` 改用可见设备数。单测 `tests-renderer/deviceVisibility.test.ts` 3 项（`test:renderer` 共 267 项），`npm run typecheck` / `npm run build` 通过。真机实测（安装版 0.1.25 + 真实 Android Xiaomi 14 `d490e50d` 在线 + HarmonyOS `68Q0224718001131` HDC Offline）：`listDevices()` 返回 2 台（含 `HarmonyOS · HDC offline`），DOM 侧栏只有 Xiaomi 14 一张卡、页面无 `HDC Offline`/`HarmonyOS` 文本、状态「Xiaomi 14 · Android」、`Runtime.exceptionThrown` 0；截图与 JSON 见 `artifacts/manual-test/device-offline-20261201/`。**未验证/限制**：现场只有「在线 Android + 离线鸿蒙」；「全部设备离线」空态与 active 仍指向离线设备的过渡文案只有单测/代码路径覆盖（Provider 约 2 轮后会自动切到在线设备）；状态判断依赖 Provider 的 `detail` 文案，文案变化需同步 `isOfflineDevice`；iPhone / Windows 未回归。
- 本轮安装版证据：窗口可见 9 秒内 `media.list` 3 次、`devices.refresh` 4 次；隐藏 12 秒内两项均 0 次；恢复可见 2 秒内各补 1 次；`document.hidden` 测试替身隐藏与 `window.focus` 补刷均生效（模拟隐藏已明确标注，非真实最小化）。干净无人值守复跑（`installed-runtime-v6`，无任何外部输入，`EXITCODE exitCode=0`、退出后无残留、0 超时、`media revision probe failed` 0 次）生成网格截图 `runtime-v6-grid.png`；该轮 100 张卡片、首屏 18 张真实缩略图、0 fallback；另有 82 张 `thumb-skeleton` 是首屏外的懒加载占位（尚未进入加载区，属预期，不是加载失败）。真实最小化因本机 TCC 拒绝辅助功能无法驱动；desktop-ui-b 运行中偶发 macOS 全遮挡（`document.hidden=true`）10 秒窗口 0/0，可作真实隐藏暂停的旁证。

## 连接诊断日志（2026-10-30，2026-11-06 扩展）

- 用途：排查「设备忽隐忽现 / 连接不稳定」。日志**常开**，不需要先复现再开开关；只在启动/退出、设备上下线与状态变化、当前设备切换、走慢路径（≥1 秒）、报错、以及每 60 秒心跳时写，正常快路径不写，避免刷屏。
- 位置优先级：`PMD_CONNECTION_LOG`（显式路径）> `PMD_ARTIFACTS_DIR/logs/connection.log`（证据/调试目录）> 平台默认 `~/Library/Logs/Phone Media/connection.log`（Windows 为 `%LOCALAPPDATA%\Phone Media\Logs\connection.log`，Linux 为 `$XDG_STATE_HOME/phone-media/connection.log` 回退 `~/.local/state/...`）。文件超过 1 MiB 轮转为 `connection.log.1`，同一行同时镜像到 sidecar 的 stderr 日志；日志目录不可写时静默降级，不影响设备功能。
- 内容与字段：
  - `sidecar start protocol=9 python=3.14.2 platform=Darwin-27.0.0 pid=… ppid=… log=…`：sidecar 每次启动（含自动重启）；
  - `devices changed|slow|steady ms=… total=… android=1 harmony=1 states=android:connected,harmony:offline active=android#fb916a85`：设备集合/当前设备变化、慢轮询（≥1000 ms）或 60 秒心跳；`states` 是每台设备的连接状态词（`connected` / `trusted` / `waiting` / `unauthorized` / `offline` / `wpd` / `present`）；
  - `device online|offline|state kind=… tag=… old=… new=…`：设备上线、下线或状态变化（首次快照不写）；
  - `devices active from=… to=…`：当前设备切换（含用户点选）；
  - `devices.select request|ok|failed|mismatch …`：用户/自动切换设备的请求与结果；
  - `devices auto-select active=…`：没有当前设备时自动选中第一台；
  - `media.list failed|slow|items changed …`：媒体列表失败、慢查询（≥2 秒）或条目数变化；
  - `afc session open ok|failed stage=usbmux|service ms=…`、`afc session close ms=…`：AFC 会话生命周期；
  - `afc idevice_id empty rc=0 count=0 repeats=… ms=…`：没有 iPhone 时的空探测按 60 秒节流，`repeats` 是窗口内累计次数；从空恢复写 `afc idevice_id recovered count=…`，成功但 ≥500 ms 写 `afc idevice_id slow …`；
  - `sidecar signal signum=…`、`sidecar shutdown begin|done`、`sidecar stdin closed, exiting`：sidecar 收到信号/优雅关闭/协议管道关闭；
  - `sidecar.log` 里的 `sidecar-client` 行还会记录「正在启动 Python sidecar」「sidecar 进程已启动 pid=…」「请求超时 method=… timeoutMs=…」「sidecar 异常退出（…），…ms 后进行第 N 次自动重启」。
- 隐私：设备 ID 只以 `kind#sha256(设备ID) 前 8 位` 的 tag 出现，不含完整 UDID/序列号；错误文本在写入前统一脱敏——已登记的设备标识（UDID、Android 8 位序列号、鸿蒙 16 位字母数字序列号）整串替换，adb / hdc 的 `device '<标识>' not found`、`device <标识> USB Offline` 按 `device` 关键字后的 token 替换（`device offline` 这类状态词保留原样），AFC 层 UDID 与媒体文件名分别替换为 `<device>`、`<media>`；日志不含媒体内容与路径。
- 读数示例（2026-11-06 真实安装版 + 真实 Android + 离线鸿蒙）：启动写 `sidecar start … pid=24698 ppid=24529` 与 `devices changed ms=94 … states=android:connected,harmony:offline active=android#fb916a85`；切到离线鸿蒙再切回时依次写 `devices.select request`、`devices active from=android#… to=harmony#…`、`devices.select ok`、`media.list failed … error=鸿蒙设备当前不可用：HDC offline`，切回后反向再写一组；60 秒窗口内空 iPhone 探测只写一条 `afc idevice_id empty … repeats=31`。
- 2026-10-30 用该日志 + macOS 系统 USB 日志定位到一次「iOS 不稳定」：14:57–15:07 与 15:47–15:53 两个窗口里 iPhone USB 链路每约 2 秒掉线重枚举一次（4 小时内 `hardware connection lost` 461 次、3 小时内 `transaction error` 2961 次），同时本机 adb server、hdc 守护进程、Chrome（含 headless 调试实例）与 ego lite 反复以独占方式打开 iPhone；应用 2 秒轮询只是如实反映链路抖动，不是应用代码问题。证据与建议见 `desktop/artifacts/manual-test/ios-connection-logging-20261030/report.md`。

- 2026-11-06 扩展验证（安装版 + 真实 Android，鸿蒙离线、无 iPhone）：连接日志新增启动 pid/ppid、`states=…` 设备状态摘要、`device online|offline|state`、`devices active from=… to=…`、用户点选 `devices.select request`、≥1000 ms 慢轮询 `devices slow`、AFC 会话 open/close、空 iPhone 探测 60 秒节流（`repeats=` 累计 30–32 次/分钟只写一行）、sidecar 信号/优雅关闭/stdin 关闭，以及 Electron 侧的启动 pid、请求超时与退出行。`desktop/tests` **306 OK (skipped=2)**（连接日志模块 30 项），`test:renderer` 36/36，安装版 `sidecar.py` `12d1d370…`、`codesign` 通过、`.pyc` 0；真实日志确认 16:45:34 启动、16:45:49/50 切到离线鸿蒙并切回（含 `devices active` 与 `media.list failed … HDC offline`）、16:46:58/16:47:59 两次 60 秒心跳各只一条空探测（`repeats=32/30`）、16:45:55 SIGTERM 后 400 ms 自动重启、16:48:37 `sidecar shutdown begin/done`。干净实例 28063/28088、无 CDP。AFC open/close、慢轮询、请求超时与真实拔插未在运行日志触发，仅单测/静态覆盖；证据 `desktop/artifacts/manual-test/connection-logs-20261106/report.md`。

## 耗时指标日志（2026-11-09）

- 目的：为启动、设备连接、媒体刷新提供可长期保留的耗时数据，不改变协议、IPC 与界面行为。日志常开、低噪声；耗时数字随系统负载变化，不是性能承诺。
- `performance.log`（Electron 主进程，1 MiB 轮转）：默认 `~/Library/Application Support/Phone Media/artifacts/logs/performance.log`（Windows 为 `%APPDATA%\Phone Media\artifacts\logs\performance.log`），行格式 `ISO时间 +进程启动后毫秒 事件 详情`。事件包括 `app-ready`、`sidecar-spawn`、`window-created`、`window-shown`、`renderer-loaded`、首次成功的 `first-devices devices=N active=yes|no ms=请求耗时` 与 `first-media items=N ms=请求耗时`。设置 `PMD_ARTIFACTS_DIR` 时落到 `<artifacts>/logs/performance.log`；「上传诊断日志」会一并上传该文件。
- `connection.log` 新增字段：`sidecar ready ms=…`（进程入口到日志系统就绪）、`devices changed|slow|steady … probeMs=… snapshotMs=…`（设备探测与快照分别计时）、`devices.select ok … ms=…`、首次成功 `startup first devices ms=… total=N` 与 `startup first media ms=… items=N`。每 60 秒一个窗口写一行 `metrics devices.refresh` / `metrics media.refresh`（`n`、`avgMs`、`p95Ms`、`maxMs`、`slow`），窗口结束即清空样本，不跨窗口累积；设备慢阈值 1000 ms、媒体 2000 ms。隐私与脱敏规则不变。
- Tk 主应用写入 `memory.jsonl`：`startup_ready elapsed_ms=…`（启动到 UI 就绪）、`media_refresh_metrics`（每 60 秒的 count/avg_ms/p95_ms/max_ms/failures/window_seconds）、首次连接 `startup_first_device elapsed_ms=… poll_ms=…`、首次媒体 `startup_first_media elapsed_ms=… items=…`；不记录设备 ID、文件名与媒体内容。
- 2026-11-09 实测（安装版 0.1.1）：macOS 启动 `app-ready +199ms`、`sidecar-spawn +253ms`、`window-created +572ms`、`renderer-loaded/window-shown +795ms`、`first-devices +1954ms`（请求 1007 ms）；`sidecar ready ms=49`、`startup first devices ms=1152`；四个 60 秒窗口的 `metrics devices.refresh` 为 `n=31/30/30/29, avgMs=70/44/38/78, p95Ms=96/98/62/444`，媒体刷新因当前只有离线鸿蒙设备而全部快速失败（`ms=0–239`）。Windows 11 Arm64 VM 启动为 `app-ready +392ms`、`window-created +1797ms`、`renderer-loaded +3987ms`、`sidecar-spawn +1532ms`、`first-devices +32525ms`、`first-media +48169ms`，`sidecar ready ms=2156`；该轮共享盘被 WPD 识别为假设备（60 项），不是真实手机。限制与完整片段见 `artifacts/manual-test/metrics-log-20261109/report.md`。

## 隐私与资源边界

- 渲染层 CSP：`default-src 'self'`，图片允许 `data:`、`media-preview:` 与投屏专用的 `http://127.0.0.1:*`（只连本机随机端口），无远程脚本、无其他网络请求；
- 预览令牌 `secrets.token_urlsafe(18)`，主进程只接受 `^[A-Za-z0-9_-]{16,128}$`，未知/过期令牌一律 404，不接受 URL 里的任意路径；
- 缩略图按 384×288 请求并由 sidecar 限制在 96×64–640×480；渲染层最多缓存 400 张 data URL，超出按插入顺序淘汰；同一时刻最多 3 个缩略图请求，滚动出屏后不再请求；
- 详情图片在 sidecar 内 EXIF 旋转 + 长边 ≤2560 后转 JPEG（质量 88）写入临时文件，最多同时保留 4 份，关闭预览即释放；
- 设备列表 2 秒轮询；媒体列表按设置轮询（默认自动档，按空闲时长 3→5→10 秒；也可固定 3/5/10 秒；预览不改变节奏）；投屏窗口另有 2 秒状态轮询与 2.5 秒设备轮询；窗口隐藏时完全暂停（按 `document.hidden` 判定，macOS 全遮挡也计入），回前台立即补刷并有 1 秒节流；媒体列表按「设备 key + 目录 mtime 指纹」在 sidecar 缓存，每次请求探测指纹、距上次全量满 15 秒强制全量；列表未变化时不重建卡片。
- 设备切换（iPhone ↔ Android 等）：当前设备被拔掉后，`app.py` 的 `AutoMediaProvider._discover_devices()` 会释放旧 Provider 并自动改选仍在连接的第一台设备（保留「AFC 持久会话仍有效时先保留一轮」的抖动窗口）；桌面端收到 `activeKey` 变化后清空当前媒体并重拉新设备列表，不再停在已拔掉的设备上持续报错。

## 非目标（本阶段）

- 不替换 Tk 主应用，不修改 `app.py` 的产品行为与打包流程；例外：只有桌面端暴露出来的共享 Provider 缺陷才允许在 `app.py` 做小而可验证的修复（例如 2026-10-25 的设备自动切换修复，Tk 同样受益），并在 `AGENTS.md`「最近验证结果」记录；
- 不在渲染层直接调用 adb/hdc/ffmpeg；
- 不引入 mock 数据或「演示模式」；
- 不做 Web 版本（这是桌面端 Electron 应用）；
- 不做 Developer ID 签名、公证与对外分发（只生成本机可运行的 ad-hoc 签名应用包）；软件更新只做检查、下载与拉起安装（Windows 会以 /S 自动覆盖安装并重启），不做后台自动检查或增量更新。
