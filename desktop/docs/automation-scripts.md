# 自动化脚本控制台（desktop/）

TypeScript 桌面前端（Electron + React）的「自动化脚本」控制台：先在主窗口「设置」→「实验功能」打开「显示实验入口」，再点主窗口顶栏或投屏窗口右侧 Dock 底部的「自动化脚本」入口；投屏窗口存在时控制台嵌入投屏窗口右侧 420px 面板，无投屏时打开独立窗口。对**当前选中的真实 Android / iPhone** 从预设目录 `examples/automation` 的下拉列表选择脚本并运行，流式展示输出，支持停止、关闭控制台与退出应用时的进程清理。入口默认隐藏；已移除系统原生文件选择框与路径输入框。预设目录当前保留两个示例脚本：`pdd_goods_ocr_search.py`（界面显示为「拼多多商品搜索 OCR」，按 goodsId 搜索 + OCR）与 `pdd_multilang_history_visit.py`（界面显示为「拼多多多语言历史浏览」，支持任意国家/地区与语言，中文作跳板，按顺序访问历史浏览第一个商品；底层 `.py` 文件名保持不变，其余自定义脚本原样显示文件名）。控制台精简为「选择脚本」、按脚本显示的输入（「商品 goodsId」/「OCR 目标」或「目标国家/语言」）、运行/下一步/停止与日志区，已移除重复脚本文件卡片、顶部说明和底部提示文案；脚本等待时状态显示「等待下一步」，点「下一步」后继续执行下一步（见第 5 节与根文档「下一步信号协议」）。

它复用仓库根目录的 `automation_backend.py`（后缀校验、`PHONE_DEVICE_*` 环境变量、独立进程组/整树停止、有界输出），与 Tk 主应用的「自动化脚本」是同一套后端语义；区别在宿主与界面实现（见第 9 节）。共享能力边界、示例脚本与 Tk 版验证见根目录 [docs/automation-scripts.md](../../docs/automation-scripts.md)。

## 1. 能力与边界

- 仅对真实 **iPhone（AFC / libimobiledevice）** 与 **Android（ADB）** 提供脚本执行；Windows WPD 后备通道、HarmonyOS 设备明确拒绝，不提供脚本执行。
- 不做 mock 设备、不内置演示脚本；脚本通过环境变量拿到当前设备信息，应用不向脚本传递其它设备数据。
- 同一时间只允许一个脚本运行；脚本在**开始运行时固定**当前选中的设备，运行期间切换设备不改变本次目标。
- 脚本在本机以子进程运行：stdin 为可写文本管道（固定注入 `PHONE_MEDIA_AUTOMATION_CONTROL=1`，用于「下一步」信号；不使用该协议的脚本可忽略），stdout/stderr 合并后流式读取；进程属于独立进程组（POSIX）或独立进程树（Windows），停止时整组结束。
- 脚本输出只进入控制台日志，不写入 sidecar 日志、memory 日志或自检报告；自动化事件只记录平台、脚本后缀、状态、退出码与耗时。
- 脚本来源固定为预设目录：开发态为仓库 `examples/automation`，安装版为 `app.getAppPath()/examples/automation`（macOS 包内 `Contents/Resources/app/examples/automation`）。控制台只列出该目录顶层、当前平台后缀的普通文件；启动时主进程再次以 realpath 校验脚本位于该目录内且不是符号链接。

## 2. 入口与窗口行为

- 入口：先在主窗口「设置」→「实验功能」打开「显示实验入口」，主窗口顶栏与投屏窗口右侧 44px Dock 底部（「投屏设置」上方）才出现「自动化脚本」入口；仅当主进程暴露 `openAutomationConsole` 时出现。关闭实验开关只隐藏入口，不关闭已展开的脚本面板、已打开的控制台，也不中断运行中的脚本。
- 窗口：投屏窗口存在时，两个入口都在投屏窗口右侧展开 420px 内嵌面板（不另开窗口），投屏画面留在左侧、最右为 44px Dock；全屏时面板为右侧覆盖抽屉并避开顶栏按钮与 Dock。无投屏时回退独立控制台 `BrowserWindow`（`?panel=automation`），默认 980×760、最小 760×560；标题固定为 **自动化脚本 · Phone Media**（页面 `<title>` 不覆盖）；macOS 使用 `hiddenInset` 标题栏。
- 迁移：打开投屏时，仅从未运行过脚本（`automationState.status === "idle"`）的独立控制台会并入投屏窗口并初始展开；运行中或已有结束结果（`succeeded`/`failed`/`stopped`）的独立控制台不强制关闭，避免丢失日志与结果。
- 收起与关闭：收起面板不中断脚本，投屏 Dock 按钮以 `aria-pressed` 反映面板是否展开、以 `data-attention` 提示脚本运行中但面板已收起；面板内 `Esc` 只收起面板、不发送 Android 返回键，面板外 `Esc` 保留返回行为。运行中关闭投屏窗口弹确认框（`Esc`/「继续运行」取消并保持投屏与脚本；「停止脚本并关闭」先停止再关闭，关闭后日志不留）；确认框层级高于设置页（z-index 120 > 100）；从入口展开面板会先关闭设置页。
- 页面：同一份单页构建，URL 带 `?panel=automation` 分流到控制台根组件（`.console-shell`）。
- 重复点击入口：不新开窗口，恢复并聚焦已有控制台。
- 控制台打开期间每 2 秒轮询一次自动化状态（窗口隐藏时 6 秒），并与主进程推送的 `automation.state` 事件合并；轮询是兜底，不替代事件流。
- 快捷键：`⌘/Ctrl+Enter` 运行；非对话框状态按 `Esc` 触发关闭窗口；关闭确认框内 `Esc` 等于「继续运行」。
- 运行中关闭窗口：主进程拦截关闭事件并推送 `{type:"close-request"}`，渲染层弹出自定义确认框「脚本仍在运行」，按钮为「继续运行」/「停止脚本并关闭」；确认后先停止脚本再关闭窗口。空闲时关闭窗口直接关闭并回到 idle 状态。

## 3. 允许的脚本类型

由宿主平台决定（主进程按平台下发 `automationSuffixes`，sidecar 再用 `automation_backend` 校验一次）：

| 宿主 | 允许后缀 | 执行方式 |
| --- | --- | --- |
| macOS | `.py` `.sh` `.command` | `.py` 用 sidecar 自己的 Python 解释器；`.sh`/`.command` 用 `/bin/sh` |
| Linux | `.py` `.sh` | 同上 |
| Windows | `.py` `.bat` `.cmd` `.ps1` | `.py` 用 sidecar 自己的 Python；`.bat`/`.cmd` 用 `cmd.exe /c`；`.ps1` 用 `powershell -NoProfile -ExecutionPolicy Bypass -File` |

- 脚本列表由主进程 IPC `automationListScripts` 通过共享模块 `desktop/src/shared/automation-scripts.ts` 读取预设目录：只列顶层的普通文件，忽略以 `.` 开头的隐藏文件、子目录和符号链接；后缀按平台过滤、不区分大小写；按文件名码位排序、最多 200 项。列表项为 `{path, name}`，其中 `path` 为 realpath 规范路径。
- 启动脚本前主进程再次校验：路径必须为非空绝对路径、≤4096 字符、无 NUL、后缀受支持；`lstat` 拒绝符号链接与非普通文件；`realpath` 必须位于预设目录内（拒绝 `..` 穿越与同前缀兄弟目录）；目录缺失/不可读、文件不存在、目录外、符号链接各有中文错误。sidecar 仍复用 `automation_backend` 的后缀与脚本文件校验。
- 渲染层脚本选择器（`ScriptPanel.tsx`）：带 `label` 的原生 `<select>` 下拉列表 + 刷新/重试小按钮，无「选择…」按钮、无路径输入框、不调用系统文件选择框。内置脚本经 `format.ts` 的 `scriptDisplayName()` 映射为中文显示名（下拉框、运行边界日志行与关闭确认弹窗统一使用：「拼多多商品搜索 OCR」/「拼多多多语言历史浏览」；`<select title>` 保留完整路径供悬停查看，其余自定义脚本原样显示文件名）。列表不可用「脚本列表不可用」，读取中「正在读取脚本列表…」，失败「脚本列表读取失败」（错误 `role="alert"`、按钮文案「重试」），空目录「暂无可选脚本」，当前选择不在列表「当前脚本不在预设列表中」，默认「请选择脚本」；列表不可用、加载、错误、空列表、运行/停止/busy 时选择框禁用；刷新按钮加载中隐藏、运行/停止/busy 时禁用。面板不再显示重复的脚本文件卡片（名称/路径/「预设」标签）、顶部「支持 .py…」说明、底部「脚本来自预设目录…」说明，也不再显示输入框下的解释段落；`AutomationConsoleWindow` 与嵌入的 `AutomationPanel` 均传递 `goodsIds` / `expectedText` / `multilangTargets` 输入状态。
- 安装版（`.app`）中的 Python 解释器来自打包时写入的 `Contents/Resources/app/runtime.json`（`pythonPath`）；开发模式使用启动 sidecar 的 `sys.executable`。

### 示例脚本 pdd_multilang_history_visit.py（拼多多多语言历史浏览，任意国家/语言）

- 仅 Android；支持切换任意国家/地区与语言（中文作跳板），留空默认 `中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语`；单个语言自动套用默认国家：马来语→马来西亚、日语→日本、俄语→哈萨克斯坦、泰语→泰国、蒙古语→蒙古、老挝语→老挝（中文与英语不切换国家；泰语与老挝语是两个独立选项）。选中本脚本后界面显示「目标国家/语言」输入框（经 `PDD_MULTILANG_TARGETS` 传入，上限 2000 字符），仅当包含「中文」时访问中文历史，否则中文仅作跳板。使用 `pmd-ocr` 在中文界面滚动精确匹配国家名，语言弹层优先 OCR 命中并在小语种场景基于实测 `中文`/`English` 行距动态探测后续行，回读地区页 XML 确认。
- 步进（2026-12-31 精简）：每个目标只等待一次——点击历史浏览第一个商品、跳转到商详前的「打开历史浏览第一个商品（<目标>）」，8 个默认目标共 8 次；进入个人中心、切回中文、选择国家/语言、打开历史浏览都在阶段内自动完成，必要的 OCR 与地区页 XML 回读保留。日志含「等待下一步：…」与 `@@PMD_NEXT@@` 并等待 stdin；可点「下一步」或按 →（右方向键）推进（按钮等待时显示 →）。退出码 `0` 完成 / `1` 运行错误 / `2` 参数或平台错误。详见根目录 [docs/automation-scripts.md](../../docs/automation-scripts.md)。

### 示例脚本 pdd_goods_ocr_search.py（仅 Android / OCR）

- 在拼多多 App 搜索框逐条打开商品链接并截图，调用 macOS 的 `pmd-ocr` helper 检查当前可见屏是否包含目标文案；命中即停止并留在商品页，未命中按返回键回搜索页继续。
- 控制台选中本脚本后显示两个输入：**商品 goodsId**（多行 `textarea`，rows=3，maxLength 8000；多个用逗号、空格或换行分隔，纯数字、去重保序）与 **OCR 目标**（单行 `input`，maxLength 1000，例如「后天达」）；留空则读取同目录 `pdd_goods_ocr_search.config.json` 的 `goods_ids` / `expected_text`。
- 输入通过 `AutomationRunRequest.goodsIds?` / `expectedText?` 传到主进程（校验字符串、trim、≤8000 / ≤1000 字符），再传给 sidecar（同样校验）；侧车仅在非空时分别将 `PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT` 注入脚本环境（`automation_backend.build_script_command` / `AutomationScriptRunner.start` 的可选 `extra_env`）。脚本原有优先级：命令行 > 环境变量 > 配置文件；控制台输入等价于环境变量。
- 依赖与退出码：真实 Android 已解锁并授权 USB 调试、拼多多停在搜索页（搜索框可见）；脚本逻辑只用 Python 标准库、adb 与 `uiautomator dump`，不依赖 Appium/Selenium；OCR 依赖 macOS `pmd-ocr`；输入链接复用应用自带的只读控制剪贴板组件（`python/android_clipboard_watch.py` + `native/scrcpy-server.jar`，系统剪贴板粘贴、不切换输入法，写入当前链接到手机剪贴板），启动时不再单独预热 OCR。退出码 0 命中、1 运行/设备/界面/OCR 错误、2 输入/配置/平台错误、3 全部未命中、130 中断。详见根目录 [docs/automation-scripts.md](../../docs/automation-scripts.md) 与 [examples/automation/README.md](../../examples/automation/README.md)。
- 步进（2026-12-26）：脚本在 3 类用户步骤前打印 `等待下一步：…` 与 `@@PMD_NEXT@@` 并等 stdin：①开始前检查是否在拼多多搜索页；②每个 goodsId 输入链接并点击搜索前；③未命中/最后一条返回搜索页前。页面跳转、等待商品页与 OCR 重试仍属内部条件轮询，保留自动等待；控制台无需额外输入。

## 4. 环境变量、解释器与工作目录

每次运行向脚本注入：

| 变量 | 值 |
| --- | --- |
| `PHONE_DEVICE_PLATFORM` | `ios` 或 `android` |
| `PHONE_DEVICE_ID` | 当前真实设备标识（iPhone 为 UDID，Android 为 serial） |
| `PHONE_DEVICE_NAME` | 设备显示名 |
| `PHONE_DEVICE_UDID` / `UDID` | 仅 iPhone，值与 `PHONE_DEVICE_ID` 相同 |
| `PHONE_DEVICE_SERIAL` / `ANDROID_SERIAL` | 仅 Android，值与 `PHONE_DEVICE_ID` 相同 |
| `PHONE_MEDIA_OCR` | 仅 macOS 且 `pmd-ocr` 可用时注入，值为 helper 绝对路径 |
| `PYTHONUNBUFFERED` | 固定 `1` |
| `PYTHONIOENCODING` | 固定 `utf-8` |
| `PHONE_MEDIA_AUTOMATION_CONTROL` | 固定 `1`（`extra_env` 不可覆盖）；与脚本 stdin 文本管道配合使用「下一步」信号协议 |

- 工作目录固定为**脚本所在目录**；脚本用相对路径读写自己的资源时以该目录为基准。
- `PHONE_MEDIA_OCR` 指向安装包内 `Contents/Resources/app/native/pmd-ocr` 或开发态 `desktop/native/pmd-ocr`。脚本可把截图 PNG 从 stdin 送入该命令，或传 `--image <png>`；成功时 stdout 是单行 JSON（`width/height/elapsedMs/items`，条目含 `text/confidence/box/normalized`），错误写 stderr 并以非 0 退出。默认 accurate，可加 `--fast`；语言固定 zh-Hans/en-US。helper 在非 macOS 或未编译时不会注入该变量，脚本应检查它是否存在，不要伪造。
- 除上述变量外继承启动 sidecar 的进程环境；脚本可以自行调用 `adb` / `idevice` 等本机工具（安装版在 `runtime.json` 里补全 `PATH` 目录）。
- 设备 ID 只通过环境变量交给脚本：不写入主进程状态、界面错误、自动化事件或测试产物。
- 脚本 stdin 为可写 UTF-8 文本管道。脚本打印整行 `@@PMD_NEXT@@` 后，后端拦截该控制行（不进入日志）并将状态置为 `awaitingNext`；用户点「下一步」时向 stdin 写入一行 `next`。协议细节见根目录文档「下一步信号协议」。

## 5. 状态机与界面文案

状态字段：`status` 为 `idle | running | stopping | succeeded | failed | stopped`；运行态快照包含 `device`（只有 `name/kind/supported`，不含设备 ID）、`scriptPath/scriptName`、`exitCode`、`startedAt/finishedAt`（Unix 毫秒）、`error`、`awaitingNext`（脚本已输出 `@@PMD_NEXT@@` 并正在等待「下一步」信号；旧 sidecar 缺失按 false）。

| 状态 | 控制台文案 |
| --- | --- |
| idle | 未运行 · 选择脚本后点击运行 |
| running | 运行中 · 已运行 N 秒（每秒刷新） |
| running + awaitingNext | 等待下一步 · 已运行 N 秒（warning 色） |
| stopping | 正在停止… · 等待脚本进程退出 |
| succeeded | 完成 · 退出码 0 · 耗时 N 秒 |
| failed | 失败 · 退出码 N（或未能读取退出码）· 耗时 N 秒 |
| stopped | 已停止 · 耗时 N 秒 |

- 状态流转只由主进程/sidecar 的真实快照驱动：开始运行时广播 running，停止时广播 stopping，脚本结束后广播 terminal 状态。
- 运行开始时控制台补一行系统边界日志「──── 运行 <脚本名> · <设备类型> · <设备名> ────」，结束时补「──── 完成/失败/已停止 · … ────」；这些边界行由渲染层生成，不属于脚本输出。
- 运行中/停止中主进程返回**本次运行固定的设备快照**；空闲时显示主窗口当前选中的设备。注意：当前主进程在本轮结束（succeeded/stopped/failed）后仍保留该轮设备快照，Tk 版是「不在运行就显示当前选中设备」——这一点 desktop-shell 正在评估是否对齐，验证结论以实际构建为准。
- 「下一步」按钮只在 `status === "running"`、`awaitingNext === true` 且无其它进行中操作时可点；运行中但未等待时禁用。点击后 `busy === "next"` 期间按钮显示「正在继续…」并禁用，主进程经 IPC `pmd:automation-next` → sidecar `automation.next` 向脚本发送继续信号并返回新快照。事件版本防护会忽略请求期间已被新事件推进的旧快照。等待期间脚本仍可输出普通日志；`@@PMD_NEXT@@` 控制行不出现在日志或事件中。脚本下一次等待（再次打印标记）时会重新触发 `awaitingNext=true` 事件。等待期间可按 →（右方向键）推进下一步：内嵌面板与独立控制台共用 `automationNextShortcut()`，只在可发送且焦点不在输入控件（禁用的输入控件除外）、无设置页/关闭确认框遮挡、非按键连发或无修饰键时触发，事件源和按钮均显示 → 提示。

## 6. 日志管道与上限

链路：脚本 stdout/stderr → `automation_backend` 逐行读取 → sidecar `automation.log` 事件（JSON Lines）→ Electron 主进程转发 → 渲染层 `useLogStream` 有界缓冲。

- 单行上限：后端读取时把超过 **4000 字符**的行截断为 4000 字符 + `…`（最多 4001 字符）；主进程和渲染层各自再做一次防御性截断。
- sidecar 事件：`{seq, stream: "stdout" | "stderr" | "system", line}`，`seq` 每轮从 1 重新编号、单调递增；`system` 目前只由渲染层边界行使用。
- 后端待取缓冲：desktop sidecar 使用 **2048 行**（`max_pending_lines`，比 Tk 版默认 400 行更大的突发余量）；监控线程有输出时连续排空、无输出才休眠 10ms，进程结束前再排空一次尾行。
- 极端突发导致待取缓冲溢出时，sidecar 会在结束前追加一行「（输出过快，已省略 N 行）」。
- 界面日志上限：**600 行 / 256 KB**；超出丢弃最早的行并显示丢弃提示；「清空日志」清空当前缓冲。
- 日志面板是 `role="log" aria-label="脚本运行输出"`，每行包含序号与文本；运行中自动跟随到底部。
- 日志不写入磁盘（`artifacts/` 里的 sidecar 日志只有 `automation started/finished status=… suffix=… elapsed=…` 这类元信息，不含脚本输出与设备 ID）。

## 7. 停止与关闭清理语义

- **停止按钮**：状态先变 `stopping`；POSIX 下向脚本所在的独立进程组发送 `SIGTERM`，等待 `STOP_GRACE_SECONDS = 3.0` 秒仍未退出则 `SIGKILL`；Windows 下优先 `taskkill /T /F /PID <pid>` 结束整棵进程树，失败再回落 `terminate()/kill()`。最终状态为 `stopped`。
- **关闭控制台（运行中）**：渲染层确认「停止脚本并关闭」后，主进程先执行与停止按钮相同的停止逻辑，再关闭窗口；确认框取消或 `Esc` 则脚本继续运行。投屏共窗模式下，运行中关闭投屏窗口同样弹确认框；确认后先停止脚本再关闭投屏窗口，关闭后日志不留存。空闲（`idle`）独立控制台在打开投屏时被迁移关闭，不属于用户关闭运行中脚本。
- **关闭应用**：`before-quit` 先兜底停止运行中的脚本；sidecar 的 shutdown 再停止一次并等待最多 2 秒，然后关闭设备 Provider 并退出。退出后不得残留 Electron / sidecar / 脚本（含脚本自己启动的子进程）。
- **sidecar 意外退出**：主进程把状态降级为 `failed`，错误文案「设备服务已中断，正在运行的脚本已结束。」。
- **输出监控异常**：sidecar 把状态降级为 `failed`，错误文案「自动化脚本输出处理已中断。」并推送 `automation.error`。

## 8. 错误文案（界面直接展示）

| 场景 | 文案 |
| --- | --- |
| 已有脚本运行 | 已有自动化脚本正在运行，请先停止或等待结束。 |
| 设备已断开 | 该设备已经断开，请刷新设备列表。 |
| 不支持设备（WPD/HarmonyOS） | 当前设备不支持运行自动化脚本，请选择 Android 或 iPhone。 |
| 后缀不被当前系统支持 | 当前系统不支持 <后缀> 脚本，可用类型：<列表>（无扩展名显示「无扩展名」） |
| 脚本路径不合法 | 脚本路径不合法，请从脚本列表中选择。（空值/非字符串/相对路径/超过 4096 字符/含 NUL） |
| 预设脚本目录不可用 | 预设脚本目录不可用，请检查应用安装包是否完整。 |
| 脚本不在预设目录 / 不存在 | 只能运行预设脚本目录中的脚本。 / 预设脚本目录中没有该脚本，请重新选择。 |
| 脚本是符号链接或不是普通文件 | 只能运行预设脚本目录中的普通脚本文件，不能是符号链接。 / 只能运行预设脚本目录中的普通脚本文件。 |
| 脚本列表读取失败 | 读取脚本列表失败。（后接具体中文原因） |
| 参数不合法 | 脚本参数不正确。 / 设备参数不正确。 / 自动化参数不正确。 |
| 渲染层前置检查 | 请从脚本列表中选择脚本。 / 请先从脚本列表中选择一个脚本。 / 请先连接并选中 Android 或 iPhone。 |
| 非控制台窗口调用 | 自动化脚本控制台尚未打开。 |
| 主进程未接入该能力 | 当前桌面端尚未接入自动化脚本控制台，请使用包含该功能的主进程版本。 |
| 脚本无法启动 | 无法启动自动化脚本，请检查脚本权限和运行环境。 |
| 无等待中的脚本时发送下一步 | 当前没有等待继续的自动化脚本。 |
| 发送下一步信号失败 | 向脚本发送继续信号失败，请重新运行脚本。 |

## 9. 与 Tk 主应用的差异

| 维度 | Tk 主应用（`app.py`） | TypeScript 桌面前端（`desktop/`） |
| --- | --- | --- |
| 窗口 | Tk 非模态独立控制台 | 投屏存在时内嵌投屏窗口右侧 420px 面板；无投屏时独立 `BrowserWindow`（`?panel=automation`） |
| 进程结构 | `app.py` 进程内 `automation_backend` + Tk UI | Electron 主进程 + Python sidecar（JSON Lines）+ React 渲染层 |
| 脚本来源与选择 | 原生文件选择框 + 可手动输入绝对路径 | 仅预设目录 `examples/automation` 的下拉列表（自绘 `<select>`），无原生文件选择框/路径输入框；启动前主进程额外做 realpath containment 校验 |
| 脚本类型 / 环境变量 / 校验 / 停止语义 | `automation_backend.py` | 同一份 `automation_backend.py`（sidecar 导入），主进程启动前再做预设目录与后缀校验 |
| 单行日志上限 | 4000 字符 + `…` | 相同，主进程/渲染层再加防御性截断 |
| 后端待取缓冲 | 默认 400 行 | 2048 行（desktop sidecar 覆盖） |
| 界面日志上限 | 600 行 / 256 KB | 相同（`useLogStream`） |
| 状态同步 | Tk 事件/轮询 | `automation.state` 事件 + 2 秒（隐藏时 6 秒）轮询兜底 |
| 下一步信号 | 无按钮：`_poll` 检测到 `runner.awaiting_next` 时自动 `signal_next()`，保持连续运行 | 「下一步」按钮 + `awaitingNext` 状态；仅 `running && awaitingNext` 且无 busy 时可点，由用户逐步骤推进 |
| 结束后的设备显示 | 不在运行即显示当前选中设备 | 当前实现仍显示该轮固定设备（待 shell 评估是否对齐） |
| 已验证宿主 | Windows（Android 真机）、macOS（iPhone/Android 真机） | macOS（iPhone 真机；安装版 E2E 16 项检查通过；2026-12-21 投屏共窗面板在隔离开发版 + 真实 Xiaomi 14 上 21/21 通过；2026-12-23 预设目录下拉选择器随本地 0.1.52 构建替换安装版，隔离安装版 + 真实 Xiaomi 14 独立控制台 19/19、投屏共窗面板 8/8，见第 10 节 E 层） |

## 10. 验证状态（2026-10-23；2026-12-21、2026-12-23、2026-12-25、2026-12-26 补充）

> 2026-12-25 当天预设目录只保留 `pdd_goods_ocr_search.py`；以下 A–E 层历史记录中出现的 `device_info.py`、`verify_real_device.py`、`pdd_product_browser.py` 均已于该日删除。控制台同日进一步精简并新增「OCR 目标」输入，隔离安装版 CDP 冒烟验证（字段显示/输入、无重复卡片与说明、420px 无横向溢出）；当时未重跑真机完整流程。2026-12-26 新增 `pdd_multilang_history_visit.py`、控制台「下一步」按钮与 `awaitingNext` 状态，两个示例脚本都改为下一步信号驱动（见 H 层）。

### A 层：sidecar 自动化测试（已完成）

- `desktop/tests/test_sidecar_automation.py` **16 项全部通过**：8 项协议/参数校验（含 `ping` 协议号、`automation.stop` 空闲返回 idle、重复运行拒绝、无效脚本/目录/后缀、未知设备、不支持设备、`automation.state` 不含设备 ID），7 项真实 iPhone（真实 `examples/automation/device_info.py` 运行、环境变量注入、流式日志、退出码 3、停止后根/子进程均消失、长行截断为 4001 字符、2000 行突发仍有界），1 项 shutdown 清理进程树。
- 全套 `cd desktop && python3 -m unittest discover -s tests` → **Ran 29 tests, OK**（3.0 秒，当前协议 3）。
- 协议 3 由 desktop-shell 为「传输文字」通道升级；automation 的 IPC 名、sidecar 方法、事件字段、4000+… 截断均未变化。

### B 层：安装版真实设备端到端（已通过，2026-10-23 14:33）

- 目标：14:22 打包的安装版 `/Volumes/ExtSSD/Applications/手机最近媒体.app`（ad-hoc 签名冻结产物，侧车协议为该次打包时的版本 = 2），真实 iPhone；`idevice_id -l` 可见 1 台设备。
- 结果：`installed/e2e-report.md` / `e2e-report.json` 记录 **16 项检查全部通过**（总耗时约 6.3 秒），B1–B5 全覆盖：
  - B1 主窗口真实点击顶栏「自动化脚本」→ 控制台独立窗口出现（标题/页头核验为「自动化脚本 · 手机最近媒体」，URL 带 `?panel=automation`），初始 idle + 当前真实设备快照；
  - B2 经控制台真实 IPC 运行 `examples/automation/device_info.py`：开始即返回 running，**运行中**就收到 14 行流式日志（`automation.log` 的 `seq` 严格递增），终态 `succeeded` / 退出码 0，界面显示「完成 · 退出码 0 · 耗时 0.2 秒」，日志含真实 `PHONE_DEVICE_PLATFORM=ios`、真实 UDID 行、机型标识 `iPhone18,1`、iOS `27.0.1`、系统构建号与「以上信息均来自真实命令输出」；再点真实 UI「运行」按钮重跑同样成功；
  - B3 长脚本（打印根/子进程 PID、循环输出）经真实 UI「停止」按钮停止 → 终态 `stopped`（界面「已停止 · 耗时 0.1 秒」），根进程与脚本自己启动的子进程均消失（PID 存活性检查）；
  - B4 运行中触发窗口关闭 → 渲染层自定义确认框「脚本仍在运行」出现，点「停止脚本并关闭」→ 控制台窗口关闭、根/子进程清理、主窗口仍存活；
  - B5 运行中通过 CDP `Browser.close` 优雅退出应用 → Electron 主进程退出、全部窗口关闭、脚本进程树清理（主进程 `before-quit` + sidecar shutdown 两层兜底），进程快照对比无新增残留进程。
- 证据：`desktop/artifacts/manual-test/automation-e2e/installed/` 下 `00-main-window.png`（主窗口）、`01-console-idle.png`（控制台首屏，可交视觉评审）、`02-console-device-info-top.png`（完成后状态/脚本信息）、`03-console-device-info-log-tail.png`（真实日志尾部，设备 ID 行已裁掉）、`04-console-stopped-top.png`（已停止）、`electron.log` 与报告（`artifacts/` 被 git 忽略）。
- 说明：安装版冻结于打包时的 sidecar 协议 2；仓库当前协议 3（传输文字通道）不影响 automation 语义，A 层测试在协议 3 下同样全绿。E2E 驱动脚本见同目录 `run-e2e.mjs`，测试计划见 `TEST_PLAN.md`。

### C 层：pdd_goods_ocr_search.py 示例脚本（2026-12-21，通过）

- 前置：隔离安装版 0.1.52（全新 `PMD_ARTIFACTS_DIR`、CDP）、真实 Xiaomi 14（Android 16，1200×2670，序列号 `d490e50d`）停在拼多多搜索页；macOS 的 `pmd-ocr` helper 由应用自动注入。
- 默认配置（3 个示例 goodsId +「后天达」）经控制台 `window.desktop.startAutomation` IPC 启动（当时版本的控制台仍带系统原生文件选择框，测试跳过该框、未点击「选择脚本…」；2026-12-23 已移除原生选择框，见 E 层）：3 条全部未命中、逐条返回搜索页，终态 `failed` / 退出码 3，界面「失败 · 退出码 3 · 耗时 1 分 25 秒」，共 64 条自动化事件，console error/warning 均为 0。
- 通过启动环境 `PDD_GOODS_OCR_CONFIG` 指定临时配置（2 个 goodsId +「本店近期」）：第 1 条 OCR 6.1 秒命中「本店近期2.1万单仅2小时发货」，终态 `succeeded` / 退出码 0，界面「完成 · 退出码 0 · 耗时 18 秒」，手机留在该商品页；console error/warning 均为 0。
- 前置条件不满足（手机不在搜索页）时脚本退出码 1，控制台显示「失败 · 退出码 1」和「未找到拼多多搜索输入框…请先在拼多多打开搜索输入页后再运行。」
- 证据：`desktop/artifacts/manual-test/pdd-goods-ocr-20261221/`（ignored），含 `console-default-all-miss.json`、`console-env-config-success-first.json`、`console-preflight-not-search-page.json` 与截图；脚本单测 30 项、全量根测试 281 OK (skipped=17)。**限制**：仅 Xiaomi 14 / Android 16；只识别当前可见屏、不滚动；3 个示例 ID 验证时均未出现「后天达」，命中路径用页面实际出现的其他文案验证；Windows 与其它设备未验证。

### D 层：投屏共窗脚本面板（2026-12-21，开发版通过；未打包安装版）

- 前置：隔离开发版 Electron（当前仓库源码构建，独立 `PMD_ARTIFACTS_DIR`/userData、CDP 9361）+ 真实 Xiaomi 14；正常安装版进程保持运行未操作；无 mock 设备；脚本夹具 `long_shared_probe.py` 只输出 tick/PID、不访问设备或网络。
- 完整流程脚本 `shared_probe.mjs` 21 项检查全部通过：
  - 无投屏时主窗口入口打开独立控制台；点击开启投屏后空闲控制台被迁移并入投屏窗口，只存在主窗口 + 投屏窗口；布局 `innerWidth=980`、`stage x=0 w=516`、`panel x=516 w=420`、`dock x=936 w=44`（516+420+44=980），面板初始展开且 Dock `aria-pressed=true`。
  - 面板收起后窗口宽 560、`aria-pressed=false`；Dock 再点重开宽 980；再收起后从主窗口入口打开仍只展开同一投屏窗口，页面仅 2 个；全屏 2560×1440 时面板 `x=2096 w=420`（绝对定位覆盖抽屉），避开顶栏与 Dock。
  - 经 `window.desktop.startAutomation` 启动 `examples/automation/device_info.py`（跳过当时版本的原生文件选择框；2026-12-23 已移除该选择框，见 E 层）：真实执行完成、退出码 0，随后真实点击面板「运行」按钮重跑成功；长脚本真实启动、面板「停止」（退出码 -15、PID 退出）与重跑；运行中收起面板后脚本仍 running，日志 45→50 行且 Dock `data-attention=true`。
  - 面板内 Esc 不触发 Android 返回（sidecar `key.back` 0→0）且面板收起；面板外 Esc `key.back` 0→1 且面板保持。关闭确认框出现时窗口仍开、脚本仍运行；框内 Esc 取消且不触发返回；设置页打开后确认框 scrim z=120 > 设置 z=100 且 `elementFromPoint` 命中对话框；再次关闭后点「停止脚本并关闭」：只剩主窗口、脚本 `stopped`/退出码 -15/PID 已退出。
- 离线：typecheck、build、renderer **365/365**、MCP **24/24**、`desktop/tests` discover 839（**Ran 826, OK, skipped=13**）、根 `tests` **281 OK (skipped=17)**。
- 最终日志抑制：迁移关闭尚在加载的空闲独立控制台时 `ERR_FAILED (-2)` 不记作加载失败；因手机从 USB 断开，改以无设备探测验证（`migration_log_probe.json`：`automationPages=0`、`mirrorPages=1`、`startup.log` 无「自动化控制台加载失败」）。完整 21/21 在加该标记前的构建上通过（`closing` 改动只影响关闭时的错误日志）。
- 证据与限制：`desktop/artifacts/manual-test/mirror-shared-window-20261221/report.md`（ignored）。保留的 `shared_probe.first-layout-check.json` 是修正断言前的 20/21 原始输出（唯一 FAIL 为漏算 44px Dock 的测试公式，实际数据证明布局正确）；修正后 21/21 输出/截图因后续清理步骤覆盖，仅恢复 4 张 JPEG 预览（`screens/recovered-*`）。验证末尾手机从 USB 消失（`adb devices -l` 为空、系统 USB 无 Xiaomi，正常安装版既有投屏随 `mirror.device-lost stream-ended` 结束）；未打包/替换安装版。未验证原生文件选择框、运行中/已结束独立控制台保留的 UI 场景、真实系统 Cmd/Ctrl+C 守卫、真实 iPhone/Windows。
### E 层：预设脚本目录选择与 pdd_product_browser.py（2026-12-23，离线验证 + 打包替换 + 隔离安装版真机验证）

- 变更：桌面端脚本选择从系统原生文件选择框/路径输入框改为预设目录下拉列表；删除 IPC `automationSelectScript` 与选择框处理器，新增 `automationListScripts`（`pmd:automation-list-scripts`）；主进程 `automationScriptDirectory()` 解析开发态仓库 `examples/automation` 或安装版 `app.getAppPath()/examples/automation`，`handleListAutomationScripts()` 调用共享 `listAutomationScripts`，启动校验调用 `resolveAutomationScriptPath`（realpath containment、非符号链接普通文件、后缀、≤4096，中文错误）；渲染层 `useAutomationSession` 挂载加载列表并支持 `reloadScripts`/`selectScript`，轮询状态不覆盖用户新选择；`ScriptPanel` 为带 label 的 `<select>` + 刷新/重试，含状态与禁用态；标签改「预设」；新增 `examples/automation/pdd_product_browser.py`（见第 3 节）与 `tests/test_pdd_product_browser.py` 14 项；旧版 Appium 回退路径将 `RemoteConnection` 连接超时设为 30 秒。
- 打包：`package_macos_app.sh` 复制 `$REPO_ROOT/examples/automation` 到 `Contents/Resources/app/examples/automation` 并清理 `__pycache__`/`.pyc`；`package_windows_stage.py` 与 `package_windows_app.sh` 复制到 `resources/app/examples/automation`（排除缓存）；两边必需文件校验含 `device_info.py`、`verify_real_device.py`、`pdd_goods_ocr_search.py`、`pdd_goods_ocr_search.config.json`、`pdd_product_browser.py`；桌面端 Python 单测新增 staging 必需文件与缓存清除断言。**打包与替换**：2026-12-23 执行 `cd desktop && bash scripts/package_macos_app.sh --hdc-dir /Applications/dev/harmony-hdc` 成功，随后恢复发布 DMG 原始文件并校验 sha256 `ec2a0046…`；安装前温和退出用户应用并把旧安装版备份至 `/tmp/Phone Media-0.1.52-before-script-picker-20261223.app`，再用 `ditto` 替换 `/Applications/Phone Media.app`；替换后 `codesign --verify --deep --strict` 通过、版本 0.1.52、`.pyc`/`.pyo`/`__pycache__` 0、`Resources/app/examples/automation` 含 `README.md`、`device_info.py`、`pdd_goods_ocr_search.py`、`pdd_goods_ocr_search.config.json`、`pdd_product_browser.py`、`verify_real_device.py`，关键文件哈希与仓库一致（`main.js` 与 `pdd_product_browser.py`）。
- 离线验证：`cd desktop && npm run typecheck` 通过；`npm run build` 通过；`npm run test:renderer` **392/392**（新增 `automation-scripts.test.ts` 8 项、`automation-script-picker.test.ts` 6 项）；`node --test tests/mcp-server.test.cjs` **24/24**；根 `python3 -m unittest discover -s tests` **295 OK (skipped=17)**（含 `test_pdd_product_browser.py` 14 项）；从仓库根运行 `python3 -m unittest discover -s desktop/tests` **874 OK (skipped=12)**（打包相关新增 2 项）；`py_compile`、`bash -n`、`git diff --check` 通过。
- 安装版实测（2026-12-23 17:36 构建；独立 `PMD_ARTIFACTS_DIR`，不操作正常安装版数据）：
  - 独立控制台（CDP 9381，主窗口 + `?panel=automation`，真实 Xiaomi 14，**19/19**）：预设下拉仅列安装包内 4 个脚本（`device_info.py`、`pdd_goods_ocr_search.py`、`pdd_product_browser.py`、`verify_real_device.py`，绝对路径位于 `Resources/app/examples/automation`）、首项占位「请选择脚本」、label 关联、无 file input/「选择脚本」按钮、`chooseAutomationScript` 为 undefined、刷新常驻；`device_info.py` 选中显示名称/「预设」标签/目录，点击运行后运行中 select/运行/刷新禁用、停止可用，完成后状态 `succeeded`、退出码 0、界面「完成 · 退出码 0 · 耗时 0.3 秒」、17 行日志；刷新后列表与选择保留；`pdd_product_browser.py` 从下拉选择并点击运行，运行中禁用态正确，无 Appium Server 时 0.2 秒失败、退出码 1、界面「失败 · 退出码 1」、日志 `Connection refused`，本轮失败日志不含设备序列号；直接从 IPC 启动预设目录外既有 `.py` 被「只能运行预设脚本目录中的脚本。」拒绝且状态未变；主窗口/控制台 console error/exception 0。
  - 投屏共窗（CDP 9382，独立 runtime，真实 Xiaomi 14，**8/8**）：开启实验功能并打开空闲独立控制台后开启投屏，空闲控制台并入投屏窗（`automationPages=0`、窗口 980、右侧面板 420、真实 native H.264 画面）；共享面板下拉列出同一批 4 个脚本、label/刷新/不溢出；选中并运行 `device_info.py` 完成（运行中 select/运行/刷新禁用、停止可用），界面恢复可用；正常关闭投屏窗后 sidecar 日志 `mirror.stop done ... stopped=True`、无残留 scrcpy/Electron/sidecar，console error 0。报告与截图见 `artifacts/manual-test/script-picker-20261223/`。
- 限制：`pdd_product_browser.py` 未在真实 Appium Server/UiAutomator2 下完整循环浏览（仅验证安装版下拉启动与无 Server 时连接失败，旧客户端兼容补丁也只验证到连接拒绝阶段；含真实 `--udid`/环境序列号在线校验与滑动返回未在 Appium 会话验证）；Windows 打包复制/安装版与真实 iPhone/其他 Android 未验证；线上 0.1.52 发布包仍为 2026-12-17 原构建（不含本改动），仅本机安装版已替换；旧安装版备份 `/tmp/Phone Media-0.1.52-before-script-picker-20261223.app`。

### F 层：控制台精简、只保留 OCR 脚本与 OCR 目标输入（2026-12-25）

- 按用户要求：预设目录只保留 `pdd_goods_ocr_search.py`（及配置），删除 `pdd_product_browser.py`、`pdd_product_browser.config.json`、`device_info.py`、`verify_real_device.py` 与 `tests/test_pdd_product_browser.py`；`package_macos_app.sh`、`package_windows_stage.py`、`package_windows_app.sh` 及 `desktop/tests/test_package_windows_stage.py`、`desktop/tests/test_sidecar_automation.py` 同步收紧。
- 控制台精简：`ScriptPanel.tsx` 移除重复的脚本文件卡片（名称/路径/「预设」标签）、顶部「支持 .py…」说明、底部「脚本来自预设目录…」说明；输入区去掉 goodsId 下方的解释段落，goodsId 改为 3 行紧凑且无 resize 手柄的 textarea，新增「OCR 目标」单行 input（maxLength 1000，placeholder「如：后天达」）；两个输入标签固定宽度以保证输入框左对齐，保留刷新、运行/停止、错误与空列表提示。
- 接线：`AutomationRunRequest.goodsIds?` 与新增 `expectedText?` 经 preload IPC → 主进程（校验字符串、trim、≤8000 / ≤1000 字符，中文错误）→ sidecar（同校验，非空才写入 `extra_env` 的 `PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT`）→ `automation_backend.build_script_command` / `AutomationScriptRunner.start` 的可选 `extra_env`；仅选中 `pdd_goods_ocr_search.py` 时显示并发送两个输入，留空使用同目录配置。
- 离线验证：`npm run typecheck` rc=0；`npm run build` 通过（`index-Bi4fybd_.js`、`index-CzuM-UqO.css`）；`npm run test:renderer` **393/393**；根 `tests` **282 OK (skipped=17)**；`desktop/tests` **873 OK (skipped=12)**；`py_compile`、`bash -n`、`git diff --check` 通过。
- 安装版：0.1.52 本地构建重新打包并替换 `/Applications/Phone Media.app`，`codesign --verify --deep --strict` 通过、`.pyc` 0、`examples/automation` 仅含 `README.md`、`pdd_goods_ocr_search.py`、`pdd_goods_ocr_search.config.json`；发布 DMG 已恢复并校验原始 sha256 `ec2a0046…`；旧安装版备份 `/tmp/Phone Media-0.1.52-before-ocr-cleanup-20261225.app`；包内 backend `28854307…`、sidecar `a13751ae…`、main `23de91b4…`、preload `654f7a11…`、renderer JS `71c0028c…`、CSS `040dfd43…`；正常应用已重启（无远程调试）。
- 隔离安装版 CDP 冒烟（全新 `PMD_ARTIFACTS_DIR`，无真机操作）：下拉仅含「请选择脚本」与 `pdd_goods_ocr_search.py`；选中后标签为「选择脚本」「商品 goodsId」「OCR 目标」，goodsId textarea rows=3/maxLength=8000/placeholder「多个用逗号、空格或换行分隔」，OCR 目标 input type=text/maxLength=1000/placeholder「如：后天达」；无 `.script-file` / `.panel-caption` / `.script-hint` / `.script-goods-note` / `.script-row`，console error 0；输入 `991759644807,1036716899861,1017136735339` 与「后天达」后值保持；980px 与 420px 视口均无横向溢出，420px 下两行标签宽 92、输入 x=132 对齐；截图 `/tmp/pmd-ocr-cleanup-final-wide.png`、`/tmp/pmd-ocr-cleanup-final-420.png`（临时，不提交）。
- 限制：本轮未在真实设备上重跑 OCR 搜索链路，也未做输入注入后的真实脚本端到端；Windows 与其他机型未验证；线上 0.1.52 发布包仍为 2026-12-17 构建，仅本机安装版替换。

### G 层：OCR 搜索输入改为剪贴板粘贴并移除预热（2026-12-25）

- 背景：用户反馈控制台运行 `pdd_goods_ocr_search.py` 时，`adb shell input text` 写入拼多多搜索框的链接被搜狗中文输入法逐字改写成中文；同时每次运行都会先做一次多余的 OCR 预热截图与识别。
- 实现：`examples/automation/pdd_goods_ocr_search.py` 新增 `find_app_python_dir` / `_load_clipboard_watch_class` / `ClipboardPaster`，延迟加载应用自带 `python/android_clipboard_watch.py`（安装版 `Contents/Resources/app/python`、开发态 `desktop/python`，可用 `PHONE_MEDIA_PYTHON_DIR` 覆盖）并使用随包 `native/scrcpy-server.jar` 的只读控制通道；清空搜索框后以 `set_clipboard(url, paste=True)` 粘贴链接并校验，失败时逐字删除后再粘贴一次，全程不切换/不读取系统输入法（会把当前链接写入手机剪贴板）。每个脚本运行只启动一次剪贴板通道并在 `finally` 停止；SIGTERM 转为 `KeyboardInterrupt` 以便控制台停止时回收远程 helper 与 forward。移除 `OCR_WARMUP_TIMEOUT` 与启动预热截图/OCR 调用，首个商品页直接执行首次 OCR。`tests/test_pdd_goods_ocr_search.py` 新增 7 项测试（不出现 `input text`、清空+粘贴、逐字删除降级、失败报错、剪贴板通道生命周期/错误包装、安装版/开发态/环境变量目录发现、预热代码移除），共 **37 项**通过；根 `tests` **289 OK (skipped=17)**。
- 真机验证（真实 Xiaomi 14 / Android 16，1200×2670，默认搜狗中文九宫格，未切换输入法）：从仓库布局与模拟安装版布局（`app/python` + `app/native` 符号链接）各运行 1 个 goodsId `991759644807` + 预期「发货」，均退出码 0；链接原样写入搜索框，点击搜索后第 1 次 OCR 均命中「未发货秒退」，分别用时 6.6 秒与 4.4 秒，无预热日志；运行后输入法仍为原搜狗输入法、无残留 `pmd-clipboard-*` 文件。曾遇一次 PDD 当前页无顶部「搜索」按钮导致预检失败（页面状态问题，重新回到搜索页后成功）。
- 安装版统一验证（2026-12-25，与 F3 相册功能同一构建）：`npm run typecheck`、`npm run build`（`index-Bk1mXtJW.js`/`index-CzuM-UqO.css`）、`npm run test:renderer` **401/401**、`desktop/tests` **881 OK (skipped=12)**、根 `tests` **289 OK (skipped=17)** 全部通过；重新打包并替换 `/Applications/Phone Media.app` 0.1.52（`codesign --verify --deep --strict` 通过、`.pyc` 0、示例目录仅 3 文件；sidecar `37181db7…`、example script `93e6aae6…`、main `d2f6dfb0…`、preload `654f7a11…`、renderer JS `1b282e83…`、CSS `040dfd43…`；发布 DMG 已恢复原始 sha256 `ec2a0046…`；旧安装版备份 `/tmp/Phone Media-0.1.52-before-ocr-f3-20261225.app`）。隔离安装版 CDP 打开自动化控制台，选择 `pdd_goods_ocr_search.py`，填 goodsId `991759644807`、OCR 目标「发货」后点击运行：退出码 0，日志出现「正在准备剪贴板粘贴通道（不切换输入法）…」「剪贴板粘贴通道已就绪。」「已清空搜索框旧内容并通过剪贴板粘贴链接，界面结构校验一致。」，无任何预热步骤；该次商品页加载较慢，首次 OCR 命中在点击搜索后 23.4 秒（命中片段含「未发货秒退」），console error 0；手机随后停留在该商品页。限制：未重跑全部 20 个 goodsId 或 Windows/其他机型。

### H 层：下一步信号按钮、pdd_multilang_history_visit.py 与 OCR 步进（2026-12-26）

- 需求/范围：控制台新增「下一步」按钮；两个示例脚本的所有用户步骤改为等待该信号；新增 `pdd_multilang_history_visit.py` 依次完成 中文 → 老挝语（App 选项 `ภาษาไทย`，Thai）→ 蒙古语（`Монгол`）历史浏览第一个商品；旧 `pdd_goods_ocr_search.py` 也改为下一步信号步进。只更新本机 macOS 安装版；线上 0.1.52 未更新。
- 实现：
  - 后端 `automation_backend.py`：新增 `NEXT_SIGNAL_MARKER="@@PMD_NEXT@@"`、`NEXT_SIGNAL_COMMAND="next"`；`build_script_command` 固定注入 `PHONE_MEDIA_AUTOMATION_CONTROL=1`（`extra_env` 不可覆盖）；脚本 stdin 改为可写的 UTF-8 文本管道；reader 按整行精确拦截 marker，不进入待取缓冲、日志或事件；`awaiting_next` / `signal_next()`（仅运行中且等待时写 `next\n` 并 flush；失败返回 False）；结束、停止或退出时复位并关闭 stdin。
  - sidecar `automation.next`（加入 `_CONTROL_METHODS` 白名单）校验 running + awaitingNext + runner.awaiting_next，成功返回最新 state、失败给出中文错误；监控线程同步并广播 `awaitingNext`。主进程 IPC `pmd:automation-next`、preload/contract `signalAutomationNext`、`AutomationState.awaitingNext`（旧 sidecar 缺省 false）。renderer：`ScriptPanel` 三按钮 `运行 / 下一步 / 停止`（仅 `running && awaitingNext && busy===null` 时可点；发送中「正在继续…」禁用）、`describeStatus` 等待时显示「等待下一步」（warning 色）、`useAutomationSession.signalNext()` 带状态事件版本防回退；独立控制台与投屏共窗 420px 面板均已接线。Tk `_poll` 检测到 `awaiting_next` 时自动 `signal_next()`（无按钮，自动继续）。
  - `examples/automation/pdd_multilang_history_visit.py`（新增，16 项单测）：任意拼多多页面 →（必要时先切中文）→ 个人中心 → 历史浏览 → 日期分组下第一条商品（点图片区域，不点顶部推荐卡片）→ 老挝 + ภาษาไทย → 再打开历史第一个商品 → `English` 中转（泰语界面国家列表只有一项不可滚动）→ `Mongolia` + `Монгол` → 再打开历史第一个商品；末态蒙古语商品详情。全部用户步骤 `NextStepper.wait`（提示 + marker + 读 stdin），页面判定/加载的内部条件轮询仍自动；纯标准库 + adb/uiautomator，无额外输入。
  - `examples/automation/pdd_goods_ocr_search.py`：新增 `NextStepper`；3 类门控（开始检查搜索页 / 每个 goodsId 输入并搜索前 / 未命中或最后一条回搜索页前）；新增 5 项单测（共 42）。
  - 打包：`desktop/scripts/package_macos_app.sh`、`desktop/scripts/windows/package_windows_stage.py`、`desktop/scripts/package_windows_app.sh` 的必需文件列表加入新脚本；`examples/automation/README.md` 与根 `docs/automation-scripts.md` 同步。
- 离线验证：`cd desktop && npm run typecheck`、`npm run build`（`index-9nwkZi4L.js`、`index-zpfUI00o.css`）、`npm run test:renderer` **405/405**；根 `tests` **320 OK (skipped=17)**（新脚本 16 项）；`desktop/tests` **889 OK (skipped=12)**；`py_compile`、`bash -n`、`git diff --check` 通过。
- 打包与安装：`cd desktop && bash scripts/package_macos_app.sh --hdc-dir /Applications/dev/harmony-hdc` 成功；`/Applications/Phone Media.app` 替换为 0.1.52 本地构建（`codesign --verify --deep --strict` 通过、`.pyc`/`.pyo`/`__pycache__` 0、示例目录含 README、配置与两个脚本）。包内 `automation_backend.py`、`sidecar.py`、新脚本（053601aa…）、OCR 脚本（f99e9a48…）与仓库一致。发布 DMG 已恢复并用 sha256 校验为原发布包 `ec2a0046…`；旧安装版备份 `/tmp/Phone Media-0.1.52-before-multilang-20261226.app`。注：打包时 `examples/automation/README.md` 尚未更新，最终包内该 README 为更新前版本（6736 B）；之后只更新了仓库文档与 Tk `app.py`（不在 Electron 安装包内），桌面端功能文件未再改动。
- 隔离安装版真机验证（macOS 0.1.52 安装版，独立 `PMD_ARTIFACTS_DIR`，CDP 9388，主窗口 + 独立自动化控制台；真实 Xiaomi 14 / Android 16，1200×2670）：
  1. 下拉列表含 `pdd_goods_ocr_search.py`、`pdd_multilang_history_visit.py`；选中脚本2时不显示 goodsId/OCR 输入框，存在运行/下一步/停止三按钮；选脚本后运行可用、「下一步」禁用。等待时「下一步」启用（文案「下一步」）、状态「等待下一步」+ warning tone、运行按钮禁用、停止可用；日志有「等待下一步：…」而无 `@@PMD_NEXT@@`；点击后状态回到运行中、按钮禁用（「正在继续…」），下一次等待再次启用。**从蒙古语商品详情页起（含先切中文）** 全程 28 次等待 / 28 次点击 → 「完成 · 退出码 0 · 耗时 3 分 44 秒」，三阶段商品标题均输出，事件流 28 条 awaitingNext 与 28 条等待提示，console error/exception 0。此次窗口曾被系统判定不可见，DOM 日志受 requestAnimationFrame 节流短暂滞后（即时 DOM 日志计数报警），事件与最终日志一致（最终补齐 28 条），不是功能失败。
  2. 从中文个人中心再跑一次控制台全流程：**23 次等待 / 23 次点击**，harness 全部检查为真；终态「完成 · 退出码 0 · 耗时 3 分 0 秒」（`elapsedMs=180288`），最终 DOM 67 行日志含 23 条等待提示、0 条 marker，三阶段标题（中文/泰语/蒙语）均输出，手机最终停在蒙古语商品详情页，console error 0。
  3. OCR 脚本：手机在中文界面并停在拼多多搜索页；控制台选 `pdd_goods_ocr_search.py`，输入 goodsId `991759644807`、OCR 目标「发货」并点「运行」；2 次等待（「检查手机是否停在拼多多搜索页…」「输入第 1/1 个商品链接并点击搜索…」）各点一次「下一步」；脚本自动准备剪贴板通道、粘贴链接（界面结构校验一致）、点击搜索、等待商品页并 OCR，第 1 次 OCR 命中「快速发货」；终态「完成 · 退出码 0 · 耗时 35 秒」，最终 DOM 26 行日志含 2 条等待提示与「OCR 第 1 次命中（21.6 秒）：快速发货」，0 条 marker，console error 0；手机停在该商品页。即时 DOM prompt 计数曾滞后 1 条（rAF），最终为 2/2。
  4. 异常与限制：仅验证 macOS 安装版 + Xiaomi 14 / Android 16。过程中曾有一次从 OCR 结束后的中文商品详情页重跑脚本2，首个 `go_profile` 在 25 秒内未回到个人中心（报「未能进入拼多多个人中心（当前界面：首页）。」）；随后经历史浏览重新进入同一商品后直接调用 `go_profile` 在 8.9 秒成功，并完成上面的中文个人中心运行；根因未定位，如实记录。iPhone、Windows、其它 Android 分辨率/机型未验证；脚本2的坐标按 1200×2670 校准；未测长时多轮/网络异常。

### H2 层：多语言脚本默认顺序调整（2026-12-31，仅离线）

- 默认目标由 `中文, 老挝:ภาษาไทย, 蒙古:Монгол` 改为 `中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语`，严格按该顺序访问 8 种语言的历史浏览第一个商品。
- 单个语言自动补全默认国家：马来语→马来西亚（`Bahasa Melayu`）、日语→日本（`日本語`）、俄语→哈萨克斯坦（`Русский`）、泰语→泰国（`ภาษาไทย`）、蒙古语→蒙古（`Монгол`）、老挝语→老挝（`ພາສາລາວ`）；中文与英语不切换国家。泰语与老挝语是两个独立选项。
- 同步更新 `ScriptPanel.tsx`「目标国家/语言」占位符与各说明文档；`tests/test_pdd_multilang_history_visit.py` 增至 **38 项**，覆盖中/英简称解析、默认顺序、默认国家映射、`resolve_targets` 优先级、完整 8 阶段运行顺序及老挝国家第 4 行 `ພາສາລາວ` 探测。
- 仅离线验证：**当时没有连接真实 Android 手机，未真机验证**；此前真机验证只覆盖中文 → 老挝（`ภาษาไทย`）→ 蒙古（`Монгол`）与 `哈萨克斯坦:Русский → 蒙古:Монгол`。马来语/日语/老挝语界面的页面导航走已有几何兜底与语言弹层动态行距探测。

### H3 层：多语言脚本提速、下一步 → 快捷键与老挝语标签修正（2026-12-31，真机验证）

- 需求：用户要求「脚本不用加过多校验，要快」「增加下一步的快捷键 ->」，随后明确「不要每一步都加下一步，只在跳转到商详需要我点下一步继续」。
- 脚本：`pdd_multilang_history_visit.py` 只在每个目标「打开历史浏览第一个商品（即将跳转商详）」前保留 1 次 `NextStepper.wait()`，默认 8 项共 8 次；去掉阶段开始及内部切换等待。为提速，复用刚读取的个人中心/设置/地区/历史页结构、弹层复用缓存地区页坐标、确认复用最近地区页，删除重复地区页读取与历史/商品重复等待，缩短固定 sleep，`dump_ui` 重试 3→2 次；必要的页面切换确认、国家/语言 OCR、动态探测与地区页 XML 回读保留。
- 真机修正：默认 8 项命令行完整运行（旧版每阶段 2 个等待）前 7 项依次通过，第 8 项老挝语探测第 3–5 行时回读真实选项为老挝文 `ພາສາລາວ`，旧 token `ภาษาลาว`（泰文拼写）不匹配而退出；已修正 token/显示名/别名并保留旧拼写作为兼容输入别名，修复后老挝语单项真机 41.8 秒通过（1 次下一步，退出码 0）。
- 快捷键：新增 `src/renderer/automation/shortcuts.ts` 纯函数；`AutomationPanel.tsx`（投屏内嵌 420px 面板）与 `AutomationConsoleWindow.tsx`（独立控制台）共用，等待时按 →（`ArrowRight`）触发同一 `signalNext()`；仅在 `running && awaitingNext && busy === null`、无输入焦点（禁用的输入控件除外）、无设置页/关闭确认框遮挡、非连发/无修饰键时触发。`ScriptPanel.tsx` 按钮等待时显示 `<kbd>` → 并始终带快捷键 title 与 `aria-keyshortcuts`。无 IPC/协议改动。
- 离线验证：脚本 **38/38**、根 `tests` **390 OK (skipped=17)**、typecheck/build、`test:renderer` **431/431**（新增 2 项快捷键纯函数与接线测试）、`test:mcp` **24/24**。
- 真机验证（macOS 0.1.55 安装版 + Xiaomi 14 / Android 16，1200×2670）：① CDP 操作最终安装版投屏内嵌面板，输入留空默认 8 项，空闲时按 → 不触发；运行后每次等待均用 CDP 真实 ArrowRight 推进（未点按钮），title 与 kbd 均为 →，连续完成前 6 项（中文→英语→马来语→日语→俄语→泰语），第 7 项（蒙古语）开始时手机被用户接管切到抖音聊天（`com.ss.android.ugc.aweme`，最终截图可见），脚本因设置页超时退出码 1（耗时 6 分 16 秒），非脚本或快捷键故障，未再占用手机重试。② 命令行走完整默认 8 项（旧版每阶段 2 个等待）前 7 项通过（377.9 秒），老挝语暴露标签问题；修复后老挝语单项通过。③ 此前中文单项从个人中心 10.5 秒完成。8 种语言均已分别/顺序真机跑通，但最终版一次连续默认 8 项整轮未完成（6/8 后用户接管手机）；独立控制台 → 为单测/接线覆盖，未单独真机按键；Windows/iPhone/其它 Android 未验证。
- 打包：重新构建并安装 `/Applications/Phone Media.app` 0.1.55（协议 21），签名通过、`.pyc` 0、脚本 `c9dfbd8d…` / `index-BL0o5Ig-.js` `cb44a3f2…` / `index-D2kocbwM.css` `b614780d…` / `sidecar.py` `a6763b3a…` 与仓库一致；旧版备份 `/tmp/Phone Media-0.1.55-before-multilang-speed-20261231.app`；测试后退出调试实例并恢复正常启动（无调试端口）。证据：`desktop/artifacts/manual-test/multilang-speed-next-20261231/report.md`（ignored）。

### 未验证（不要当成已完成）

- Windows 宿主与 `.bat/.cmd/.ps1`、`taskkill /T /F` 整树停止路径：代码复用 `automation_backend` 且仅 POSIX 路径在 macOS 实测，Windows 需在 Windows 构建机上跑；
- Linux 宿主；Android 真机（2026-10-23 当时的 B 层无 Android 连接；2026-12-21 仅对 PDD 示例脚本做了真实 Xiaomi 14 验证，见 C 层）；WPD/HarmonyOS 的「不支持运行」界面路径只做过 sidecar 单元测试，未在对应真机上点过；
- 安装版的 Developer ID 签名/公证（只做本机 ad-hoc 签名）。
- 投屏共窗脚本面板（2026-12-21）：完整 21/21 只在隔离开发版 + 真实 Xiaomi 14 上验证；最终仅增加关闭日志抑制标记后手机从 USB 断开，未能在最终二进制重跑全套真机流程；当时版本的原生文件选择框未自动操作（2026-12-23 已移除该选择框，改从预设目录下拉选择，见 E 层）；运行中/已结束独立控制台不强制迁移的 UI 场景未实测；面板内真实系统 `Cmd/Ctrl+C` 守卫仅静态测试覆盖；真实 iPhone、Windows 未验证；未重新打包或替换安装版。
- 预设脚本目录选择器与 `pdd_product_browser.py`（2026-12-23）：离线单测、typecheck/build、打包、替换安装版及隔离安装版 + 真实 Xiaomi 14 的独立控制台 19/19、投屏共窗 420px 面板 8/8 已通过；`pdd_product_browser.py` 未在真实 Appium Server 下完整循环浏览（仅验证安装版下拉启动与无 Server 时连接失败，旧客户端回退路径仅验证到 `Connection refused`），Windows 与真实 iPhone/其他 Android 未验证；线上 0.1.52 发布包仍为旧构建，仅本机安装版替换。

## 11. 复现与测试入口

```bash
# 自动化 sidecar 测试（真实 iPhone 在线时真实设备用例执行；无设备时跳过）
cd desktop && python3 -m unittest discover -s tests

# 只跑自动化测试
cd desktop && python3 -m unittest discover -s tests -p 'test_sidecar_automation.py'

# 拼多多商品链接 + OCR 示例脚本的单测（不连接设备）
python3 -m unittest tests.test_pdd_goods_ocr_search

# 预设脚本列表/路径校验、选择器与输入框接线测试（无需设备）
cd desktop && node --test tests-renderer/automation-scripts.test.ts tests-renderer/automation-script-picker.test.ts
cd desktop && npm run test:renderer

# 真机手工运行前：解锁手机，在拼多多 App 打开搜索页；控制台「选择脚本」下拉列表选择
# pdd_goods_ocr_search.py；可直接在「商品 goodsId」「OCR 目标」输入框填写（留空使用同目录配置）后点运行
```

## 12. 隐私边界

- 设备 ID 只通过环境变量交给脚本，不进入 `AutomationState`、`automation.*` 事件、界面错误或 sidecar 日志；
- 脚本输出只存在于控制台内存与用户可见界面，不落盘、不上传；
- 自动化事件与 sidecar 日志只记录平台、脚本后缀、成败、退出码、耗时；
- E2E 产物默认脱敏（设备 ID 替换为「<设备 ID 已隐藏>」，截图避开脚本打印设备 ID 的行）；
- 桌面端脚本列表 IPC 只接受控制台窗口 sender，只返回预设目录内脚本的名称与路径，不读取设备信息；控制台输入的 goodsId / OCR 目标仅通过本次脚本子进程环境变量传递，不写入状态、事件或日志。
