# 本机 Apple USB 驱动备份

已按用户要求导出并单独提供本机 Apple USB **538.0.0.0 x64** 驱动包：[下载 Release](https://github.com/weichuangxin420/iphone-media-desktop/releases/tag/apple-usb-driver-538.0.0.0)。ZIP 约 129 KiB，不包含 Apple Devices 主程序、iTunes 或 AMDS。

## 文件来源与验证

2026-09-11，从 Windows 驱动库使用 `pnputil /export-driver oem42.inf` 导出；`oem42.inf` 是本机分配的名称，原始 INF 为 `appleusb.inf`，提供者 `Apple, Inc.`，驱动日期 2023-06-14，版本 538.0.0.0，架构 `NTamd64`。

| 原始文件 | 字节数 |
| --- | ---: |
| AppleKmdfFilter.sys | 39,272 |
| AppleLowerFilter.sys | 55,608 |
| AppleUSB.cat | 23,286 |
| appleusb.inf | 17,266 |
| AppleUsbFilter.dll | 134,464 |

五个文件与 DriverStore 原件的 SHA-256 一致，保留原始 INF、CAT、SYS、DLL，没有修改、重新签名或从 iTunes 剥离 MSI。`AppleUSB.cat` 的签名状态为 `Valid`，发布者是 `Microsoft Windows Hardware Compatibility Publisher`。校验助手固定五个原始文件的哈希并验证 CAT 发布者，不依赖目标电脑已登记该目录文件。

文件级哈希和来源元数据见 [driver-manifest.json](../packaging/windows/apple-usb-driver/driver-manifest.json)。ZIP 为 132,159 字节，SHA-256：

```text
fa2979268fbb5963aa77938fe88767c9c5ecefc55a95f50b2abd697727897e01
```

本轮已通过：原件哈希比对、签名检查、ZIP CRC、中文带空格路径解压校验，以及原始包通过/缺少 SYS 拒绝/修改 INF 拒绝三项 PowerShell 5.1 回归。未安装或更换本机驱动。

本轮导出时没有连接手机；系统保留的 Apple USB 两个设备节点均指向 `oem42.inf` / 538.0.0.0。此前该版本已在本机 Windows 11 分别配合 [iTunes 的 AMDS](windows-itunes-validation.md) 和 [Apple Devices](apple-devices-offline.md) 完成真实 iPhone 最近 100 项、缩略图和高清照片读取。**没有在缺驱动的新 Windows 10 上安装本导出包**，因此作为预发布的驱动备份提供。

## 安装与恢复

1. 完整解压 ZIP，先双击“检查USB驱动包.cmd”；默认入口只检查，不改系统。
2. 仅在 USB 驱动缺失或异常时，右键“安装USB驱动.cmd”并选择“以管理员身份运行”。
3. 安装入口先验证文件，随后调用 `pnputil /add-driver driver\appleusb.inf /install`。Windows 负责匹配设备并选择排名；返回成功不保证选中了此版本，也不代表手机已经信任电脑。
4. 接入、解锁并信任 iPhone，确认设备管理器状态正常，再验证媒体列表、真实缩略图及高清图片读取。

该安装入口要求 Windows 10 1607 / 14393 或更新的 x64 系统；这来自所用 PnPUtil 命令的可用版本，不是所有 Windows 10 组合均已验证的承诺。Apple Devices 应用包另要求 Windows 10 22H2 / 19045，不能用 USB 驱动的要求替代应用要求。

微软文档说明，`/install` 不会强制绑定排名较低的驱动。本助手不卸载、强制降级或自动重启；返回 3010 时由用户保存工作后自行重启。详见 [PnPUtil 命令语法](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax)。

仍需 **Apple Devices 或 iTunes/Apple Mobile Device Support** 提供设备通信服务。包中不含手机配对记录、设备序列号、媒体及 Windows 系统文件；Apple 的 Ethernet 网络共享驱动与相册读取无关，本次未分发。驱动引用的 `usb.inf`、`winusb.inf`、UMDF 框架由目标 Windows 提供。

日志默认位于 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\` 的 `apple-usb-driver-check.log` / `apple-usb-driver-install.log`，各保留 `.1`，目录不可写时回退 TEMP。助手只记录检查结果、退出码以及“已绑定/最新版”的计数，不记录 PnPUtil 可能输出的手机实例 ID。安装失败查看系统 `%WINDIR%\INF\setupapi.dev.log`；系统日志可能含设备标识，分享前需脱敏。其他问题参见 [组件失效恢复方案](windows-itunes-validation.md#组件失效时的恢复方案)。

## 再次导出

在管理员终端确认本机设备的实际 OEM INF 名称后，只导出对应包；其他电脑不一定叫 `oem42.inf`。本次执行的命令是：

```powershell
pnputil /export-driver oem42.inf dist\windows\apple-usb-driver-x64-538.0.0.0\driver
python -m unittest discover -s tests -p test_apple_usb_driver.py -v
```

辅助脚本和清单位于 `packaging/windows/apple-usb-driver/`，原始驱动仅存放于忽略的 `dist/windows/` 和 Release 附件，不提交 Git。驱动更新后应重新核对实际绑定、原始文件、版本和签名，再更新固定哈希；不把不同版本的 SYS/INF 混合。
