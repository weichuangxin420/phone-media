# TS 桌面前端设计方向（Claude Code Terminal · Light）

本文件是 desktop/ 前端的视觉与交互唯一依据。渲染层实现必须遵守；偏离时先在
shared task 里说明理由。设计参考了以下两个 skill（均已按公开内容实际核对）：

- **top-design**（wondelai/skills，MIT）：https://github.com/wondelai/skills/blob/HEAD/top-design/SKILL.md
  核心：typography IS the design；white space 是主动设计材料；每像素都有意图；
  自定义 easing、编排式入场、尊重 prefers-reduced-motion；避免纯黑纯白；
  一套强 accent 克制使用；细节到 focus/loading/empty 状态。
- **web-design-guidelines**（vercel-labs）：https://raw.githubusercontent.com/vercel-labs/web-interface-guidelines/main/command.md
  核心：可访问性、键盘可达、对比度、语义化、无布局抖动、图片尺寸明确。

当前目标不是营销落地页，而是**专业媒体工具的终端式界面**：白纸底、单色墨迹、
等宽字体、方角实边、信息密度高但呼吸充分。2026-10-28 起由旧「Cinematic Dark
Gallery」改为 Claude Code（Anthropic 终端 TUI）风格的**浅色版**。评分目标
（top-design rubric）：当前自评 7/10；完成后 ≥8/10。

## 1. 视觉基调

- 主题：Claude Code 终端浅色版。纯白纸面（--bg #ffffff）为底，暖灰面板分两层，
  近黑墨色文字，全部界面使用**单一 clay accent**（#b0532f）做强调色。
- 材质：1px 实线边框代替投影/内高光；不使用背景光晕、径向渐变、blur 玻璃、
  大阴影与位移。层级靠底色差与边框表达，而不是阴影。
- 形状：方角。卡片 4px、面板 6px、控件 4px；不使用胶囊（badge/状态改为小方角，
  输入框、按钮、toast 全部方角）。
- 终端语汇：❯ 提示符用在 eyebrow 与传输文字标题前；// 注释前缀用于空状态大标题
  （如 // No device）；品牌名后跟一个块状光标并在 1.2s 节奏内闪烁；控制台标题用
  方括号（自动化脚本 [Console]）。
- 大面积留白 + 克制的字号阶梯：空状态大标题是唯一的大字号，卡片与标签保持
  9–13px 的终端密度，避免界面像网页营销页；Hero 不显示媒体总数、设备名、排序方式
  与刷新间隔等说明性文案（这些信息由侧栏设备卡、底部状态栏与网格本身承担）。

## 2. Design tokens（CSS 变量，必须集中定义）

~~~css
color-scheme: light;
--bg: #ffffff;
--bg-glow-warm: transparent;
--bg-glow-cool: transparent;
--surface-1: #faf9f6;
--surface-2: #f2f0eb;
--surface-3: #e9e6df;
--line: #e2ded4;
--line-strong: #8f897d;
--hairline: var(--line);
--hairline-strong: var(--line-strong);
--text-1: #1d1c19;
--text-2: #5c5850;
--text-3: #6f6a61;
--accent: #b0532f;
--accent-strong: #9a4526;
--accent-soft: rgba(176, 83, 47, 0.10);
--accent-ring: rgba(176, 83, 47, 0.55);
--on-accent: #ffffff;
--success: #2f7d43;
--warning: #8a5a12;
--danger: #b3392f;
--danger-strong: #8f2a23;
--danger-soft: rgba(179, 57, 47, 0.08);
--radius-card: 4px;
--radius-panel: 6px;
--radius-control: 4px;
--shadow-card: none;
--shadow-overlay: 0 18px 48px rgba(29, 28, 25, 0.18);
--ease-expo: cubic-bezier(0.2, 0.8, 0.2, 1);
--ease-quart: cubic-bezier(0.2, 0.8, 0.2, 1);
--topbar-height: 52px;
--sidebar-width: 296px;
~~~

对比度硬约束（白底实测值，均在 docs 与审计脚本里可复算）：

- 正文 --text-2 / --text-3 在 #ffffff 或 --surface-1 上 ≥ 4.5:1（实测 5.1–5.37）；
- 标题 --text-1 ≥ 12:1；
- 主按钮白字 --on-accent 在 --accent 上实测 5.09:1；
- accent 只用于少量细节（品牌块、提示符、主按钮、focus ring、选中边框、链接式
  文案），不得大面积铺色，也不得作为正文颜色。

## 3. 字体

- 全界面单一等宽字体栈：SF Mono / SFMono-Regular / Cascadia Mono / Cascadia Code /
  JetBrains Mono / Fira Code / ui-monospace / Menlo / Consolas / Liberation Mono，
  中文回退 PingFang SC / Hiragino Sans GB / Microsoft YaHei / Noto Sans CJK SC。
  --font-body、--font-display、--font-mono 指向同一栈；数字使用 tabular-nums。
- 不使用 bundled 字体：Space Grotesk 与 Instrument Serif 的 @font-face、字体文件与
  OFL 许可证均已删除；禁止 runtime 请求 Google Fonts 或任何网络字体。
- 尺度：正文 13px / 1.55；大写标签 9.5–10px、letter-spacing 0.16–0.22em；空状态大标题
  clamp(28px, 3.4vw, 38px)；传输文字面板 9–11.5px。终端风靠等宽与字重（400/500/600）
  区分层级，不用衬线体与超大字重。

## 4. 布局规格

窗口：1280×820 默认，最小 980×640；macOS 使用 hiddenInset 标题栏（顶部 52px
拖拽区，左侧给红绿灯留 96px）；Windows 用系统边框。窗口底色与外框同 --bg（白），
避免启动/缩放时闪深色。

~~~text
┌────────────────────────────────────────────────────────────┐
│ Topbar 52px：品牌方块+「Phone Media」+ _ 光标               │
│           右侧：设备状态点 + 状态文案 + 最后刷新时间        │
├───────────────┬────────────────────────────────────────────┤
│ Sidebar 296px │ Main（padding 24px 28px）                   │
│ ❯ Devices /   │  传输文字面板（单行输入 + 获取/发送）       │
│   设备        │  Hero：❯ RECENT MEDIA + Photos/Videos 统计  │
│ 设备卡片列表   │        分隔 1px 实线                        │
│ 底部版本信息   │  Media Grid（gap 10px，卡片最小 124px）     │
└───────────────┴────────────────────────────────────────────┘
~~~

- Sidebar 只放设备，不出现媒体分类导航（产品基线）。
- 设备卡片：方角 4px、1px 实边、无阴影；kind 图标（iPhone/Android/Harmony/WPD
  glyph），名称 1 行截断，detail 2 行；active 状态边框变实色 --accent + surface-2
  背景，不使用左侧竖条、橙光或位移；hover 只改边框与底色。
- 侧栏空态：1px 实线框 + 左侧 2px accent 竖线，正文 11px text-3；不使用虚线大圆角。
- Hero 只保留 ❯ RECENT MEDIA 标签与右侧 Photos / Videos 统计；不显示媒体总数、设备名、
  排序方式与刷新间隔（2026-10-30 按用户要求删除，这些信息与侧栏/网格重复）。
- Media grid：repeat(auto-fill, minmax(124px, 1fr))、gap 10px，1280 宽窗口单行
  7 张卡片（窄窗自动降列）；缩略图 4:3、object-fit: cover；视频卡片右上角时长 badge（3px 角、白底半透明
  rgba(255,255,255,.92) + 1px --line-strong 边框、无模糊）与左下角播放 glyph。
- 卡片：无入场动画、无 translateY、无大投影；hover 只把边框换成 --line-strong 并
  轻微变深底色（缩略图内侧 1.02 轻度推近，不移动卡片）；选中态 2px accent 实边 + inset 1px ring（等效外扩 2px），不使用
  橙色阴影。方向键移动单选时焦点一并跟到新卡片；选中卡片不再叠加焦点环，焦点停在
  未选中卡片时用中性灰虚线（见 §8），避免看起来像第二个「选中态」。信息区文件名固定
  单行、超出用省略号裁切（完整文件名靠原生 `title` 悬停提示与预览层标题查看，卡片
  高度不随文件名变长），meta 行「相对时间 · 大小」。
- 懒加载：IntersectionObserver rootMargin 240px；缩略图并发 ≤ 3；失败项显示克制的
  字符占位 glyph，不无限重试（最多 2 次）。
- 骨架：shimmer 高光用 rgba(29,28,25,0.05) 的浅灰扫光（白底不出现白色高光）；
  reduced-motion 时改为静态占位。
- 空状态/错误状态：// accent 前缀 + 等宽大字 + 一句人话 + 下一步动作提示
  （检查 USB 调试/信任电脑等），不使用假图片。

## 5. 预览 overlay

- 打开：浅色遮罩 rgba(250,249,245,0.985)（无 backdrop blur），fade 120ms；关闭
  100ms。保持终端观感：遮罩也是纸面，不压暗成黑色电影感。
- 顶部：文件名（14px 600 mono）+ meta（时间 · 大小 · 分辨率）；右侧：复制、关闭 X
  （icon-button 30px 方角）。预览是 role=dialog + aria-modal：遮罩容器本身
  不显示 outline，键盘焦点环由内层 dialog 控件表达。
- 窗口拖拽：预览层是整窗模态，必须对整层显式声明 `-webkit-app-region: no-drag`。
  主顶栏的 window drag 区覆盖窗口顶部 52px，且会吞掉落在其上的所有指针事件
  （Electron 文档化行为），否则预览层右上角的复制 / 关闭按钮在 y < 52px 时点不动；
  关闭预览后顶栏拖拽区自动恢复。该规则见 `app.css` 基础层 `.preview-overlay`。
- 图片：在 min(90vw, 100%) × calc(100vh - 210px) 内 contain，保持真实宽高比；
  圆角 2px + 1px --line-strong 边框，无大阴影；双击或滚轮缩放 1–4x，放大后可拖动；
  左右导航按钮 34px 方角（白底、边框、hover accent 描边）+ ←/→ 键；Esc 关闭。
- 标注编辑（2026-11-24，仅图片预览）：顶栏「复制 / 关闭」左边多一个「标注」按钮，
  点击进入编辑态；编辑态顶栏隐藏「复制」，只保留「关闭」（复制动作统一收敛到「完成」）。
  此时底部控制条换成 `.annotation-bar`（4px 方角、1px --line-strong、
  --surface-1 纸面、无阴影）：左侧「箭头 / 画框」两个方角文字按钮（10.5px mono，选中态
  clay 实底 + on-accent 字），中间 6 个 18×18 方色块（红、橙、绿、蓝、黑、白；选中态双层
  clay 描边），右侧「撤销 / 清空 / 完成」（无标注时撤销与清空禁用，完成为 clay 主按钮）。
  标注画布绝对覆盖 `.preview-image-frame`：非编辑态 `pointer-events: none`，编辑态
  `cursor: crosshair` 且只在画面内接收指针；线宽随图片长边缩放（原图 0.5%，最小 1.5px），
  箭头头部按线宽与线段长度自适应。编辑态禁用滚轮缩放、拖拽平移、双击复位与 ←/→ 切换，
  保证拖动即绘制；`Esc` 只退出编辑、不写剪贴板，再按一次才关闭预览。编辑态按 `⌘C` / `Ctrl+C`
  等同「完成」：复制当前结果（有标注合成标注图、无标注为原图）并退出编辑、回到放大模式；
  普通预览的 `⌘C` 仍只复制、不改变界面。`完成` 退出编辑并
  **自动把当前结果写入系统剪贴板**（有标注时合成标注图，无标注时为原图），导出路径与普通预览
  的顶栏「复制」/ `⌘C` 相同；导出沿用原图真实分辨率（最长边超过 8192 等比缩小），标注坐标按同一归一化比例烧录，
  不出现缩放错位。
- 视频：HTML5 video，默认 paused、音量 1.0，使用原生 controls；画布保持黑色
  （#000）以正确显示视频；倍速菜单 0.5–2.0（必须同时影响音画，playbackRate）。
- 底部：当前序号 "3 / 100"（mono、--text-3）与快捷提示；边界继续切换时轻 toast
  「已经是第一项」。
- 预览打开期间保持后台列表刷新（刷新节奏与未预览时相同，不因打开详情而放慢），但不得改变当前预览对象；若当前对象在刷新后消失，
  显示 toast 并关闭预览。
- 切换媒体时 overlay 保持挂载：只替换图片/视频内容并按图复位缩放与偏移，不重建
  覆盖层、不重播入场动画；放大态切换瞬间禁用图片 transform 过渡
  （.preview-stage.is-switching），避免「旧图放大 → 新图 100%」的过渡中间帧。

## 5.1 投屏窗口（2026-11-03，同日晚复刻 Wormhole 布局）

- 独立 BrowserWindow：页面 `?panel=mirror`，hiddenInset 标题栏，与主窗口/控制台共用同一套
  浅色终端 tokens，不共享 DOM。内容区宽 = 舞台 + 右侧 Dock，舞台按流的宽高比铺满：
  Android 1200×2664 → 展开 480×1004（舞台 436）、收起 Dock 480×1102（舞台 480）；
  舞台不再有左右留白和上下 chrome，画面与舞台同尺寸；竖屏流在宽窗口/全屏时仍有等比
  留白，衬底用主题底色 `--bg`（2026-11-19 由纯黑改为浅色，避免全屏时出现两块大黑边）；宽夹
  360–720、高最小 280，并夹在当前显示器工作区内。启动、每 2 秒状态刷新、Dock 折叠/
  展开、设置页开关都会重算，key 为 `流宽 x 高 : Dock 宽 : 是否设置页`（幂等，不覆盖
  用户手动缩放）；全屏时不自动改尺寸。
- 顶栏 36px（2026-11-11 由 52/46px 收窄）：左侧品牌方块 + 「投屏」，右侧是「收起操作栏」
  折叠按钮、「全屏」按钮和 24px 关闭按钮（2026-11-19 起全屏从 Dock 移入顶栏，位于关闭
  按钮左边，三个按钮各 24×24；2026-11-12 起折叠按钮在关闭按钮左边）。设备 chip（两行小字
  设备名/状态）与三档画质控件均已删除：画质改由「投屏设置」打开的主设置页统一管理，
  连接状态与失败原因改由画面区错误卡片、toast 表达。macOS 交通灯位置随 36px 顶栏收到
  y=12（原 22 是 52/46px 时代的取值）。顶栏仍是 window drag 区（darwin 左内边距 84px），
  所有按钮 `-webkit-app-region: no-drag`。
- 画面区：主题底色 `--bg` 底（2026-11-19 由纯黑/`--surface-2` 改为浅色，letterbox 直接透出
  该底色）、flex 居中 contain；`<img>` 用
  `width:100%; height:100%; object-fit:contain` 撑满舞台（不能只写 max-width/max-height：
  自动行轨道上百分比 max-height 会退化成 auto，图片按自然高度撑出窗口并被
  `overflow:hidden` 从底部裁掉），1px `--line-strong` 边框、2px 圆角、黑色内底；
  未出帧时显示 300px 占位卡片。
- 交互映射：指针按下/移动按 naturalWidth/Height 与 letterbox 换算成 0–1 坐标，位移
  <8px 视为 tap，否则 swipe；滚轮 80ms 累积后发 scroll；坐标由 AndroidInputController
  按当前 rotation 还原成物理像素。画质切换先 stop 再 start。
- Dock 44px（竖向，贴右列、不侵占舞台）：置顶、home、back、recent、音量±、
  电源、旋转、通知栏、快捷设置、截屏到剪贴板、录屏、键盘、手机声音（Android / iPhone，静音/取消静音，2026-11-30 新增）；末尾固定「开启剪贴板互通」
  「投屏设置」，最底部是「投屏开关」（34×34 Dock 按钮里放 24×12 轨道 + 8px 圆滑块，
  `role="switch"`，关闭后滑块回左、轨道转中性灰）。「投屏设置」弹出与主窗口同一个
  SettingsPage（改完立即写入 `phone-media.preferences.v1`，画质改动重开投屏生效）；
  设置页打开时窗口临时撑到 608（560 面板 + 两侧 12 留白），与首页同宽且沿用首页版式
  （2026-11-19 把 ≤620px 的紧凑规则限定到 `.app-shell`，投屏内不再切纵向行布局），遮罩用不透明
  `--bg` 且顶部留 44px 让开 macOS 交通灯。Dock 折叠由顶栏按钮控制：整列收起后舞台
  占满整宽、没有边缘把手，再次点顶栏按钮恢复。短窗口（max-height 620px）切 26px
  紧凑并保留 4px 可见滚动条；全屏时 opacity .35。
  iPhone 除置顶/全屏/关闭外均 disabled，title 说明「iPhone 控制需要蓝牙 HID，尚未实现」。
- 三档画质：`native` 不缩放、不锁 30、`-q:v 3`、50 Mbps（发送侧 60Hz pacer）；`1080p` 1080/30/`q:v 4`/
  20 Mbps；`720p` 720/30/`q:v 5`/10 Mbps。底栏 Android 为「USB 有线 · 本机投屏 · 原生画质」、
  iPhone 为「USB 有线 · 只读画面（控制需蓝牙 HID）」，后接
  `宽×高 · N fps · M 帧`（native 显示 60 fps 发送节奏）。
- 旋转：`MirrorSession.restart_capture()` 用同一 HTTP server/token 重启 adb+ffmpeg，
  旧 generation 的帧丢弃，sidecar 在 rotate 后 1.5 秒去抖；新流宽高变化后窗口自动换向。
- 键盘：仅 ASCII 1–256 字符；中文/非 ASCII 直接拒绝并提示需要 ADBKeyboard（未内置）。
  iPhone 只读，固定 30 fps，AVFoundation 采集路径尚未真机验证。
- 错误态：340px 卡片、1px `--danger` 边框、中文原因与「重试」「关闭」；设备切换/断开
  （activeKey 变化）或采集失败时显示错误并停止会话，不保留黑屏。状态点 6px 方角
  （ok = success、error = danger、启动中 = 空心 steps 脉冲），不使用光晕。
- 生命周期与安全：本地流只允许 `http://127.0.0.1:<port>/stream/<token>`（随机端口 +
  24 位令牌、最多 4 个客户端）；关闭窗口、切换设备、退出应用都停止采集并结束
  adb/ffmpeg 子进程；窗口隐藏时暂停状态/设备轮询，MJPEG 画面仍由浏览器解码。
- 验证范围（2026-11-03 最终安装版）：macOS + USB + 真实 Android a1b2c3d4（Xiaomi 14）
  E2E **29/29 PASS**——竖屏 480×1013 / natural 1200×2670；横屏 720×407 / natural
  2670×1200、图片盒 644×291、宽高比偏差 <0.06；回转竖屏 480×1013；全屏 2560×1440
  后恢复；重开 480×1013；Dock 14 项、720p → 324×720、native 恢复、Settings/WLAN/
  BACK/HOME/RECENTS、滑动、键盘 ASCII、置顶/全屏、关闭无 adb/ffmpeg 残留；
  `Runtime.exceptionThrown` 0、console error 0。iPhone 仍未真机验证。
- 卡顿修复：native 编码加 `-fps_mode passthrough` / `-flush_packets 1`，Python 侧 60Hz
  pacer 只发最新帧、静止 0.25 秒后停发；安装版实测交付 56.62 fps、区间中位 59.52 fps、
  静止 1.603 秒增量 0。
- 已知上限：Android `screenrecord` 没有帧率参数，源本身约 24–50 fps 且会成簇/短暂停顿，
  60Hz 是把最新帧按固定节奏重发，不是提高源帧率；要稳定原生 60 fps 仍需 Wormhole 那种
  注入 APK / 直接 MediaCodec 的采集路径，当前未复刻。

## 5.2 设置页、实验功能与软件更新（2026-11-05，2026-11-09 增补更新）

- 顶栏「设置」打开整窗模态：遮罩 `rgba(29,28,25,0.3)`（无 blur），面板宽 `min(560px, 100%)`、最大高 760px，`--surface-1` 底、1px `--line-strong` 实边、6px 方角；`--shadow-overlay` 是界面里少数允许的投影，用于把模态与纸面分开。
- 头部：`❯ Preferences` eyebrow（10px accent、大写、0.16em）、标题「设置」20px 600、副标题 11.5px `--text-2`；右上角关闭按钮 28px 方角、`--surface-2` 底，hover 只变 accent 边框与字色。
- 分组：组标题 10.5px 大写 0.14em，组间用 1px 虚线 `--line` 分隔；「实验功能」标题旁是 2px 方角、accent 实边的 `EXPERIMENTAL` 小标签。行内标签 12.5px `--text-1`，说明 11px `--text-3`（最大宽 310px）；行与行之间 1px 实线分隔。
- 分段控件（刷新间隔、密度）：外层 1px `--line`、4px 方角、`--surface-2` 底；每段 11px mono、只留 1px 右分隔；选中段为 accent 实底 + `--on-accent` 白字，不做滑块或胶囊。
- 开关：30×16 轨道、2px 方角、1px `--line-strong` 边，滑块 10×10 方角；开启时轨道与滑块变 accent / `--on-accent`，只做 120ms 颜色与 12px 位移，不弹跳；`prefers-reduced-motion` 下瞬时。
- 实验说明条：`--surface-2` 底 + 左侧 2px `--line-strong` 竖线，11px `--text-3`，不使用警告色大块。
- 底部：`--surface-2` 底、1px 顶边；左侧「恢复默认设置」描边小按钮，中间版本信息 10px mono `--text-3` 单行省略（`v0.1.0 · Electron 45.0.0 · 协议 10`），右侧「完成」为 accent 实底主按钮。
- 媒体刷新间隔为四段：自动 / 3 秒 / 5 秒 / 10 秒，自动为默认。自动档按距上次媒体列表变化的空闲时长放慢：<15 秒 3 秒、15–60 秒 5 秒、≥60 秒 10 秒；预览打开不改变刷新节奏。分段控件仍用同一套方角选中态，自动段与固定段互斥。
- 实验功能默认关闭：关闭时顶栏只有「设置」；打开后出现「投屏」「自动化脚本」。只改变入口可见性，不关闭已经打开的窗口。
- 「iPhone 投屏控制」行**只在 macOS 显示**，排在「投屏画质」之后：开关默认关闭，说明为「默认关闭，只影响 iPhone 投屏窗口：开启后才能用鼠标、键盘与纯文本剪贴板操作手机。USB 控制通道在投屏时自动连接，首次可能需要准备 Xcode 开发者镜像。」；它只控制输入是否生效，不决定 USB 控制通道是否连接，也不受「显示实验入口」约束；关闭时投屏窗口控制条只留「打开设置开启」与状态说明，不提供「准备 USB 控制」。
- 「iPhone 连接通道」行**只在 Windows 显示**，排在「网格密度」之后：与刷新间隔、密度共用同一套方角分段控件（`WPD` / `AFC`，默认 `WPD`，选中段 accent 实底），说明为「Windows 默认走 WPD；AFC 需要 Apple Mobile Device 支持。切换后约 2 秒生效。」；macOS 不渲染该行，也不出现空占位。
- 「文案后端域名」行：输入框沿用 4px 方角、`--surface-2` 底、1px `--line-strong` 边，等宽 11px；聚焦时 1px accent 边框而不是外发光；非法 URL 时边框转 `--danger`，下方 10.5px 错误行以 `role="alert"` 呈现，不写入偏好。说明文案写明只接受 `http`/`https` origin、默认域名与 `/msg`、`/logs` 两个路径。
- 「软件更新」组在「诊断」之前：组标题「软件更新」+ accent 方角 `UPDATE` 小标签；第一行显示当前版本与 28px 方角描边「检查更新」按钮；发现新版本后显示最新版本、发布时间、等宽换行的纯文本更新说明（左侧 2px accent 竖线、`--surface-2` 底、保留换行）与 accent 实底「下载更新」按钮；检查中/下载中按钮禁用并换文案；结果用 `role="status"`（成功/无更新）或 `role="alert"`（错误）的行内状态，不弹窗、不使用进度条或胶囊。
- 「诊断」组放在更新组之后：组标题 `❯ Diagnostics`，一行说明（脱敏设备 ID/设备名/媒体文件名、单文件上限 1 MiB、总上限 2 MiB、只上传 `sidecar.log` 与连接日志），右侧是 28px 方角描边「上传日志」按钮；上传中禁用并显示进行时文案，成功用 `is-success` 的 `--success` 文本显示字节数，失败用 `--danger` 文本 + `role="alert"`。不使用进度条、弹窗或胶囊。
- 「Apple USB 驱动包」行**只在 Windows 安装版显示**，排在「iPhone 连接通道」之后：左侧是标题与手动安装说明（「手动安装用。在资源管理器打开下面目录，右键「安装USB驱动.cmd」以管理员身份运行；「检查USB驱动包.cmd」只做校验、不改系统。」），右侧是路径框 `.settings-driver-path`（1px `--line-strong` 方角边框、`--bg` 底、等宽 10.5px、`overflow-wrap: anywhere` 允许折行、`user-select: all` 点击即全选），下方提示「点击路径可全选，复制后粘贴到资源管理器地址栏。」。这一行**只读**：没有按钮、不发起安装、不弹 UAC；路径来自主进程 `environment.appleUsbDriverPath`，为 `null` 时显示「未找到内置驱动包（仅安装版提供）」。macOS 不渲染该行。
- 窄窗（≤620px，仅首页 `.app-shell`）：设置行改为纵向排列、底部版本信息换行到下一行；投屏窗口内打开的同一设置页不套这层紧凑规则，保持与首页同宽同版式（2026-11-19）；设置页不引入新的字体、颜色或圆角 token。
- 紧凑网格（设置项生效时）：`.app-shell[data-density="compact"]` 把列宽改为 104px、gap 6px，卡片内边距 6/7px，文件名 10.5px、meta 9.5px；缩略图比例与卡片结构不变。

## 6. 动效

- 仅使用 CSS transition/animation + 极少量 JS 编排；不引入动画库。
- 只做终端感的短促反馈：颜色/边框/背景 120–160ms、overlay 淡入 120ms / 淡出 100ms。
- 品牌光标：.brand-title::after 为块状下划线字符，1.2s steps(1) 无限闪烁；
  reduced-motion 下改为常亮、不闪。
- 禁止：卡片入场动画、hover 位移（缩略图 1.02 轻度推近除外）、大范围 transform、阴影扩散；所有过渡都不改变
  布局（不动画 width/height/top/left）。
- 所有动效必须尊重 prefers-reduced-motion: reduce（改为瞬时）。

## 7. 文案与状态

- 全部简体中文；英文仅作 eyebrow 装饰（如 "DEVICES / 设备"、"RECENT MEDIA"），
  等宽、大 tracking、前带 ❯。
- 状态文案必须真实：
  - 无设备：「还没有连接手机」/「请在手机开发者选项中打开 USB 调试并重新插线」
  - 未授权：「等待手机上的 USB 调试授权」
  - 读取中：「正在读取最近媒体…」+ skeleton，不显示假数据
  - 读取失败：展示后端返回的真实中文错误 + 「重试」按钮
- 顶栏状态点语义色：已连接 success、读取出 warning、无设备 text-3、错误 danger；
  状态点是 6px 小方角/圆点，无 glow。
- 不使用「演示模式」「示例数据」等任何 mock 入口。

## 8. 可访问性与细节

- 所有交互控件必须键盘可达，focus-visible 显示 1px accent 实线 + 2px offset；
  不使用 outline: none 而不提供替代。媒体卡片例外：方向键移动单选时焦点会跟随新
  卡片（`App.tsx` 的 `moveSelection`），选中卡片由 clay 边框 + 勾选角标表达、不再叠加
  焦点环；焦点落在未选中卡片上时显示 1px 中性灰（`--text-3`）虚线 + 2px offset，与
  clay 选中态明确区分（见 `app.css` 的 `.media-card:focus-visible` 覆盖）。
- 卡片用 button 语义或 role=button + tabIndex + Enter/Space；图片 alt 用文件名。
- 滚动条：width 8px、方头，thumb var(--line-strong)，hover accent-soft；不显示
  箭头按钮。
- 选中文本 / selection 色为 rgba(176,83,47,0.22)；未单独设置 caret-color（品牌光标为块状伪元素，见 §6）。
- 对比度审计（harness desktop/artifacts/manual-test/ui-claude-theme-20261026/harness/pmd_theme_audit_light.mjs，
  遍历所有带文本元素、逐层合成祖先背景）：主窗口 29 项 0 失败、最低 5.09:1；
  自动化控制台 30 项 0 失败、最低 5.09:1（普通文本阈值 4.5、大字 3.0）。
- 空列表只显示空状态块（`// No device` 或「暂无媒体」）；Hero 右侧 Photos / Videos
  统计在空列表时显示 0，Hero 不再有媒体总数计数。
- 所有网络/子进程错误只在 UI 显示中文人话，不把设备序列号写进 console 日志。

## 9. 自检契约（必须实现）

渲染层维护 window.__PMD_STATE__（RendererState，见 src/shared/contract.ts），
在设备/媒体/缩略图/预览状态变化后更新（可节流 250ms）；首次渲染完成后调用
window.desktop.reportReady()。Electron 自检模式依赖它判断页面是否真正加载出
真实媒体，并按以下顺序验证真实链路，结果写入 artifacts/self-check.json：

1. 网格：items ≥ 1、缩略图 ≥ 8，截图 artifacts/self-check.png；
2. 预览：双击首项后预览层出现真实像素（图片 naturalWidth > 0，或视频
   readyState ≥ 2），地址必须是 media-preview://preview/<token>，截图
   artifacts/self-check-preview.png；
3. 协议：主进程直接请求令牌地址，校验整文件 200、Range: bytes=0-1023 返回 206
   且长度 1024、未知令牌 404（Range 通道是视频拖动的前提）；
4. 复制：点击预览层「复制」，确认系统剪贴板出现图片；自检前先把原剪贴板文字与图片
   物化，结束后用新的 ClipboardItem 重建写回（clipboard.read() 的条目不能直接
   write），读不出既有内容时跳过复制检查；
5. 释放：发送 Esc 后预览层关闭、预览令牌登记表清空、预览临时目录文件数不超过
   自检前。

任何一项失败都必须让自检以 DESKTOP_SELF_CHECK_FAIL 退出，不允许只截一张图就报通过。

## 10. 非目标（当前阶段）

- 不做 Web 版本（这是 Electron 桌面应用，macOS 为主并另提供 Windows x64 安装器），不引入 mock 数据、演示媒体或假设备；
  没有设备就展示真实空状态；
- 不修改 Python/Tkinter 主应用的行为与打包流程，desktop/ 独立演进；
- 不做 Developer ID 签名、公证、自动更新与对外分发（macOS 只生成本机可运行的 ad-hoc 签名应用包，Windows 安装器无签名）；
- Windows 已通过安装器静默安装/启动/卸载与 sidecar 协议验证，并通过 virtio NIC + ADB over TCP 隧道（非 USB 透传）连接真实 Android 完成 self-check（1 设备 / 100 项 / 12 缩略图 / 预览与剪贴板）；投屏/控制/APK/自动化脚本的 Windows 真机路径、iPhone 的 Windows 路径、WPD 真实媒体读取与 Linux 宿主不在本轮验证范围（前端复用同一套真实 Provider）；
- 已做 Android / iPhone 的 USB 有线投屏：Android 支持 tap/swipe/scroll/按键/旋转/通知栏/快捷设置/截屏到电脑剪贴板与三档画质（native 原生分辨率 + 60Hz 平滑发送，1080p/720p 为 30 fps），iPhone 只读、固定 30 fps 且尚未真机验证；静态画面由 `screencap` 首帧兜底。仍不做电脑剪贴板粘贴到手机、文件拖放传输、无线投屏（AirPlay / 局域网），也没有复刻 Wormhole 的注入 APK / 60 fps 采集。

### 10.1 2026-10-23 功能迁移补充（2026-10-28 视觉更新）

Tk 主应用的可见功能已全部迁移到桌面端，新增界面沿用同一套终端浅色设计语言：

- 传输文字面板位于「最近项目」标题上方：单行输入框（32px 高、11.5px 等宽）+「获取」
  「发送」两个方角按钮（10.5px），面板标题 10.5px、目标行 9px，聚焦时 1px accent ring；
  无真实设备 ID 时整体禁用并降低透明度；面板底色 --surface-1、1px 实边；
- 视频复制、Android 无选媒体截图复制沿用同一 toast 样式：方角、白底、1px 实边、无
  blur 无阴影；预览打开时 toast 抬到距窗口底部 96px，实测与底部控制条 overlap 0；
- APK 拖放覆盖层覆盖媒体区（白纸半透明遮罩 + 1px 虚线 accent 描边），文案「松开安装
  APK 到 <设备名>」；安装中状态条固定左下角，1px accent 边框 + accent 旋转指示器，
  不遮挡传输文字输入框与底部 toast；
- 卡片文件名固定单行、超出省略号裁切（完整名靠 `title` 悬停与预览标题），卡片高度不随文件名变长；元信息保持单行不折行；
- 视频预览只保留原生播放/进度/静音控件，隐藏原生倍速菜单与画中画
  （controlsList="nodownload noplaybackrate" + disablePictureInPicture），倍速统一由
  自定义 0.5×–2× 控制，避免两套入口重复；
- 自动化控制台（独立窗口或投屏窗口内嵌面板）沿用同一套终端浅色 tokens（不共享主窗口 DOM）：面板
  --surface-1、去 shadow、运行按钮 accent、停止按钮 danger、日志序号 --text-3、
  错误行 danger、目标设备卡 6px 方角，详见 docs/automation-scripts.md；底栏元信息与
  日志序号使用 --text-3（实测 ≥ 4.5:1），空态主标签为「无输出」；