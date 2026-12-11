# iPhone 安装 iOS 应用（Volantis / IPA）

2026-12-10 新增，2026-12-11 补齐 Windows 后端。用户给出 Volantis 下载页（例如 `https://volantis.pdd.net/downloadApp.html?id=3643144`）时，把对应 IPA 安装到**当前选中的真实 iPhone**，不再依赖 macOS 的“iOS App Installer”把应用装到 Mac。

Windows 的 Python 后端、sidecar 任务、主进程 IPC 与顶栏入口均已接通，0.1.39 Windows 安装器已构建并发布；但没有执行真实 iPhone 安装，也没有在 Windows 真机运行，因此不能视为 Windows 界面/安装真机通过。

## 入口与交互

- macOS 安装版或 Windows 桌面端、且当前选中设备是 iPhone 时，顶栏出现「安装 iOS 应用」。Windows 对 `kind=iphone` 或 `wpd` 可见；默认 WPD 时对话框提示先在设置页把「iPhone 连接通道」切到 AFC。Windows 优先使用包内 coredevice-runtime 的 pymobiledevice3，缺失时回退 `ideviceinstaller.exe`。
- 对话框输入 Volantis 下载页、`itms-services://` 清单或直接 `.ipa` 链接；`Enter` 开始，`Esc` / 遮罩 / 关闭按钮在非安装态关闭，Tab 焦点限制在对话框内，关闭后归还触发按钮。
- 打开对话框时固定目标 iPhone（设备 key 与 UDID 由主进程、sidecar 两处校验）；安装中切换设备不会改目标，对话框标题仍显示打开时的设备名，安装事件按主进程生成的 `installId` 归属。
- 状态：解析下载页 → 下载安装包（百分比）→ 安装到 iPhone（百分比或不确定进度）→ 成功。失败显示中文原因，可修改链接重试；安装中可取消。
- 成功 toast「已安装 <应用名> 到 <设备名>。」；事件不包含设备 ID、源链接或本地 IPA 路径。

## 支持的链接

1. **Volantis 下载页**：host 以 `.pdd.net` 结尾、path 以 `downloadApp.html` 结尾，query 只有一个 1–20 位数字 `id`。调用 `https://volantis-api.pdd.net/ci/buildindexs/v3/<id>`，要求 `platform=iOS`、返回 `itms-services://` 清单，并从清单的 `software-package` 取 IPA。若返回 `size` / `md5`，下载后会校验。
2. **itms-services 清单**：`itms-services://?action=download-manifest&url=<https 清单>`，解析 plist 的 `items[0].assets[kind=software-package].url`，并读取 `metadata.bundle-identifier` / `bundle-version` / `title` 做后续比对。
3. **直接 `.ipa` 链接**：必须 https，以 `.ipa` 结尾；没有服务端 MD5/大小可比，只做 ZIP/`Info.plist` 校验。

Volantis 页面只作为解析入口；实际 IPA 地址仍必须通过 https 获取。模块拒绝 http、无主机名、超过 4096 字符的链接；https 请求若被重定向到 http，会在读取正文前拒绝。

## 下载与校验

- 元数据 JSON ≤2 MiB、manifest ≤512 KiB、IPA ≤1 GiB、`Info.plist` ≤4 MiB、ZIP 条目 ≤20,000；下载总预算 180 秒（不是单次 socket 超时），安装超时 600 秒，sidecar 外层兜底 900 秒。
- 使用系统 CA（macOS 优先 `/etc/ssl/cert.pem`）并显式禁用 HTTP(S) 代理；Volantis 是内网服务，走用户代理会失败或不稳定。
- IPA 先写 `.part` 临时文件，按 256 KiB 分块下载；下载完成前校验服务端声明的大小和 MD5，失败删除临时文件。
- ZIP 必须恰好有一个 `Payload/<应用>.app/Info.plist`；读取 `CFBundleIdentifier`、`CFBundleShortVersionString`、`CFBundleVersion`、显示名；与页面给的 bundle id/版本不一致就拒绝。
- 本模块不执行 IPA、不安装描述文件，也不自行判断企业签名有效性；最终签名校验由 iPhone 的安装服务（macOS 经 `ideviceinstaller`，Windows 经 `pymobiledevice3`）完成。只应粘贴可信来源的链接。

## 安装通道

### macOS

- 需要本机有 `ideviceinstaller`。查找顺序：环境变量 `PMD_IDEVICEINSTALLER` → `PATH` → `/opt/homebrew/bin/ideviceinstaller` → `/usr/local/bin/ideviceinstaller`。当前 macOS 打包**没有内置**该命令；本机验证使用 Homebrew `ideviceinstaller 1.2.0`。
- 先用 `ideviceinstaller -u <UDID> list -b <bundle>` 判断是否已安装：已安装走 `upgrade`，否则走 `install`。
- 安装/升级命令带 `-w/--notify-wait`，等 iPhone 发出安装完成通知后再判定成功；随后解析 `Copying` / `Installing` / 百分比，成功必须进程退出码为 0 且输出中没有 error 行。
- 中文错误覆盖：Coordinator 残留（提示重启 iPhone）、签名/描述文件失败、已存在、空间不足、连接断开、安装服务内部错误、超时。
- 安装子进程以独立进程组启动；源链接写到工作目录内 0600 的 `source.txt`，由 `--source-file` 读取，不放进 argv。取消、应用退出或 sidecar 停止会先发 SIGTERM、等待 3 秒后 SIGKILL 兜底，并删临时目录。UDID 仍需传给 `ideviceinstaller -u`，进程列表可见这一点无法在本模块内消除。

### Windows

- 优先使用安装包内 `resources/app/native/coredevice-runtime` 的 `pymobiledevice3`：
  - 运行时自带 `python.exe` 时直接使用；当前交叉构建的运行时只有 `site-packages`，则用应用自带 `runtime/python.exe` 并通过 `PYTHONPATH` 指向运行时的 `site-packages`（不能用 `-I/-E`，否则会忽略该路径）。
  - 先检查站点包是否同时具备 `ansilogs`、`typer`、`typer_injector`、`wsproto`、`click`、`h11`。齐全时走 CLI：静态检查 `pymobiledevice3/cli/apps.py` 是否支持 `--streaming`，支持则执行
    `python.exe -B -m pymobiledevice3 apps install --udid <UDID> --streaming <IPA>`，
    不支持则退回不带 `--streaming` 的普通 `apps install`。
  - CLI 依赖不齐时（当前 win32 运行时就是这种情况）改走 `ios_install_runtime.py` 库 API 子进程：优先 `StreamingZipConduitService(lockdown).install(IPA)`；失败或传 `--no-streaming` 时回退 **分块 AFC 上传**（`AfcService.push()` 到 `/PublicStaging/pymobiledevice3/<uuid>.ipa`）+ `InstallationProxyService.send_package()`，不再调用会把整个 IPA 读入内存的 `install_from_local()`。安装结束在 `finally` 删除远端临时 IPA。子进程只输出进度和脱敏短句，不打印 UDID/完整路径。
  - 库 API 的 AFC 模块顶层会导入 `pygnuutils`（只用于交互式 `ls`，安装不使用）；裁剪运行时没有该包时，子进程注入最小占位模块，不修改运行时文件。
  - 库 API 后端用 IPA 的 bundle id 查询已安装应用：已安装时发送 `Upgrade`，否则 `Install`；CLI 后端仍由 pymobiledevice3 `apps install` 处理新装/升级。
- 找不到可用 coredevice-runtime 时，回退 `PATH` 中的 `ideviceinstaller.exe`（也接受 `PMD_IDEVICEINSTALLER`）；再找不到就返回中文错误「未找到内置的 iOS 安装运行时或 ideviceinstaller.exe」。
- Windows 上启动安装子进程使用 `CREATE_NO_WINDOW`，不弹控制台窗口；取消/退出仍走整个进程树终止与临时目录清理。临时目录删除最多重试 3 次，仍失败只写 `ios.app cleanup failed class=<异常类型>`（不写路径/源链接）；sidecar 启动后后台清扫 6 小时前的 `%TEMP%/pmd-ios-app-*` 残留。
- 依赖：Windows 仍需系统已安装并能运行 Apple Mobile Device（usbmuxd）服务/驱动；pymobiledevice3 通过它访问 USB iPhone。运行时缺失时的 ideviceinstaller 回退需要用户机器自行提供该 exe 及其 libimobiledevice DLL。
- 安装目标必须能提供 iPhone 的 UDID：Windows 默认「iPhone 连接通道」为 WPD 时，设备快照的 kind 是 `wpd`，sidecar 不接受；需先在设置页把通道切到 AFC（kind 为 `iphone` 并带 UDID）。Windows 入口已接入，默认 WPD 时对话框会给出该引导。
- 回退 `ideviceinstaller.exe` 时，安装/升级命令带 `-w/--notify-wait`，等 iPhone 发出安装完成通知后再判定成功；随后解析 `Copying` / `Installing` / 百分比，成功必须进程退出码为 0 且输出中没有 error 行。pymobiledevice3 后端以进程退出码和最后一行 stderr 判定。
- 中文错误映射由两种后端共用：Coordinator 残留（提示重启 iPhone）、签名/描述文件失败、已存在、空间不足、连接断开/Apple Mobile Device 不可用、开发者模式/镜像未准备、安装服务内部错误、超时。
- 安装子进程以独立进程组启动（Windows 用隐藏窗口 + `taskkill /T /F` 终止进程树）；源链接写到工作目录内 0600 的 `source.txt`，由 `--source-file` 读取，不放进 argv。取消、应用退出或 sidecar 停止会先发 SIGTERM（Windows 直接终止树），等待 3 秒后 SIGKILL 兜底，并删临时目录。UDID 仍需传给 `ideviceinstaller -u` 或 pymobiledevice3 `--udid`，进程列表可见这一点无法在本模块内消除。

## 诊断日志与脱敏

- sidecar 每个阶段写一行 `ios.app.install backend=<pymobiledevice3|pymobiledevice3-library|ideviceinstaller|unknown> phase=<resolving|downloading|installing|succeeded|failed> udid=<sha256 前 8 位>`；不写完整 UDID。
- pymobiledevice3 的 stderr 可能包含大量 CLI 日志：只保留脱敏后的最后一行，失败时写 `ios.app.install ... stderr=<最后一行>`；该行中的 UDID、Windows/macOS 用户目录、IPA 临时路径会被替换为 `<设备>`/`<路径>`。
- 失败事件只带中文原因，不转发后端原始 stderr、源链接或本地路径；`backend` 字段只供 sidecar 日志，不进入渲染层事件。

## 命令与测试

只下载并校验、绝不安装：

```bash
python3 desktop/python/ios_app_install.py --verify-only \
  'https://volantis.pdd.net/downloadApp.html?id=3643144'
```

stdout 是逐行 JSON：`resolving` / `downloading` / `installing` / `verified` / `succeeded` / `failed`；诊断信息只在 `PMD_IOS_INSTALL_DEBUG=1` 时写 stderr。

单元测试：

```bash
cd desktop
python3 -m unittest tests.test_ios_app_install tests.test_sidecar_ios_app
```

## 实现位置

- `desktop/python/ios_app_install.py`：链接解析、下载、IPA 校验、平台后端选择（macOS `ideviceinstaller`；Windows `pymobiledevice3` CLI / `pymobiledevice3-library` 库 API → `ideviceinstaller.exe` 回退）、安装与错误映射。
- `desktop/python/ios_install_runtime.py`：Windows 裁剪运行时缺 CLI 依赖时，由 `ios_app_install.py` 以子进程启动；通过 `StreamingZipConduitService`/`InstallationProxyService` 库 API 安装，不依赖 typer/ansilogs。
- `desktop/python/sidecar.py`：`ios.app.install` / `ios.app.cancel` 非阻塞任务、事件白名单、子进程生命周期、退出清理。
- `desktop/src/shared/contract.ts`、`preload.ts`、`electron/main.ts`：IPC、参数校验、当前 iPhone 校验、事件广播。
- `desktop/src/renderer/ios/IosInstallDialog.tsx`、`install-event.ts`、`App.tsx`、`styles/app.css`：入口、对话框、installId 事件过滤/焦点圈与进度样式。
- 主进程 `main.ts` 负责生成 `installId`、拒绝并发启动、按 id 广播事件；契约 `contract.ts` 的事件与启动结果均含 `installId`。

## 验证状态（2026-12-11）

- Windows Python 后端只做离线单测：`test_ios_app_install.py` 覆盖运行时/python.exe/CLI 依赖齐全走 CLI/CLI 依赖缺失走库 API 子进程/`--streaming`/旧运行时普通 install/无效 runtime/缺 runtime 回退 ideviceinstaller.exe/失败清理/**bundle id 与 Install/Upgrade 选择**/**分块 AFC 上传与远端清理**；`test_sidecar_ios_app.py` 覆盖 Windows 启动、CREATE_NO_WINDOW、backend/phase 日志、最后一行 stderr 脱敏、Windows 取消/包装进程退出时 `taskkill /T /F`、**临时目录重试/脱敏日志/6 小时清扫**。两个模块共 **41 项**通过。没有 Windows 真机安装、没有真实 iPhone 安装，不能写成 Windows 真机通过。
- 2026-12-11 本轮全量：`desktop/tests` **724 OK (skipped=9，macOS 宿主口径；部分 Windows 专属用例按平台跳过)**；根 `tests` **211 OK (skipped=17)**。库 API 子进程的导入已在 macOS 同版本 runtime 上用 `PYTHONPATH` 验证 `InstallationProxyService`/`StreamingZipConduitService` 可导入（补 `pygnuutils` 占位；未连接设备）。
- 2026-12-10 macOS 记录：`npm run typecheck` rc=0；`npm run test:renderer` **302/302**；`desktop/tests` **683 OK (skipped=9，设备离线口径)**，其中 `test_ios_app_install.py` 13 项、`test_sidecar_ios_app.py` 6 项；根 `tests` **206 OK (skipped=17)**；`npm run build` 通过。
- 真实 Volantis 链路只跑 `--verify-only`（经 0600 source-file 入口）：页面 id 3643144 → iOS 用户端 8.36.0 → IPA **38,617,624 B**，服务端 MD5 `7655fe96faf47e5a4eee3987a8139b39` 校验一致，ZIP/`Payload/pinduoduo.app/Info.plist` 校验通过，bundle `com.xunmeng.pinduoduo.beta`；结果 `results/volantis-verify-only-final2.jsonl`（699 B，sha256 `006b366418077f1a6a1396e1aed3fe933081a7f25ca2a3ef5fe79b7b29104fa2`）。
- 当前 iPhone `00008150-000648420EC0401C`（iOS 27.2.1）已安装同一构建 8.36.0；因此没有重复安装。
- **没有执行真实 iPhone 安装**：用户 2026-12-10 15:30 明确「暂时不要真的安装」。此前一次 streaming 安装试验被中断，在手机上留下 process-scoped 安装协调器；下次安装同一 bundle 前需要重启 iPhone 清除，不能把本轮写成真机安装通过。
- 0.1.39 Windows 安装器已构建并发布线上更新服务（2026-12-11T14:53:58Z，224,029,335 B，sha256 `4a5eeb43…`）；macOS dmg 0.1.39 也已发布（157,224,528 B，sha256 `c3700bcf…`）。没有 Windows 真机/VM 安装运行，没有真实 iPhone 安装，Windows 入口只完成代码与静态测试。

## 已知限制

- macOS 依赖外部 `ideviceinstaller`/libimobiledevice，用户机器未安装时只能报「未找到 ideviceinstaller」，不会自动安装 Homebrew 组件。
- Windows 优先依赖安装包内 coredevice-runtime；若回退 `ideviceinstaller.exe`，需要用户自行提供 exe 与 libimobiledevice DLL。Windows 侧还需要 Apple Mobile Device（usbmuxd）服务/驱动可用。
- Windows 入口已接入主进程/渲染层（`kind=iphone` 或 `wpd`，默认 WPD 时提示切 AFC），0.1.39 安装器已构建/发布，但未在 Windows 真机安装运行、未做真实 iPhone 安装；`pymobiledevice3` 的 `--streaming` 分支、分块 AFC 回退、`Install/Upgrade` 选择、企业信任弹窗、取消时序均只由假 runtime/假进程覆盖。
- 只验证 Volantis IPA 的下载校验；未验证直接 IPA、itms 清单、企业信任弹窗、升级安装、取消、超时、空间不足、`-w` 等待行为、SIGTERM→SIGKILL 时序等真实分支。
- 企业签名的应用首次启动可能还要在 iPhone 上手动信任；本功能只负责安装，不处理信任或打开应用。
- IPA 只校验 ZIP 结构与 Info.plist，不校验代码签名和描述文件；安全边界依赖 https 来源和 iPhone 安装服务。
- macOS `itms-services://` 的默认处理程序仍是系统「iOS App Installer」；本功能不抢系统关联，用户必须在 Phone Media 内粘贴链接。
