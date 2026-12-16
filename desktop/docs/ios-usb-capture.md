# iPhone USB 投屏：原生采集与权限

当前支持 macOS 与 Windows 上的真实 iPhone USB 投屏，不要求安装手机 App。macOS 与 Windows QuickTime 后备不要求开发者模式或挂载开发者镜像；Windows CoreDevice 主通道要求 iOS 27+ 与开发者模式（需要时再准备开发者镜像）。macOS 画面默认由 VideoToolbox 编码 H.264，在 Electron 客户端解码，不再逐帧转 JPEG。Windows 的 AFC/WPD 媒体读取与有线画面采集是不同通道；Windows iPhone 优先走 CoreDevice USB 主通道（iOS 27+，HEVC，需系统安装 HEVC 视频扩展），旧系统或未内置运行时时回退 [QuickTime USB 原生 H.264 采集原型](ios-windows-quicktime.md)（需现成可信的 libusb0 设备级过滤驱动，安装包不提供）；两条通道的 USB 采集都保持原生画面，Windows 渲染端可选 1080p/720p 缩放，均尚待 Windows 真机验证，不自动安装驱动或挂载镜像。

## 正常使用

以下以 macOS 为主；Windows 的 CoreDevice/QuickTime 流程与限制见 [控制文档](ios-coredevice-control.md) 和 [QuickTime 文档](ios-windows-quicktime.md)。

1. USB 连接 iPhone，解锁并保持屏幕点亮；手机询问时选择“信任此电脑”。
2. 通过 Finder、Dock 或 `open` 启动安装版 `Phone Media.app`，选中 iPhone，打开“投屏”。
3. 首次采集的“摄像头”授权在 **Mac** 上出现。允许 Phone Media；若之前拒绝，在 Mac“系统设置 → 隐私与安全性 → 摄像头”中打开它，并按系统要求退出/重新打开应用。
4. 默认不采集手机声音，也不会请求麦克风权限。只有在设置页开启「投屏时采集手机声音」后，`ios_video.py` 才会创建音频监听并向 helper 传 `--audio-port`/`--audio-token`；此时 helper 写出视频首个关键帧后再异步请求 macOS“麦克风/音频采集”授权；画面启动不等待音频授权或 PCM。授权后在同一次投屏里接入声音；只有收到经校验的实际 PCM 才显示声音按钮。拒绝、超出首帧后的约 30 秒等待预算，或音频握手与视频首帧都完成后 8 秒仍未收到 PCM，都只释放音频资源，画面仍可用；稍后允许权限可重新打开投屏恢复声音。已有授权时仍与视频一起采集，静音偏好不变。

这是 Mac 上 AVFoundation 的采集授权，不是要求 iPhone 弹摄像头授权，也不需要给整个终端或开发工具开放相机或麦克风。Apple 的 [requestAccess 文档](https://developer.apple.com/documentation/avfoundation/avcapturedevice/requestaccess(for:completionhandler:))说明该 API 请求运行它的应用取得媒体采集权限；系统保存用户选择，可在系统设置中修改。

开发包使用 ad-hoc 签名。重新打包后代码签名的要求可能变化：系统设置中旧的开关即使显示打开，新版仍可能重新申请授权。应根据当前系统提示确认 Phone Media 的权限；不直接编辑 TCC 数据库，不重置其他应用权限。2026-11-04 的签名失配已由 tccd 日志证实，经用户明确同意后通过系统设置为新版确认并重启。

从 DSH/终端 shell 直接运行 `Contents/MacOS/Electron` 做调试时，macOS 会把摄像头 TCC 授权归因到 responsible 进程（例如 `com.deepseek.dsh`），而不是 Phone Media；responsible 进程若没有摄像头 entitlement，系统会直接拒绝且不弹窗，日志为 `Policy disallows prompt ... kTCCServiceCamera denied`。需要 CDP 时也应通过 LaunchServices 启动：`env -u ELECTRON_RUN_AS_NODE PMD_ARTIFACTS_DIR=... open -a '/Applications/Phone Media.app' --args --remote-debugging-port=9333 --user-data-dir=...`；正常 Finder/Dock 启动不受影响。

## 原生会话

入口为 `desktop/native/macos/pmd_ios_capture.swift`，Python 会话为 `desktop/python/ios_video.py`，生命周期与本机 HTTP 服务复用 `mirror.py`；H.264 分帧和背压在 `h264_transport.py`，与 Android 共用。

```text
选中真实 iPhone
  → 启动一个 pmd-ios-capture --device-name <所选设备名>
  → 设置 CMIO 屏幕采集属性并确认 Mac 摄像头权限
  → 显式枚举 muxed 通道，通过主 RunLoop 接收连接事件
  → 名称唯一匹配，在该进程内取得并绑定 uniqueID
  → AVCaptureVideoDataOutput → VideoToolbox H.264（保留采集 PTS）
  → AVCaptureAudioDataOutput → 48 kHz / 双声道 / s16le PCM（可选；仅设置开启时接入，首次授权在首个关键帧后异步请求）
  → 有界 GOP / 带随机令牌的 loopback 视频流
  → Electron WebCodecs → canvas（仅保留一张待绘制帧）
```

候选必须为 `modelID == "iOS Device"` 的已连接 muxed 屏幕设备。与 Continuity Camera 的 video 摄像头区分，不按顺序猜第一台；名称为空、找不到所选名称或同名多台时拒绝采集。名称匹配仍不能替代完整的 AFC UDID 与 AVFoundation 身份映射；多机/同名场景需要另外验证。

`--list` 保留给手动诊断；生产启动不再调用它后立即退出，再把结果交给另一个进程采集。CMIO 屏幕通道会随发现进程退出而释放/重建，连续两次探测实测出现“第一次 1 台，第二次 0 台”；拆成两个进程会重新引入启动竞争。当前由同一原生进程拥有发现结果、采集设备和会话。

这与 Wormhole 恢复材料中 `WiredAirPlayer::Start` 请求权限、`VideoSource::setupDevice:` 设置 CMIO 属性并在原生会话中 `deviceWithUniqueID`/添加输出的职责分配一致；反编译伪代码不是原始可编译源码，也不证明当前系统版本上的兼容性。当前使用独立 helper 与自有 H.264 展示链路，不复用第三方闭源二进制，默认不采集音频；设置开启后才在同一个采集会话中增加 muxed 屏幕音频输出（48 kHz / 双声道 / 16-bit PCM），经独立回环 TCP 交给 Python 后走既有 `/audio/<token>` 通道，音频失败只无声、不影响画面。

### 画质与资源上限

- 设置页选择原生画质、1080p、720p；重开投屏或重新连接后生效。两档缩放限制**短边**为 1080 / 720，长边按比例计算，不放大原始画面。
- macOS 由采集 helper 直接编码目标尺寸；Windows iPhone（CoreDevice 与 QuickTime）的 USB 采集仍为原生画面，由 Electron 渲染层在解码后按同一短边规则缩放，只影响显示与截图尺寸，不改变 USB 带宽。细节与声音边界见 [iPhone USB 高级控制](ios-coredevice-control.md) 的「Windows 画质与音频能力」一节。
- 采集目标上限 60 fps，实际帧率由手机 USB 通道和当前画面决定；不重复静态帧伪造 60 fps。
- H.264 用真实采集 PTS 限制帧率，不再因 USB 回调集中到达而按 Mac 回调时刻额外丢帧。原生档仅在采集报告可用的原生 NV12 格式时直送编码，否则保留既有 BGRA 路径；编码器支持时限制前瞻缓存。码率、分辨率档位与关键帧策略不变。
- 原生 helper 在启动后的前 12 个 5 秒窗口记录 `samples`（收到的样本）、`avDrops`（AVFoundation 丢帧回调）、`pacingDrops`（限帧及无效 PTS）、`pressureDrops`（缩放或编码回压）和 `submitted`（提交编码）。这些计数用于区分 `sourceFps`（后端实际编码包速率）和渲染窗口实际绘制帧率，不记录画面内容或设备标识。
- 编码器最多 3 张在途原始帧，缩放池最多 3 张缓冲；落后时丢新帧。禁止异步编码时反复覆盖同一块像素缓冲。
- 每个编码包 ≤8 MiB；GOP ≤12 MiB / 120 包，每客户端 ≤8 包 / 12 MiB。慢客户端清空依赖并等关键帧，不把全部历史帧积压在内存。
- 旧 helper 的 JPEG 模式仍可手动诊断，但桌面端默认使用 `--format h264`，不是 H.264 → JPEG → 浏览器的中转路径。
- 单独启动画面不会启用控制。2026-11-12 起可显式连接独立 CoreDevice USB 控制（iOS 27+、开发者模式及镜像），支持中文与纯文本剪贴板；蓝牙 HID 仍为后备。见 [iPhone USB 高级控制](ios-coredevice-control.md)。

### 低延迟 SPS VUI（2026-12-08）

iPhone 的 VideoToolbox 编码器输出 H.264 时没有在 SPS VUI 里声明 `max_num_reorder_frames=0` / `max_dec_frame_buffering=1`。macOS WebCodecs 的硬件解码器按 Level 5.1 的最大 DPB（1206×2622 为 14 帧）等待重排，`decode_p50` 因此约为 `14 / 实际帧率`：历史会话 202 个窗口的中位数为 **279.4 ms**（231–558 ms），`decode_p50 × sourceFps / 1000` 中位数 13.46 帧；同机 Android 为 2.3 ms。解码队列峰值只有 1–2、`resets=0`，主线程与 Media 线程空闲，确认是解码器 DPB 缓冲而不是采集/USB/渲染瓶颈。

修复只在 iPhone 配置包进入 `H264StreamSession` 前重写 SPS：`desktop/python/h264_sps.py` 的 `rewrite_low_latency_config(data)` 解析 Annex B SPS（支持 High profile、scaling list、VUI/HRD），无 VUI 时插入最小 VUI，无 `bitstream_restriction` 时补上 restriction；保留原 `max_num_ref_frames`，写入 `reorder=0, buffering=max(refs,1)`（既满足 H.264 的 DPB 约束，又不为当前 refs=1 的 iPhone 码流增加延迟）。PPS/SEI/其他 NAL 与原始 3/4 字节起始码保留，改写后用同一解析器自检，失败或异常原样返回，重复调用幂等。`desktop/python/ios_video.py` 只在 `CONFIG_FLAG` 包调用它并每会话只记一次日志，Android 路径与帧数据不变。

额外前置保护：helper 在创建编码器时检查 `VTSessionSetProperty(AllowFrameReordering=false)` 的返回值，失败就终止会话，避免在编码器实际允许 B 帧时写入 `reorder=0` 的错误 VUI；`MaxFrameDelayCount` 不受支持时只记 stderr 并继续（本机实测 `AllowFrameReordering=0`、`MaxFrameDelayCount=-12900`）。

验证：`desktop/tests/test_h264_sps.py` **11/11**（新增 refs=2、已有 VUI 无 restriction、3 字节起始码、重写异常回退、每会话一次日志）；当前无设备时全量 `desktop/tests` **629 OK (skipped=9)**，有设备基线需在设备恢复后复跑。安装版 0.1.30 在真实 iPhone（00008150-000648420EC0401C，iOS 27.2.1，1206×2622）上两次会话共 117 个 5 秒窗口 `decode_p50` 中位数 **1.8 ms**（1.5–4.0）、p95 中位数 **2.9 ms**（2.4–11.7），日志同时出现 `sps low-latency=1` 与 `mirror.decoder configured ... hw=prefer-hardware`；较修复前约 **155 倍**下降。0.1.31 包含上述 refs/B 帧前置保护与测试，未能再次真机复测（交付时 iPhone/Android 均离线），证据仍来自 0.1.30 的同一码流路径。证据：`desktop/artifacts/ios-latency-20261208/report.md`（含 WebCodecs 基准、独立复核 P0/P1/P2、真实复测、TCC 启动注意事项与限制）。

限制：未用高速摄像机测端到端人眼延迟；只验证 macOS / Electron 45 / 本机 VideoToolbox 硬件解码器，Windows 与软件解码路径未跑真实 iPhone；helper 的前置保护未在 0.1.31 连接的 iPhone 上重新跑完整会话（设备离线），但 `AllowFrameReordering=false` 属性已在同机 VideoToolbox 上独立返回 0。`m50755` 要求的「默认不采集声音 / iPhone 不请求麦克风」已于 0.1.35 实现：偏好 `mirrorAudio` 默认 false，关闭时 `IOSVideoSession` 不创建音频监听、不传 `--audio-port`/`--audio-token`，helper 的 `audioWriter` 为 nil，因此不会调用 `AVCaptureDevice.requestAccess(for: .audio)`；本轮设备离线，未在真实 iPhone 上观察默认关闭时无麦克风弹窗，也未复测开启后的声音。

### Windows 研究边界（2026-11-11，历史）

已用隔离虚拟环境只读探测当前 iOS 27.2 真机：USB / RSD 可连接、开发者模式已开，但未公布 `com.apple.coredevice.displayservice`。未挂载开发者镜像、未改 USB 驱动、未主动重启手机。

本次检索的 [pymobiledevice3 v11.52.1 DisplayService](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/core_device/display_service.py) 明确将视频最低版本设为 iOS 27.0；[userspace RSD tunnel](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/rsd_tunnel.py) 可用于 Windows，但这不等于已有可用画面。该库为 GPL-3.0-or-later，Windows 本轮未打包它；后续 macOS 的可选隔离运行时见控制文档。用户选择先完成 macOS、Windows 暂不挂载镜像；不得把此研究写成 Windows 投屏已完成或已通过真机验证。该结论之后已被 2026-11-26 的 CoreDevice 主通道与 2026-12-11 的 Windows 画质/音频/安装能力实现超越；当前状态是代码与离线测试完成、Windows 真机仍未验证。

## 2026-11-04 定位与修复

- 旧版安装包的 Mac 摄像头开关已打开；在应用自身授权上下文中探针读到 `authorizationStatus == 3`，不能继续将失败归结为“用户没允许”。
- 在本机 macOS 27，仅用 external/muxed `DiscoverySession` 等待没有发现屏幕；仅把 sleep 换成 RunLoop 也未解决。
- 显式 muxed 枚举配合 RunLoop，约 0.92 秒发现 1 台；同样的 muxed 枚举使用阻塞 sleep 时仍是 0 台。当前显式枚举并与 modern 结果按 uniqueID 去重，通过 RunLoop 处理连接事件。
- 原生采集改成同进程选择、绑定和持续输出。传给 helper 的是所选 DeviceName（`--device-name`），不再依赖前一个短命进程的采集 ID。
- 原生授权失败/超时使用明确退出码，Python 诊断接口不再一概变成空设备列表，不将任意 stderr/设备标识写进用户错误。实际采集错误通过既有有界错误通道返回。
- 首次授权最多等待 60 秒；同进程采集首帧预算 90 秒，外层 `mirror.start` RPC 100 秒，避免默认 30 秒先结束界面等待。

## 验证与边界

### 2026-11-11 H.264 真机复验

在安装版 0.1.14 / macOS 27 / 真实 iOS 27.2 上目视确认主屏画面：原生 1206×2622、1080p 1080×2348、720p 720×1564，均为 H.264。720p 曾因浮点数向下对齐产生 718 短边，已改为整数比例并用最终安装版复验为 720。

原生阶段后端 10 秒窗口采样约 48–56 fps；其他阶段也出现低帧窗口，不能宣称稳定 60 fps。此处是采集/编码包帧率，不是客户端绘制帧率或独立内容刷新率。本轮未获取最终客户端绘制统计，也未完成动态滚动、长时间运行或物理拔插验收。

关闭投屏后 helper 为 0；重新打开与 1080p 重新连接成功。恢复原生时一次画面连接失败，同期 USB/AFC 探测也短暂异常，手动重试约 2.7 秒恢复；尚未确定根因，不能宣称所有重连稳定通过。最终恢复原生偏好并保持投屏打开。没有点击蓝牙连接或向手机注入触摸/文字。

离线 Python **379 项通过**（含 3 项已编译 Swift helper 纯几何测试，排除 13 项会自动操作手机的集成用例），前端 **122 项通过**，typecheck / build、应用 deep strict 签名、包内 `.pyc` 0 与 6 个投屏 Python 文件逐字节一致性通过。证据记录在 `desktop/artifacts/manual-test/ios-mirror-20261111.CpOaMN/report.md`（Git 忽略）。

用户随后要求保持最高画质/帧率并对齐 Android 的持续触控、中文输入和剪贴板。再次只读探测确认：RSD 可连接，但 display / universal HID / Indigo buttons / pasteboard 四项服务均未公布。当前画面仍使用原生尺寸、60 fps 目标；没有降档兜底。完整输入路线需要进一步验证开发者镜像相关通道；本机已有 Xcode 的 iOS DDI 文件，但尚未因本次要求而挂载、个性化或下载镜像，也没有把实验用 pymobiledevice3 加入产品依赖。

以上是当时的只读探测结果。2026-11-12 用户随后批准 macOS 高级控制实现，本机 Xcode 镜像已通过 Apple HTTPS 个性化并请求临时安装；真实 USB 控制、中文及剪贴板验证见 [控制文档](ios-coredevice-control.md)。SDK 仅在可选隔离辅助进程中打包，原生画面不依赖它；Windows 暂不挂镜像的边界保持不变。

证据目录为 `desktop/artifacts/manual-test/ios-mirror-fix-20261104/`（Git 忽略）。

- 原生候选在真实 Phone Media 授权上下文运行：约 10 秒内收到 139 个真实 JPEG，1206×2622；首帧已检查为手机屏幕，非相机或演示图。
- 新版已安装到 `/Volumes/ExtSSD/Applications/Phone Media.app`。Mac 授权确认后，安装版显示真实手机画面，帧数持续增长；720p 为 332×720，普通键盘切换到 720p、鼠标恢复 native 均通过。
- 关闭投屏后原生 helper 为 0，主应用保持 1 个；重新打开可再次采集。安装版无 CDP 参数，9333 没有监听。
- Python 桌面回归 274 项通过，主动排除 13 项会自动操作真实手机的集成用例；文字纯函数 11 项、TypeScript 类型检查、构建和 macOS 签名验证通过。使用现有本地脚本控制台运行只读采集探针；未向手机注入触摸、按键或 APK 安装命令，未请求业务后端。
- UI 的 30 fps 表示目标发送节奏，不是实测稳定独立帧率。未覆盖长时间运行、拔插、所有 iOS 版本、多台同名设备、通话/受保护内容等音频路由、iPhone 控制及 Windows iPhone 画面。

发现并保留的限制：本机通过辅助功能 AXPress 激活画质按钮，两次触发 Electron 45 渲染进程 `EXC_BREAKPOINT`；普通键盘/鼠标切换同一控件正常，已在系统崩溃报告中留证。该辅助功能路径尚未修复，不能写成“所有交互无崩溃”。复核时应将 AXPress、普通鼠标和键盘分别记录。

若已连接但画面全黑，先点亮/解锁手机，在主屏或设置页验证，区分锁屏/内容限制与启动失败。本轮亮屏后确认安装版出现真实画面；`unlockedSinceBoot=true` 只表示开机后曾解锁，不能用它单独证明当前没有锁屏。
