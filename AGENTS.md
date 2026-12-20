# AGENTS.md

本文件是仓库的长期工作约定和当前状态快照。实现细节、接口参数和历史验证记录以 `README.md`、`desktop/README.md`、`desktop/docs/` 与 `desktop/artifacts/` 为准；这里只保留必须遵守的规则和仍然有效的事实。

最近一次交接快照见 `HANDOFF.md`（2026-12-14），其中的未完成事项和机器状态是一次性记录；长期规则仍以本文件为准。

## 1. 沟通与文件规范

- 面向用户的说明、界面文案和项目文档使用简体中文；文本文件统一按 UTF-8 读取和保存。
- 修改前先读本文件和 `README.md`。改动后同步更新相关文档，不要让实现、README 和本文件互相矛盾。
- 每次完成改动后，把源码、测试与文档提交并推送到 `origin/main`，不要留下未提交改动；证据目录 `desktop/artifacts/` 被 Git 忽略，不提交。
- 项目必须连接真实手机工作，不添加或回退到 mock、演示媒体、随机设备数据。没有真机时只能做静态/离线验证，并如实标注“未真机验证”。

## 2. 项目定位与仓库

这是一个通过 USB 管理手机最近媒体的桌面应用，包含两个并行前端：

- **Tk 主应用**（仓库根目录 `app.py`）：Python/Tk，读取 iPhone、Android、HarmonyOS 的媒体；不提供投屏，不做文件关联。
- **桌面端**（`desktop/`）：Electron 45 + React 19 + TypeScript 5.9 + Vite 8。主进程通过 JSON Lines 驱动 `desktop/python/sidecar.py`，复用根目录 `app.build_provider()` 的真实设备 Provider，不创建 Tk 窗口。提供投屏、控制、MCP、OCR、APK 安装、iOS 应用安装等功能，有独立的 macOS `.app` 和 Windows NSIS 安装器。

关键路径与版本：

- macOS 仓库：`/Applications/dev/iphone-media-desktop`
- Windows 仓库：`D:\dev\iphone-media-desktop`
- 远程仓库：`weichuangxin420/phone-media`（`origin`），默认分支 `main`
- Tk 版本：`0.7.0`，定义在 `app.py` 的 `APP_VERSION`
- 桌面端版本：`0.1.52`（2026-12-17 已发布线上，sidecar 协议：`21`；`0.1.50` 为 2026-12-16 上一线上版本，0.1.49 为协议 20）；线上 Windows/x64 与 macOS/arm64 均为 0.1.52
- 当前 macOS 安装版：`/Applications/Phone Media.app` 已于 2026-12-20 晚再次替换为用当前工作区源码（提交 `5cd9783`）打包的 `0.1.52` 本地构建（协议 21；含 2026-12-18 iOS 缺开发者镜像恢复条、2026-12-20 放大模式顶部拖动修复、最近商详 Monitor 小工具、投屏剪贴板自动同步修复与投屏窗顶栏拖动改造；`codesign --verify --deep --strict` 通过、`.pyc` 0、关键文件与仓库一致；仅本机使用，未发布线上，未真机复测恢复条/真实 iPhone 剪贴板自动同步，未用真实鼠标验收拖动；此前 0.1.50 本地性能优化构建与当日早先本地构建均已替换；打包证据 `desktop/artifacts/manual-test/local-build-20261220-evening/report.md`）。0.1.50 线上发布包为 2026-12-16 构建（macOS dmg 157,234,628 B sha256 `43938d95…`、Windows 安装器 229,199,802 B sha256 `852fac3d…`）。0.1.52 发布包已于 2026-12-17 发布线上：`desktop/build/Phone-Media-0.1.52-arm64.dmg`（发布原包，133,995,702 B，sha256 `ec2a0046…`；2026-12-20 本地重打包清除 build 目录后已从线上下载恢复，同目录的 `Phone Media.app` 为本地构建而非发布包）与 `desktop/artifacts/windows-release-0152-20261217/Phone Media Setup 0.1.52.exe`（176,911,445 B，sha256 `f72dadcc…`），未在 Windows 真机安装、未单独启动；0.1.51 本地 Windows 安装器保留在 `desktop/artifacts/windows-release-0151-20261217/`（229,220,071 B，sha256 `fe597a7a…`），历史记录见 `desktop/artifacts/release-0151-20261217/report.md`。
- 当前 Windows 目标机：2026-12-16 用 0.1.50 final3 安装器完成真机复测（fresh bind usbccgp→libusb0、UDID SUCCESS、ProgramData 任务 `-f -t -p -l`、日志量、卸载 `/S` 恢复 usbccgp）；final2 已覆盖应用投屏 UI。当前目标机为干净卸载态（无 Phone Media 进程/计划任务/27015·37015 监听/替代栈目录），恢复 usbccgp + WUDFWpdMtp；`C:\Windows\Temp` 留 final3 与 CR 修复版安装器。CR 修复版仅完成无手机 Windows 实测，未再做真机复测。0.1.50 已于 2026-12-16 发布线上；最终发布安装器在 CR 修复后且含冗余清理，未再在 Windows 真机安装，真机证据仍属于 final3。

## 3. 当前状态（2026-12-20）

- **Monitor 小工具（最近商详）+ 二维码回归（2026-12-20 实现；2026-12-20 晚随本地 0.1.52 构建替换安装版，未发布线上）**：顶栏「投屏」左侧 icon-only 扳手打开「小工具」弹窗，默认「最近商详」、另一个「二维码解析」页签；Monitor 只含鉴权检查/登录与固定大号/小号最近商详查询（不含截图/抓取/入库），只由主进程用 `net.fetch` 请求本机 Charles Web/后端（默认 3000，仅连接失败回退 9090，`PMD_CHARLES_ORIGIN` 覆盖；HTTP 错误不回退）；路径 `auth/status`、`login/open`、`recent-visits`，超时 70/200 秒、响应 ≤32 MiB；渲染层不直接访问网络/不读 Cookie/Token/剪贴板、不写业务日志；等待手机确认每 3 秒串行轮询、关闭即停；查询固定条件、1–60 分钟、默认 10 分钟，主进程按 preset 重建 query 并忽略额外字段；结果倒序、统计/窗口/截断 warning/空态 limit、429 Retry-After、HTTP errorMsg、双地址失败错误；查询成功自动复制排序后第 2 条（单条复制该条）；文本/JSON 复制与截断行禁用 JSON。用户可见网络错误与说明写「本机 Monitor 服务」「本机 Charles Web/后端」。验证：typecheck rc0、renderer 361/361（monitor-tools 20 项）、MCP 24/24、build 成功、`desktop/tests` 832 OK (skipped=10)、根 `tests` 251 OK (skipped=17)；CDP UI 冒烟 **41/41**（0 consoleErrors/0 exceptions；截图 02–12 于 2026-12-20 18:58 最终构建重跑），证据 `desktop/artifacts/manual-test/tools-monitor-20261220/report.md`。**限制**：全部 HTTP 由本机 stub 模拟，未连真实 charles 后端、未做真实手机 Knock、未测真实慢网/超时、未在 Windows/多显示器/深色/输入法验证，未验证真实 32 MiB 回包；二维码本轮只回归 Tab 与真实 Cmd+V 解码。
- **投屏剪贴板自动同步修复（2026-12-20 实现；2026-12-20 晚随本地 0.1.52 构建替换安装版，未发布线上）**：用户所报主根因是 macOS iPhone 投屏只在 Android 分支启动「手机→电脑」自动同步，`coredevice` 控制就绪且剪贴板可用时从未 `startAuto`；现在 `handleStartMirror` 在 Android scrcpy 会话立即启动，`handleMirrorStatus` 对 Android 或 iPhone `coredevice ready+clipboard` 幂等启动，iPhone 未就绪/断开仍停止；`MirrorClipboard` 重构为启动只建基线（null 首读二次确认，旧文本不覆盖电脑）、仅 ≤64 KB 纯文本自动同步、电脑为图片/文件/不可读/>64 KB 时**可见阻断不覆盖**、手机侧 >64 KB 提示并在短文本后恢复、电脑读取失败不覆盖手机、电脑恢复文本或手动取用后继续、停止会话停止读写；阻断文案只在变化时 toast 一次，电脑侧阻断高亮 Dock 复制按钮并切换 label/title。验证：Android 真机（隔离 dev）基线哨兵 ≥23 秒未覆盖、真实 PNG 跨 12 秒多轮保持且 `pbpaste` 空、toast 单次（2676→5440 ms）、Dock `data-attention=true` + 文案/高亮、手动取用得到手机文字后回 AUTO、关闭投屏 `mirror-stop ok=1` 后 3.2 秒电脑不变；隔离 harness（真实 Electron 45 + 真实系统剪贴板 + 真实 `dist-electron` 类、手机侧 fake remote）**30/30**（新文本 405 ms 自动写入、PNG 阻断、70 KB 双向、手机 >64 KB、读取失败恢复、`stop()` 后不读不写）。**限制**：当前在线 iPhone 为 iOS 16.7.16，CoreDevice 控制要求 iOS 27+，未触发 prepare/授权、未改手机剪贴板，**真实 iPhone 未验证**；Android 无 `cmd clipboard` 且不安装 App，无法从外部写手机剪贴板，「手机侧外部新文本→自动写电脑」仅由隔离 harness 覆盖；Android 无投屏时既有协议 20 `clipboard.watch` 会恢复，因此「停投屏后新手机文本不再同步」未在 Android 真机完整验证（harness 覆盖类 `stop()`）；Windows 未验证；本机安装版已包含该修复但只做启动校验，未单独复测剪贴板自动同步。证据 `desktop/artifacts/manual-test/mirror-clipboard-20261220/report.md`。
- **投屏窗口顶栏拖动改造（2026-12-20 实现；2026-12-20 晚随本地 0.1.52 构建替换安装版，未发布线上）**：原实现依赖 Electron CSS `-webkit-app-region: drag`。排查中原生命中区和区域在 dev 构建中完整正确（Android 投屏窗 13 region / 6 rect 覆盖顶栏除按钮），但合成系统鼠标（CGEvent）无法触发 Electron 原生 CSS drag（最小对照窗亦不动），无法据此复现或证明真人鼠标失败；未找到原 CSS 的具体产品缺陷。为保证可实证可用，macOS 非全屏投屏窗顶栏改为**显式指针拖动**：renderer `pointerdown`（仅 darwin、左键 primary、非全屏、非按钮/链接/输入等交互元素）→ `setPointerCapture` → 独立 IPC（`pmd:mirror-drag-start/end`，仅投屏窗口 sender）→ 主进程 16 ms 轮询 `screen.getCursorScreenPoint()` 并按起始 bounds + 光标位移 `setPosition`；按光标所在显示器 `workArea` 夹取（横向至少保留 160 px 可见、顶栏在上下工作区之间）；结束覆盖 pointerup/pointercancel/blur/窗口 hide/closed/进入全屏/销毁，幂等；删除 `.mirror-topbar` 的 `drag`，保留 win32/按钮/全屏 `no-drag` 安全网。真实 Android（Xiaomi 14，隔离 dev）+ 真实系统指针（CGEvent/HID tap）实测：顶栏空白拖 +120,+120 → bounds `1000,156→1120,276`，品牌区拖回；按钮点击与按钮上按下拖动不误触发；快速跳变 +600,+300 精确且抬起后不拖尾；出窗释放结束；全屏 `0,0,2560,1440` 时 IPC 返回 false、退出全屏恢复后可拖；toast=null；镜像日志 8 次 start/8 次 end=renderer。证据 `desktop/artifacts/manual-test/mirror-drag-20261220/report.md`。**限制**：未做真人鼠标回归（根因仍未直接证明）、跨屏/不同缩放未实测、Windows 未验证、预览/主窗口仍用 CSS drag（`7f5f0f3`，不在本次范围）；AppKit 有 4 次 `Window move completed without beginning` 噪声未见异常；顶栏拖动不再依赖原生机制，未验证系统级双击缩放/吸附等特性。
- **图片放大模式恢复顶部拖动窗口（2026-12-20 实现并打包替换本机安装版；未真实鼠标验收）**：根因是 `.preview-overlay` 整层 `-webkit-app-region: no-drag` 盖住主顶栏、且 `.preview-top` 没有拖动区；修复为去掉预览层整层 `no-drag`，`.preview-top` 设为 `drag`，`.preview-actions` 与顶部 `button/a/input/select/textarea/[role="button"]` 显式 `no-drag`，图片区域与底部工具栏不参与拖窗。验证：typecheck rc=0、renderer 331/331、MCP 24/24、build 通过，编译产物与隔离 Electron 测试窗计算样式确认（`.preview-top: drag`、`.preview-actions`/按钮 `no-drag`、`.preview-overlay: none`）及按钮点击；**限制**：未用真实鼠标在安装版/开发版窗口确认原生拖动，未在 Windows 验证。提交 `7f5f0f3` 已推送；2026-12-20 已用当前工作区源码重新打包并替换 `/Applications/Phone Media.app`（0.1.52 本地构建，`codesign` 通过、`.pyc` 0、关键文件与仓库一致，已启动主进程与 sidecar）。
- **iPhone 控制缺开发者镜像恢复流程（2026-12-18 实现；2026-12-20 随本地 0.1.52 构建安装，未发布线上、未真机复测）**：后端在 `desktop/coredevice_helper/prepare.py` 新增只读 `read_developer_mode`（按已解析 USB 序列号查询）与 `has_installed_ddi_cryptex`（RSD Cryptexd，4 秒超时，失败返回 `None`）；`worker.py` 在 RSD 缺少 display/HID 服务时分类：开发者模式明确关闭 → `developer_mode_required`，明确已装 DDI cryptex → `ddi_installed_services_unavailable`，否则 → 新 `developer_image_required`；日志 `connect services_missing=display,hid devmode=... ddi_installed=...` 只含固定字段，不记录设备标识；保留 `services_unavailable` 兼容兜底。`coredevice_control.py` 把 `developer_image_required` 纳入 `PREPARATION_CODES`，区分 macOS/Windows 文案，移除旧文案“先开启开发者模式”的误导。渲染层 `mirror-ui.ts`/`MirrorWindow.tsx` 仅在缺镜像时于顶栏下方显示非阻塞恢复条（「准备并连接控制」/「稍后」），走既有原生确认框与 `prepareImage=true`，准备期间保留进度并在成功/失败后准确提示，自动重试不空转、toast 不再建议无效重连；Dock 保留备用入口，开发者模式未开/镜像已装但服务未就绪不显示准备。验证：typecheck rc=0、renderer 331/331、MCP 24/24、root 251 OK (skipped=17)、desktop 819 OK (skipped=13)、build 与 `py_compile`/`git diff --check` 通过。**限制**：实现当日 18:20 只读探测时 USB 未枚举到 iPhone，未做真机复测；未在 Electron 窗口实际点击恢复条；2026-12-20 已随 0.1.52 本地构建打包替换本机安装版，但线上发布的 0.1.52 仍不包含该改动，需手机重连后由用户用新构建确认完整准备与挂载链路。
- **项目与安装包瘦身（2026-12-17，0.1.52 已发布线上）**：按用户要求保留全部用户可见功能与必需运行/构建环境（仅精简桌面端未使用的 OpenCV 后备/Tk 拖放可选依赖与开发组件）前提下精简项目目录与安装包。项目 `du -sh` 约 12G→4.1G（-66%；`desktop/artifacts` 11G→3.3G，-70%）：清理旧 `.app` 副本、旧安装器/重复构建 staging、旧 coredevice previous、旧 VM/截图等与性能基准临时缓存，保留 `desktop/artifacts/windows-build-20261211/assets`（510M，含 Electron zip、Windows runtime、Apple USB 驱动）、`toolchains`、`coredevice-runtime`（74M）、`coredevice-runtime-win32`（57M）、最新交付物与关键报告；已跟踪源码/测试未受影响。Windows 桌面包新增共享 `desktop/scripts/windows/prune_windows_desktop_staging.py`（只处理 staging；`package_windows_stage.py` 与 `package_windows_app.sh` 的 stage/verify 都调用），删除 2,127 个文件/221.6 MiB（`cv2`/`numpy`/`numpy.libs`、`pip`/`ensurepip`/`idlelib`/`lib2to3`/`pydoc_data`/`unittest`/`venv`/`turtle`、`tkinterdnd2`、`include`/`libs`/`Scripts`、多余 Electron locales 与 platform-tools 文件），保留 adbutils 2.12.0、Pillow/HEIF、FFmpeg、HDC、Apple USB 驱动包、iPhone USB 替代栈、CoreDevice、scrcpy/Android MediaHelper 与 Tcl/Tk；staging 809,416→577,536 KiB（-28.6%），Windows 安装器 229,220,071→176,911,445 B（-22.8%，NSIS 0.1.52.0，195 秒，SHA-256 `f72dadccd05b96c924c51a715c3325c3d267f74b8dfdba02904a61dde04c259c`）。`package_macos_dmg.sh` 改用 `UDBZ`：DMG 157,326,098→133,995,702 B（-14.8%，SHA-256 `ec2a004602257c14a681aedaed769360e5363c3aed8cba075f710ccfc38bced4`），app 本体 328M 未减（安装包 50% 瓶颈是 Electron Framework/FFmpeg 等底座，两平台安装包均未达到 50%）。校验：typecheck rc0、renderer 330/330、MCP 24/24、root 251 OK (skipped=17)、desktop 829 项（新增 4 项瘦身测试全部通过；`Ran 816 tests`、`OK (skipped=13)`）、build 成功、`py_compile`/`bash -n`/`git diff --check` 通过；DMG `hdiutil verify`/挂载版本 0.1.52/codesign/`.pyc` 0/关键文件哈希与仓库一致；Windows 安装器 PE 与构建日志/精简校验/adbutils 校验通过。限制：**精简后的 Windows 桌面包未在 Windows 真机运行验证**；桌面包内不含 cv2/OpenCV 后备与 tkinterdnd2（Tk 视频预览/Tk 拖放不在 Electron 前端，FFmpeg 视频缩略图仍随包；Tk 便携包共用源 runtime 资产未改，不受影响）；发布时 0.1.52 未覆盖本机安装版、未单独启动；Windows 安装器仍含未修 P1-1 脚本。0.1.52 已于 2026-12-17 发布线上，发布记录见 `desktop/docs/update-release-runbook.md` 第 33 节，线上验收证据 `desktop/artifacts/manual-test/publish-0152-20261217/`。
- **0.1.51 本地打包（2026-12-17，历史，未发布）**：`desktop/package.json`/`desktop/package-lock.json` 由 0.1.50 升到 0.1.51，未改产品源码；typecheck rc0、renderer 330/330、MCP 24/24、root `tests` **251 OK (skipped=17)**、`desktop/tests` **825 OK (skipped=12)**、`npm run build` 通过。macOS DMG `desktop/build/Phone-Media-0.1.51-arm64.dmg` **157,326,098 B** sha256 `620961a609a4ceb266288aac6de5553e2943301802161d7b61cfcfaa8e382618`（`hdiutil verify` VALID、版本 0.1.51、codesign 通过、`.pyc` 0，DMG 内与 build app 一致）；Windows 交叉构建 NSIS 安装器 `desktop/artifacts/windows-release-0151-20261217/Phone Media Setup 0.1.51.exe` **229,220,071 B** sha256 `fe597a7a8f9d375adf87f0cb582cc6fedd15c447f2d2018836cfdcd4cd6565fa`（267 秒，NSIS 0.1.51.0，staging 790M/809,416 KiB、`.pyc` 0；staging `app.py`/`sidecar.py`/helper JAR/main.js/renderer 与仓库哈希一致）。两平台均**未发布线上**（线上仍为 0.1.50），安装器未在 Windows 真机安装、沿用未修 P1-1 脚本；打包时 `/Applications/Phone Media.app` 0.1.50 正在运行，未覆盖安装，0.1.51 未启动验证。证据 `desktop/artifacts/release-0151-20261217/`。
- **Android 性能优化改动（2026-12-16 实现；2026-12-17 真机验证并随 0.1.52 发布）**：新增 Android 12+ 常驻 MediaHelper（`desktop/native/android-media-helper.jar`，SHA-256 `ab15272e…`，`app_process` + shell UID MediaStore + loopback HTTP/随机 token，`/list`/`/thumbnail`/`/revision`/`/device`/`/ping`）与 sidecar 预览编码缓存（inode 键、64 个/128 MiB/24h、0700/0600、损坏清理、`.part` 清理）；宿主先查 `ro.build.version.sdk`，API<31 不 push/启动；只对当前选中在线 Android 预热，超时只做短 ping/冷却与失效退避，失败/坏缩略图（完整解码校验）/旧系统回退原 ADB，UI/协议/功能不变。打包（macOS/Windows 桌面端与 Tk Windows 便携包）已纳入 helper JAR。离线：根 `tests` 251 OK (skipped=17)、`desktop/tests` 825 OK (skipped=12)、typecheck、renderer 330/330、MCP 24/24、build 通过；独立复核 `review/static-review.md`、`static-review-addendum.md`、`final-audit.md`，P1-A 与 P2-1..P2-5 已修，残留 P3（预览编码缓存元数据存在且同尺寸中间字节损坏可能命中）等见 final-audit。真实 Xiaomi 14（Android 17）验证：helper 成功启动，`/list` 17.2 ms/100 行、`/revision` 10.4 ms、合法 JPEG 缩略图；隔离重跑冷 `media.list` 400.2 ms（基线 1474.3 ms，3.68×）、冷启动首屏 28 张 2.89 s（10.81 s，3.74×）、冷缩略图 image/video 18.0/51.8 ms（5.48×/4.66×，设备已热；最早 helper 冷请求 83.4/137.5 ms 仅 1.18×/1.76×，首轮侧车 77.4/53.4 ms 约 1.28×/4.52×）、100 张缩略图顺序/并发 3 4.92/1.61 s（2.18×/6.28×）、同会话热图片预览 0.7 ms（44.9 ms，64.14×，最高单项）；冷预览约 1.0×，`devices.refresh`/热缩略图无提升；**整体/冷路径未达到 100×**。helper 被杀后可自动重启恢复（`media.list` 667.9 ms），关闭无残留；纯 ADB 回退、Android 12 以下、Windows 真机、长稳与空闲 CPU 未验证。真实安装版 UI 录屏 `desktop/artifacts/perf-100x-20261216/recording/real/android-demo.mp4`（13 s，21/21 步，`screencapture` 单窗口，无回退）；报告 `desktop/artifacts/perf-100x-20261216/report.md`。首轮相对 TMPDIR 共享缓存的 sidecar 数据已归档 `optimized/sidecar-shared-tmp-invalid/`，不得作为结论。
- 两平台上一线上发布版为 `0.1.50`（协议 21），2026-12-16 发布记录（历史，已被 0.1.52 接替，见上及 §9）：windows/x64 `publishedAt=2026-12-16T06:27:50Z`，安装器 **229,199,802 B** sha256 `852fac3dee3d453ffc4c5587f8c7a33e6700ec0058598175ee6f211f488e1618`；macos/arm64 `2026-12-16T06:27:59Z`，dmg **157,234,628 B** sha256 `43938d9508c839a54b70f41af9487ffedc222a8a9c72302749033cb6ce76e304`。`publish verify` 两平台 OK，线上 API 200/latest 0.1.50/asset 元数据一致、`currentVersion=0.1.50` 返回 asset=null、linux 400/macOS x64 404/POST 405、HEAD 200 且 immutable、两平台完整下载大小与 SHA-256 一致且 dmg `hdiutil verify` VALID/版本 0.1.50/codesign/.pyc 0；发布后服务器 tmp 副本已清理。Windows iPhone 截图筛选、WPD 投屏设备识别与控制状态提示随 0.1.50 发布；Windows 安装器可选的 iPhone USB 替代驱动栈默认不勾选、需管理员。
- **0.1.50 发布前 macOS 开发版测试（2026-12-16，历史）**：新增顶栏二维码小工具，并重建安装 `/Applications/Phone Media.app` 0.1.50；renderer `index-B9a-SK82.js` 443,366 B `76b40682…`、`jsQR-R1_eQblN.js` 129,975 B `bf1332ad…`、CSS `index-D7n4lUXS.css` 83,196 B `dbcc7d63…`、main `b6459b55…` 251,680 B、preload `f90b1855…` 13,982 B；codesign 通过、`.pyc` 0；当时未创建 dmg、未发布；发布构建结果见上。QR UI 冒烟 18/18、Chrome 6/6；最终 typecheck rc0、renderer 335/335、MCP 24/24、desktop 849 OK (skipped 12)、root 229 OK (skipped 17)；证据 `desktop/artifacts/manual-test/qr-tool-20261216/report.md`、`final-0150-20261216/`。
- **0.1.50 Windows 深度 CR 修复与构建（2026-12-16，发布前构建）**：CR 报告 `desktop/artifacts/windows-deep-cr-20261216/report.md`（P0=0、P1=2、P2=4、P3=5）；已修 P1-2、P2-1–P2-4（P2-4 采用允许的“明确部分状态 + 非零退出”，未自动回滚）、P3-1–P3-4，P3-5 按 Apple WPD 含 iPad 文档化（iPad 未真机验证）；P1-1（UAC 前脚本位于用户可写目录）未修，仅限受控环境。CR 修复版安装器 **229,184,630 B sha256 `79a00deeb1f58b85c4b828dfe169a8517fb7f8865ae2158aaf65dad1d30dfd34`**（构建 202 秒，NSIS 0.1.50.0，staging 790M 809,372 KiB、`.pyc` 0；install ps1 `d8059e35…`、uninstall ps1 `d3b1c433…`）。Windows 无手机实测通过：`/S` exit0 35,758ms 安装成功且不建栈目录/任务/监听；`/S /EnableIosUsbStack` 无 iPhone exit2（34,313ms），未创建 ProgramData 栈目录或 installed.json，应用保留 0.1.50；`/S` 卸载 exit0 5,103ms 清理干净。CR 后未真机复测，真机结果仍属于 final3 安装器；最终线上发布构建为 229,199,802 B（清理后重建，脚本哈希与 CR 版相同），同样没有在 CR 后做真机复测。
- **2026-12-16 冗余旧代码清理（清理时未重新打包）**：按只读审计将 H1–H4 高置信度冗余删除，代码与配套文档 14 文件 +25/-1039（净 -1014；生产源码约 -553、测试约 -461），连同本交接记录共 15 文件 +27/-1039（净 -1012）。删除 Tk 旧导入/下载链与 Provider.download 覆写、`mirror.py` 旧 iPhone MJPEG 设备选择/命令及 `prefer_ios_h264` 兼容参数、旧连接信息栏/画质菜单纯逻辑/图标与失效测试、H4 死常量/包装/只写字段/死导入。保留蓝牙 HID、未接线更新签名、测试专用观察 API 等待决策项；保留 `_pull_to`/`_expected_download_size`、`IOSVideoSession`/helper 路径/诊断 CLI、`MirrorPhase`/`positiveInt`。验证：typecheck rc0、renderer 330/330、MCP 24/24、desktop 803 OK (skipped=13)、root 229 OK (skipped=17)、build 成功；详见 `desktop/artifacts/redundancy-audit-20261216/cleanup/report.md`。
- 此前 0.1.49 Windows 安装器：224,321,029 B，SHA-256 `86f95baca3e24d80c1fc975838351549a27bcca18e1dc1c49f1b31adff8c82b6`。
- 此前 0.1.49 macOS dmg：157,191,531 B，SHA-256 `9daf10adebeb14feb14eba4b02c8d572d071fdd5484e102d0bfc05c25e945e83`。
- 0.1.49 的 Windows 修复：Android 投屏的 adbutils 推送在 Windows 上改用 `check=False`；遇到空 `AdbError` 时重启 ADB、等待设备回到 `device` 状态后重试一次；明确 `WinError 590`、offline、unauthorized 不重试。
- Windows 11 + Xiaomi 14（`d490e50d`）真机：静默升级到 0.1.49，scrcpy H.264 投屏 2/2 PASS，控制与输入正常；每轮 adbutils 推送 90,980 B 成功。自然空 `AdbError` 未复现，重试分支仅通过注入失败验证。
- macOS 安装版 0.1.49：renderer `index-mpKD8kWa.js`（426,436 B，sha256 `d5236d37…`）、CSS `index-fENJQX6q.css`（sha256 `1da6e27f…`）、`dist-electron/electron/main.js` `6a89ad31…`、`python/android_video.py` `e43ca2fc…`（41,386 B）；`codesign --verify --deep --strict` 通过、`.pyc` 0。
- 0.1.49 发布验证通过。renderer 319/319，MCP 24/24，`desktop/tests` 820 项（跳过 12 项，必须从仓库根运行），根 `tests` 219 项（跳过 17 项），类型检查与构建通过。
- 证据：`desktop/artifacts/manual-test/publish-0149-20261214/report.md`（release、Windows 安装/投屏、macOS 安装与限制）。
- **2026-12-15 Windows 安装器 0.1.50 集成（发布前历史）**：把手工 libusb-win32 + qvh 用户态 usbmuxd 方案做成默认不勾选的可选实验组件（交互勾选或 `/EnableIosUsbStack`，需管理员/UAC），并打包 `pytun_pmd3`/Wintun。独立静态复核（task-140）后已加固：NSIS 优先经 Sysnative 调 64 位 PowerShell、`installed.json` 在任何系统改动前写入（complete=false）、卸载恢复只认记录 `instanceId` 且需服务回到 `usbccgp`、计划任务加 AtStartup 与重试、ProgramData 目录所有者/reparse/ACL 校验、portproxy 精确匹配、37015 监听者核对、`netsh` 退出码与 UDID 严格格式校验。final2 安装器（228,370,924 B，sha256 `fde390a6…`）在 Windows 11 + 真实 iPhone（iOS 27.2.1）真机：`/S /EnableIosUsbStack` exit 0，任务迁到 ProgramData 并由 SYSTEM 运行、UDID 校验 SUCCESS、`installed.json complete=true`；0.1.50 安装版显示 iPhone 与 100 项媒体，投屏 UI 5/5（1216×2656、H.264、控制 ready），记录到 8 个输入命令成功（画面为播放中的视频，触控效果不单独计为通过），卸载 `/S` exit 0 且恢复 usbccgp/WUDFWpdMtp。真机还暴露并修复了三项问题：① `-v -v -w` 使 `usbmuxd.log` 数分钟超过 1 GB；② 重新绑定后对 `idevice_id` 的单次校验早于设备重新枚举约 2 秒；③ `wdi-simple` 把 `usb_driver\` 解压进了安装目录。修复版 **final3 安装器 228,386,444 B，sha256 `bf3c93b1f454398ad7f491657a716f3dc5c4df2f3afb1ce5260aa507aec00241`**（任务参数改为 `-f -t -p -l`；UDID 最多重试 40×500ms；wdi-simple 用 `-d` 指向 `$stateDir\wdi-work` 并在绑定后清理；新增回归测试）。**final3 已在 2026-12-16 于 Windows 11 + 真实 iPhone 真机复测通过**：iPhone 重新稳定后 `/S /EnableIosUsbStack` 88.3 秒完成 fresh bind（usbccgp→libusb0，wdi exit 0）并向 ProgramData 任务迁移；helper 日志 `SUCCESS ... UDID`，`installed.json complete=true`，任务参数 `-f -t -p -l`；`usbmuxd.log` 10:51:02–10:52:21 的 12 次采样均为 1,649 B，卸载前 1,689 B（final2 对应 2–3 分钟 731,927,736 B）；`Uninstall.exe /S` exit 0（21,294 ms）移除任务、端口、portproxy、栈目录/安装目录并恢复 usbccgp + WUDFWpdMtp，10:55:53 复查仍稳定（APPLE_PRESENT=2）；`wdi-work` 已清理、安装目录无 `usb_driver\`。首次 10:37 尝试遇 iPhone WPD/MTP 约 1 秒周期重连（`NO_IPHONE`，无系统改动），重连稳定后重跑成功。应用自身 Wintun 仍要求管理员令牌，普通非提升双击未验证。
- **2026-12-15 Windows + 真实 iPhone 突破**：在用户授权（IT 默许的手工实验）下，把 iPhone 的 Apple USB 复合设备改绑 libusb-win32（WinUSB 试验失败），停 Apple Devices 三进程，用 qvh 构建的用户态 usbmuxd（37015）+ `portproxy` 27015→37015 枚举到真实 iPhone iOS 27.2.1；发现安装版 `coredevice-runtime` 误排除 `pytun-pmd3`（Windows Wintun 支持）并修复打包脚本，手工补入后 0.1.49 安装版建立 CoreDevice 隧道：H.264 1216×2656、约 56–60 fps、控制就绪、真实锁屏滑动后画面改变。手工驱动栈、风险、恢复与限制见 `desktop/docs/windows-usbmuxd-libusb.md`。0.1.50 的 Windows 安装器将同一驱动栈做成默认不勾选的可选实验组件（交互勾选或静默 `/EnableIosUsbStack`，需管理员/UAC），并把修复后的 `pytun_pmd3`/Wintun 打入运行时且在打包时强制检查。0.1.49 安装包仍不含这些修复；正常 Apple 服务路径、音频、文字、剪贴板、MCP/OCR、QuickTime 与长稳仍未验证。

## 4. 功能边界

### 4.1 媒体读取

- iPhone：`libimobiledevice` 的 AFC/DCIM，只读媒体，不要求手机装 App。
- Android：ADB 查询 MediaStore、拉取媒体、获取截图、安装 APK，不要求手机装 App。
- HarmonyOS：官方 HDC + Media Library/`mediatool` 读取媒体；不提供投屏或控制。
- Windows 的 iPhone 默认 WPD，设置页可切换 AFC。桌面端「仅看截图」只在 Windows 选中 Apple WPD 设备（含 WPD 枚举到的 Apple iPad，未在 iPad 真机验证）或 AFC iPhone 时提供，筛选最近媒体中的 EXIF 截图标记，范围为 WPD 最多 300 项、AFC 最多 100 项。未开启筛选时不额外读取原图。
- 所有媒体处理在本机完成，不上传媒体或文件名。只有用户主动触发的“传输文字”、日志上传和更新请求会联网。
- 所有前端都只刷新当前选中设备；切换设备时使媒体缓存、列表请求和异步响应失效，不能把旧设备的结果写进新设备。
- 不要同时启动 Tk 主应用和桌面端，也不要开两个桌面端实例争抢同一台手机。

### 4.2 投屏与控制

- **Android**：三级通道 `scrcpy H.264 → screenrecord H.264 → MJPEG`。scrcpy server 固定 3.3.4、启动前校验 SHA-256（Apache-2.0，90,980 B）；MediaCodec H.264 + PTS 直接交给 WebCodecs/canvas，不安装手机 App。控制使用同会话第二条 socket 或常驻 adb shell；支持触控、按键、旋转、剪贴板。
- Android 投屏窗口：左右边缘横向滑动返回；`Esc` 发送 Android 返回键，不再关闭投屏窗口。设置页/键盘/录屏卡片/全屏仍优先处理 Esc。默认不采集手机声音。
- 投屏窗口顶栏（macOS 非全屏）按住可拖动：由渲染层 pointer capture + 独立 IPC（`pmd:mirror-drag-start/end`）让主进程跟随系统光标 `setPosition`，不依赖 CSS `-webkit-app-region: drag`；全屏不可拖，按钮/链接/输入等交互元素不触发拖动；Windows 保留原生标题栏与 `no-drag` 安全网；预览/主窗仍使用 CSS drag。
- Android 剪贴板：投屏期间手机→电脑纯文本自动同步（≤64 KB），窗口可见即可、不要求前台；会话开始只建基线，电脑侧同时在变或当前为图片/文件/不可读/>64 KB 剪贴板时不覆盖并可见提示，手动取用或恢复文本后继续；手机侧 >64 KB 提示并在短文本后恢复；阻断文案只按变化 toast 一次，电脑侧阻断高亮 Dock「立即复制手机文字到电脑」并切换 label/title；手动取用/粘贴仍要求投屏窗口前台。没有投屏会话时也通过协议 20 的 `clipboard.watch.*` 只读同步；启动投屏、切换设备或退出应用即停止。投屏画面通道中断后自动关窗回首页，不停在错误页。
- **macOS iPhone**：`ios_video.py` → 打包 Swift helper，CMIO muxed 屏幕 + VideoToolbox H.264；首次需摄像头权限。控制走独立 CoreDevice USB helper（pymobiledevice3 11.52.1，要求 iOS 27+、开发者模式与镜像），默认开启，设置页可关闭。支持中文/表情输入、纯文本剪贴板、原生双指滚动和 `F3` 画面复制。CoreDevice 控制就绪且剪贴板可用（`ready=true && clipboard=true`）后同样启动手机→电脑纯文本自动同步；未就绪/断开不启动并停止，重连重新建基线；电脑侧图片/文件/>64 KB/读取失败不覆盖并同样可见提示/手动取用。真实 iPhone 自动同步因当前在线设备 iOS 16.7.16 不支持 CoreDevice 控制尚未真机验证。
- **Windows iPhone** 使用所选 AFC 或 WPD 设备。WPD 组合接口只有位置号时，只能从该接口经核对的 Apple USB 父设备读取完整序列号。保留原设备 key，切换设备后拒绝旧投屏输入。iOS 27+ 使用 CoreDevice USB，画面与控制共用会话，需 Apple 移动设备服务、信任、开发者模式、开发者镜像和 HEVC 视频扩展。低版本可尝试 QuickTime H.264，仅查看，需现成可信的 libusb0 过滤驱动，包内不提供。2026-12-15 在用户授权的手工驱动栈（libusb-win32 + qvh 用户态 usbmuxd + portproxy + `pytun-pmd3`/Wintun）上已验证真实 Windows 与 iPhone：CoreDevice H.264 画面约 56–60 fps、控制就绪、真实锁屏滑动生效；该栈需管理员且会让 Apple Devices 不可用。0.1.50 Windows 安装器将它做成默认不勾选的可选实验组件（停 Apple 设备进程、绑定 libusb-win32、以 SYSTEM 计划任务运行 ProgramData 下的 usbmuxd 并加 27015→37015 portproxy；卸载尝试恢复 Apple 绑定），详见 `desktop/docs/windows-usbmuxd-libusb.md`。
- 画面/控制与 AFC 是独立通道：不要承诺一条 AFC 连接同时完成媒体、画面和控制。蓝牙 HID 仅作为 macOS iPhone 的后备，仍需完成真实配对验证。
- 应用本身不自动安装驱动、不自动开启开发者模式、不自动准备/替换开发者镜像；涉及 Apple 授权端点的操作必须由用户明确确认。Windows 安装器只有在用户勾选「iPhone USB 替代驱动栈」或传 `/EnableIosUsbStack` 并确认 UAC 时，才运行管理员脚本改 USB 驱动绑定；默认安装/静默升级不触碰它。

### 4.3 APK 安装

- 仅当前选中真实 Android 时可用：拖入一个 `.apk`，后台执行 `adb -s <serial> install -r`；开始后固定目标设备，切换设备不改变本次安装。成功必须同时满足返回码 0 和输出含独立 `Success` 行。
- Tk 的拖放依赖固定为 `tkinterdnd2 0.6.2`，主窗口使用 `TkinterDnD.Tk`；依赖缺失时仍可退回普通 Tk 启动，但 APK 拖放不可用。APK 不读入 Python 内存。
- 桌面端支持系统“打开方式”：macOS `Info.plist` 声明 `.apk`（Viewer + Alternate）并 `lsregister`；Windows 只写 `HKCU\Software\Classes` 的 `OpenWithProgids`、ProgID 和 `Applications`，不写默认处理程序。入口覆盖 macOS `open-file`、Windows 冷启动 `argv`、已运行实例 `second-instance`。
- 限制：不主动设默认；系统没有其他处理程序时 macOS 可能把 Phone Media 设为唯一候选；MIUI/HyperOS 需机主点“继续安装”；Windows 的“始终使用”由系统 `UserChoice` 记录，卸载无法清理。Windows 端只有安装器/注册表与静态验证，尚未完成“打开方式”真机 E2E。

### 4.4 iOS 应用安装

- 仅当前选中真实 iPhone 时显示“安装 iOS 应用”；Windows 默认 WPD 时提示先切 AFC（设置 → iPhone 连接通道）。支持 Volantis 下载页、`itms-services://` 清单和直接 https `.ipa`。
- 下载到临时目录（`.part`），校验服务端 size/MD5、ZIP 唯一 `Payload/<应用>.app/Info.plist` 与 bundle id/版本，再交给 `ideviceinstaller`（macOS）或包内 `pymobiledevice3`/回退 `ideviceinstaller.exe`（Windows）。不执行 IPA，不自行判定签名。
- 元数据 ≤2 MiB、manifest ≤512 KiB、IPA ≤1 GiB、Info.plist ≤4 MiB、ZIP 条目 ≤20,000；下载总预算 180 秒、安装 600 秒。源链接通过 0600 临时文件传给子进程，不放进 argv。
- 安装事件用不透明 `installId` 归属，拒绝并发启动；取消、退出、sidecar 停止和 900 秒兜底都会终止进程组并清临时目录。
- **没有执行真实 iPhone 安装**（用户曾要求暂不安装）。不要写成已真机安装通过。

### 4.5 手机投屏 MCP 与 OCR

- MCP 默认关闭，开启后绑定 `127.0.0.1:31987/mcp` + Bearer，只操作当前手动选中、正在 H.264 USB 投屏的 Android 或 iPhone。iPhone 还需本地控制开启、CoreDevice USB 已连接且内屏正向竖屏。
- 截图凭证 60 秒一次性使用，绑定设备、会话、方向和尺寸；切设备、停投屏、手动接管或关闭授权会作废凭证。截图不上传业务后端，不写日志，不保存令牌。
- OCR 走 `desktop/native/macos/pmd_ocr.swift` 生成的 `pmd-ocr`（macOS）；Windows 使用 PowerShell `Windows.Media.Ocr` helper，需系统简体中文 OCR 语言包，未在 Windows 真机验证。
- 扩大授权范围时旧 Android 配置不自动启用；重新开启后复制新令牌。

### 4.6 自动化脚本

- 顶栏“自动化脚本”打开独立控制台；运行开始时固定当前选中的 Android 或 iPhone，运行期间切换设备不改变目标。WPD 与 HarmonyOS 不提供脚本执行。
- 允许后缀：macOS `.py/.sh/.command`，Linux `.py/.sh`，Windows `.py/.bat/.cmd/.ps1`。`.py` 使用应用自带 Python，工作目录固定为脚本所在目录。
- 注入 `PHONE_DEVICE_PLATFORM`、`PHONE_DEVICE_ID`、`PHONE_DEVICE_NAME`；Android 追加 `PHONE_DEVICE_SERIAL`/`ANDROID_SERIAL`，iPhone 追加 `PHONE_DEVICE_UDID`/`UDID`，并设置 `PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`。设备 ID 只通过环境变量传递，不写进界面错误或日志事件。
- 同一时间只允许一个脚本；stdin 关闭，stdout/stderr 合并流式读取。单行最多 4000 字符，界面日志最多 600 行/256 KB。停止使用独立进程组（POSIX `killpg`，Windows `taskkill /T /F`），关闭控制台或退出应用必须清理。

### 4.7 传输文字

- 获取：`GET http://hanshousang-hss.test.net/msg/{device_id}`；发送：同路径 `POST`，JSON `{"message":"..."}`。设备 ID 必须路径段百分号编码，不得复制到查询参数、日志或错误文案。
- 后台线程请求，超时 15 秒；单次文案 ≤64 KB，响应 ≤256 KB。成功后自动复制到系统剪贴板；写入失败保留输入框内容。
- 粘贴时按 Chromium 单行输入框语义把 CRLF/CR/LF 压成空格，再对整段输入值去首尾空白；只对粘贴生效，普通键入不 trim。空白剪贴板不插入字符、不改变选区。
- “传输文字”会发送用户输入文字和当前手机 ID；当前后端为明文 HTTP，不得宣称传输加密或用于敏感文字。媒体始终不上传。

### 4.8 设置与软件更新

- 设置页包含刷新策略（自动/3/5/10 秒）、网格密度、视频默认静音、适配触控板（仅 macOS）、实验功能、Windows iPhone 连接通道、文案后端域名、上传诊断日志、软件更新。
- 文案后端域名只接受 http/https origin，拒绝账号密码、query/hash 和非 `/msg` 路径；获取/发送走 `{域名}/msg/{device_id}`，日志上传走 `{域名}/logs`。
- 上传诊断日志只在用户点击时执行：单文件 ≤1 MiB 尾部、总上限 2 MiB、超时 30 秒；提交前脱敏设备 ID/名和媒体文件名，成功后显示字节数。
- 实验功能默认关闭；关闭只隐藏入口，不关闭已打开窗口。
- 软件更新只在用户点击时请求 `{域名}/update/desktop/latest?platform=…&arch=…&currentVersion=…&channel=stable`，只发送平台/架构/当前版本，不发送设备信息；清单 ≤64 KiB、超时 10 秒。
- 下载安装包 ≤1 GiB、15 分钟、单飞；校验精确字节数与 SHA-256 后覆盖安装。macOS 替换当前应用并重启；Windows 由隐藏 cmd 脚本在退出后静默覆盖，握手失败时回退打开向导。
- Windows 安装器未签名，macOS 只有 ad-hoc 签名，更新通道为明文 HTTP；不得宣称已签名/公证或加密传输。
- 旧版（<0.1.26）Windows 自动更新器的 VBScript 存在引号 bug，可能报 `800A0409`；处理方式是手动安装一次 0.1.49，之后更新链路正常。

### 4.9 小工具：最近商详（Monitor）与二维码解析（2026-12-20 更新）

- 顶栏「投屏」开关左侧 icon-only 扳手按钮（title/aria-label「打开小工具」，`ToolsGlyph`）打开「小工具」弹窗，不受实验功能开关影响，不依赖手机连接。弹窗含「最近商详」（默认）与「二维码解析」两个页签：tablist/tab/tabpanel ARIA，非当前面板 `hidden` 保留挂载，左右方向键切换并移动焦点；`role="dialog"` + `aria-modal` + `aria-labelledby`；打开聚焦面板，Tab/Shift+Tab 焦点圈，Esc/遮罩/关闭按钮关闭并归还焦点；打开期间 App 全局方向键/复制快捷键让路。
- **Monitor 范围与网络边界**：只实现鉴权（检查状态、登录）和最近商详（固定大号/小号查询），交互对齐 `charles_goods_data` 前端接口与交互；不包含 `/capture`、`/capture/history`、`/harvest-goods`；只请求本机 Charles Web/后端，不读取或上传手机媒体与文件名。仅主进程用 `net.fetch` 请求本机服务：默认先 `http://127.0.0.1:3000`，仅连接失败回退 `http://127.0.0.1:9090`（HTTP 错误不回退）；`PMD_CHARLES_ORIGIN` 仅合法 http/https origin 覆盖。路径固定为 `/charles/monitor-log/auth/status`（GET）、`/login/open`（POST）、`/recent-visits`（POST）；超时 auth/login 70 秒、recentVisits 200 秒；响应体上限 32 MiB，超限拒绝且不解析。IPC 仅主窗口 sender；渲染层不直接 fetch/XHR/WebSocket/ipcRenderer、不读 Cookie/Token、不直接读剪贴板、不写业务日志；主进程不记录凭据或回包正文。用户可见错误写「本机 Monitor 服务」，不写“请求 Charles”。
- **Monitor 鉴权**：打开弹窗自动检查一次；`success=false` 但带 status 的 check 响应按状态展示不报错；`loginPending` 时每 3 秒串行检查，直到 `authenticated` 或关闭/卸载停止，关闭后旧轮询不得继续；pending 期间登录按钮禁用、检查按钮可用。只展示安全字段（会话/Profile 初始化、authenticated、loginPending、clientAvailable、截断的 message），不接收、展示或导出 Cookie、Token。凭据由后端管理。
- **最近商详**：固定大号 `'"6046081566" and "renderResponse"'`、小号 `'"6846484021681" and "renderResponse"'`；默认 10 分钟、1–60 分钟整数，错误文案「时间范围必须是1-60分钟的整数」；UI 请求只传预设与分钟数，主进程按预设重建 query 并忽略渲染层额外字段，只接受 main/sub 与合法整数分钟。结果按时间倒序；含统计/查询窗口/空态/limitReached/超限 warning；429 优先 Retry-After 秒数（「查询过于频繁，请在 N 秒后重试」，无有效秒数用「查询过于频繁，请稍后重试」）；HTTP 错误展示后端 errorMsg 或中文兜底；全部地址连接失败才网络错误。查询成功后自动复制排序后第 2 条（只有一条复制该条）的 uid、goodsId、访问时间、trace；行内与工具栏可复制文本或格式化 JSON；JSON 解析首个 `RESP:` 并还原 Unicode 转义，非法 JSON/非对象/空回包给中文错误；截断行禁用「复制JSON」并说明原因；复制走系统剪贴板。
- **二维码解析（保持本机离线）**：只通过主进程 IPC 读取系统剪贴板图片：Electron 45 的 `clipboard.read()` 取 image/* Blob → `nativeImage` → PNG data URL；限制原图 ≤8192 边、≤16MP、PNG ≤24MiB，超限返回 too_large 且不编码。IPC 只接受主窗口 sender；响应只含 dataUrl/宽高/字节数，不含本地路径，不写日志、不联网。渲染层重新校验字节/尺寸，再把图缩到 ≤1600 边、≤2MP 的 canvas，交给动态 import 的 jsQR 1.4.0（Apache-2.0）离线解码。
- **二维码解析（续）**：仅 trim 后完整 http/https URL（长度 ≤4096、无控制字符/凭据、主机名非空）才显示「用默认浏览器打开」；用户必须点击按钮，主进程 `shell.openExternal` 前再次调用 `safeQrExternalUrl`。`javascript:/file:/data:/mailto:/smb` 和其他文本只显示/可复制，不自动打开。二维码内容只在必要时复制或交给默认浏览器，不写日志/业务后端。弹窗内 Cmd/Ctrl+V 仅在「二维码解析」页签且焦点不在输入框时读取剪贴板图片；复制文本优先 `execCommand("copy")`、失败回退 `navigator.clipboard.writeText`。
- 验证：2026-12-20 macOS 开发版 Electron 0.1.52（不连接真实 charles 后端）Monitor 纯函数/静态接线 20/20、CDP UI 冒烟 41/41（覆盖默认最近商详页签、登录 3 秒轮询、pending 关闭停止轮询、查询/排序/自动复制/手动复制/JSON、空态与 limit、429、HTTP 500、IPC 白名单、9090 回退、网络错误、二维码 Cmd+V 回归与焦点归还），详见 `desktop/artifacts/manual-test/tools-monitor-20261220/`；2026-12-16 QR 开发版 18/18 + 真实 Chrome 6/6，详见 `desktop/artifacts/manual-test/qr-tool-20261216/`。未验证真实 Monitor 登录/手机 Knock 确认/真实商详接口；Windows UI 未手工点验。

## 5. 产品与性能硬约束

- Tk 主应用只刷新当前设备：macOS iPhone/Android 每 3 秒读最近 100 项，HarmonyOS 每 9 秒读最近 100 项；Windows WPD 最多 300 项，两次完整扫描至少间隔 15 秒。当前设备短暂探测不到时保留约 15 秒重试窗口；确认断开后停止预览/子进程并释放卡片、图片、线程和会话。
- 桌面端媒体列表默认自动档：按距上次变化的空闲时长 3 → 5 → 10 秒（静置阈值 15/60 秒）；窗口隐藏时停止轮询，回到前台立即补刷并做 1 秒节流。也可在设置页固定 3/5/10 秒。设备轮询固定约 2 秒；失败按设备 2/4/8/16 秒、媒体 3/6/12/24/30 秒退避，成功即重置；同一轮询同一时刻只允许一个在飞请求。
- 媒体列表逐项比较 id/文件名/类型/时间/大小/宽高/时长；完全一致时不重建卡片、不自动重选第一项。列表默认单选第一项，左右键切换。
- sidecar 以“设备 key + 媒体目录 mtime 指纹”缓存媒体列表（WPD 最多 300 项，其余最多 100 项）；指纹一致且距上次全量查询不足 15 秒才复用；满 15 秒即使指纹未变也后台核对。切换设备立即失效。WPD/非 macOS AFC/探测失败按设备 key 复用。WPD 首次会话可先读最多 600 个候选对象，临时列表的 `scannedAt` 为 `null`，15 秒后后台全量核对。
- 缩略图限制在 96×64–640×480；渲染层同时最多 3 个缩略图请求、最多缓存 400 张 data URL。图片预览支持缩放和拖动，详情导航用左右键、不循环；视频详情默认暂停、1.0×、0.5–2×。`Cmd/Ctrl+C` 复制当前详情或列表单选媒体；视频复制完整原文件，超过 150 MB 明确拒绝。没有选中媒体时，`Cmd/Ctrl+C` 通过 `adb exec-out screencap -p` 获取当前 Android 屏幕，这是一张按需截图，不是持续镜像。
- 内存上界是正确性要求：高风险版本曾出现 7–12 GB 内存问题。磁盘缓存按设备隔离并有容量/文件数/过期淘汰；高清只在需要时解码；最多一个读取 + 一个待处理；FFmpeg 短生命周期；线程/队列有界；关闭后不得持有 Tk 对象；保留 `memory_diagnostics.py` 5 秒采样。
- 日志常开、1 MiB 轮转。设备 ID 只以 `kind#sha256(id)[:8]` tag 出现；错误文本统一脱敏；不得记录媒体文件名、令牌或截图。诊断日志单文件 ≤1 MiB 尾部、总上限 2 MiB。
- UI 文案、时间/大小格式与错误提示使用简体中文；渲染层不得直接执行 adb/hdc/ffmpeg。

## 6. 代码结构

- `app.py`：Tk 主应用、Provider 抽象与设备发现；`afc_backend.py`：iPhone AFC；`wpd_backend.py` + `native/windows/`：Windows WPD 后备；`automation_backend.py`：自动化子进程；`memory_diagnostics.py`：内存采样。
- `examples/automation/`：真实设备示例脚本与使用说明；`docs/automation-scripts.md` 记录脚本类型、环境变量、日志和停止行为。
- `desktop/src/electron/`：主进程、sidecar 驱动、预览协议、更新器；`desktop/src/renderer/`：React 界面；`desktop/src/shared/contract.ts`：IPC 通道、协议版本和类型。
- `desktop/python/`：sidecar、投屏采集（`mirror.py`、`android_video.py`、`ios_video.py`）、控制（`mirror_control.py`、`coredevice_control.py`）、MCP、OCR、安装器等。
- `desktop/tests/`：Python sidecar 与设备后端测试；`desktop/tests-renderer/`：渲染层纯函数测试；`desktop/scripts/`：打包、原生 helper 构建和 Windows 交叉打包。
- Provider 与 UI 保持抽象边界：设备操作通过 `MediaProvider`/具体 Provider 完成，不要在卡片或预览控件里直接拼 ADB/AFC 命令。跨线程结果统一投递回 Tk 主线程，后台线程不得直接操作 Tk 控件。
- 修改共享契约时必须同步主进程、preload、渲染层和 sidecar；协议版本变化要更新文档和测试。

## 7. 开发、验证与发布

安装依赖并启动 Tk：

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

每次修改 Tk 相关代码至少执行：

```bash
python3 -m py_compile app.py afc_backend.py automation_backend.py memory_diagnostics.py
python3 app.py --smoke-test
```

桌面端验证（从仓库根或 `desktop/` 按下列路径执行）：

```bash
cd desktop
npm_config_cache=/tmp/npm-cache npm ci
npm run typecheck
npm run test:renderer
npm run test:mcp
npm run build
python3 -m unittest discover -s desktop/tests   # 必须在仓库根运行
```

### 7.1 Tk/Windows 构建约束

- Windows 便携包：在 Windows 原生运行 `scripts/build_windows_portable.ps1`；macOS/Linux 运行 `scripts/build_windows_portable.sh`，但必须先从 Windows 机器生成并复制 `bin/wpd/` 的三个运行文件，缺失时脚本应直接失败。
- 修改包清单时同步 `scripts/windows_build_helpers.py` 与两种构建脚本；`automation_backend.py`、WPD 助手及启动入口都是启动必需文件。
- Windows 启动必须走 `packaging/windows/launch_windows.ps1` → 包内 `python.exe -I` → `launch_app.py` 链路，禁止直接 `pythonw.exe app.py`，否则会丢失启动日志。启动日志按 1 MiB 轮转，不能记录含媒体名或设备 ID 的运行时异常消息。
- 中文 PowerShell 脚本必须保存为 UTF-8 BOM；`.cmd` 使用 CRLF。
- Windows 的 iPhone 功能默认依赖系统 Apple Mobile Device 驱动；应用包不替代该驱动。不要自动卸载或重装 Apple Devices/USB 驱动，也不要强制降级。0.1.50 起安装器的可选 iPhone USB 替代驱动栈（libusb-win32 + 用户态 usbmuxd）只可在用户明确勾选/传参并确认 UAC 时运行，不得改成默认或自动启用；它需要管理员、会停用 Apple 设备并改 USB 绑定，详见 `desktop/docs/windows-usbmuxd-libusb.md`。
- 跨平台构建 Windows wheel 时必须按 pip 的 target 安装规则重定位 `.data/platlib` 与 `.data/purelib`，不能直接解压 wheel；打包前逐文件校验导入位置和 SHA-256。
- HEIC 支持必须调用 `pi_heif.register_heif_opener(thumbnails=False)` 验证，不能只检查 `import pi_heif`，否则会漏掉原生 DLL 加载失败。

需要真实设备时再执行：

```bash
idevice_id -l
adb devices -l
hdc list targets -v
```

- 环境里 `ELECTRON_RUN_AS_NODE=1` 时，启动 Electron 必须用 `env -u ELECTRON_RUN_AS_NODE`，否则它只按 Node 运行。
- 真实设备自检：`env -u ELECTRON_RUN_AS_NODE ./node_modules/.bin/electron . --self-check --no-sandbox`；会写 `desktop/artifacts/self-check*.png`，并短暂改写系统剪贴板，结束前恢复。
- macOS 打包：`desktop/scripts/package_macos_app.sh`（可传目标 Applications 目录；`--no-build` 复用产物）。从 `node_modules/electron/dist/Electron.app` 组装，写入 `runtime.json`，编译 iOS helper，做 ad-hoc 签名；不做 Developer ID 签名/公证。`desktop/scripts/package_macos_dmg.sh` 使用 `-format UDBZ` 创建 DMG，并执行 `hdiutil verify`、挂载版本核对与 SHA-256 记录。
- Windows 打包：`desktop/scripts/package_windows_app.ps1` 在 Windows 原生构建 NSIS per-user 安装器；`desktop/scripts/windows/package_windows_stage.py` 负责 staging。Windows PowerShell 中文脚本必须 UTF-8 BOM，`.cmd` 使用 CRLF。桌面端 staging 必须经共享的 `desktop/scripts/windows/prune_windows_desktop_staging.py` 精简并在 stage 完成后与 verify 时各校验一次；只允许改 staging，不得修改或删除共享 `desktop/artifacts/windows-build-20261211/assets`、`toolchains` 与 coredevice runtime 资产；新增桌面运行环境必须先加入脚本 `REQUIRED_KEPT_FILES` 并补 `desktop/tests/test_package_windows_slimming.py`。
- 发布：按 `desktop/docs/update-release-runbook.md` 上传 Windows/macOS 产物，先 `publish` 再 `publish verify`；验收线上清单、HEAD、完整下载大小/SHA-256 和 dmg 完整性。详细步骤见 runbook，不在本文件重复。
- 每次改动后更新 `README.md`/`desktop/README.md`/`AGENTS.md` 中受影响的事实，提交并推送 `origin/main`；确认工作区 clean（`desktop/artifacts/` 除外）。

## 8. 已知限制与待验证

- 2026-12-20 未发布改动（Monitor 小工具、投屏剪贴板自动同步修复、投屏窗顶栏自定义拖动）：Monitor 未连接真实 charles 后端/真实手机 Knock/真实慢网，Windows 未手工点验；投屏剪贴板修复在真实 Android App 与隔离 harness 验证，但当前在线 iPhone 为 iOS 16.7.16（CoreDevice 需 iOS 27+）未做 iPhone 真机验证，Android 无法外部写手机剪贴板，「手机侧外部新文本→自动写电脑」与“停止后不再同步”的类行为仅由隔离 harness 覆盖；投屏窗顶栏拖动通过真实 Android 投屏窗 + 系统合成指针验证位移，未做真人鼠标回归、跨屏/缩放与 Windows 验证，原 CSS drag 在真人鼠标下失效的根因仍未证明，预览/主窗仍走 CSS drag。本机安装版已于 2026-12-20 晚替换为包含上述改动的 0.1.52 本地构建（未发布线上）；上述真机/真实鼠标验证限制对安装版同样成立。
- iPhone 应用安装：代码、静态/离线测试和下载校验完成，但没有执行真实 iPhone 安装；Coordinator 残留、签名失败、断连、超时、取消等错误分支未真机覆盖。
- Windows iPhone 已真机验证 WPD 到 USB 的身份核对和 Apple 移动设备服务不可用时的失败清理。2026-12-15 在**手工 libusb-win32 + 用户态 usbmuxd 驱动栈**上验证了安装版 0.1.49 的 CoreDevice H.264 画面（1216×2656，约 56–60 fps）与真实锁屏滑动；默认 Apple 服务路径、音频、文字输入、剪贴板、滚轮/多指、MCP、OCR、QuickTime、长时间稳定性和普通非管理员令牌未真机验证。排查相册时用的 `--disable-gpu` 会在该目标机导致 HEVC 配置探测失败。Windows 安装器未签名。
- Android 中文输入：部分输入法/浏览器注入粘贴会丢字，不能宣称整体真机通过。
- HarmonyOS `mediatool` 回退路径未全面真机覆盖。
- 蓝牙 HID 后备未完成真实配对；Windows QuickTime 需要用户自行准备可信 libusb0 过滤驱动。
- 更新通道为明文 HTTP；Windows 安装器未签名，macOS 仅 ad-hoc 签名。旧版（<0.1.26）Windows 自动更新器有 VBS 引号 bug，需手动安装一次 0.1.49。
- 0.1.49 的自然空 `AdbError` 未复现。重试分支只通过注入失败验证。该次发布未重复覆盖 Windows 全新 VM 安装/卸载或 iPhone 真机。
- Windows 的截图筛选已在 WPD 真机读取原图。远程会话默认渲染下曾出现预览没有刷新的情况，软件渲染连续两轮通过。Windows AFC 截图筛选未真机验证。
- Android 常驻 MediaHelper 与 sidecar 预览编码缓存（2026-12-17 真机验证，已随 0.1.52 发布）：真实 Xiaomi 14（Android 17）已验证 helper 启动、100 项列表、revision、合法缩略图与关闭清理，隔离基准见 §9；纯 ADB 回退（永久不可用/超时/坏图）、Android 12 以下真机、Windows 真机、长稳与空闲 CPU 未验证；首轮 sidecar 冷缓存数据因相对 TMPDIR 共享 /tmp 已作废归档。预览编码缓存残留 P3（元数据存在且同尺寸中间字节损坏可能命中）与全局缓存不按设备隔离；Windows `os.link` 回退仅单测模拟。整体未达到 100×，不得宣称。
- 0.1.50 Windows 安装器可选的 iPhone USB 替代栈仍有未修 P1-1：自提权脚本在 UAC 前位于用户可写安装目录，同用户低权限进程可在 UAC 前替换脚本；须改用签名 helper 或可信管理员执行入口，在修复前仅限受信任用户和受控机器。0.1.50 发布安装器沿用 CR 修复脚本，但 CR 后只做 Windows 无手机实测，未再真机复测；真机结果属于 final3。2026-12-17 本地交叉构建的 0.1.51 与线上发布的 0.1.52 Windows 安装器沿用同一脚本，P1-1 未修，仅限受信任用户和受控机器使用；0.1.52 未在 Windows 真机安装。QR 小工具在发布前 macOS Electron 0.1.50 实测，macOS 发布安装版已检查启动与真实 iPhone 媒体列表，Windows 真机 UI 未手验。
- 2026-12-18 的 iPhone 缺开发者镜像恢复流程只有离线/静态验证：服务缺失分类、只读开发者模式与 DDI cryptex 查询、UI 提示与自动重试/恢复条逻辑有单测；改动后未在真机执行“确认→Apple 授权→临时镜像挂载→自动重连”，也未在真实 Electron 窗口点击恢复条或在 Windows 上验证；实现时 USB 未枚举到 iPhone。线上发布 0.1.52 不包含该改动；本机安装版已于 2026-12-20 替换为包含该改动的 0.1.52 本地构建，但尚未真机点击验证，不得写成真机验证通过。
- 0.1.52 桌面端/安装包瘦身（2026-12-17）：项目目录约 12G→4.1G（-66%），Windows staging -28.6%/安装器 -22.8%，macOS DMG -14.8%；仅对 Windows staging 与 DMG 压缩做精简，未达到安装包 50% 目标（Electron/FFmpeg/运行时底座）。共享 Windows runtime/toolchains/coredevice 资产与 Tk 便携包未改；**精简后的 Windows 桌面包未在 Windows 真机运行验证**；桌面包不含 cv2/OpenCV 后备与 tkinterdnd2（Tk 视频预览/Tk 拖放不在 Electron 前端，FFmpeg 视频缩略图仍随包），macOS app 本体 328M 未减。0.1.52 已于 2026-12-17 发布线上，但未在 Windows 真机安装/运行、未单独启动；Windows 安装器沿用 P1-1 未修脚本。

## 9. 当前验证结果（2026-12-20）

- **2026-12-20 晚再次本地打包并替换安装版（含 Monitor/剪贴板/顶栏拖动）**：按用户要求用提交 `5cd9783` 源码（版本号保持 0.1.52）执行 `bash desktop/scripts/package_macos_app.sh --hdc-dir /tmp/pmd-hdc-macos`，exit 0（耗时 12 秒；renderer `index-DCS00-yq.js` 466.59 kB、`index-gOVFgh8J.css` 90.58 kB），Swift/OCR helper 编译、CoreDevice/Android video/HDC 内置、ad-hoc 签名与 `.pyc` 0 检查通过。`desktop/build/Phone Media.app`（328M）与仓库 `dist`/`dist-electron` 逐文件一致，JS SHA-256 `39f45136…`、CSS `696d402d…`、main `51bf3445…`、preload `00149609…`、sidecar `6cb8a29d…`。打包前备份发布原包 DMG，脚本清空 `desktop/build` 后已恢复 `Phone-Media-0.1.52-arm64.dmg`（133,995,702 B，sha256 `ec2a0046…`）。旧安装版（当日早先 `7f5f0f3` 本地构建，主进程 PID 27206、sidecar 27242）于 21:04 经 AppleScript 优雅退出（1.5 秒，helper 清零），以 `ditto` 替换 `/Applications/Phone Media.app` 并刷新 LaunchServices；21:07 校验安装版版本/包内 package.json 均 0.1.52、`codesign --verify --deep --strict` 通过、`.pyc` 0、`dist`/`dist-electron` 与仓库一致，JS 含「最近商详/二维码解析/打开小工具」，main 含 `无法连接本机 Monitor 服务` 与 `handleStartMirrorWindowDrag`，preload 含 `pmd:mirror-drag-start/end`。安装后新实例运行中（主进程 PID 41036、sidecar PID 41087、renderer helper 1 个；`open -a` rc=0）。**限制**：本轮只重新打包/替换，未改源码或版本、未发布线上；Monitor 仍仅 stub 验证、真实 iPhone 剪贴板自动同步未验证、拖拽未做真人鼠标回归，详见上文。证据 `desktop/artifacts/manual-test/local-build-20261220-evening/report.md`。
- **2026-12-20 Monitor 小工具（最近商详）最终验证**：基于最终源码构建，`cd desktop && npm run typecheck` rc=0；`npm run test:renderer` **361/361**（`monitor-tools.test.ts` 20 项）；`npm run test:mcp` **24/24**；`npm run build` 通过；`desktop/tests` **Ran 832 tests OK (skipped=10)**；根 `tests` **Ran 251 tests OK (skipped=17)**；开发版 Electron 0.1.52（CDP 9347，`dist/index.html`）经 `tools-smoke.mjs` 对本机 3000/9090 stub 最终 **41/41**（0 failed、0 consoleErrors、0 exceptions；`startedAt=2026-12-20T10:58:39.201Z`，截图 02–12 于 18:58 重跑；错误文案为「无法连接本机 Monitor 服务（已尝试 http://127.0.0.1:3000、http://127.0.0.1:9090）。请确认 Web 前端或后端已启动。」）。早期并行构建期间一次 37/39 失败（运行中 Electron 遇 QR 懒加载 chunk 失效 + harness 等待旧文案）归档在 `harness/early-run-1840/`，修正 harness 与重启 Electron 后最终通过。**限制**：stub 模拟全部 HTTP，未连真实 charles 后端/手机 Knock/真实慢网/32 MiB 回包；Windows 未手工点验。证据 `desktop/artifacts/manual-test/tools-monitor-20261220/report.md`。
- **2026-12-20 投屏剪贴板自动同步修复验证**：最终 typecheck rc=0、renderer **361/361**（含 `mirror-clipboard.test.ts` 28 项、新增 8 项）、MCP **24/24**、build 成功、`desktop/tests` **832 OK (skipped=10)**、根 `tests` **251 OK (skipped=17)**；Android 真机（隔离 dev，18:25–18:31）基线哨兵未覆盖、真实 PNG 阻断跨 12 秒保持且 `pbpaste` 空、toast 单次（2676→5440 ms）、Dock 高亮/label、手动取用后回 AUTO、关闭投屏后 3.2 秒电脑不变；隔离 harness（真实类/真实系统剪贴板/fake remote）**30/30**；`git diff --check` 通过（最终提交前）。**限制**：真实 iPhone 未验证（iOS 16.7.16 不支持 CoreDevice 控制，未触发 prepare/授权）；Android 无法外部写手机剪贴板，「手机侧外部新文本→自动写电脑」仅隔离 harness；Android 无投屏时协议 20 clipboard watch 恢复，停止后不同步的类行为仅 harness；Windows 未验证。证据 `desktop/artifacts/manual-test/mirror-clipboard-20261220/report.md`。
- **2026-12-20 投屏窗顶栏拖动改造验证**：`npm run typecheck` rc=0、renderer **361/361**（新增 2 项 `mirror-ui.test.ts`）、MCP **24/24**、`npm run build` 通过、`desktop/tests` **Ran 832 tests OK (skipped=10)**、根 `tests` **Ran 251 tests OK (skipped=17)**、`git diff --check` 通过；隔离 dev（CDP 9223，独立 user-data-dir）真实 Xiaomi 14 + 真实系统指针（CGEvent/HID tap）：顶栏空白 +120,+120 → bounds `1000,156→1120,276`，品牌区拖回；按钮点击/按钮上起拖不误触发；快速跳变 +600,+300 精确、抬起后不拖尾；出窗释放后结束；全屏 `0,0,2560,1440` 时 start IPC 返回 false、退出全屏后可拖；toast 全程 null；镜像日志 8 次 start / 8 次 end=renderer；镜像 webContents 原生 drag region 为 0，主窗口仍 21 region / 11 drag。原型对照窗与真实 dev 验证中 CSS drag 在合成系统指针下不触发（合成输入限制），修复改为显式指针拖动后真实位移。**限制**：未做真人鼠标回归，原 CSS drag 在真人鼠标下为何失效仍未直接证明；跨屏/缩放未实测；Windows 未验证；预览/主窗仍走 CSS drag；AppKit 4 次 `Window move completed without beginning` 噪声未见影响；系统级双击缩放/吸附未验证。证据 `desktop/artifacts/manual-test/mirror-drag-20261220/report.md`。
- **2026-12-20 放大模式顶部拖动修复与本地打包替换**：CSS 修复提交 `7f5f0f3` 已推送；typecheck rc=0、renderer **331/331**、MCP **24/24**、build 通过，`git diff --check` 通过（当次改动 2 文件 +18/-5）。生产构建编译产物与隔离 Electron 测试窗确认计算样式 `.preview-overlay: none`、`.preview-top: drag`、`.preview-actions`/按钮 `no-drag` 及按钮点击；未验证真实鼠标原生拖动。`bash desktop/scripts/package_macos_app.sh --hdc-dir /tmp/pmd-hdc-macos /Applications` rc=0，`/Applications/Phone Media.app` 的 Info.plist 版本/构建号与包内 package.json 均为 **0.1.52**，`codesign --verify --deep --strict` 通过、`.pyc` 0，dist CSS/JS、main.js/preload.js、sidecar.py/coredevice_control.py、coredevice_helper prepare.py/worker.py、app.py 与工作区逐字节一致（CSS `index-BA5ewEOf.css` `0483c50b…` 84,008 B、JS `index-ByPSo9AH.js` `46b6f823…` 446,551 B、main `b6459b55…` 251,680 B、sidecar `6cb8a29d…` 210,972 B、app.py `e12e1fb6…`）；安装后已启动，主进程与 sidecar 均运行。发布原包 `desktop/build/Phone-Media-0.1.52-arm64.dmg` 已从线上恢复（133,995,702 B，sha256 `ec2a0046…`，`hdiutil verify` VALID），与同目录本地构建的 `Phone Media.app` 区分。**限制**：未用真实鼠标在安装版窗口确认放大模式顶部拖动，未在 Windows 上验证；iOS 缺开发者镜像恢复条仍未真机复测。证据 `desktop/artifacts/manual-test/local-build-20261220/report.md`。
- **2026-12-18 iOS 控制缺开发者镜像恢复流程（未真机）**：typecheck rc=0、renderer **331/331**、MCP **24/24**、root `tests` **251 OK (skipped=17)**、`desktop/tests` **Ran 819 tests OK (skipped=13)**（新增 2 项 worker 分类/探针测试 + 1 项控制错误映射测试）、`npm run build` 通过、`py_compile` 与 `git diff --check` 通过。真机只读探测时 `usbmux` USB 设备数为 0（iPhone 已断开），未能复测新增的 `dev_mode/ddi_installed` 查询与完整恢复路径；未在真实 Electron 窗口验证恢复条；当时未重新打包/发布/覆盖本机 0.1.50（2026-12-20 已随本地构建安装，见上条）；`git stash@{0}` 中此前的 Android 截图修复 WIP 原样保留，未混入本次提交。
- **2026-12-17 0.1.52 发布线上并完成验收（已执行）**：Windows/x64 `publishedAt=2026-12-17T13:21:12Z`（176,911,445 B，sha256 `f72dadccd05b96c924c51a715c3325c3d267f74b8dfdba02904a61dde04c259c`）、macOS/arm64 `publishedAt=2026-12-17T13:21:35Z`（133,995,702 B，sha256 `ec2a004602257c14a681aedaed769360e5363c3aed8cba075f710ccfc38bced4`）；发布使用服务器 `publish.mjs --root /Users/anduyin/charles_goods_data/app/update-service-data --operator hanshousang`（`--notes-file` 485 B，sha256 `aecc4d3402ef361546d20eaa422a5039fbdc62dacff1b8826630ab424a946d16`），`publish verify` 两平台 OK、`publish list` 两条 asset=ok，audit 已追加；服务器 tmp 副本已删除。线上验收：两平台 `currentVersion=0.1.50` 返回 200（`schema=1`、`channel=stable`、`latestVersion=0.1.52`、publishedAt/asset 元数据与 releaseNotes 一致、`Content-Type: application/json; charset=utf-8`、`Cache-Control: no-store`）；`currentVersion=0.1.52` 返回 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405（`Allow: GET`）；两个 asset HEAD 200，Content-Length 176,911,445 / 133,995,702，`Cache-Control: public, max-age=31536000, immutable`；完整下载（约 238 秒）大小、SHA-256 与清单一致，下载 exe `MZ` 头正常，下载 dmg `hdiutil verify` VALID、版本 0.1.52、`codesign --verify --deep --strict` 通过、`.pyc` 0、dmg 内 `app.py`（`e12e1fb6…`）/`sidecar.py`（`6cb8a29d…`）/`android-media-helper.jar`（`ab15272e…`）哈希与仓库一致；临时下载已清理。限制：精简后的 Windows 桌面安装包未在 Windows 真机安装/运行，Windows 安装器沿用 P1-1 未修脚本；发布时 0.1.52 未覆盖本机 `/Applications/Phone Media.app`（当时 0.1.50）也未单独启动；未做客户端「检查更新/下载并安装」E2E，Windows 未签名、macOS ad-hoc、更新通道明文 HTTP。证据：`desktop/artifacts/manual-test/publish-0152-20261217/`、`desktop/docs/update-release-runbook.md` 第 33 节。
- **2026-12-17 0.1.52 瘦身与本地打包（已发布线上）**：typecheck rc=0、renderer **330/330**、MCP **24/24**、root `tests` **251 OK (skipped=17)**、`desktop/tests` **829 项（`Ran 816 tests`，`OK (skipped=13)`；新增 4 项瘦身测试全部通过）**、`npm run build` 通过；`py_compile`/`bash -n`/`git diff --check` 通过。macOS DMG **133,995,702 B** sha256 `ec2a004602257c14a681aedaed769360e5363c3aed8cba075f710ccfc38bced4`（UDBZ，`hdiutil verify` VALID、版本 0.1.52、codesign、`.pyc` 0、DMG 挂载后 `app.py`/`sidecar.py`/helper/main.js/dist 哈希与仓库一致）；Windows NSIS **176,911,445 B** sha256 `f72dadccd05b96c924c51a715c3325c3d267f74b8dfdba02904a61dde04c259c`（NSIS 0.1.52.0，195 秒，staging 564M/577,536 KiB，`.pyc` 0，adbutils 2.12.0 校验通过，Apple USB/iPhone USB 栈/hdc 校验通过）。项目 `du -sh` 约 12G→4.1G（-66%），`desktop/artifacts` 11G→3.3G；残留 `desktop/artifacts/release-0152-20261217/report.md`。2026-12-17 已发布线上并完成 API/HEAD/完整下载/dmg 验收（见 §9 发布记录），但精简后的 Windows 桌面安装包仍未经 Windows 真机安装/运行验证，发布时 0.1.52 未单独启动或覆盖本机 0.1.50 安装版。
- **2026-12-17 0.1.51 本地打包（历史，未发布）**：版本号升级（package.json/package-lock.json），typecheck rc=0、renderer 330/330、MCP 24/24、root `tests` **251 OK (skipped=17)**、`desktop/tests` **825 OK (skipped=12)**、`npm run build` 通过。macOS DMG **157,326,098 B** sha256 `620961a609a4ceb266288aac6de5553e2943301802161d7b61cfcfaa8e382618`（`hdiutil verify` VALID、版本 0.1.51、codesign、`.pyc` 0）；Windows NSIS 安装器 **229,220,071 B** sha256 `fe597a7a8f9d375adf87f0cb582cc6fedd15c447f2d2018836cfdcd4cd6565fa`（267 秒，NSIS 0.1.51.0，staging 790M/809,416 KiB、`.pyc` 0）。未发布线上、未在 Windows 真机安装；本机运行中的 0.1.50 安装版未替换、0.1.51 未单独启动。证据 `desktop/artifacts/release-0151-20261217/`。
- **2026-12-17 Android 性能优化真机验证（真机验证时未发布；后随 0.1.52 发布）**：真实 Xiaomi 14（Android 17）上 helper 真机运行成功；隔离重跑数据：冷 `media.list` 1474.3→400.2 ms（3.68×）、冷启动首屏 10.81→2.89 s（3.74×）、冷缩略图 98.7→18.0 ms / 241.6→51.8 ms（5.48×/4.66×，设备已热；最早 helper 冷请求 83.4/137.5 ms 仅 1.18×/1.76×，首轮侧车 77.4/53.4 ms 约 1.28×/4.52×）、100 张缩略图顺序/并发 3 10.74→4.92 s / 10.11→1.61 s（2.18×/6.28×）、热图片预览 44.9→0.7 ms（64.14×，最高单项）、冷预览约 1.0×、`devices.refresh` 与热缩略图无提升；整体**未达到 100×**。helper 被杀后自动重启恢复（`media.list` 667.9 ms、未缓存缩略图 17.6 ms），关闭后无残留；纯 ADB 回退未做真机端到端验证。真实安装版 UI 录屏 `desktop/artifacts/perf-100x-20261216/recording/real/android-demo.mp4`（Xiaomi 14，13 s，21/21 步，无 mock、无回退），报告 `desktop/artifacts/perf-100x-20261216/report.md`。离线：根 `tests` 251 OK (skipped=17)、`desktop/tests` 825 OK (skipped=12)、typecheck、renderer 330/330、MCP 24/24、build 通过；独立复核见 `review/final-audit.md`（P1-A/P2-1..P2-5 已修，残留 P3 等）。首轮相对 TMPDIR 共享缓存的 sidecar 数据已归档 `optimized/sidecar-shared-tmp-invalid/`，不得作为结论。
- **2026-12-16 0.1.50 发布源码验证与构建（已发布）**：基于 da0d4cf（含 fc06adf 冗余清理），typecheck rc0、renderer **330/330**、MCP **24/24**、desktop **816 OK (skipped=12)**、root **229 OK (skipped=17)**、`npm run build` 成功；macOS 打包安装 `/Applications/Phone Media.app` 0.1.50（协议 21），`codesign --verify --deep --strict` 通过、`.pyc` 0、dmg `hdiutil verify` VALID/版本 0.1.50、安装版启动后连接真实 iPhone 读取 100 项媒体；Windows 安装器 **229,199,802 B** sha256 `852fac3dee3d453ffc4c5587f8c7a33e6700ec0058598175ee6f211f488e1618`（构建 285 秒，NSIS 0.1.50.0，staging 790M/809,356 KiB、`.pyc` 0，staging 源码与当前仓库逐文件一致），该发布构建未在 Windows 真机安装。两平台发布、API/HEAD/完整下载与 dmg 校验全部通过，证据 `desktop/artifacts/manual-test/publish-0150-20261216/`。（该安装态已于 2026-12-17 被性能优化后的 0.1.50 本地构建替换；发布包未变。）
- **2026-12-16 冗余代码清理回归**：typecheck rc0、renderer **330/330**、MCP **24/24**、desktop **803 OK (skipped=13)**、root **229 OK (skipped=17)**、`npm run build` 成功（renderer 资源哈希不变）；代码与配套文档净删 1014 行（14 文件：+25/-1039），连同 AGENTS 记录共 15 文件 +27/-1039（净 -1012）；清理提交 `fc06adf`；清理当时未重新打包/安装，随后 0.1.50 发布构建已包含本清理，见上条。证据 `desktop/artifacts/redundancy-audit-20261216/cleanup/`。
- **0.1.50 发布前开发构建（2026-12-16，历史）**：macOS 安装版 0.1.50 安装完成，QR 小工具 18/18 UI + 6/6 Chrome，最终 typecheck rc0、renderer 335/335、MCP 24/24、desktop **Ran 849 OK (skipped=12)**、root 229 OK (skipped=17)；Windows CR 修复版安装器 **229,184,630 B sha256 `79a00deeb1f58b85c4b828dfe169a8517fb7f8865ae2158aaf65dad1d30dfd34`**，无手机 Windows 实测 `/S` exit0、`/S /EnableIosUsbStack` exit2 且无 ProgramData 栈目录/任务/监听、`/S` 卸载 exit0 且清干净；CR 后未再真机复测（真机证据见下条 final3）。详细证据 `desktop/artifacts/manual-test/final-0150-20261216/` 与 `qr-tool-20261216/`。
- 0.1.50 Windows 安装器发布前 final3 构建（历史）：**final3 修复版安装器 228,386,444 B sha256 `bf3c93b1f454398ad7f491657a716f3dc5c4df2f3afb1ce5260aa507aec00241`**，NSIS 0.1.50.0，构建 246 秒，staging 790M（808,448 KiB）、`.pyc` 0；`install-ios-usb-stack.ps1` sha256 `93b19b67d541e996e48d9926eac903b349083240d433b2ed704cc6ed0f065b07`。final2 安装器（228,370,924 B，sha256 `fde390a6…`）真机：`/S /EnableIosUsbStack` exit 0，任务迁到 `C:\ProgramData\Phone Media\ios-usb-stack\usbmuxd.exe` 并由 SYSTEM 运行（AtStartup、失败重试 3 次），37015/27015 监听和精确 portproxy，`idevice_id` 校验 SUCCESS，`installed.json complete=true`；应用显示 iPhone、100 项媒体，投屏 UI 5/5（1216×2656 H.264，控制 connected）；真实输入命令 8/8 ok（视频播放中，触控生效未单独证实）；投屏后续出现 `stream_stalled`/`TimeoutError`（原因未查清）。卸载 `/S` exit 0，设备恢复 `usbccgp` + `WUDFWpdMtp`，任务/端口/stack 目录移除。真机复测还发现并已修复：verbose 导致 `usbmuxd.log` 数分钟 >1 GB；UDID 单次校验过早约 2 秒；wdi-simple 在安装目录遗留 `usb_driver\`。测试：typecheck rc=0、renderer 323/323、MCP 24/24、desktop/tests **Ran 831 OK (skipped=13)**、根 `tests` 229 OK (skipped=17)、`test_windows_ios_usb_stack.py` **12/12**、`git diff --check` 通过。**final3 真机复测通过（2026-12-16）**：fresh bind usbccgp→libusb0 成功、UDID SUCCESS、`usbmuxd.log` 1,649–1,689 B（55 秒采样不增长）、卸载 `/S` exit 0 并恢复 `usbccgp` + `WUDFWpdMtp`；证据：`desktop/artifacts/manual-test/windows-ios-usb-installer-20261215/report.md`、独立复核 `desktop/artifacts/static-review/ios-usb-stack-installer-20261215/report.md`。
- Windows 11 + 真实 iPhone（iOS 27.2.1，**手工** libusb-win32 + qvh 用户态 usbmuxd + 手工补入 `pytun-pmd3`/Wintun 驱动栈）验证 0.1.49 安装版：`media.list` 100 项；H.264 1216×2656、约 56–60 fps（3 秒 157–173 帧）、控制就绪；真实锁屏竖向滑动后截图改变。修复 `prepare_coredevice_runtime.py` 误排除 `pytun-pmd3`（新增 win32 Wintun 文件检查）和 `h264_transport.py` 的 `status()` 首帧同时间戳除零，各新增 2 项单测。`npm run typecheck` rc=0、`test:renderer` 323/323、`test:mcp` 24/24、`desktop/tests` 832 OK (skipped=10)、根 `tests` 229 OK (skipped=17)、`git diff --check` 通过。证据与截图：`desktop/artifacts/manual-test/windows-ios-mirror-20261215/`。未重打安装包、未发布；默认 Apple 服务路径及音频、文字输入、剪贴板、滚轮/多指、MCP、OCR、QuickTime、长稳未真机验证。

- Windows 开发版（协议 21）已在 Windows 11 上从真实 iPhone 的 WPD 接口找到 USB 父设备，投屏连接停在 Apple 移动设备服务不可用。类型检查、构建与离线测试通过，renderer 323 项、MCP 24 项、desktop 828 项（跳过 12 项）、根目录 229 项（跳过 17 项）。详见 `desktop/artifacts/manual-test/windows-iphone-control-20261214/report.md`。
- Windows 开发版（协议 21）通过真实 iPhone 的 WPD 通道读取 300 项最近媒体，验证了截图筛选、双击预览和还原列表。离线测试通过，renderer 321 项、MCP 24 项、desktop 822 项（跳过 12 项）、根目录 229 项（跳过 17 项）。详见 `desktop/artifacts/manual-test/windows-ios-screenshots-20261214/report.md`。
- 0.1.49 已发布线上：Windows/x64 与 macOS/arm64 `publishedAt=2026-12-14T06:38:34Z`；`publish verify` 两条 OK；线上清单、HEAD、完整下载大小/SHA-256 通过。
- macOS 安装版 0.1.49 覆盖安装；`codesign` 通过、`.pyc` 0；干净实例无 CDP。
- Windows 11 + Xiaomi 14：线上下载 → `/S` 静默安装 → 版本 0.1.49 → 启动 → scrcpy H.264 投屏 2/2 PASS → 关闭无残留；adbutils 推送每轮成功。
- 测试：typecheck rc=0、renderer 319/319、MCP 24/24、desktop 820 OK (skipped=12)、根 219 OK (skipped=17)、build 通过。
- 历史发布和更早的安装记录见 `desktop/artifacts/manual-test/`、`desktop/README.md` 和 `desktop/docs/update-release-runbook.md`，不在本文件累积。
