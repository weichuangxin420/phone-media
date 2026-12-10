# iPhone 安装 iOS 应用（Volantis / IPA）

2026-12-10 新增。用户给出 Volantis 下载页（例如 `https://volantis.pdd.net/downloadApp.html?id=3643144`）时，在 macOS 桌面端把对应 IPA 安装到**当前选中的真实 iPhone**，不再依赖 macOS 的“iOS App Installer”把应用装到 Mac。

## 入口与交互

- 仅 macOS 安装版、且当前选中设备是 iPhone 时，顶栏出现「安装 iOS 应用」。Windows 端本轮没有内置 `ideviceinstaller`，也不暴露入口。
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
- 本模块不执行 IPA、不安装描述文件，也不自行判断企业签名有效性；最终签名校验由 iPhone 的安装服务和 `ideviceinstaller` 完成。只应粘贴可信来源的链接。

## 安装通道

- 需要本机有 `ideviceinstaller`。查找顺序：环境变量 `PMD_IDEVICEINSTALLER` → `PATH` → `/opt/homebrew/bin/ideviceinstaller` → `/usr/local/bin/ideviceinstaller`。当前 macOS 打包**没有内置**该命令；本机验证使用 Homebrew `ideviceinstaller 1.2.0`。
- 先用 `ideviceinstaller -u <UDID> list -b <bundle>` 判断是否已安装：已安装走 `upgrade`，否则走 `install`。
- 安装/升级命令带 `-w/--notify-wait`，等 iPhone 发出安装完成通知后再判定成功；随后解析 `Copying` / `Installing` / 百分比，成功必须进程退出码为 0 且输出中没有 error 行。
- 中文错误覆盖：Coordinator 残留（提示重启 iPhone）、签名/描述文件失败、已存在、空间不足、连接断开、安装服务内部错误、超时。
- 安装子进程以独立进程组启动；源链接写到工作目录内 0600 的 `source.txt`，由 `--source-file` 读取，不放进 argv。取消、应用退出或 sidecar 停止会先发 SIGTERM、等待 3 秒后 SIGKILL 兜底，并删临时目录。UDID 仍需传给 `ideviceinstaller -u`，进程列表可见这一点无法在本模块内消除。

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

- `desktop/python/ios_app_install.py`：链接解析、下载、IPA 校验、`ideviceinstaller` 安装与错误映射。
- `desktop/python/sidecar.py`：`ios.app.install` / `ios.app.cancel` 非阻塞任务、事件白名单、子进程生命周期、退出清理。
- `desktop/src/shared/contract.ts`、`preload.ts`、`electron/main.ts`：IPC、参数校验、当前 iPhone 校验、事件广播。
- `desktop/src/renderer/ios/IosInstallDialog.tsx`、`install-event.ts`、`App.tsx`、`styles/app.css`：入口、对话框、installId 事件过滤/焦点圈与进度样式。
- 主进程 `main.ts` 负责生成 `installId`、拒绝并发启动、按 id 广播事件；契约 `contract.ts` 的事件与启动结果均含 `installId`。

## 验证状态（2026-12-10）

- `npm run typecheck` rc=0；`npm run test:renderer` **302/302**；`desktop/tests` **683 OK (skipped=9，设备离线口径)**，其中 `test_ios_app_install.py` 13 项、`test_sidecar_ios_app.py` 6 项；根 `tests` **206 OK (skipped=17)**；`npm run build` 通过。
- 真实 Volantis 链路只跑 `--verify-only`（经 0600 source-file 入口）：页面 id 3643144 → iOS 用户端 8.36.0 → IPA **38,617,624 B**，服务端 MD5 `7655fe96faf47e5a4eee3987a8139b39` 校验一致，ZIP/`Payload/pinduoduo.app/Info.plist` 校验通过，bundle `com.xunmeng.pinduoduo.beta`；结果 `results/volantis-verify-only-final2.jsonl`（699 B，sha256 `006b366418077f1a6a1396e1aed3fe933081a7f25ca2a3ef5fe79b7b29104fa2`）。
- 当前 iPhone `00008150-000648420EC0401C`（iOS 27.2.1）已安装同一构建 8.36.0；因此没有重复安装。
- **没有执行真实 iPhone 安装**：用户 2026-12-10 15:30 明确「暂时不要真的安装」。此前一次 streaming 安装试验被中断，在手机上留下 process-scoped 安装协调器；下次安装同一 bundle 前需要重启 iPhone 清除，不能把本轮写成真机安装通过。
- 没有安装 0.1.36 桌面版、没有做对话框运行态截图；只做了类型检查、单元测试、构建与真实下载/校验。CR 后最终产物：renderer `index-Dgkurm3-.js`（sha256 `01fd5fe21bf01a0d8ec771d898c2a1ce58f9b889c4b0002b694285444e729db1`，422,550 B）/ `index-TxfmccOP.css`（`a691f1a4…`，76,311 B）、`main.js` `fdd3fe05…`、`ios_app_install.py` `9129bf56…`、`sidecar.py` `bfaf24f1…`；协议仍 20。Windows 未构建。

## 已知限制

- 依赖外部 `ideviceinstaller`/libimobiledevice；用户机器未安装时只能报「未找到 ideviceinstaller」，不会自动安装 Homebrew 组件。
- 只验证 Volantis IPA 的下载校验；未验证直接 IPA、itms 清单、企业信任弹窗、升级安装、取消、超时、空间不足、`-w` 等待行为、SIGTERM→SIGKILL 时序等真实分支。
- 企业签名的应用首次启动可能还要在 iPhone 上手动信任；本功能只负责安装，不处理信任或打开应用。
- IPA 只校验 ZIP 结构与 Info.plist，不校验代码签名和描述文件；安全边界依赖 https 来源和 iPhone 安装服务。
- macOS `itms-services://` 的默认处理程序仍是系统「iOS App Installer」；本功能不抢系统关联，用户必须在 Phone Media 内粘贴链接。
