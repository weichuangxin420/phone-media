# Phone Media

<img src="assets/app-icon.png" width="88" align="right" alt="Phone Media 图标" />

通过 USB 读取真实 iPhone、Android、HarmonyOS 设备中的最近照片和视频，并可在本机对当前 Android 或 iPhone 进行投屏、控制与本地自动化。所有媒体处理都在电脑本地完成，不使用 mock 或演示数据，也不会上传媒体与文件名。

> **本机安装版 2026-12-31 多语言脚本提速与「下一步」→ 快捷键**　桌面端 `0.1.55`（协议 21）已精简 `pdd_multilang_history_visit.py`：只在跳转到商品详情前（打开历史浏览第一个商品前）等待「下一步」，默认 8 项共 8 次；内部减少重复界面读取/等待并缩短固定 sleep；控制台内嵌 420px 面板与独立控制台新增 **→（右方向键）** 推进下一步，等待时按钮显示「下一步 →」并带快捷键 title。真机发现并修正老挝语 App 选项实为 `ພາສາລາວ`（保留兼容输入别名 `ภาษาลาว`）。离线验证：脚本单测 **38/38**、根 `tests` **390 OK (skipped=17)**、`npm run typecheck`/`build`、`npm run test:renderer` **431/431**、`npm run test:mcp` **24/24**。已替换本机 `/Applications/Phone Media.app`（签名校验通过、`.pyc` 0；包内脚本 `c9dfbd8d…`、`index-BL0o5Ig-.js` `cb44a3f2…`、`index-D2kocbwM.css` `b614780d…`、`sidecar.py` `a6763b3a…` 与仓库一致）并正常重启；旧版备份 `/tmp/Phone Media-0.1.55-before-multilang-speed-20261231.app`。真实 Xiaomi 14 / Android 16（1200×2670）：最终安装版投屏内嵌面板用 → 推进，前 6 项（中文 → 英语 → 马来语 → 日语 → 俄语 → 泰语）依次完成；第 7 项开始时手机被用户切到抖音，脚本打开设置超时退出（非功能故障，未再占用手机）。命令行默认 8 项（旧版每阶段 2 次等待）跑完前 7 项并在第 8 项暴露老挝语标签问题，修正后老挝语单项 **41.8 秒通过（1 次下一步）**。8 种目标语言均已分别/顺序真机跑通，但最终版本一次连续默认 8 项整轮未完成（6/8 后用户接管手机）。证据见 `desktop/artifacts/manual-test/multilang-speed-next-20261231/report.md`（ignored）。线上发布仍暂停。

> **2026-12-31 早先的本地构建：多语言脚本默认顺序更新**　桌面端 `0.1.55` 已将 `pdd_multilang_history_visit.py` 的默认目标顺序改为 **中文 → 英语 → 马来语 → 日语 → 俄语 → 泰语 → 蒙古语 → 老挝语**（单个语言自动套用默认国家/地区：马来语→马来西亚、日语→日本、俄语→哈萨克斯坦、泰语→泰国、蒙古语→蒙古、老挝语→老挝；中文与英语不切换国家；泰语 `ภาษาไทย` 与老挝语 `ພາສາລາວ` 为两个独立选项），并同步更新控制台「目标国家/语言」占位符与文档。离线验证：单测 `tests/test_pdd_multilang_history_visit.py` **38/38**、根 `tests` **390 OK (skipped=17)**、`npm run typecheck`、`npm run build`、`npm run test:renderer` **429/429**、`npm run test:mcp` **24/24**。已替换本机 `/Applications/Phone Media.app`（`codesign --verify --deep --strict` 通过、`.pyc` 0、包内脚本 `b3d6ced6…` 与仓库一致）并重启；旧版备份 `/tmp/Phone Media-0.1.55-before-multilang-default-20261231.app`。因当时没有连接真实 Android 手机，**新的 8 项默认顺序尚未真机验证**。线上发布仍暂停。

> **本机安装版 2026-12-31 更新**　桌面端 `0.1.55` 修复鸿蒙粘贴 `testhelper` 在 `$(...)` 捕获下丢失输出导致文字只写入手机剪贴板而不粘贴进输入框的回归（改为两步独立直连 PTY 的 `hdc shell` + `__PMD_TESTHELPER_RC__=` 门控，协议 21）；此前同日版本已支持鸿蒙手机 `F3` 截屏到电脑剪贴板，媒体下载繁忙时也可截屏，默认自动刷新可识别同一秒新增多张截图与文件修改时间变化。已在 macOS 和 HUAWEI ALT-AL10 验证（本次粘贴修复实测 Step 1/2 直连 PTY 返回成功标记与 `No Error`、0 残留，因检测时屏幕未在输入框待用户点中输入框按 `Cmd+V` 复验），尚未发布线上。

> **2026-12-30 早些时候的本机构建**　`/Applications/Phone Media.app` 已替换为本地 `0.1.55` 构建（源码已在 `3b12e10` 升至 `0.1.55`，线上发布暂停待确认），包含 12-27 未发布改动、12-28 iPhone 虚拟键盘按次注册修复（CR 已补超时与 `finally` 保护；未真机验证）、**鸿蒙 `.hap` / `.app` 安装支持**（CR 已修扫描竞态与 IPC 状态顺序；macOS 支持 `.hap`「打开方式」与 `.hap`/`.app` 拖放安装，Windows NSIS 配置 `.hap`/`.app`「打开方式」与拖放；已在 HUAWEI Mate X5 实测 `open -a` `.hap` 与 `.app` 解压推送、`bm install`、`9568266` 中文提示及远端清理，因测试包为 `enterprise` + `release` 签名被系统拒绝，Debug 签名包安装成功终态与 Windows 实机尚未验证）、**iPhone 未投屏 F3 截图常驻隧道失效误报缺镜像修复与 CR 全面加固**（补齐 `pymobiledevice3` 非 `OSError` 断链异常退役、`--no-aux` 异常快速退出、锁外关闭防阻塞、复用旧会话对 `ios_capture_unavailable`/`timeout`/非硬超时 `MirrorControlError` 单次重连、`retire=True` 文案与 `closed` 竞态保护、`main.ts` 超时调至 35s；`50f0982` 前版已在真机 iOS 27.3 验证正常截图、`SIGKILL` 后自动重连与 `ios_capture_unavailable` 一次重连成功，本轮 CR 加固时无 iPhone 连接，尚未真机复测）、**`pdd_multilang_history_visit.py` 任意国家/语言升级与控制台「目标国家/语言」输入**（中文作跳板、`pmd-ocr` 滚动定位国家 + 动态行距探测小语种并回读地区页 XML，仅填写了中文才访问中文历史；已在真实 Xiaomi 14 实测 `哈萨克斯坦:Русский → 蒙古:Монгол` 退出码 0 / 2 分 35 秒，及隔离安装版 CDP 输入切换/`PDD_MULTILANG_TARGETS`/`下一步` 0 console error）、**自动化脚本控制台界面中文名称**（下拉、日志运行边界与关闭确认弹窗分别显示「拼多多商品搜索 OCR」「拼多多多语言历史浏览」，底层 `.py` 文件名保持不变；已在隔离安装版 CDP 验证，0 console error）、**「小工具 → 最近商详」时间范围本地持久化**（自动记住上次 1-60 分钟合法设置，关闭重开弹窗与重启应用均保持，恢复默认设置重置为 10 分钟；已在隔离安装版跨重启 CDP 验证，0 console error），以及 **鸿蒙未投屏主窗口 `Cmd/Ctrl+V` 整段秒贴与 CR R4 全面加固**（经 `harmony.clipboard.paste`，独立单线程池、40 s 总预算/主进程 50 s、非阻塞锁；首选 `testhelper set-pastedata` 经 `case "$out"` 门控后再触发 `uitest uiInput keyEvent 2072 2038`，精确 `"--"` 与老固件自动回退 `uitest uiInput text`、`__PMD_REMOTE_REMOVED__` 防漏清理、`HDC Unknown` 非就绪拦截；并修复自动化 `\0` 拒绝、小工具跨窗口 `StorageEvent` 同步、脚本中文名大小写无关及多语言脚本 `stdin=DEVNULL`/印尼语映射/双向滚动/语言探测边界等；前版已在真实 HUAWEI `ALN-AL80` HarmonyOS 7.0.0.111 完成 URL/中文/emoji/`"help"` E2E，本轮 CR R4 离线全过且纯本机 CDP 验证小工具外部同步通过，因真机已从 USB 断开，本轮加固与脚本改动尚未真机复测；旧版备份 `/tmp/Phone Media-0.1.55-before-cr-r4-fixes-20261230.app`）。线上 `0.1.54` 发布包尚未包含 12-27 至 12-30 的改动。

> **桌面端 0.1.54 已上线**（2026-12-27，协议 21）。Windows x64 和 macOS Apple 芯片用户可以在「设置 → 软件更新」检查更新。升级后可在「设置 → 快捷键 → 截屏到剪贴板」修改快捷键，默认仍为 F3。详见[发布记录](desktop/docs/update-release-runbook.md#release-0-1-54)。当前源码（未重新打包发布，协议 21）新增启动静默检查更新与「更新提示弹窗」（支持立即更新、稍后提醒与顶栏入口、跳过此版本），收紧主窗口与投屏模式的「自动化脚本」入口及内嵌面板门控（默认关闭，仅开启「设置 → 实验功能 → 显示实验入口」后启用），并优化「小工具 → 二维码解析」（粘贴截图识别到安全 `http`/`https` 链接后直接用默认浏览器打开，结果卡与缩略图双栏前置展示）。

> 上一版 0.1.53（协议 21，2026-12-26）。Windows/x64 与 macOS/arm64 均已发布并通过线上验收（完整下载 SHA-256、Windows `MZ` 头、macOS `hdiutil verify`/版本/codesign/`.pyc` 0/关键文件哈希、API/HEAD/错误路径校验；证据 `desktop/artifacts/manual-test/publish-0153-20261226/report.md`）。Windows `0.1.53` 安装版已在真实 Windows 11 + 华为 P30 Pro（Android 10）完成静默升级、`sidecar.py` H.264 投屏与剪贴板通道、以及 `Phone Media.exe --self-check` 10/10 验收；macOS `0.1.53` 已在隔离实例连接真实 iPhone 验证协议 21 与 100 项媒体（未覆盖本机 `/Applications/Phone Media.app`）。未安装真实可安装 APK 验证 `Success` 终态，未在 Windows 接入真实 iPhone 复测最终 `0.1.53` 安装版，macOS 为 ad-hoc 签名、Windows 未签名、更新通道为内网明文 HTTP。0.1.53 的上一版为 **0.1.52**（2026-12-17）。本机 `/Applications/Phone Media.app` 曾于 2026-12-22 晚用当时工作区源码（提交 `e254d54`，含 `09cbeba`、`0c4dfaa`）重新打包并替换为 **0.1.52 本地构建**（协议 21），包含 2026-12-18 iPhone 缺失开发者镜像的错误分类与恢复条、2026-12-20 图片放大模式顶部拖动窗口修复、最近商详 Monitor 小工具（2026-12-22 晚默认请求线上 Web 同域 `http://hanshousang-hss.test.net`）、投屏剪贴板自动同步修复与投屏窗顶栏拖动改造、Android 原生画质编码器失败自动降级 1080p、投屏窗口右侧 Dock 的「自动化脚本」入口与投屏共窗脚本面板、未开启投屏时主窗口 F3 截屏 / Cmd+V 粘贴到 Android；上述改动均未发布线上，线上 0.1.52 发布包不含这些改动，恢复条未点击、真实鼠标拖动未验收、真实 iPhone 剪贴板自动同步未验证。2026-12-22 晚在替换后的安装版 + 真实华为 BAH3-W09（Android 10）复验未投屏 Cmd+V/F3 **17/17**（真实备忘录收到电脑文字、F3 写入 1920×1600 PNG、输入框/设置弹层守卫、console error/warning 0；首次用户反馈不生效的原因为旧安装版未含 `0c4dfaa`），证据 `desktop/artifacts/manual-test/cmdv-installed-fix-20261222/report.md`。2026-12-23 又加入「iPhone 未投屏主窗口 Cmd/Ctrl+V 粘贴」与「iPhone 未投屏主窗口 F3 截屏」后重新打包替换安装版（仍为 0.1.52 本地构建、协议 21，未发布线上）：离线全量测试（renderer **377/377**、MCP **24/24**、`desktop/tests` **872 OK (skipped=12)**、根 `tests` **281 OK (skipped=17)**、typecheck/build）与新安装版隔离实例 + Xiaomi 14 非破坏性 Android 回归 **7/7** 已通过；iPhone 未投屏真机粘贴/截屏尚未验证（实现与打包时 USB 未连接 iPhone），见 `desktop/artifacts/manual-test/ios-nomirror-paste-20261223/report.md`。Python/Tk 桌面端 **0.7.0**。两套前端共用同一套真实设备 Provider，可安装在同一台机器上，但不要同时启动两个实例争抢同一台手机连接。2026-12-17 完成保留全部用户功能与运行环境的瘦身：项目目录 `du -sh` 约 12G→4.1G（-66%，其中 `desktop/artifacts` 11G→3.3G）；Windows 安装器 229,220,071→176,911,445 B（-22.8%），macOS DMG 157,326,098→133,995,702 B（-14.8%）；保留 adbutils、Apple USB 驱动包、iPhone USB 替代栈、CoreDevice、FFmpeg、HDC 与全部用户可见功能及必需运行环境，详见 [desktop/README.md](desktop/README.md) 与 `desktop/artifacts/release-0152-20261217/report.md`。

## 主要能力

### 媒体浏览与预览

- 自动识别同时连接的 iPhone、Android、HarmonyOS 设备，左侧切换当前设备；每台设备独立保留列表、选中项、滚动位置、草稿与缓存。
- 读取最近媒体并显示真实文件名、时间、大小、图片尺寸和视频时长；缩略图按需加载、有界缓存，列表无变化时不重建界面。Android 12+ 当前选中的在线设备可由后台常驻 MediaHelper 加速媒体列表、缩略图和变更指纹（不改变界面/协议/功能）；helper 不可用、超时、返回非 JPEG 或旧系统自动回退原 ADB 路径。该优化已于 2026-12-17 在真实 Xiaomi 14（Android 17）上验证：冷媒体列表与首屏约 3.7×，冷缩略图约 4.7–5.5×（设备侧 MediaStore 已热；最早 helper 冷请求 83.4/137.5 ms 仅约 1.18×/1.76×），100 张缩略图并发 3 约 6.3×，同会话热图片预览约 64×；整体与冷路径未达到 100×，真实录屏与完整报告见「已知限制」及 `desktop/artifacts/perf-100x-20261216/report.md`。
- 桌面端选中 HarmonyOS 手机后，保持主窗口可见并使用「自动」刷新。检测到「截图」等相册变化后会提前读取新内容，单个相册新增图片时优先只重读该相册。刚发生变化的目录会再核对一次，避免同秒连续截图只显示第一张。选择固定 3、5 或 10 秒时仍按设置刷新。窗口隐藏时暂停轮询，回到前台后补刷。
- Windows 桌面端选中 iPhone 后，在最近媒体旁点击「仅看截图」，可浏览、预览和复制手机已保存的系统截图。默认 WPD 分批识别最近最多 300 项，AFC 最多 100 项；Windows WPD 设备发现也会包含 Apple iPad，同样显示该入口（共用 EXIF 筛选路径，未在 iPad 真机验证）。缺少系统截图标记的图片可能被漏掉，详见 [Windows 截图筛选](desktop/README.md#windows-读取-iphone-已保存的截图)。
- 高清预览支持图片缩放/拖动、视频播放与倍速、左右切换、`⌘C` / `Ctrl+C` 复制；图片预览支持箭头/画框标注并直接导出到剪贴板。
- Android 未选中媒体时，复制快捷键会获取当前手机屏幕截图；视频复制完整原文件（超过 150 MB 拒绝）。
- 当前选中 Android 时，可把单个 `.apk` 拖入窗口（或通过系统「打开方式」打开），经 ADB 安装到该设备。Windows 端自 **0.1.53**（2026-12-26 已发布）起默认改用纯标准库原生 ADB Shell V2（`adb_shell_v2.py`，可由 `PMD_ANDROID_SHELL_V2=1/0` 覆盖）替代 `adb push`、`adbutils.sync.push` 与 `adb install`（已完成 3 轮独立 CR 并在真实 Windows 11 + 华为 P30 Pro Android 10 验证：0 B～16 MiB 边界校验与最高 24.72 MiB/s、特殊/UTF-8 路径无注入、6 轮 H.264 投屏与 3 轮剪贴板循环、截图存入相册、`install_apk` 流式无效包探针与 0.8 ms 取消，以及安装版 `sidecar` 与 `--self-check` 10/10；未验证真实 APK `Success` 安装；macOS/Linux 默认路径不变，`adb pull` 与既有 `adbutils` 打包链路暂保留）。
- 当前选中 HarmonyOS 设备时（2026-12-29 起，协议保持 21），支持安装单个 `.hap` 或鸿蒙 `.app`（App Pack）：macOS 注册 `.hap` 为可选「打开方式」（不注册 `.app` 避免与系统应用程序包冲突，鸿蒙 `.app` 可拖入窗口安装），Windows NSIS 注册 `.hap`/`.app` 为可选「打开方式」并支持拖放；底层经内置 `hdc` 推送到设备临时目录并执行 `bm install -r -p`（`.app` 在电脑端防 Zip Slip 安全解压并按 `pack.info` 设备类型过滤），严格校验输出并清理远端临时目录。已在 HUAWEI Mate X5（HarmonyOS 7.0.0.111）实测真实 `open -a` `.hap`（110.9 MB）与 `.app` 解压推送、中文错误提示及远端清理；因所测包为 `enterprise` + `release` 签名，鸿蒙系统对 `bm install` 与官方 `hdc install -r` 均返回 `code:9568266`，Debug 签名包安装成功终态与 Windows 实机尚未验证。

### 未投屏快捷操作与截屏设置

- 在「设置 → 快捷键 → 截屏到剪贴板」点击「修改」，按下功能键（如 `F8`）或组合键（如 `Ctrl+Shift+S`、`⇧⌘S`）即可保存。按 `Esc` 取消录入。「停用」仅关闭按键触发，投屏窗口仍可点击截屏按钮。「恢复 F3」只重置这一项。从 0.1.54 起支持自定义快捷键，0.1.53 仍使用固定 F3。
- 截屏默认按 `F3`，快捷键仅在应用内生效。未投屏时在主窗口按，投屏时在投屏窗口按。截屏会把当前手机画面复制到电脑剪贴板。未投屏时，`Cmd/Ctrl+V` 将电脑剪贴板纯文本粘贴到手机焦点输入框。
- 未投屏截屏支持 Android、iPhone 与 HarmonyOS。鸿蒙手机解锁并授权 USB 调试后，在主窗口按 `F3` 或已设置的快捷键即可通过 HDC 截屏。电脑收到原分辨率 PNG（最大 20 MB），手机仅使用临时文件，不会在相册中新增图片。超时的请求不会补截，正常退出时会等待当前截图清理。
- Android 写入当前屏幕 PNG。iPhone 复用常驻 CoreDevice 控制-only 会话的 `ScreenCaptureService` 截屏（sidecar 新增 `ios.screenshot.capture`），不开启投屏、不采集或解码视频画面；iPhone 需 iOS 27+、开发者模式、已挂载开发者镜像且屏幕点亮解锁（熄屏提示「请先点亮 iPhone 屏幕后再截图。」，缺镜像时提示先在投屏窗口完成准备），PNG ≤20 MB，横竖屏均可（不要求输入框焦点）。未投屏 `Cmd/Ctrl+V` 支持 Android、iPhone 与 HarmonyOS，其他设备类型提示仅支持 Android、iPhone 与 HarmonyOS；电脑剪贴板不是纯文本或为空时提示「电脑剪贴板没有可粘贴的纯文本。」。焦点在输入框、弹层打开、正在投屏（含启动中）、按键连发或输入法组合时不触发；输入框内保留浏览器原生粘贴。
- 电脑剪贴板文字只由 Electron 主进程读取；协议版本保持 21。Android 经控制-only 剪贴板通道 `clipboard.watch.set` 写入并触发粘贴，后台自动同步仍只读取手机→电脑。iPhone 经新增 sidecar 方法 `ios.clipboard.ensure/paste/stop` 保持 CoreDevice 控制-only 常驻会话（`--no-aux`：只开 HID/剪贴板/截图 RSD 服务，不开 AuxiliaryMedia 画面与媒体流，因此不占用投屏媒体会话，也不会因锁屏无视频帧触发 `stream_stalled`）；`ios.screenshot.capture` 复用同一常驻会话，**只在手动按 `Cmd/Ctrl+V` 时**写入手机剪贴板（回读确认）并发硬件键盘 `Cmd+V`，不在后台读取手机剪贴板、不自动改写电脑剪贴板；开投屏、停投屏完成后恢复、切设备、通道切换、应用退出均自动释放/重建。HarmonyOS 经 `harmony.clipboard.paste`（通过 `hdc file send` 传输原始 UTF-8 临时文件，独立单线程池、40 s 总预算与非阻塞锁，首选两步独立直连 PTY 的 `hdc shell`：Step 1 执行 `testhelper set-pastedata "$t"` 并打印 `__PMD_TESTHELPER_RC__=`，避免 `testhelper` 在 `$(...)`/重定向下不 flush stdio 丢失输出，严格校验 `rc=0` 及成功标记后，Step 2 再独立直连 PTY 触发 `uitest uiInput keyEvent 2072 2038` 走系统剪贴板整段秒贴，防止 `testhelper` 报错误贴旧剪贴板；精确 `"--"` 与老固件缺失/不支持 `testhelper` 时自动回退 `uitest uiInput text "$t"` 并拆段 `"help"`，`cat` 失败中断并以 `__PMD_REMOTE_REMOVED__` + `finally` 兜底清理临时文件）实现手动粘贴；前版已在真实 HUAWEI `ALN-AL80`（HarmonyOS 7.0.0.111）验证 65 B 纯英文 URL（`1096.6 ms`）、中文/特殊字符/emoji 与 `"help"` 均整段逐字一致，0 临时残留与脱敏日志，2026-12-31 PTY 修复已在真实 HUAWEI `ALT-AL10`（HarmonyOS 7.0.0.111）实测 Step 1/2 直连 PTY 均成功（总耗时 `1290.5 ms`、0 残留；检测时屏幕未在输入框，直填终态待点中输入框按 `Cmd+V` 复验），Windows 端及老固件回退路径未实机复测。虚拟 HID 键盘仅在手动粘贴/按键时临时注册并立即关闭，不随 USB 连接、投屏或后台常驻会话保留，避免 iOS 把手机识别为接了外接键盘而隐藏屏幕软键盘。iPhone 未投屏粘贴需 **iOS 27+、开启开发者模式、已挂载开发者镜像（重启后临时镜像失效需先准备）、已信任电脑且屏幕解锁**；缺镜像时提示先在投屏窗口点「准备并连接控制」（或「准备 USB 控制」）完成准备。
- 设置页「截图同时存入手机相册」默认关闭。开启后用快捷键或投屏窗口按钮截屏，在把截图写入电脑系统剪贴板后，主进程把同一张预览 PNG 交 sidecar 保存到 Android 手机相册 `Pictures/PhoneMedia/`，触发媒体扫描并查询 MediaStore 确认 _id/大小/路径入库后才提示「屏幕截图已复制到剪贴板，并已存入手机相册。」；未确认入库会删除远端文件并提示剪贴板已成功但相册失败原因。关闭时不操作手机相册。iPhone 和 HarmonyOS 仅支持复制到电脑剪贴板。即使开启此选项，仍会复制成功并提示当前设备不支持写入相册。
- 验证：2026-12-22 在 macOS 隔离开发版及当晚替换后的安装版 + 真实华为 BAH3-W09（Android 10）验证 Android Cmd+V/F3 均 **17/17**（备忘录收到文字、F3 PNG 与手机截图约 0.04% 像素差、输入框/设置弹层守卫通过）。2026-12-23 加入 iPhone 未投屏粘贴与 iPhone 未投屏 F3 截屏后，离线 typecheck/build/MCP 24/24/renderer **377/377**/`desktop/tests` **872 OK (skipped=12)**/根 `tests` **281 OK (skipped=17)** 通过，新安装版隔离实例 + Xiaomi 14 非破坏性 Android 回归 **7/7**（后台 watch 正常、不误启 iPhone 会话、图片剪贴板提示无纯文本、输入框守卫、console 0 error）；**iPhone 未投屏 Cmd+V 粘贴与 F3 截屏尚未真机验证**（实现与打包时 USB 未连接 iPhone，真机验证后补记），Windows/Linux 未验证；线上 0.1.52 发布包未包含上述改动。2026-12-25 新增 F3 截图存入手机相册：设置页开关默认关闭；隔离安装版 + 真实 Xiaomi 14（Android 16）CDP 验证默认关闭时 F3 仅写剪贴板 PNG、MediaStore 无新记录；开启开关后 F3 剪贴板成功、toast 显示已存入相册、MediaStore 新增 `Pictures/PhoneMedia/pmd-screenshot-*.png` 记录且远端文件大小一致（验证后已清理）；iPhone 仅离线提示文案验证，未真机。

### USB 投屏与控制

- Android：通过 USB/ADB 使用 MediaCodec → H.264，目标上限 60 fps，支持原生分辨率、1080p、720p 三档；原生画质启动遇到设备硬件编码器不支持时，会自动以 1080p 参数重试同一 scrcpy 通道并提示「设备编码器不支持当前画质，已自动降低画质（1080p）」，仍失败再回退 screenrecord/MJPEG（2026-12-21，华为 BAH3-W09 真机验证），设置页的画质偏好保持不变。投屏窗口可点击、滑动、滚动、输入中文、使用手机按键与剪贴板。投屏期间手机→电脑的纯文本剪贴板自动同步（≤64 KB），电脑剪贴板是图片/文件、不可读或超限时不会覆盖并给出可见提示，可手动取用手机文字；详见下方「投屏剪贴板」。
- macOS iPhone 使用 AVFoundation/VideoToolbox 原生 USB 采集，首帧后连接 CoreDevice 控制。键盘输入使用的虚拟 HID 键盘仅在发送按键时临时注册并在完成后关闭，不用键盘功能时 iPhone 屏幕软键盘会正常显示。首次麦克风授权不阻塞画面。开发者模式已开但缺少开发者镜像时（常见于重启或系统升级后），画面正常但控制失败：投屏窗口顶栏下方会显示「画面正常，操作手机还需要开发者镜像」恢复条，一次确认后准备临时镜像并自动连上控制，重启后失效；「稍后」只隐藏当前会话。开发者模式未开、镜像已存在但服务未就绪会分别提示，不会统称缺镜像。CoreDevice 控制就绪且剪贴板可用后同样自动同步手机→电脑纯文本剪贴板；2026-12-20 修复了 iPhone 投屏未启动自动同步的问题，但当前在线 iPhone 为 iOS 16.7.16（不支持 CoreDevice 控制），真实 iPhone 尚未验证。
- Windows 版自 0.1.53 起在交互安装时默认勾选 **iPhone USB 连接驱动** 和 **登录启动**。使用 libusb0 + netmuxd 时无需 AppleKmdfFilter，但 Apple 设备、iTunes、系统照片导入可能不可用。要保留原通道，请取消勾选。请先关闭 Apple 设备和 iTunes，连接并解锁一台 iPhone。首次连接需确认信任，投屏和控制需 iOS 27+、开发者模式及开发者镜像。可在「设置 → 检查 iPhone 驱动」只读检查连接。详见 [安装、故障处理和卸载](desktop/docs/windows-usbmuxd-libusb.md)。
- Android 和 macOS iPhone 投屏可播放手机声音，支持在投屏窗口静音和恢复。Windows iPhone 已接入 CoreDevice 音频，音频、文字输入、剪贴板和滚轮/多指未真机验证；早期手工配置的 qvh usbmuxd 已验证画面与一次锁屏滑动。2026-12-26 另用 netmuxd 验证了画面和控制通道连接，未发送触控操作。
- 窗口按画面比例自适应，支持全屏、置顶、截屏与 MP4 录屏。macOS 投屏窗顶栏可按住拖动（全屏不可拖）；2026-12-20 起改为由指针事件驱动、主进程按系统光标移动窗口，已在真实 Android 投屏窗上用系统指针验证位移，未做真人鼠标回归。
- 投屏剪贴板：Android 与 macOS iPhone（控制就绪且剪贴板可用）在投屏期间自动同步手机→电脑的 ≤64 KB 纯文本，窗口可见即可、不要求前台；启动/重连只建基线，旧文本不覆盖电脑。电脑剪贴板是图片/文件、不可读或超过 64 KB 时不覆盖并在投屏窗提示（阻断文案变化时提示一次），同时高亮操作栏的复制按钮并改为手动取用提示；手动取用或电脑恢复短文本后继续。手机文字超过 64 KB 时提示，改回短文本后恢复。手动取用/粘贴仍要求投屏窗口在前台；停止投屏或切换设备停止自动读写（Android 没有投屏会话时保留既有协议 20 剪贴板同步，后台只读手机→电脑；主窗口未投屏截屏与粘贴见「未投屏快捷操作与截屏设置」）。真实 iPhone 自动同步尚未真机验证；Android 真机已验证基线、图片阻断、提示/高亮与手动取用。
- 可选的本机 MCP 服务：显式开启后，本机 MCP 客户端可对正在投屏的设备截图、点击、滑动与 OCR；默认关闭，不接入业务后端。macOS 已真机验证；Windows 仅完成代码/静态回归，未在 Windows 真机验证。

### 传输文字与自动化

- 「传输文字」按设备隔离草稿，向兼容后端发送/获取文字；获取成功后自动复制到系统剪贴板，单次 64 KB 上限。
- 「自动化脚本」可从主窗口顶栏或投屏窗口右侧 Dock 底部（「投屏设置」上方）打开（需先在设置中开启实验功能）：投屏窗口存在时，脚本控制台嵌入投屏窗口右侧 420px 面板（投屏画面仍可见，全屏时为右侧覆盖抽屉）；无投屏时回退独立控制台窗口。打开投屏时，从未运行过脚本的空闲独立控制台会并入投屏窗口，运行中或已有结果的控制台保留；收起面板不中断脚本，运行中关闭投屏窗口需确认并停止脚本。桌面端控制台只从预设目录 `examples/automation`（安装版为应用包内同路径）的「选择脚本」下拉列表选择脚本，已移除系统原生文件选择框、路径输入框、重复脚本卡片和多余的说明文案；界面下拉框、运行边界日志与关闭确认弹窗将内置脚本显示为中文名称（**拼多多商品搜索 OCR** / **拼多多多语言历史浏览**），底层 `.py` 文件名仍保持 `pdd_goods_ocr_search.py`（及配置）与 `pdd_multilang_history_visit.py` 不变，其余自定义脚本原样显示文件名。选中 OCR 脚本后显示「商品 goodsId」与「OCR 目标」输入框（留空使用同目录配置，填写后分别经 `PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT` 传给脚本）；选中多语言历史脚本后显示「目标国家/语言」输入框（留空默认 `中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语`，单个语言自动套用对应默认国家，填写后经 `PDD_MULTILANG_TARGETS` 传给脚本）。运行区「下一步」按钮与 →（右方向键）快捷键：脚本打印「等待下一步：…」与控制标记 `@@PMD_NEXT@@` 并等待时，状态显示「等待下一步」、「下一步」才可点/可按 →，每推进一次脚本走一个用户步骤；页面加载、OCR 重试等步骤内部轮询仍自动。快捷键在投屏内嵌面板与独立控制台均生效，输入控件（禁用的输入框除外）、设置页、关闭确认框、按键连发或带修饰键时让路。2026-12-26 已重新打包替换本机 0.1.52 安装版，隔离安装版用真实 Xiaomi 14 验证脚本2 与 OCR 脚本经「下一步」按钮走通（见 `desktop/docs/automation-scripts.md` H 层）；未在 Windows / iPhone 验证。
- 示例脚本 [examples/automation/pdd_goods_ocr_search.py](examples/automation/pdd_goods_ocr_search.py)：按 goodsId 列表在拼多多 App 中逐个搜索商品链接，用 macOS 版 OCR helper 检查当前商品页是否出现预期文案；命中立即停止并停在商品页，未命中按返回键回搜索页继续，全部未命中退出码 3。在应用内选中脚本后，可直接在「商品 goodsId」和「OCR 目标」输入框填写（留空使用[同目录配置](examples/automation/pdd_goods_ocr_search.config.json)），点运行即可。使用说明与限制见[自动化脚本](docs/automation-scripts.md)和[示例说明](examples/automation/README.md)。
- 示例脚本 [examples/automation/pdd_multilang_history_visit.py](examples/automation/pdd_multilang_history_visit.py)：支持切换到拼多多任意国家/地区与语言（中文作跳板），按顺序访问各语言历史浏览第一个商品；留空默认 中文 → 英语（English）→ 马来语（马来西亚 / Bahasa Melayu）→ 日语（日本 / 日本語）→ 俄语（哈萨克斯坦 / Русский）→ 泰语（泰国 / ภาษาไทย）→ 蒙古语（蒙古 / Монгол）→ 老挝语（老挝 / ພາສາລາວ）；中文与英语不切换国家，泰语与老挝语为两个独立选项。选中后可在控制台「目标国家/语言」输入框填写（经 `PDD_MULTILANG_TARGETS` 传入，上限 2000 字符），仅当包含中文时访问中文历史；使用 `pmd-ocr` 滚动匹配中文国家名与动态行距探测小语种并回读地区页 XML 确认。2026-12-31 起每个目标只在跳转到商详前（打开历史浏览第一个商品前）等待「下一步」（默认 8 项 8 次），可按 → 推进；同时精简重复界面读取/等待与固定 sleep 以提速。此前已在真实 Xiaomi 14 实测 `哈萨克斯坦:Русский → 蒙古:Монгол`（退出码 0，21 次等待）；2026-12-31 完成提速、→ 快捷键与老挝语标签修正，真机默认 8 项投屏内嵌面板前 6 项用 → 通过（第 7 项时手机被用户切到抖音），命令行前 7 项通过、老挝语单项修复后 41.8 秒通过；最终版本一次连续 8 项整轮未完成，详见[验证报告](desktop/artifacts/manual-test/multilang-speed-next-20261231/report.md)（ignored）。使用说明与限制见[自动化脚本](docs/automation-scripts.md)和[示例说明](examples/automation/README.md)。

### 设置、更新与诊断

- 设置页集中管理刷新档位、卡片密度、投屏画质、触控板适配、iPhone 控制、实验功能（控制主窗口顶栏与投屏窗口 Dock 的自动化脚本入口，关闭只隐藏入口，不关闭已展开的脚本面板或已打开的控制台，也不中断脚本）等；偏好保存在本机。
- 顶栏「投屏」左侧的小工具按钮打开「小工具」弹窗，含「最近商详」（默认）与「二维码解析」两个页签：二维码解析从系统剪贴板粘贴图片在本机离线解码，识别到安全的 `http`/`https` 链接后直接用默认浏览器打开（主进程再次校验），非链接文本仅展示且不自动打开，不写日志、不上传，也不依赖手机连接；最近商详只由主进程请求线上 Web 同域服务（默认 `http://hanshousang-hss.test.net`，与 `charles_goods_data` 线上页面同域，不再默认请求本机 `127.0.0.1:3000/9090`；可用 `PMD_CHARLES_ORIGIN` 覆盖为合法 http/https origin），提供鉴权检查/登录与固定大号/小号最近商详查询、复制（时间范围默认 10 分钟、1-60 分钟整数，自动记住上次合法设置，重启后保留，设置页「恢复默认设置」重置为 10 分钟），不读取或上传手机媒体与文件名，不包含截图/抓取/入库接口。详见 [桌面端说明](desktop/README.md)。
- 软件更新检查需要自建更新服务，接口见 [更新接口](desktop/docs/update-api.md)。当前更新通道为明文 HTTP，安装包也没有代码签名，不适合作为不可信网络下的分发渠道。
- 诊断日志只记录进程、内存、耗时与错误分类，不记录媒体文件名、媒体内容或设备 ID；日志上传必须由用户主动触发。

## 两套桌面端

| 前端 | 技术栈 | 入口 | 说明 |
| --- | --- | --- | --- |
| Electron 桌面端 | Electron 45 + React 19 + TypeScript 5.9 + Vite 8 | `desktop/` | 包含投屏、控制、声音、标注、设置与更新，具体能力取决于设备和投屏通道。Python sidecar 复用仓库根目录的设备 Provider |
| Python/Tk 桌面端 | Python 3 + Tkinter | `app.py` | 原始桌面界面，包含媒体、传输文字、APK 安装与自动化脚本；不包含投屏 |

## 安装与运行

### 环境要求

- macOS（已在 Apple Silicon 上验证）；或 Windows 10 22H2 及以上 x64。
- 设备连接：
  - Android：安装 Android Platform Tools，开启 USB 调试并在手机上授权；
  - iPhone：macOS 安装 `libimobiledevice`（`brew install libimobiledevice`）。Windows 可走原 WPD 通道，AFC 需要支持 usbmux 的服务，桌面安装版可选择 netmuxd。
  - HarmonyOS：安装 DevEco Studio 或 HarmonyOS SDK，确保 `hdc` 可用。
- 媒体与投屏还需要 `ffmpeg`；Python/Tk 版需要 Python 3 与 `requirements.txt` 中的依赖。

### 从源码运行 Electron 桌面端

```bash
cd desktop
npm ci
npm run build
npm start
```

更完整的开发前置条件、打包参数与验证方法见 [desktop/README.md](desktop/README.md)。

### 构建 macOS 应用

```bash
cd desktop
npm run package:macos -- /Applications
```

产物为 `desktop/build/Phone Media.app`。打包脚本使用本机已安装的 Python 3、Pillow 与 `adb` / `idevice` / `ffmpeg`，只做 ad-hoc 签名，不做 Developer ID 签名与公证；首次打开可能需要在「系统设置 → 隐私与安全性」中放行。

### 构建 Windows 安装器

在 macOS 上交叉构建（需要 `makensis`、`unzip` 与带 Pillow 的 `python3`）：

```bash
cd desktop
npm run package:windows
```

产物为 NSIS per-user 安装器，安装到 `%LOCALAPPDATA%\Programs\Phone Media`，支持 `/S` 静默安装。安装器未签名，Windows SmartScreen 可能提示风险。

### 运行 Python/Tk 桌面端

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

## 开发与测试

Electron 桌面端：

```bash
cd desktop
npm run typecheck
npm run test:renderer
npm run build
```

Python sidecar 与共享 Provider：

```bash
python3 -m unittest discover -s desktop/tests
python3 -m unittest discover -s tests
```

真实设备自检（会短暂显示窗口，并在 `desktop/artifacts/`（已忽略）写入截图与报告）：

```bash
cd desktop
env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-check --no-sandbox
```

## 项目结构

```text
phone-media/
├── app.py                      # Python/Tk 桌面界面与设备 Provider 入口
├── afc_backend.py              # iPhone AFC/DCIM
├── wpd_backend.py              # Windows WPD 后备通道
├── automation_backend.py       # 自动化脚本执行
├── memory_diagnostics.py       # 内存与运行诊断日志
├── assets/app-icon.png         # 应用图标
├── desktop/                    # Electron + React + TypeScript 桌面端
│   ├── src/electron/           # 主进程、preload、窗口与 IPC
│   ├── src/renderer/           # React 界面、预览、标注、投屏、设置
│   ├── src/shared/contract.ts  # 冻结的 IPC / sidecar 契约
│   ├── python/                 # sidecar、投屏、音频、编码与控制
│   ├── native/                 # macOS / Windows 原生采集与 HID 辅助
│   ├── tests/                  # Python sidecar 测试
│   └── docs/                   # 桌面端设计与功能文档
├── docs/                       # Tk 版、Windows 与传输文字文档
├── tests/                      # 根目录 Python 回归测试
└── scripts/                    # Windows 便携包与辅助脚本
```

## 隐私与安全

- 媒体、缩略图、预览与投屏画面只在本机处理；媒体只通过一次性的 `media-preview://` 令牌地址提供给渲染层，渲染层拿不到本地文件路径。
- 投屏服务只监听 `127.0.0.1` 并使用随机 token；投屏与音频连接在会话结束时清理。
- 「传输文字」会发送用户输入的文字和当前手机 ID；需要自建兼容后端（见 [传输文字接口](docs/device-message-api.md)）。默认端点仅用于项目内部测试，不保证可用；接口使用明文 HTTP 时不要发送敏感内容。
- 自动化脚本以当前用户权限在本机执行，只应选择可信脚本。
- MCP 与日志上传均默认关闭或需要显式操作。

## 已知限制

- Windows 版已通过 USB 连接真实 iPhone，验证默认 WPD 读取原图、筛选截图和预览。远程会话使用软件渲染时连续两轮通过，默认渲染下曾出现界面没有刷新的情况。Windows AFC 截图筛选、MCP、OCR、iOS 应用安装、QuickTime 后备，以及 CoreDevice 音频/文字/剪贴板仍未真机验证；Windows 0.1.50 配合 libusb0 + netmuxd 已用真实 iPhone 验证 AFC 媒体、缩略图与投屏视频解码。0.1.53 安装版只完成无手机升级和驱动检查，媒体与投屏未真机验证。
- 主要验证环境是 macOS + 真实 iPhone/Android。Windows 安装器已在 Windows 11 Arm64 虚拟机完成静默安装、启动与卸载。Windows 尚未完成真机全功能回归。
- HarmonyOS 支持媒体读取、未投屏截屏、粘贴文字和安装鸿蒙应用，暂不支持投屏或投屏控制。iPhone 高级控制依赖 iOS 27+、开发者模式与开发者镜像，Windows 的 iPhone 默认 Apple 服务端到端链路仍未完成验证。
- **历史验证（0.1.49–0.1.50）**。Windows iPhone 已在真机上从 WPD 接口找到对应的 USB 设备。在 Apple 移动设备服务不可用的目标机上，2026-12-15 经用户授权使用手工 libusb-win32 + qvh 用户态 usbmuxd 驱动栈，验证了 0.1.49 安装版的 CoreDevice H.264 画面与真实锁屏滑动（详见 [Windows iPhone USB 替代驱动栈](desktop/docs/windows-usbmuxd-libusb.md)）；0.1.50 安装器把该驱动栈集成为默认不勾选的可选组件（final2 已验证安装/投屏/卸载恢复，final3 于 2026-12-16 通过 fresh bind、UDID、日志量与卸载复测）。之后深度 CR 修复了静默退出码传播、无手机早退与卸载 fail-closed 等问题并重建安装器（229,184,630 B，SHA-256 `79a00dee…`），CR 版只完成 Windows 无手机实测（`/S` exit 0、`/EnableIosUsbStack` 无手机 exit 2 且不创建栈目录、`/S` 卸载 exit 0），**未再真机复测**。最终 0.1.50 发布安装器（229,199,802 B，SHA-256 `852fac3d…`）在清理后源码上重建，脚本与 CR 修复版一致，同样未在 CR 后真机复测。默认 Apple 服务路径、音频/文字/剪贴板/长稳仍待验证。该替代栈安装器在 UAC 提权前仍会执行用户可写安装目录里的脚本（已知 P1-1 本地提权风险，需签名 helper/可信执行入口），只应在受控环境使用。CoreDevice 还需系统 HEVC 视频扩展，Windows 用户态 TUN 需管理员权限创建 Wintun 网卡；QuickTime 仅查看画面且需现成可信的 libusb0 过滤驱动（安装包不提供）。默认 WPD 通道安装 iOS 应用前需切到 AFC。
- 中文输入在部分 Android 输入法/浏览器中仍存在兼容性问题；不同机型、系统版本与 USB 驱动的行为可能不同。
- 未投屏截屏快捷键和 `Cmd/Ctrl+V` 均支持 Android、iPhone 与 HarmonyOS。iPhone 两项操作均需 iOS 27+、开发者模式、已挂载开发者镜像且已信任电脑，粘贴还需解锁焦点输入框、截屏需屏幕点亮解锁（熄屏会提示点亮屏幕，缺镜像提示先准备镜像）。iPhone 未投屏时经常驻控制会话 `ScreenCaptureService` 截屏，不投屏、不开画面流，PNG ≤20 MB、横竖屏均可；投屏时请在投屏窗口使用截屏快捷键。Android 已在华为 BAH3-W09 与 Xiaomi 14 隔离验证（12-22 备忘录真实粘贴 17/17；12-23 新安装版非破坏性回归 7/7）；**iPhone 未投屏 Cmd+V 与 F3 尚未真机验证**（12-23 实现与打包时 USB 未连接 iPhone，仅单测/静态覆盖），Windows/Linux 未验证；线上 0.1.52 发布包未包含本轮改动。2026-12-25 新增「F3 截图同时存入手机相册」设置（默认关闭，Android 生效）：F3/投屏窗截屏复制到剪贴板后经 sidecar 把同一张 PNG 推送到 `Pictures/PhoneMedia/` 并用 MediaStore 确认入库；iPhone 与 HarmonyOS 保留剪贴板并提示不支持。已用真实 Xiaomi 14 隔离安装版验证默认关闭不写入、开启后剪贴板与相册同时成功；Windows/Linux 未验证。
- macOS 应用为 ad-hoc 签名，Windows 安装器未签名，更新清单也未签名；当前仅适合本机或受控环境使用。
- Tk 桌面端与 Electron 桌面端的部分功能并不对等，详见 [desktop/README.md](desktop/README.md)。
- Android 常驻 MediaHelper 与 sidecar 预览编码缓存（2026-12-17 真机验证，已随 0.1.52 发布）：真实 Xiaomi 14（Android 17）上 helper 可启动并返回 100 项媒体列表、revision 与合法缩略图；真机验证使用的优化后安装版为 0.1.50 本地构建（未替换线上发布包；源码随后升级到 0.1.52 并发布，见上）实测冷媒体列表 400.2 ms（基线 1474.3 ms，3.68×）、冷启动首屏 28 张 2.89 s（10.81 s，3.74×）、冷缩略图 image/video 18.0/51.8 ms（5.48×/4.66×；设备侧 MediaStore 已热；最早 helper 冷请求 83.4/137.5 ms 约 1.18×/1.76×，首轮侧车 77.4/53.4 ms 约 1.28×/4.52×）、100 张缩略图顺序/并发 3 4.92/1.61 s（2.18×/6.28×）、同会话热图片预览 0.7 ms（44.9 ms，64.14×，最高单项）；冷预览约 1.0×，设备刷新与热缩略图无提升，整体与冷路径**未达到 100×**。真实安装版 UI 录屏（Xiaomi 14，13 s，21/21 步，无 mock、无回退）在 `desktop/artifacts/perf-100x-20261216/recording/real/android-demo.mp4`，测试报告在 `desktop/artifacts/perf-100x-20261216/report.md`。helper 被杀后可自动重启恢复，关闭清理无残留；纯 ADB 回退（永久不可用/超时/坏图）、Android 12 以下真机、Windows 真机、长稳与空闲 CPU 未验证。helper 仅支持 Android 12+（API 31+，宿主侧先查询 SDK，低于 31 不 push/启动），其余回退原 ADB 路径；详见 [desktop/README.md](desktop/README.md)。当前源码 0.1.52 已于 2026-12-17 发布线上：macOS `desktop/build/Phone-Media-0.1.52-arm64.dmg`（133,995,702 B，sha256 `ec2a0046…`）、Windows `desktop/artifacts/windows-release-0152-20261217/Phone Media Setup 0.1.52.exe`（176,911,445 B，sha256 `f72dadcc…`），线上验收记录见 `desktop/artifacts/manual-test/publish-0152-20261217/report.md`；校验值、瘦身明细与限制见 [AGENTS.md](AGENTS.md) 及 `desktop/artifacts/release-0152-20261217/report.md`。0.1.52 未覆盖本机安装版、未单独启动，精简后的 Windows 桌面包未在 Windows 真机运行验证。

## 文档

- [Electron 桌面端说明](desktop/README.md)
- [Android 投屏画质与帧率](desktop/docs/android-video.md)
- [iPhone USB 投屏](desktop/docs/ios-usb-capture.md)
- [iPhone CoreDevice 控制](desktop/docs/ios-coredevice-control.md)
- [手机投屏 MCP](desktop/docs/android-mcp.md)
- [自动化脚本](docs/automation-scripts.md)
- [Windows 部署](docs/windows-deployment.md)
- [传输文字接口](docs/device-message-api.md)
- [软件更新接口](desktop/docs/update-api.md)

## 许可证

本仓库目前未附开源许可证。在明确授权前，请勿再分发或用于商业用途。Apple、iPhone、Android、HarmonyOS 等名称和商标归各自权利人所有。
