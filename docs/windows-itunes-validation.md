# 无 Apple Devices 的 iPhone 连接验证

## 2026-09-09 本机验证

本轮按用户要求卸载当前 Windows 用户的 Apple Devices，再验证 iTunes 所提供的设备支持组件。宿主为 Windows 11，不能代替故障 Windows 10 电脑的验证。

| 项目 | 结果 |
| --- | --- |
| Apple Devices | 原版本 1.1540.23042.0，卸载后当前用户包数量为 0 |
| Apple Mobile Device Support | 从 Apple 官方 iTunes 12.13.10.3 安装程序本地解压，安装 19.4.0.10；MSI 的 Apple Inc. 数字签名有效，安装退出码为 0 |
| Apple Mobile Device Service | Running，Automatic |
| 本机 USB 通信服务 | 安装前没有监听 27015；安装后成功响应 usbmux `ListDevices` 协议请求 |
| 既有 Apple USB 驱动 | 保留 538.0.0.0；卸载商店应用不会自动清除驱动仓库，本轮不是无驱动的新系统测试 |
| 参考项目的 USB 驱动 | 从微软更新目录下载 486.0.0.0，CAT 的 Microsoft Windows Hardware Compatibility Publisher 签名有效；未覆盖本机较新驱动 |
| 真实设备 | 接入一台真实 iPhone 后，USB 驱动绑定为 538.0.0.0、PnP 状态正常；AFC 连续读取最近 100 项媒体（80 张图片、20 个视频） |
| 真实文件读取 | 使用新的磁盘缓存验证设备传输；缩略图 221×480，高清图片 438,601 字节、1206×2622，文件大小校验和解码均通过 |
| 便携应用 | 0.6.10 的模块、DLL、工具及实际启动入口检查通过 |
| 正常窗口自动刷新 | 检测到 1 台设备并展示 100 项，驻留 30 个缩略图，RSS 约 70.6 MiB，UI 队列 0–1、线程数 2，未触发文字请求；验证后正常关闭，启动器退出码 0 |

本机仅安装了 iTunes 内的设备支持组件，没有安装 iTunes 主程序，也没有恢复 Apple Devices。该结果证明本机在没有商店应用时可以完成真实 AFC 相册访问；其他电脑仍需核对服务、驱动绑定和信任授权，不能直接认定其故障已解决。

原始本地记录位于 `dist/windows/validation/apple-itunes-20260909/`，包括安装前驱动清单、MSI 安装日志和不含设备 ID 的通信检查结果；这些文件与安装程序不提交 Git。

## 参考项目的作用与局限

[Apple-Mobile-Drivers-Installer 源码](https://github.com/NelloKudo/Apple-Mobile-Drivers-Installer/blob/main/AppleDrivInstaller.ps1)会从 Apple 下载 iTunes，解压并安装 `AppleMobileDeviceSupport64.msi`，再从微软更新目录安装 Apple USB 和网络共享驱动。

对本项目，相册访问需要设备支持服务、可用的 USB 驱动以及手机信任授权。网络共享驱动不是 AFC 相册读取的必要组件。本机保留已有网络驱动，没有额外重装它。

参考脚本没有检查安装子进程的退出码，也没有显式校验下载文件的签名，因此脚本最后的完成提示不能作为安装成功的证据。排查时应分别核对签名、安装退出码、服务状态、设备识别和 AFC；不能只看 iTunes 图标是否存在。

## 无法连接时的排查顺序

1. 连接并解锁 iPhone，确认信任。先确认 Windows 设备管理器出现 Apple/iPhone USB 设备；只显示便携相机不代表 Apple 通信驱动已正常绑定。
2. 检查 `Apple Mobile Device Service`。若停止，按 [Apple 官方 AMDS 排错](https://support.apple.com/zh-cn/102347)将启动类型设为自动并重新启动；这只适用于 iTunes 的传统服务路径，不能用来判断商店 Apple Devices 是否可用。
3. 服务缺失或无法修复时，重新运行 Apple 官方完整 iTunes 安装包。若仍缺少设备支持，可参考上述项目，在目标电脑本地将已验签的完整 EXE 用 `/extract` 解压到一个新目录，核验解出的 `AppleMobileDeviceSupport64.msi` 的 Apple Inc. 签名后安装该原始组件。不要将剥离的 MSI 制作为第三方驱动包分发。
4. 检查设备管理器的驱动状态与版本。微软更新目录中的驱动可以用于补齐缺失驱动，但不要因为参考脚本使用旧版本，就卸载或强制覆盖已经正常工作的较新版本。
5. 运行便携包中的“检查依赖.cmd”，查看 `idevice_id` 是否发现设备。工具退出码为 0 且数量为 0，只表示枚举命令执行完成，不能证明驱动、信任或 AFC 正常。
6. 出现设备后，再在应用中检查真实相册读取。安装提示需要重启时，由用户保存工作后重启；诊断流程不自动重启电脑。

请保留故障电脑的 Windows 版本、iTunes 来源与版本、AMDS 服务状态、USB 驱动版本及应用启动日志。日志和反馈无需包含完整手机 ID、设备名称或媒体文件名。
