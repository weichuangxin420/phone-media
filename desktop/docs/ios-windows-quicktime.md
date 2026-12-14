# Windows iPhone USB QuickTime 投屏后备原型

> **2026-11-26 更新**：Windows 端已新增基于 `usbmux` + `UserspaceRsdTunnel` 的纯 USB CoreDevice 一体化视频（HEVC）与高级控制主通道（无需 `libusb0` 内核过滤驱动，支持触控、滚轮、按键、中文输入与剪贴板，详见 [ios-coredevice-control.md](ios-coredevice-control.md)）。当打包产物包含 `native/coredevice-runtime` 时默认优先走 CoreDevice 通道；本文档描述的 QuickTime 通道保留为未内置 CoreDevice 运行时或显式设置 `PMD_WIN_IOS_BACKEND=quicktime` 时的只读画面后备原型。CoreDevice 主通道与本文 QuickTime 后备均只完成代码与离线测试，尚未在 Windows 真机验证。

2026-11-16：已接入 TypeScript 桌面端的 QuickTime USB / H.264 **采集原型**，尚未通过 Windows + iPhone 真机验收。不是“安装新版就一定能投屏”的发布功能；Tk 主应用、普通媒体读取、macOS 原生采集和已有控制通道不变。

## 本版范围

- 只读画面；USB 采集保持原生尺寸，显示端可按设置缩放；不经 JPEG，不二次编码，不重复静态帧。来源决定实际分辨率与帧率，没有固定 60/120 fps 承诺。
- 设置页的 1080p/720p 对 Windows iPhone 可用，但只由 Electron 渲染层在解码后按短边缩放显示与截图，USB 采集仍是原生分辨率，不省 USB 带宽；QuickTime 回退同样只缩放显示。
- 复用现有投屏窗口、H.264 WebCodecs/canvas、随机 token 的 loopback 地址及有界 GOP/慢客户端背压。
- 不要求安装手机 App、开发者模式或开发者镜像；没有音频请求（不发送 HPA1），不注入触控、中文或剪贴板。
- 使用 `Valeria=true` 采集模式，手机视频中的状态栏可能呈现 Apple 演示时间/电量；真实设备上的表现待核实。
- 不安装驱动、不写驱动注册表、不弹 UAC、不重启 Apple 服务，不要求传统 AMDS。Apple Devices 独立进程托管与传统服务的区别不会被当作驱动故障。

## 启动前提与安全门禁

只针对 Windows x64 和 USB `VID_05AC / PID_12A8` 的 iPhone；Windows on ARM 不在本次支持范围。点击投屏后才执行只读 PnP/签名检查；普通启动、设备发现、相册读取不会加载 PyUSB 或初始化 USB 后端。

当前准入条件：

1. 从所选 AFC UDID、WPD USB PnP ID 或已核实的 WPD 组合接口的直接父设备提取真实的 24/40 位 USB 序列号。与 [CoreDevice 共用身份核对逻辑](ios-coredevice-control.md#windows-识别当前手机)。容器 GUID、`6&...` 位置号、名称与枚举顺序均不能代替序列号。无法确认时要求切到 AFC 或重新连接。
2. 唯一匹配的 USB 父设备使用系统 `usbccgp`，且有**设备级** `libusb0` UpperFilter。设备状态正常，过滤驱动处于 Running，系统目录内 `libusb0.sys` 的 Authenticode 签名为 Valid；使用系统目录内的 x64 `libusb0.dll`。
3. 没有另一个本应用采集会话，也没有已经启用的 QuickTime USB 配置。后者可能属于其他程序，原型拒绝接管或关闭它。

**Apple USB 538 驱动不是这个采集过滤驱动。** 不要为通过检查使用 Zadig 把 Apple/复合父设备替换成 WinUSB/libusb，也不要关闭内存完整性、驱动签名检查或修改 Netaapl。当前包不提供过滤驱动安装器；没有可信、兼容的现成驱动时停在检查阶段。过滤驱动在 Windows 10/11、内存完整性开启环境下的可用性是正式交付前的阻断项，不能拿库文件存在来代替验证。

## 开发与构建

在仓库根目录准备用户态依赖：

```bash
python3 desktop/scripts/prepare_ios_quicktime.py desktop/artifacts/toolchains/ios-quicktime
```

脚本仅下载约 58 KB 的 PyUSB 1.3.1 原始 wheel，固定大小与 SHA-256 后提取 Python 模块和 BSD-3-Clause 许可证；不下载内核驱动。运行前重新核对逐文件清单，缺失、篡改、额外源码及原生扩展都会拒绝。worker 从校验时冻结的源码字节直接编译，不把依赖目录加入 `sys.path`；即使存在有效 `.pyc` 缓存或校验后文件发生变化，也不会执行未校验内容（`-B` 本身不能禁止读取已有字节码）。开发时只有这一步需要网络，实际采集没有下载或联网授权。

`package_windows_app.sh` 会把同一套依赖和 MIT 协议参考说明放到 `resources/app/vendor/ios-quicktime/`，把 Python 采集文件随既有 `python/` 目录复制；不改变 Tk 便携包，也不把闭源 Wormhole DLL 或非商业许可的 iUsbBridge 打进包。

需要只读诊断时，在安装目录的 `resources/app` 打开 CMD，手动提供目标手机的真实 UDID，然后调用包内解释器：

```bat
set "PMD_QT_DEVICE_ID=替换为目标手机UDID"
runtime\python.exe -I -B python\ios_quicktime_worker.py --check
set "PMD_QT_DEVICE_ID="
```

输出仅为 `{"ok":true,"code":0}` 或失败码，不含设备标识；`--check` 不初始化 USB 库、不切换手机配置。失败码含义：10 平台/架构，11 Python 依赖，12 未唯一找到父设备，13 父驱动不适合，14 缺过滤驱动/用户库，15 驱动状态/签名，16 无法检查，18 身份无法确认。

## 生命周期与恢复

```text
显式点击投屏 → 固定目标 → 只读门禁 → 独立 Python worker
  → 唯一匹配 USB 序列号 → 本次启用 QuickTime → 占用视频 bulk 接口
  → PING/SYNC/ASYN/FEED → CoreMedia/AVC/PTS → 有界本机视频流
关闭/父进程退出/错误 → HPD0 → 短暂等待 RELS → 释放接口
  → 仅撤销本次启用的 QuickTime 配置 → 按同一序列号核实恢复
```

父进程停止时关闭 worker stdin，仍持续排空 stdout，让子进程有机会执行恢复；最多等待 4 秒，再终止异常进程。父进程异常退出后，worker 自身也有 3.5 秒退出看门狗，避免坏掉的原生调用无限留下孤儿进程。启动/占用失败后，恢复前先尝试取得同一视频接口；接口已被其他程序占用则不强制关闭它。包长度 ≤8 MiB + 256 KiB、单个 H.264 帧 ≤8 MiB，字典深度/元素数、NAL 数和依赖大小均有上限；消费者背压沿用 `h264_transport.py`。原始 USB 错误/设备名/UDID 不写入日志，worker stderr 仅接受恢复状态白名单。

`mirror.log` 中 `usb restore ok backend=quicktime-usb` 表示恢复检查成功；`code=40 reconnectRequired=1` 或 `forcedStop=1` 表示未能确认恢复，应**重新插拔手机**后检查相册和 Apple Devices。恢复失败、worker 看门狗以 40 退出或父进程超时强制收尾时，另通过协议 17 的 `mirror.warning` 事件通知主进程，显示固定的“请重新插拔 iPhone”系统提示；不依赖已关闭的投屏窗口或已清除的会话，启动失败/取消时同样提示，同一次采集去重。事件仅带固定错误码和随机标识，不带设备信息或 USB 原始错误；正常退出会等提示关闭再结束应用。强杀整个应用、系统崩溃、设备拔线不能保证恢复或显示提示；其他厂商投屏程序同时启动的竞态也不能完全排除，因此测试时先关闭它们。不通过全局 USB reset、重启系统服务或修改驱动掩盖问题。

libusb0 的 `-116` 普通读超时按“暂时没有新数据”处理，不断开画面；兼容 PyUSB 在 Windows 上将其包装为普通 `USBError` 的行为。其他 USB 错误及命令写入超时仍失败，避免吞掉真正的断连或丢失协议命令。

## 验证状态

已在 macOS 上做离线代码验证：公开 QuickTime 原始 FEED 样本解析得到 1126×2436 的 H.264、关键帧与原始 PTS；转换后的 Annex-B 交给本机 FFmpeg 实际解码一帧成功（stderr 为 0 字节），AFMT 回复与 MIT 参考样本逐字节一致。单测覆盖分片、畸形包、大小上限、精确身份、WPD 路由、占用拒绝、部分切换后的恢复，以及真实 OS 子进程/管道/本机 HTTP 生命周期。测试里的协议对端不是产品设备 Provider。

2026-11-16 CR 修复后检查：QuickTime 测试 47/47；桌面 Python 离线套件执行 515 项（3 项 Mac 原生几何测试因未指定本轮 helper 而跳过，另有 13 项会操作真实手机的测试主动排除）；前端/主进程纯逻辑测试 196/196、TypeScript 类型检查、生产构建、Python 语法、根应用 Smoke、6 项 Windows 包布局回归与 `git diff --check` 通过。新增反例覆盖真实 PyUSB 的 Windows 超时映射、有效恶意字节码、校验后源码变化、退出/取消恢复失败及主进程提示去重/退出等待；OS 子进程/管道测试同样覆盖恢复失败通知。没有因此宣称 Windows 驱动或真机通过。

**未验证**：Windows PnP/驱动签名脚本实际执行、libusb0 Windows API、真实手机首帧与画质/帧率/旋转、拔插、多机、Apple Devices/AFC/WPD 共存和退出恢复；也未重建/安装 Windows 安装器。本轮没有重启现用 macOS 应用或挂载镜像。Windows 高级控制、中文与剪贴板不属于本原型完成范围。

参考：[MIT QuickTime 协议实现](https://github.com/danielpaulus/quicktime_video_hack/tree/d81396e2e7758d98c2a594853b64f98b54a8a871)、[PyUSB](https://github.com/pyusb/pyusb)、[社区 Windows 驱动共存研究](https://github.com/RayrenSX/iPhoneMirror/blob/85e56f183286c065e8bd674c87a0e62ed41755ed/docs/DRIVER_DEPENDENCIES.md)。后者仅供方案研究，未复制其 GPL 代码或安装/修复逻辑。
