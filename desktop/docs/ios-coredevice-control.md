# iPhone 纯 USB 投屏与高级控制（macOS / Windows，实验功能）

- **macOS**：画面继续使用原生 CoreMediaIO / AVFoundation / VideoToolbox（H.264，原生分辨率，目标上限 60 fps）；控制是独立的 CoreDevice 子进程。
- **Windows** 在内置 `coredevice-runtime` 时，通过有线 `usbmux` 和 `lockdown` 精确匹配所选手机，检查信任、系统版本和开发者模式。禁止自动配对与 Bonjour Wi-Fi 回退。
  - **iOS 27 及以上**通过用户态 `UserspaceRsdTunnel` 连接。隔离的 `coredevice_helper --video` 进程提供 HEVC 视频、连续触控、滚轮、按键、中文输入和纯文本剪贴板。WebCodecs 需要系统支持 HEVC 解码。此通道不依赖 `libusb0` 过滤驱动，但 Windows 上创建 TUN 需要管理员权限（Wintun，`pytun_pmd3` 的 `wintun.dll`）。2026-12-15 在手工 `libusb-win32` + 用户态 `usbmuxd` 驱动栈上真机验证了此通道（见下文）；正常的 Apple Mobile Device / usbmux 服务路径仍未验证。
  - **iOS 低于 27** 时不提示准备开发者镜像，可尝试 [QuickTime USB H.264](ios-windows-quicktime.md) 后备。未内置 CoreDevice 运行时或显式设置 `PMD_WIN_IOS_BACKEND=quicktime` 时也走此通道。它需要已有的可信过滤驱动，仅支持查看画面。
- 蓝牙 HID 通道代码仍保留，但 2026-11-26 起界面不再暴露「蓝牙后备」入口。

## Windows 识别当前手机

选择 WPD 或 AFC 后，投屏保留原媒体设备 key。AFC 的 UDID 或 WPD 路径内完整的 USB 序列号可直接用于匹配。有些 WPD 组合接口只带 `6&...` 位置编号。此时通过 Windows [接口属性](https://learn.microsoft.com/en-us/windows/win32/api/cfgmgr32/nf-cfgmgr32-cm_get_device_interface_propertyw) 读取设备实例 ID，逐段核对后只查其[直接父设备](https://learn.microsoft.com/en-us/windows/win32/api/cfgmgr32/nf-cfgmgr32-cm_get_parent)。只接受匹配的 Apple USB 设备及完整的 24 或 40 位十六进制序列号。若无法确认归属则停止，不按名称、位置号或枚举顺序选机。

控制复用投屏的 USB 会话。输入及剪贴板操作须匹配当前设备和会话，连续拖动期间无需再枚举 WPD。选择其他设备后旧会话拒绝输入。QuickTime 报告控制不可用，窗口显示「仅查看」。

2026-12-14 在 Windows 11 上连接真实 iPhone，已从 WPD 位置编号定位 USB 父设备。目标机的 Apple USB 服务未响应，程序显示连接指导并释放会话，未触发镜像准备。默认启动的 Electron 可接受本次 HEVC 配置，使用 `--disable-gpu` 后不接受。

2026-12-15 在另一台 Windows 11 目标机上，经用户授权把 iPhone 的 Apple USB 复合设备改绑 `libusb-win32`，停用 Apple Devices 用户态进程，运行 qvh 用户态 `usbmuxd`（37015）并以管理员 `portproxy` 转发到 27015，再手工把 `pytun_pmd3`/Wintun 补入安装版 `coredevice-runtime`。0.1.49 安装版随即可从 WPD/AFC 看到真实 iPhone（iOS 27.2.1），建立 CoreDevice 隧道并得到 H.264 投屏（1216×2656，约 56–60 fps，3 秒 157–173 帧），投屏 UI 5/5 PASS，真实锁屏上发送竖向滑动后截图画面改变。该方案需要管理员、会破坏 Apple Devices 的正常用途；0.1.50 的 Windows 安装器已把同一驱动栈做成默认不勾选的可选实验组件（交互勾选或 `/EnableIosUsbStack`，UAC 提权），并把 `pytun_pmd3`/Wintun 打入运行时。步骤、风险与恢复见 [Windows iPhone USB 替代驱动栈](windows-usbmuxd-libusb.md)。 0.1.50 final2 安装器又在同一台真实 iPhone 上验证了安装器提供的可选驱动栈路径（安装/ProgramData 任务/UDID/投屏 UI 5/5/卸载恢复 usbccgp）；真机暴露的问题修复后，final3 于 2026-12-16 真机复测通过（fresh bind usbccgp→libusb0、UDID SUCCESS、日志量正常、卸载恢复 usbccgp + WUDFWpdMtp）。

## 使用

1. CoreDevice 主通道要求 macOS 或 Windows x64、iOS 27 或更新、受信任的 USB 有线连接（Windows 需安装 Apple Mobile Device / Apple Devices 自带的 `usbmux` 服务）及手机开发者模式；Windows 的 iOS 26 及以下会回退 QuickTime 只读画面。若本机 Apple 服务不提供设备，只能在用户知情授权下使用 [libusb-win32 + 用户态 usbmuxd 替代驱动栈](windows-usbmuxd-libusb.md)（0.1.50 安装器提供默认不勾选的实验组件，需管理员/UAC，且会让 Apple Devices 不可用）。Windows 用户态 TUN 所需 Wintun 驱动来自 `pytun-pmd3`，同样需要管理员权限。
2. 打开实验功能与投屏：
   - **macOS**：原生采集先启动；视频首帧成功后才预连独立 CoreDevice 控制 helper（2026-12-09 起，避免控制辅助媒体会话被视频流顶掉），控制就绪和画面可用后才接受输入。失败时自动重试最多 6 次；确定性错误不重试，并在投屏窗口顶栏下方显示针对性的恢复条（仅缺开发者镜像时提供准备按钮）。
   - **Windows** 先按照 [Apple 连接说明](https://support.apple.com/zh-cn/108643) 在「Apple 设备」的侧栏中确认手机。保持默认渲染，打开设置里的「iPhone 投屏控制」，选中手机并点击「投屏」。顶栏会显示「正在连接控制…」「USB 可控制」「控制未连接」或「仅查看」。服务不可用、未信任或开发者模式关闭时，先按相应提示操作并重试。
   - 普通启动、设备发现和日常导图绝不会自动挂载镜像或启动 CoreDevice 通道。
3. 提示缺少开发服务时，先分辨原因（2026-12-18 起，应用只读查询，不自动改动设备）：
   - **开发者模式未开** → 提示到 iPhone“设置 → 隐私与安全性 → 开发者模式”手动开启，不提供准备镜像入口。
   - **开发者模式已开、缺少开发者镜像** → 常见于手机重启或系统升级后，画面仍可用但控制失败。投屏窗口顶栏下方会出现恢复条「画面正常，操作手机还需要开发者镜像」，主按钮「准备并连接控制」，也可通过右侧 Dock 的「准备 USB 控制（开发者镜像）」进入。自动重试不会空转，toast 也不会再建议“重新连接”。
   - **开发者镜像已存在但控制服务未就绪** → 只提示保持手机解锁后重新连接，不重复安装；自动重试仍可覆盖解锁所需时间。
   - 点击「准备并连接控制」后，主进程先弹出原生确认框，写明会向 Apple 的 HTTPS 授权端点发送 ECID、芯片参数和 nonce；取消确认不会发起任何 Apple 请求，恢复条保留。同意后：**macOS** 使用本机 Xcode 的 `/Library/Developer/DeveloperDiskImages/iOS_DDI/Restore`（缺失或版本不匹配时提示通过 Xcode 安装/更新设备支持）；**Windows** 若应用缓存目录（`%LOCALAPPDATA%\Phone Media\Cache\ios-ddi-cryptex\Restore`）缺失，先经系统证书校验的 HTTPS 下载并原子缓存，再准备镜像。准备成功后自动连接控制并提示镜像的临时性；进行中恢复条会显示当前阶段。镜像挂载为 `persistence=0 / nonce_persistence=0`，重启或系统升级后会失效。点「稍后」只隐藏当前投屏会话的恢复条，Dock 条件入口仍在。
4. 连接后可连续点击/拖动/长按/滚轮滚动，使用主页、音量、电源、回车、退格、全选与复制。键盘输入支持中文、表情和特殊字符，通过 USB 纯文本剪贴板与分阶段修饰键粘贴，不拼 shell 命令。虚拟 HID 键盘只在真正发送按键时临时注册一条独立连接，按键完成（或失败清理）后立即关闭；连接 USB、投屏或后台剪贴板常驻会话都不会保留虚拟键盘，因此 iOS 不会把手机当成接了外接硬件键盘，屏幕软键盘可正常弹出（2026-12-28 修复）。
5. Dock 提供手动复制/粘贴，以及默认关闭的「剪贴板互通」。互通仅在投屏窗口前台执行，启用与重新回到前台时只建立基线，不补发旧内容；显式开启后新复制的文字会覆盖另一端文字。仅纯文本、最多 64 KiB，不拉取图片、文件或富文本的次级载荷。`F3` 截屏会把当前投屏画面写入系统剪贴板：iPhone 直接复制投屏 canvas 帧（画质与当前投屏一致），Android 走 adb 截图；其他设备类型提示不支持。未开启投屏时，主窗口的 `F3` / `Cmd(Ctrl)+V` 目前仅支持 Android（截屏或经 Android 控制通道粘贴电脑文字）；iPhone 会提示先开启投屏，不能在没有投屏会话时使用。

不支持的 Android 专有动作（返回键、任务列表、通知栏、快捷设置）仍禁用。

## 诊断日志与隐私边界

所有关键阶段均落盘到有界滚动日志（`mirror.log` 1 MiB、`sidecar.log` 512 KiB），支持通过「设置 → 上传诊断日志」一并采集：

- **主进程（`main`）**：记录开发者镜像确认弹窗结果（`mirror.prepare dialog=confirmed|cancelled`）、会话启停耗时（`mirror-start` / `mirror-first-frame` / `mirror-stop` / `mirror-summary`）。
- **渲染层（`renderer`）**：记录 WebCodecs 流类型与硬件解码协商结果（`mirror.decoder stream=hevc|h264`、`mirror.decoder configured codec=hev1... mode=hvcc|annexb hw=prefer-hardware`、`mirror.decoder unsupported|decode_error`）以及每 5 秒帧率/解码延迟窗口；画质缩放首次生效或尺寸变化时记录 `mirror.display quality=... decoded=...x... display=...x... displayScale=...`。
- **Python 桥与隔离 Worker（`sidecar` / `[mirror]`）**：worker 仅允许通过严格 ASCII 正则白名单（`^[A-Za-z0-9_.:=,/+-]{1,240}$`）上报阶段耗时与计数器（如 `prepare stage=... ms=...`、`connect tunnel_ready ios=... ms=...`、`connect services_missing=display,hid devmode=true|false|unknown ddi_installed=true|false|unknown`、`video first_keyframe codec=...`、每 5 秒 `video rtp pkts=... aus=... keys=... gaps=... droppedAus=... plis=...`、`close inputs=... clipGets=... clipSets=...`）。`services_missing` 只记录固定服务名 `display`/`hid`，`devmode` 与 `ddi_installed` 只记录布尔值或 `unknown`，用于区分开发者模式、缺镜像与镜像已装但服务未就绪。
- **严格隐私红线**：任何设备 UDID/序列号、ECID、芯片参数、nonce、TSS 票据、手机名称、输入坐标、按键内容及剪贴板正文均**绝不写入日志**。

## 安全与清理

- 开始时固定真实 device ID；主进程、sidecar 和辅助进程均保留 deviceKey/sessionId/代次检查。旧响应不得写到新手机；输入有界排队，抬起优先，失焦取消触点。
- 触点按至少 1/60 秒间隔发送；输入源或队列合并产生大跨度位置跳变时，最多补成 9 段短路径，抬起前补送最后位置。正常细粒度移动不额外插值，取消和退出时的释放不等待补点。
- 不自动开启开发者模式，不主动重启手机、不改 USB 驱动、不替换或卸载已有镜像、不自动配对。发送任何开发者镜像/DDI 请求前必须由用户明确确认。个性化使用系统信任库验证 HTTPS 证书，不允许 HTTP、证书跳过或跨站重定向，响应上限 2 MiB；不记录授权参数、票据或输入内容。应用不会自动安装或更换 USB 驱动；[Windows 替代驱动栈](windows-usbmuxd-libusb.md) 只在用户于安装器勾选/传参并确认 UAC 时由安装辅助脚本执行，或由维护者按用户授权手工执行。
- 镜像配置 `persistence=0` / `nonce_persistence=0`；不主动重启手机验证该配置，也不在退出时卸载镜像。
- Windows `--video` 模式与 HID 共用同一条 `DisplayService` 会话（不额外打开竞争流），实时发送每帧回执、20 Hz RCTL 速率反馈、1 Hz RTCP RR 保活以及丢包时的限频 RTCP PLI 关键帧恢复，并持有 `PreventUserIdleDisplaySleep` 防息屏断言。
- 关闭先释放触点和键盘，再关本应用的连接。若 DDI 返回明确绑定本会话 UUID 的数字 token，才按 token 停止；当前真机 DDI 不返回 token，因此仅关闭自己的接收端，由手机在 RTCP 超时后回收会话（可能延迟约 20 秒）。**绝不调用全局 stopAll，也不猜测别人的 token**。

## 连接失败与重试（2026-12-09）

macOS 的控制 helper 会在 `mirror.control coredevice connect ready` 后依赖一条 AuxiliaryMedia 媒体会话完成 HID 认证。若控制先于视频采集建立，视频 helper 启动时会接管 DisplayService，控制侧 `check_alive` 报 `stream_stalled`；之后在新的控制 helper 中又会看到已有媒体会话，重试返回 `media_session_in_use`。因此预连回调必须在视频首帧之后触发；渲染层自动重试为 6 次（首次立即，之后 1.5 / 3 / 6 / 6 / 6 秒，约 22.5 秒），覆盖手机侧约 20 秒的会话释放窗口。确定性错误（开发者模式未开、未信任、iOS 版本过低、缺少开发者镜像或其准备组件）仍不自动重试；缺开发者镜像时由恢复条引导用户确认后准备（2026-12-18 起，与“开发者模式未开”和“镜像已装但服务未就绪”分开提示，不再统称 `services_unavailable`）。

## 构建独立运行时

媒体 Provider 不导入 `pymobiledevice3`；GPL-3.0-or-later 协议实现只在 `coredevice_helper/` 子进程使用。分进程不是自动免除许可证义务：运行时包含依赖许可证、未修改的 Python 源码、版本清单，以及 GPL/LGPL/MPL 依赖对应的原始源码压缩包与 SHA-256；不复制 Wormhole 闭源组件。

macOS 本机构建（在仓库 `desktop/` 下执行）：

```bash
python3 -m venv artifacts/coredevice-build-venv
python3 scripts/prepare_coredevice_runtime.py --print-requirements > artifacts/coredevice-profile.txt
artifacts/coredevice-build-venv/bin/python -m pip install --no-deps -r artifacts/coredevice-profile.txt
artifacts/coredevice-build-venv/bin/python -B scripts/prepare_coredevice_runtime.py
bash scripts/package_macos_app.sh
```

在 macOS 上交叉准备 Windows x64 运行时并打入 Windows 安装包（需与 Windows runtime 的 Python 主次版本一致，如 `3.12`）：

```bash
python3 scripts/prepare_coredevice_runtime.py --target-platform win32 --python-version 3.12 artifacts/coredevice-runtime-win32
bash scripts/package_windows_app.sh
```

`package_windows_app.sh` 检测到 `artifacts/coredevice-runtime-win32/manifest.json`（或环境变量 `PMD_WIN_COREDEVICE_BUNDLE`）时自动打入 `resources/app/native/coredevice-runtime` 并校验完整性。

## Windows 画质与音频能力（2026-12-11）

- **画质**：Windows iPhone 的 `1080p` / `720p` 不再在启动前报错。CoreDevice 与 QuickTime 两条后端都继续以原生分辨率采集/解码，渲染层在 WebCodecs 出帧后按**短边** 1080/720 缩放（长边向下取偶数、保持宽高比、不放大）。`canvas.width/height`、`F3`/截屏复制出的 PNG 尺寸和指针归一化坐标使用同一显示尺寸，滚轮/触控坐标仍相对画面比例计算；因此切换到 720p 只改变显示和截图清晰度，不降低 USB 带宽或控制精度。后端启动日志记录 `quality=`、`decoded=WxH`、`display=WxH`、`displayScale=`，渲染层记录 `mirror.display`。
- **声音（2026-12-12 实现，未真机验证）**：仅当设置「投屏时采集手机声音」开启时，`WindowsCoreDeviceVideoSession` 才向 worker 传 `--audio`；worker 用与视频相同的 `client_session_id` 启动 DisplayService 音频流，接收 PT=101 的 AAC-ELD RTP（跳过 CSRC/extension 与 RTCP），每秒发 RTCP RR 防止 20 秒回收，把 AU 带 `AUDIO_FLAG` 复用视频回环 TCP 发给 sidecar。sidecar 用安装包内 `ffmpeg.exe` 以流式 Matroska 解码为 `pcm_s16le/48 kHz/双声道`，接入现有 `PcmAudioBroadcaster` 的 `/audio/<token>`；worker 用连续 RTP 时间戳差值自动识别 480/512 samples 帧长，并在首个 AU 前发 `AUDIO_CONFIG_FLAG=1<<59` + `samples=...`；sidecar 映射到 `f8e65000`/`f8e64000`，识别不出时回退 480，`PMD_AAC_ELD_ASC` 仍可强制覆盖，日志打印 ASC 与 frameSamples。首块至少 1920 B PCM 后才返回 `audioSupported=true`/`audioUrl`；ffmpeg 提前 EOF、非零退出、异常或 `-loglevel error` 下任何 stderr 行都只降级音频并回收子进程，不影响视频（任何 stderr 即失败偏保守，需真机确认正常流不会误杀）。worker 的音频启动/接收失败通过 `AUDIO_ERROR_FLAG=1<<60` 把 reason 透传到父会话 `audioReason`（如 `coredevice_windows_audio_<reason>`），不再停在 pending。关闭偏好时 worker 不启动设备音频流，状态返回 `audioReason=audio_disabled`。QuickTime 回退仍只有视频帧（`audioReason=quicktime_usb_video_only`）。
- 验证边界：本机用 FATE AAC-ELD 样本验证流式 Matroska 解码 PCM 与 MP4 直接解码逐字节一致；RTP/RTCP、AUDIO_FLAG/AUDIO_ERROR_FLAG、偏好门控、stop/首包竞态、ffmpeg EOF/stderr 失败/回收均有单元测试（`desktop/tests` 755 OK，skipped=9）。**尚未在 Windows 真机 + iPhone 上验收真实 RTP/RTCP、480/512 帧长、音画同步与可听声音**；Windows 包内 FFmpeg 9.0.1 未实际执行。独立复核 P0=0/P1=0/P2=1/P3=8；该 P2 已用 RTP 时间戳自动识别处理并补单测，真实设备仍待验证，见 `artifacts/windows-audio-review-20261212/report.md`。

## 当前验证边界

- **Windows + 真实 iPhone / iOS 27.2.1（2026-12-15，手工驱动栈）**：在 Windows 11 + 0.1.49 安装版上，经手工 `libusb-win32` 绑定 + qvh 用户态 `usbmuxd` + `portproxy` 27015→37015 + 手工补入 `pytun_pmd3`/Wintun 后，成功建立隧道：`media.list` 100 项、`mirror.start` H.264 1216×2656，首帧约 1.6–1.8 s，3 秒 157–173 帧（约 56–60 fps），控制 `connected`，真实锁屏竖向滑动后画面改变。**未验证**：正常 Apple Mobile Device 服务路径、音频、文字输入、剪贴板、滚轮/多指、MCP、OCR、QuickTime、长时间稳定性与普通非管理员令牌。详见 [Windows 手工 usbmuxd / libusb-win32 驱动栈](windows-usbmuxd-libusb.md)。
- **macOS + 真实 iPhone / iOS 27.2**：已在真机验证连续触控、主屏快速翻页、中文/表情/特殊字符输入、剪贴板复制粘贴与互通及长稳运行（详见历史记录 `desktop/artifacts/manual-test/ios-control-20261111.mNGjoC/report.md`）。
- **Windows 纯 USB CoreDevice 视频 + 控制（2026-11-26）**：已完成代码实现与离线单元回归验证（覆盖 RTP/HEVC 聚合与分片解包、Apple 14 字节私有尾部剥离、SPS/hvcC 编解码配置生成、丢包 PLI 恢复、Windows 跨平台 stdin/信号处理、DDI 缓存与下载边界校验、一体化视频+控制会话生命周期及日志脱敏白名单）。2026-12-15 已在**手工驱动栈**上通过真实 Windows 11 + iPhone iOS 27.2.1 验证 H.264 画面、控制就绪和一次真实锁屏滑动（见上）；正常的 Apple 服务路径仍待验证。音频、文字输入、剪贴板、滚轮/多指、首次在线 DDI 准备耗时、MCP、OCR、QuickTime 与长时间稳定性仍未真机验证。

实现参考：[pymobiledevice3 HID](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/core_device/hid_service.py)、[剪贴板](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/core_device/pasteboard_service.py)、[Cryptex](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/services/cryptexd.py)、[Truststore](https://truststore.readthedocs.io/en/latest/)。
