# 自动化脚本控制台（desktop/）

TypeScript 桌面前端（Electron + React）的「自动化脚本」控制台：先在主窗口「设置」→「实验功能」打开「显示实验入口」，再点主窗口顶栏或投屏窗口右侧 Dock 底部的「自动化脚本」入口；投屏窗口存在时控制台嵌入投屏窗口右侧 420px 面板，无投屏时打开独立窗口。对**当前选中的真实 Android / iPhone** 运行用户自己的本地脚本，流式展示输出，支持停止、关闭控制台与退出应用时的进程清理。入口默认隐藏。

它复用仓库根目录的 `automation_backend.py`（后缀校验、`PHONE_DEVICE_*` 环境变量、独立进程组/整树停止、有界输出），与 Tk 主应用的「自动化脚本」是同一套后端语义；区别在宿主与界面实现（见第 9 节）。共享能力边界、示例脚本与 Tk 版验证见根目录 [docs/automation-scripts.md](../../docs/automation-scripts.md)。

## 1. 能力与边界

- 仅对真实 **iPhone（AFC / libimobiledevice）** 与 **Android（ADB）** 提供脚本执行；Windows WPD 后备通道、HarmonyOS 设备明确拒绝，不提供脚本执行。
- 不做 mock 设备、不内置演示脚本；脚本通过环境变量拿到当前设备信息，应用不向脚本传递其它设备数据。
- 同一时间只允许一个脚本运行；脚本在**开始运行时固定**当前选中的设备，运行期间切换设备不改变本次目标。
- 脚本在本机以子进程运行：stdin 关闭，stdout/stderr 合并后流式读取；进程属于独立进程组（POSIX）或独立进程树（Windows），停止时整组结束。
- 脚本输出只进入控制台日志，不写入 sidecar 日志、memory 日志或自检报告；自动化事件只记录平台、脚本后缀、状态、退出码与耗时。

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

- 脚本必须是绝对路径的普通文件，扩展名不区分大小写；选择框按平台后缀过滤，路径长度上限 4096。
- 安装版（`.app`）中的 Python 解释器来自打包时写入的 `Contents/Resources/app/runtime.json`（`pythonPath`）；开发模式使用启动 sidecar 的 `sys.executable`。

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

- 工作目录固定为**脚本所在目录**；脚本用相对路径读写自己的资源时以该目录为基准。
- `PHONE_MEDIA_OCR` 指向安装包内 `Contents/Resources/app/native/pmd-ocr` 或开发态 `desktop/native/pmd-ocr`。脚本可把截图 PNG 从 stdin 送入该命令，或传 `--image <png>`；成功时 stdout 是单行 JSON（`width/height/elapsedMs/items`，条目含 `text/confidence/box/normalized`），错误写 stderr 并以非 0 退出。默认 accurate，可加 `--fast`；语言固定 zh-Hans/en-US。helper 在非 macOS 或未编译时不会注入该变量，脚本应检查它是否存在，不要伪造。
- 除上述变量外继承启动 sidecar 的进程环境；脚本可以自行调用 `adb` / `idevice` 等本机工具（安装版在 `runtime.json` 里补全 `PATH` 目录）。
- 设备 ID 只通过环境变量交给脚本：不写入主进程状态、界面错误、自动化事件或测试产物。

## 5. 状态机与界面文案

状态字段：`status` 为 `idle | running | stopping | succeeded | failed | stopped`；运行态快照包含 `device`（只有 `name/kind/supported`，不含设备 ID）、`scriptPath/scriptName`、`exitCode`、`startedAt/finishedAt`（Unix 毫秒）、`error`。

| 状态 | 控制台文案 |
| --- | --- |
| idle | 未运行 · 选择脚本后点击运行 |
| running | 运行中 · 已运行 N 秒（每秒刷新） |
| stopping | 正在停止… · 等待脚本进程退出 |
| succeeded | 完成 · 退出码 0 · 耗时 N 秒 |
| failed | 失败 · 退出码 N（或未能读取退出码）· 耗时 N 秒 |
| stopped | 已停止 · 耗时 N 秒 |

- 状态流转只由主进程/sidecar 的真实快照驱动：开始运行时广播 running，停止时广播 stopping，脚本结束后广播 terminal 状态。
- 运行开始时控制台补一行系统边界日志「──── 运行 <脚本名> · <设备类型> · <设备名> ────」，结束时补「──── 完成/失败/已停止 · … ────」；这些边界行由渲染层生成，不属于脚本输出。
- 运行中/停止中主进程返回**本次运行固定的设备快照**；空闲时显示主窗口当前选中的设备。注意：当前主进程在本轮结束（succeeded/stopped/failed）后仍保留该轮设备快照，Tk 版是「不在运行就显示当前选中设备」——这一点 desktop-shell 正在评估是否对齐，验证结论以实际构建为准。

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
| 后缀不被当前系统支持 | 当前系统不支持 <后缀> 脚本，可用类型：<列表> |
| 脚本文件无效 | 请选择有效的自动化脚本文件。 |
| 参数不合法 | 脚本参数不正确。 / 设备参数不正确。 / 自动化参数不正确。 |
| 渲染层前置检查 | 请先选择一个本地脚本。 / 请先连接并选中 Android 或 iPhone。 |
| 非控制台窗口调用 | 自动化脚本控制台尚未打开。 |
| 主进程未接入该能力 | 当前桌面端尚未接入自动化脚本控制台，请使用包含该功能的主进程版本。 |
| 脚本无法启动 | 无法启动自动化脚本，请检查脚本权限和运行环境。 |

## 9. 与 Tk 主应用的差异

| 维度 | Tk 主应用（`app.py`） | TypeScript 桌面前端（`desktop/`） |
| --- | --- | --- |
| 窗口 | Tk 非模态独立控制台 | 投屏存在时内嵌投屏窗口右侧 420px 面板；无投屏时独立 `BrowserWindow`（`?panel=automation`） |
| 进程结构 | `app.py` 进程内 `automation_backend` + Tk UI | Electron 主进程 + Python sidecar（JSON Lines）+ React 渲染层 |
| 脚本类型 / 环境变量 / 校验 / 停止语义 | `automation_backend.py` | 同一份 `automation_backend.py`（sidecar 导入） |
| 单行日志上限 | 4000 字符 + `…` | 相同，主进程/渲染层再加防御性截断 |
| 后端待取缓冲 | 默认 400 行 | 2048 行（desktop sidecar 覆盖） |
| 界面日志上限 | 600 行 / 256 KB | 相同（`useLogStream`） |
| 状态同步 | Tk 事件/轮询 | `automation.state` 事件 + 2 秒（隐藏时 6 秒）轮询兜底 |
| 结束后的设备显示 | 不在运行即显示当前选中设备 | 当前实现仍显示该轮固定设备（待 shell 评估是否对齐） |
| 已验证宿主 | Windows（Android 真机）、macOS（iPhone/Android 真机） | macOS（iPhone 真机；安装版 E2E 16 项检查通过；2026-12-21 投屏共窗面板在隔离开发版 + 真实 Xiaomi 14 上 21/21 通过，见第 10 节） |

## 10. 验证状态（2026-10-23；2026-12-21 补充）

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
- 默认配置（3 个示例 goodsId +「后天达」）经控制台 `window.desktop.startAutomation` IPC 启动（**跳过系统原生文件选择框**，未点击「选择脚本…」）：3 条全部未命中、逐条返回搜索页，终态 `failed` / 退出码 3，界面「失败 · 退出码 3 · 耗时 1 分 25 秒」，共 64 条自动化事件，console error/warning 均为 0。
- 通过启动环境 `PDD_GOODS_OCR_CONFIG` 指定临时配置（2 个 goodsId +「本店近期」）：第 1 条 OCR 6.1 秒命中「本店近期2.1万单仅2小时发货」，终态 `succeeded` / 退出码 0，界面「完成 · 退出码 0 · 耗时 18 秒」，手机留在该商品页；console error/warning 均为 0。
- 前置条件不满足（手机不在搜索页）时脚本退出码 1，控制台显示「失败 · 退出码 1」和「未找到拼多多搜索输入框…请先在拼多多打开搜索输入页后再运行。」
- 证据：`desktop/artifacts/manual-test/pdd-goods-ocr-20261221/`（ignored），含 `console-default-all-miss.json`、`console-env-config-success-first.json`、`console-preflight-not-search-page.json` 与截图；脚本单测 30 项、全量根测试 281 OK (skipped=17)。**限制**：仅 Xiaomi 14 / Android 16；只识别当前可见屏、不滚动；3 个示例 ID 验证时均未出现「后天达」，命中路径用页面实际出现的其他文案验证；Windows 与其它设备未验证。

### D 层：投屏共窗脚本面板（2026-12-21，开发版通过；未打包安装版）

- 前置：隔离开发版 Electron（当前仓库源码构建，独立 `PMD_ARTIFACTS_DIR`/userData、CDP 9361）+ 真实 Xiaomi 14；正常安装版进程保持运行未操作；无 mock 设备；脚本夹具 `long_shared_probe.py` 只输出 tick/PID、不访问设备或网络。
- 完整流程脚本 `shared_probe.mjs` 21 项检查全部通过：
  - 无投屏时主窗口入口打开独立控制台；点击开启投屏后空闲控制台被迁移并入投屏窗口，只存在主窗口 + 投屏窗口；布局 `innerWidth=980`、`stage x=0 w=516`、`panel x=516 w=420`、`dock x=936 w=44`（516+420+44=980），面板初始展开且 Dock `aria-pressed=true`。
  - 面板收起后窗口宽 560、`aria-pressed=false`；Dock 再点重开宽 980；再收起后从主窗口入口打开仍只展开同一投屏窗口，页面仅 2 个；全屏 2560×1440 时面板 `x=2096 w=420`（绝对定位覆盖抽屉），避开顶栏与 Dock。
  - 经 `window.desktop.startAutomation` 启动 `examples/automation/device_info.py`（跳过原生文件选择框）：真实执行完成、退出码 0，随后真实点击面板「运行」按钮重跑成功；长脚本真实启动、面板「停止」（退出码 -15、PID 退出）与重跑；运行中收起面板后脚本仍 running，日志 45→50 行且 Dock `data-attention=true`。
  - 面板内 Esc 不触发 Android 返回（sidecar `key.back` 0→0）且面板收起；面板外 Esc `key.back` 0→1 且面板保持。关闭确认框出现时窗口仍开、脚本仍运行；框内 Esc 取消且不触发返回；设置页打开后确认框 scrim z=120 > 设置 z=100 且 `elementFromPoint` 命中对话框；再次关闭后点「停止脚本并关闭」：只剩主窗口、脚本 `stopped`/退出码 -15/PID 已退出。
- 离线：typecheck、build、renderer **365/365**、MCP **24/24**、`desktop/tests` discover 839（**Ran 826, OK, skipped=13**）、根 `tests` **281 OK (skipped=17)**。
- 最终日志抑制：迁移关闭尚在加载的空闲独立控制台时 `ERR_FAILED (-2)` 不记作加载失败；因手机从 USB 断开，改以无设备探测验证（`migration_log_probe.json`：`automationPages=0`、`mirrorPages=1`、`startup.log` 无「自动化控制台加载失败」）。完整 21/21 在加该标记前的构建上通过（`closing` 改动只影响关闭时的错误日志）。
- 证据与限制：`desktop/artifacts/manual-test/mirror-shared-window-20261221/report.md`（ignored）。保留的 `shared_probe.first-layout-check.json` 是修正断言前的 20/21 原始输出（唯一 FAIL 为漏算 44px Dock 的测试公式，实际数据证明布局正确）；修正后 21/21 输出/截图因后续清理步骤覆盖，仅恢复 4 张 JPEG 预览（`screens/recovered-*`）。验证末尾手机从 USB 消失（`adb devices -l` 为空、系统 USB 无 Xiaomi，正常安装版既有投屏随 `mirror.device-lost stream-ended` 结束）；未打包/替换安装版。未验证原生文件选择框、运行中/已结束独立控制台保留的 UI 场景、真实系统 Cmd/Ctrl+C 守卫、真实 iPhone/Windows。
### 未验证（不要当成已完成）

- Windows 宿主与 `.bat/.cmd/.ps1`、`taskkill /T /F` 整树停止路径：代码复用 `automation_backend` 且仅 POSIX 路径在 macOS 实测，Windows 需在 Windows 构建机上跑；
- Linux 宿主；Android 真机（2026-10-23 当时的 B 层无 Android 连接；2026-12-21 仅对 PDD 示例脚本做了真实 Xiaomi 14 验证，见 C 层）；WPD/HarmonyOS 的「不支持运行」界面路径只做过 sidecar 单元测试，未在对应真机上点过；
- 安装版的 Developer ID 签名/公证（只做本机 ad-hoc 签名）。
- 投屏共窗脚本面板（2026-12-21）：完整 21/21 只在隔离开发版 + 真实 Xiaomi 14 上验证；最终仅增加关闭日志抑制标记后手机从 USB 断开，未能在最终二进制重跑全套真机流程；原生文件选择框未自动操作（首次经 IPC 启动）；运行中/已结束独立控制台不强制迁移的 UI 场景未实测；面板内真实系统 `Cmd/Ctrl+C` 守卫仅静态测试覆盖；真实 iPhone、Windows 未验证；未重新打包或替换安装版。

## 11. 复现与测试入口

```bash
# 自动化 sidecar 测试（真实 iPhone 在线时 16 项全跑；无设备时真实设备用例自动跳过）
cd desktop && python3 -m unittest discover -s tests

# 只跑自动化测试
cd desktop && python3 -m unittest discover -s tests -p 'test_sidecar_automation.py'

# 手工验证脚本：控制台里选择 examples/automation/device_info.py 运行
# （会在日志中出现真实设备平台、UDID、机型标识、iOS 版本，均来自真实 libimobiledevice 命令）

# 拼多多商品链接 + OCR 示例脚本的单测（不连接设备）
python3 -m unittest tests.test_pdd_goods_ocr_search

# 真机手工运行前：解锁手机，在拼多多 App 打开搜索页；控制台中选择
# examples/automation/pdd_goods_ocr_search.py，编辑同目录 pdd_goods_ocr_search.config.json 后点运行
```

## 12. 隐私边界

- 设备 ID 只通过环境变量交给脚本，不进入 `AutomationState`、`automation.*` 事件、界面错误或 sidecar 日志；
- 脚本输出只存在于控制台内存与用户可见界面，不落盘、不上传；
- 自动化事件与 sidecar 日志只记录平台、脚本后缀、成败、退出码、耗时；
- E2E 产物默认脱敏（设备 ID 替换为「<设备 ID 已隐藏>」，截图避开脚本打印设备 ID 的行）。
