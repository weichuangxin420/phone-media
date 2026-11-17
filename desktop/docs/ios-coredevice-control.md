# iPhone USB 高级控制（macOS，实验功能）

画面继续使用原生 CoreMediaIO / AVFoundation / VideoToolbox：原生分辨率、目标上限 60 fps，不为控制降档。控制是独立的 CoreDevice 子进程，不经过 AFC，不安装手机 App；蓝牙 HID 保留为手动选择的后备。

## 使用

1. 当前实现要求 macOS、iOS 27 或更新、受信任的 USB 连接及手机开发者模式。Windows 本轮不准备或挂载开发者镜像，亦未完成投屏/控制适配。
2. 打开实验功能与投屏，点击「连接 USB 控制」。已有可用开发服务时直接连接，普通启动、设备发现和连接按钮不会自动挂镜像。
3. 提示缺少开发服务时点击「准备 USB 控制」。主进程会弹出确认：只使用本机 Xcode 的 `/Library/Developer/DeveloperDiskImages/iOS_DDI/Restore`，向 Apple 的 HTTPS 授权端点发送 ECID / 芯片参数 / nonce，再请求安装临时开发者镜像。请保持手机解锁。无本地镜像时需先通过 Xcode 安装设备支持；不自动下载第三方镜像。
4. 连接后可连续点击/拖动/长按/滚动，使用主页、音量、电源、回车、退格、全选与复制。键盘输入支持中文、表情和特殊字符，通过 USB 纯文本剪贴板与分阶段修饰键粘贴，不拼 shell 命令。
5. Dock 提供手动复制/粘贴，以及默认关闭的「剪贴板互通」。互通仅在投屏窗口前台执行，启用与重新回到前台时只建立基线，不补发旧内容；显式开启后新复制的文字会覆盖另一端文字。仅纯文本、最多 64 KiB，不拉取图片、文件或富文本的次级载荷。

不支持的 Android 专有动作（返回键、任务列表、旋转命令、通知栏、快捷设置）仍禁用。蓝牙后备不提供中文输入或剪贴板，真机配对/输入仍未验证。

## 安全与清理

- 开始时固定真实 device ID；主进程、sidecar 和辅助进程均保留 deviceKey/sessionId/代次检查。旧响应不得写到新手机；输入有界排队，抬起优先，失焦取消触点。
- 触点按至少 1/60 秒间隔发送；输入源或队列合并产生大跨度位置跳变时，最多补成 9 段短路径，抬起前补送最后位置。正常细粒度移动不额外插值，取消和退出时的释放不等待补点。
- 不自动开启开发者模式，不主动重启手机、不改 USB 驱动、不替换或卸载已有镜像、不自动配对。个性化使用系统信任库验证 HTTPS 证书，不允许 HTTP、证书跳过或重定向，响应上限 2 MiB；不记录授权参数、票据或输入内容。
- 镜像配置 `persistence=0` / `nonce_persistence=0`；不主动重启手机验证该配置，也不在退出时卸载镜像。
- HID 授权需要一个额外的 CoreDevice 媒体会话，RTP 只接收并丢弃，不解码、不展示、不录制，不采集音频。每秒发送 RTCP 保活；静止画面不能被当作断线。
- 关闭先释放触点和键盘，再关本应用的连接。若 DDI 返回明确绑定本会话 UUID 的数字 token，才按 token 停止；当前真机 DDI 不返回 token，因此仅关闭自己的接收端，由手机在 RTCP 超时后回收辅助会话（可能延迟约 20 秒）。**绝不调用全局 stopAll，也不猜测别人的 token**。这段时间手机可能仍显示屏幕共享状态或限制相机/麦克风。
- 控制连接断开不关闭原生 USB 画面；停止投屏、切设备、关闭窗口或应用退出都会回收应用级辅助进程。超时输入不重放。

## 构建独立运行时

媒体 Provider 不导入 `pymobiledevice3`；GPL-3.0-or-later 协议实现只在 `coredevice_helper/` 子进程使用。分进程不是自动免除许可证义务：运行时包含依赖许可证、未修改的 Python 源码、版本清单，以及 GPL/LGPL/MPL 依赖对应的原始源码压缩包与 SHA-256；不复制 Wormhole 闭源组件。

以下在仓库的 `desktop/` 下执行，使用与打包解释器相同版本/架构的 Python（本轮为 macOS arm64 / Python 3.14）：

```bash
python3 -m venv artifacts/coredevice-build-venv
python3 scripts/prepare_coredevice_runtime.py --print-requirements > artifacts/coredevice-profile.txt
artifacts/coredevice-build-venv/bin/python -m pip install --no-deps -r artifacts/coredevice-profile.txt
artifacts/coredevice-build-venv/bin/python -B scripts/prepare_coredevice_runtime.py
bash scripts/package_macos_app.sh
```

这是仅覆盖当前功能的最小 SDK profile，不是完整的 pymobiledevice3 CLI 环境。组装时校验精确版本、源码来源/哈希与隔离导入，不连接手机；产物在忽略的 `artifacts/coredevice-runtime/`。macOS 打包脚本存在该产物时自动内置，也可用 `PMD_COREDEVICE_BUNDLE` 指定位置；不存在时明确提示并保留投屏和蓝牙后备。`PMD_COREDEVICE_RUNTIME` 只用于开发环境覆盖运行时位置。

## 当前验证边界（2026-11-12）

真实 iPhone / iOS 27.2 已验证：

- 独立生产 helper 保持连接超过 25 分钟，原生 USB 画面与 CoreDevice 同时工作；主页、点击及持续 down/move/up 滚动可见生效。
- 安装版 0.1.16 在系统设置搜索框完整显示中文、表情和 `$&` 等特殊字符；手动「复制手机文字到电脑」与「粘贴电脑文字到手机」均按完整字符串独立回读核对。分阶段修饰键修复了单帧 Cmd+V 被识别为普通 `v` 的问题。
- 快速拖动最初只有 down / 一次大跨度 move / up，系统列表可滚动但主屏不翻页。加入有界补点和抬起前最终位置后，安装版主屏双向快速翻页均目视通过。
- 显式开启互通后，电脑和手机各产生一条新测试文字，另一端均回读一致；但没有关闭系统「通用剪贴板」，所以不把这组结果当作 USB 链路独占性证明。默认关闭、前台限制、基线不覆盖与竞争处理另有离线回归覆盖。测试结束已关闭互通，并按所有原始格式逐字节恢复电脑剪贴板；手机剪贴板按用户明确许可被测试文字覆盖。
- 断开控制后采集进程与画面仍运行，完整退出后控制/采集辅助进程退出；新版重启后重新连接成功。当前 DDI 辅助会话的延迟回收仍是上文的已知限制。

最终离线回归为 Python 446 项通过（主动排除 13 项会操作真实手机的用例，含 3 项已编译 Swift helper 几何测试），渲染层 168 项通过；typecheck、构建和安装包 deep strict 签名检查通过。测试期间还修复了单测进程替身的 stderr 永不 EOF 所引发的自旋；这不是手机数据或实际应用运行时故障。记录：`desktop/artifacts/manual-test/ios-control-20261111.mNGjoC/report.md`（Git 忽略）。

未验证：Windows、旧于 iOS 27、多屏/折叠屏、不同输入法与各业务 App、全新无开发环境电脑、开发者模式开启流程、手机重启后镜像状态，以及蓝牙真实配对。60 fps 是目标上限，不是持续实际显示帧率承诺。

实现参考：[pymobiledevice3 HID](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/core_device/hid_service.py)、[剪贴板](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/remote/core_device/pasteboard_service.py)、[Cryptex](https://github.com/doronz88/pymobiledevice3/blob/v11.52.1/pymobiledevice3/services/cryptexd.py)、[Truststore](https://truststore.readthedocs.io/en/latest/)。
