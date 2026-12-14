# HANDOFF.md — Phone Media 项目交接

> 交接时间：2026-12-14 16:07（Asia/Shanghai）
> 交接基线：`main` @ `76b948a`，工作区 clean。
> 本文件是**一次性交接快照**；长期规则和功能边界以 [AGENTS.md](AGENTS.md) 为准，不把这里的临时状态当成永久约束。

## 1. 项目一句话

Phone Media 是一个通过 USB 管理手机最近媒体的桌面应用，包含 Python/Tk 主应用和 Electron 桌面端：

- Tk：`app.py`，读取 iPhone（AFC）、Android（ADB）、HarmonyOS（HDC）媒体；不做投屏和文件关联。
- 桌面端：`desktop/`，Electron 45 + React 19 + TypeScript，复用 Tk 的真实设备 Provider；提供投屏/控制、MCP、OCR、APK 安装、iOS 应用安装、自动化脚本、传输文字和自动更新。
- 禁止 mock/演示设备；没有真机时只能做静态/离线验证，并明确标注“未真机验证”。

## 2. 代码、版本与发布

- 仓库：`/Applications/dev/iphone-media-desktop`（macOS）；Windows 目标机仓库：`D:\dev\iphone-media-desktop`。
- 远程：`origin = https://github.com/weichuangxin420/phone-media.git`，分支 `main`。
- 当前桌面端版本：`0.1.49`；sidecar 协议：`20`；Tk 主应用版本：`0.7.0`。
- 0.1.49 已发布线上更新服务：Windows/x64 与 macOS/arm64 均 `publishedAt=2026-12-14T06:38:34Z`。
- Windows 安装器：`Phone Media Setup 0.1.49.exe`，224,321,029 B，SHA-256 `86f95baca3e24d80c1fc975838351549a27bcca18e1dc1c49f1b31adff8c82b6`。
- macOS dmg：`Phone-Media-0.1.49-arm64.dmg`，157,191,531 B，SHA-256 `9daf10adebeb14feb14eba4b02c8d572d071fdd5484e102d0bfc05c25e945e83`。
- 发布记录与完整验收：`desktop/artifacts/manual-test/publish-0149-20261214/report.md`。
- 最新验证数字：typecheck rc=0；`test:renderer` 319/319；`test:mcp` 24/24；`desktop/tests` 820 OK（skipped=12，必须从仓库根运行）；根 `tests` 219 OK（skipped=17）；`npm run build` 通过。
- 0.1.49 的 Windows 关键修复：Android 投屏推送改用 adbutils，`check=False`；Windows 上遇到空 `AdbError` 时重启 ADB、等待设备回到 `device` 后重试一次；`WinError 590`、offline、unauthorized 不重试。不要再把 Android 推送改回 `adb push` 子进程。

## 3. 交接时机器状态

- macOS 安装版 `/Applications/Phone Media.app` 为 `0.1.49`，当前正在运行：主进程约 PID 80914，sidecar 约 PID 80956；没有 CDP 9333。
- 当前 iPhone 已连接，应用处于干净空闲态；sidecar 最近日志显示 `media full scan done items=100`，说明 AFC 库路径修复在真实设备上生效。
- 当前没有 Android/HarmonyOS 在线（`adb devices` 为空，未找到 `hdc`）。
- Windows 目标机已安装 `0.1.49`（`%LOCALAPPDATA%\Programs\Phone Media`），当前应用未运行；此前 0.1.49 真机安装 + 启动 + Xiaomi 14 scrcpy H.264 投屏 2/2 PASS。
- 注意：agent shell 带 `ELECTRON_RUN_AS_NODE=1`，启动 Electron 必须 `env -u ELECTRON_RUN_AS_NODE`；`open -a` 会继承该变量，直接启动会以 Node 模式 0.3 秒退出。
- 不要同时启动 Tk 和桌面端，也不要开两个桌面端实例争抢同一台手机。

## 4. 已交付能力（交接只需知道边界）

- **媒体**：iPhone AFC/DCIM、Android ADB MediaStore、HarmonyOS HDC/mediatool；Windows iPhone 可切 WPD/AFC。只刷新当前设备，切换设备要作废旧缓存/旧异步响应。
- **Android 投屏**：三级 `scrcpy H.264 → screenrecord H.264 → MJPEG`；固定 scrcpy 3.3.4 并校验 SHA-256；支持触控/按键/旋转/剪贴板、左右边缘滑动返回、Esc 返回、默认不采音。
- **macOS iPhone 投屏**：CMIO/VideoToolbox H.264；CoreDevice USB 控制默认开启，可关闭；中文/表情、纯文本剪贴板、原生双指滚动、F3 画面复制。要求 iOS 27+、开发者模式和镜像。
- **Windows iPhone 投屏**：CoreDevice USB（HEVC）与 QuickTime H.264 两条通道，**均未在 Windows 真机验证**；CoreDevice 需要系统 HEVC 扩展，QuickTime 需要现成可信 libusb0 过滤驱动。
- **APK**：拖放安装和系统“打开方式”；macOS 已真机 E2E，Windows 只有安装器/注册表与静态验证。
- **iOS 应用安装**：支持 Volantis、itms-services、直链 IPA；下载校验和安装代码完成，但**没有执行真实 iPhone 安装**（用户明确暂停）。
- **MCP/OCR**：默认关闭，`127.0.0.1:31987/mcp` + Bearer；只对当前正在 H.264 投屏的 Android/iPhone；Windows 侧未真机。
- **自动化脚本、传输文字、更新器**：边界和限制见 `AGENTS.md`；更新通道是明文 HTTP，Windows 安装器未签名，macOS 仅 ad-hoc 签名。

## 5. 未完成事项与风险

### P1：需要产品决定或外部条件

1. **Windows iPhone 全链路未验证**
   - 2026-12-12 的历史日志里 Windows 没有成功枚举到 iPhone：无 WPD 记录，`idevice_id -l` 全部 empty，也没有成功 AFC session。
   - 这更像 Windows USB/Apple 驱动/usbmux 层问题，不是界面隐藏；但不能据此断定具体原因。
   - 下一步：把 iPhone 接到 Windows，先确认系统能看到 Apple 便携设备、`idevice_id -l` 有输出、Apple Mobile Device 服务运行，再分别测试 WPD 媒体、AFC、CoreDevice/QuickTime 投屏、MCP/OCR。不要自动卸载/重装驱动。

2. **adbutils 空 `AdbError` 的自然复现仍未完成**
   - 0.1.49 的重试分支只用注入失败验证过；真实偶发失败尚未复现。
   - 如果再出现，优先收集：`capture adb push failed ... error=-`、`capture adb push recover ...`、adb-version/cmd 探测、`adb.log` 中的 `connection terminated`/`write terminated`，以及当时设备是否 online。不要先归因 EDR/DLP（此前已确认该归因是错误记录）。

3. **iPhone 应用真实安装未做**
   - 用户当时要求“暂时不要真的安装”；未经再次确认不要安装、重启手机或清理安装协调器。
   - 代码/下载校验/离线测试完成；真实安装、企业信任、升级、取消、超时等分支未覆盖。

4. **Windows APK「打开方式」真机 E2E 未做**
   - Windows 安装器写入的注册表项和静态逻辑已验证，但没有完成“资源管理器打开 .apk → Phone Media 安装”的 Windows 真机验证。

### P2：低风险但未验证

- **投屏默认不采音**：0.1.35 已实现，当前 iPhone 在线但未做“默认设置启动 iPhone 投屏 → 确认无麦克风请求”的最终真机记录。
- **Windows MCP/OCR**：代码和静态测试完成，Windows helper 未真机执行。
- **Android 中文输入**：部分输入法/浏览器注入粘贴会丢字，不能宣称整体通过。
- **HarmonyOS mediatool 回退**：未在支持 mediatool 的另一台真机覆盖。
- **旧版 Windows 更新器**：<0.1.26 的 VBScript 引号 bug 会报 `800A0409`；让用户手动安装一次 0.1.49 后恢复正常更新链路。

## 6. Timeline 旧树提示

不要直接按 Timeline 的 active/pending 状态续做旧任务，部分树没有随发布更新：

- `tree-f40119e1d08f83c7`「iPhone 投屏跟手度」：旧的 B 帧/解码延迟 A/B 和原生滚动任务很多已完成或已暂停；SPS VUI 延迟修复已在 0.1.30/0.1.31 交付，原生滚动已在 0.1.32 交付。不要重复做这两项。
- `tree-56b2ef82495ea674`「iOS 投屏延迟排查」：主体已完成；其中 audio-default 已被 `tree-0e7324349947a92a` 的“默认不采音”实现覆盖。
- `tree-ded1c20ad78611c2`「iPhone 媒体读取失败排查」：已随 `1756873` 修复，并在 2026-12-14 当前 iPhone 上读到 100 项；该树已标记 done。
- `tree-0e7324349947a92a`「投屏默认不采音」：代码和构建已完成，只剩真实 iPhone 的默认关闭/开启恢复验证。
- `tree-6b6054605a7186e2`「iPhone 安装 Volantis 应用」：paused，等用户明确同意才做真实安装。

## 7. 下一步建议

1. 先读 [AGENTS.md](AGENTS.md) 和 `desktop/README.md`，再向用户确认当前优先事项；不要因为旧 Timeline 状态直接开工。
2. 如果继续 Windows 方向：优先解决 Windows iPhone 枚举，再谈 Windows iPhone 投屏/MCP/OCR；Android 投屏链路已在 0.1.49 真机通过。
3. 如果继续 iPhone 方向：当前设备可用，可先做“默认不采音”真机确认和当前媒体读取的回归；真实安装必须先获得用户明确同意。
4. 如果只是发布新版本：按 `desktop/docs/update-release-runbook.md` 打包、上传、`publish`、`publish verify`，再做线上完整下载校验；两平台产物都要保留 SHA-256。
5. 每次测试结束恢复干净实例：关闭 CDP，确认单主进程 + 单 sidecar，无遗留 adb/scrcpy/FFmpeg 进程。

## 8. 常用命令

```bash
# 仓库状态
git status --short
git log -3 --oneline

# 桌面端验证
cd desktop
npm run typecheck
npm run test:renderer
npm run test:mcp
npm run build
cd ..
python3 -m unittest discover -s desktop/tests   # 必须从仓库根运行

# 真机存在性
adb devices -l
idevice_id -l
hdc list targets -v

# 干净启动安装版（macOS）
env -u ELECTRON_RUN_AS_NODE open -a '/Applications/Phone Media.app'
```

Windows 原生打包：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File desktop/scripts/package_windows_app.ps1
```

macOS 打包：

```bash
desktop/scripts/package_macos_app.sh --no-build --hdc-dir /path/to/hdc /Applications
```

## 9. 关键文档与证据

- 长期规则：`AGENTS.md`
- 桌面端说明：`desktop/README.md`
- 发布流程：`desktop/docs/update-release-runbook.md`
- Android 投屏：`desktop/docs/android-video.md`
- iPhone 投屏/控制：`desktop/docs/ios-usb-capture.md`、`desktop/docs/ios-coredevice-control.md`
- MCP/OCR：`desktop/docs/android-mcp.md`
- iOS 应用安装：`desktop/docs/ios-app-install.md`
- 自动化脚本：`desktop/docs/automation-scripts.md`
- 0.1.49 发布与 Windows 真机证据：`desktop/artifacts/manual-test/publish-0149-20261214/`
- 0.1.48 及更早的 Windows 证据：`desktop/artifacts/manual-test/windows-0148-20261214/`

## 10. 交接检查清单

- [x] 工作区 clean，HEAD 与 `origin/main` 一致。
- [x] macOS 安装版 0.1.49，`codesign` 通过，`.pyc` 0。
- [x] Windows 目标机安装版 0.1.49；上次真机投屏 2/2 PASS。
- [x] 线上 0.1.49 清单、HEAD、完整下载大小/SHA-256 已验收。
- [x] 当前 iPhone 真机读取 100 项，AFC 路径修复生效。
- [ ] Windows iPhone 枚举/投屏/MCP/OCR 真机验证。
- [ ] adbutils 空 `AdbError` 自然复现与长期观察。
- [ ] iPhone 应用真实安装（需用户明确同意）。
- [ ] Windows APK「打开方式」真机 E2E。
