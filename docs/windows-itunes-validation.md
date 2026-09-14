# iPhone 设备支持与 USB 驱动验证

## 2026-09-09 本机验证

本轮按用户要求卸载当前 Windows 用户的 Apple Devices，再验证 Apple 官方安装包内的设备支持组件。宿主为 Windows 11，不能代替故障 Windows 10 电脑的验证。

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

本机仅安装了 Apple 官方安装包内的设备支持组件，没有安装或打开 iTunes 主程序，也没有恢复 Apple Devices。该结果证明本机在没有商店应用时可以完成真实 AFC 相册访问；其他电脑仍需核对服务、驱动绑定和信任授权，不能直接认定其故障已解决。

原始本地记录位于 `dist/windows/validation/apple-itunes-20260909/`，包括安装前驱动清单、MSI 安装日志和不含设备 ID 的通信检查结果；这些文件与安装程序不提交 Git。

## 参考项目的作用与局限

[Apple-Mobile-Drivers-Installer 源码](https://github.com/NelloKudo/Apple-Mobile-Drivers-Installer/blob/main/AppleDrivInstaller.ps1)会从 Apple 下载 iTunes，解压并安装 `AppleMobileDeviceSupport64.msi`，再从微软更新目录安装 Apple USB 和网络共享驱动。该段仅记录旧版验证方案；当前完整包已改用包内 Apple Devices 离线文件和 538 USB 驱动，不再内置或下载 iTunes，也不安装网络共享驱动。

对本项目，相册访问需要设备支持服务、可用的 USB 驱动以及手机信任授权。网络共享驱动不是 AFC 相册读取的必要组件。本机保留已有网络驱动，没有额外重装它。

参考脚本没有检查安装子进程的退出码，也没有显式校验下载文件的签名，因此脚本最后的完成提示不能作为安装成功的证据。当前完整包菜单 2/3 验证并安装 Apple Devices 原始 MSIX/依赖，菜单 4/5 验证并按需安装 USB 驱动；排查时仍应分别核对服务状态、设备识别和 AFC，不能只看应用图标是否存在。

## 无法连接时的排查顺序

1. 连接并解锁 iPhone，确认信任。先确认 Windows 设备管理器出现 Apple/iPhone USB 设备；只显示便携相机不代表 Apple 通信驱动已正常绑定。
2. 检查 `Apple Mobile Device Service`。若停止，按 [Apple 官方 AMDS 排错](https://support.apple.com/zh-cn/102347)将启动类型设为自动并重新启动；这只适用于 iTunes 的传统服务路径，不能用来判断商店 Apple Devices 是否可用。
3. 服务缺失或无法修复时，运行便携包“首次使用.cmd”的菜单 2 检查、菜单 3 安装 Apple Devices；它会验证原始 MSIX/依赖的哈希和签名。不要将历史 iTunes MSI 剥离后作为第三方组件分发。
4. 检查设备管理器的驱动状态与版本。USB 绑定异常时先选择菜单 4 校验，确实需要时再选择菜单 5；不要因为参考脚本使用旧版本，就卸载或强制覆盖已经正常工作的较新版本。
5. 运行便携包中的“检查依赖.cmd”，查看 `idevice_id` 是否发现设备。工具退出码为 0 且数量为 0，只表示枚举命令执行完成，不能证明驱动、信任或 AFC 正常。
6. 出现设备后，再在应用中检查真实相册读取。安装提示需要重启时，由用户保存工作后重启；诊断流程不自动重启电脑。

请保留故障电脑的 Windows 版本、iTunes 来源与版本、AMDS 服务状态、USB 驱动版本及应用启动日志。日志和反馈无需包含完整手机 ID、设备名称或媒体文件名。

## 组件失效时的恢复方案

以下是故障电脑的按需恢复步骤，不是开机自动执行的修复脚本。每完成一项就重新连接并验证；恢复后停止继续卸载或重装。本轮真机验证覆盖的是前文记录的环境，未逐项制造下列故障。

| 现象 | 先检查 | 对应方案 |
| --- | --- | --- |
| 已装 iTunes，却没有设备支持服务 | 是否使用商店版 iTunes、是否安装 Apple Mobile Device Support | A：补齐设备支持组件 |
| 服务存在但已停止，或启动后再次停止 | 启动类型、Windows 服务错误、安全软件拦截记录 | B：恢复服务 |
| 设备管理器有黄色叹号、未知 USB 设备或错误驱动 | 数据线、端口、设备状态与当前绑定驱动 | C：恢复 USB 驱动 |
| 更新驱动前能用，更新后失效 | 驱动版本和更新时间是否对应故障发生时间 | D：回退最近驱动变更 |
| USB 可见，但一直要求信任或 AFC 打不开 | 手机是否解锁，是否误点“不信任” | E：恢复信任授权 |
| 服务和 USB 都正常，只有本应用读取失败 | 是否完整解压、启动日志、是否多个应用实例同时运行 | F：排查应用读取链路 |
| 安装失败、要求重启或无管理员权限 | 安装错误信息、签名、系统安装策略 | G：处理安装失败 |

### A. 设备支持组件缺失或损坏

在使用桌面版 iTunes 或独立 AMDS 的电脑上，运行以下只读检查：

```powershell
Get-Service -Name 'Apple Mobile Device Service' -ErrorAction SilentlyContinue |
    Select-Object Name, Status, StartType
```

没有输出时，先区分安装来源：商店 Apple Devices 不一定使用传统服务；商店版 iTunes 还应检查任务管理器“启动应用”中的 **iTunes Mobile Device Helper** 是否启用，不能只凭服务缺失判定组件损坏。Apple 对商店版 iTunes 的说明见[信任授权排错](https://support.apple.com/zh-cn/109054)。

确认使用传统 AMDS 后，在 Windows“已安装的应用”或“程序和功能”中找到 **Apple Mobile Device Support**，优先使用其“修复”入口（如有）；如需改用当前离线方案，先安装包内 Apple Devices（菜单 2/3），再重新验证。历史 iTunes/AMDS 验证结果仅供排查参考。

验收：服务存在并运行，重新连接手机后能被枚举，最后由应用读取真实媒体。不要仅凭“安装完成”提示验收。

### B. 设备支持服务停止或反复失效

先关闭本应用和 iTunes、拔下 iPhone。按 `Win+R`，输入 `services.msc`，找到 **Apple Mobile Device Service**，将启动类型设为“自动”，停止后重新启动。完成后保存工作并重启电脑，再接入手机。这是 [Apple 官方 AMDS 恢复流程](https://support.apple.com/zh-cn/102347)。

熟悉 PowerShell 的用户也可在管理员窗口执行以下服务恢复命令；这些命令会中断正在进行的 Apple 设备连接：

```powershell
$appleService = Get-Service -Name 'Apple Mobile Device Service' -ErrorAction Stop
Set-Service -Name $appleService.Name -StartupType Automatic -ErrorAction Stop
if ($appleService.Status -eq 'Running') {
    Restart-Service -Name $appleService.Name -ErrorAction Stop
} else {
    Start-Service -Name $appleService.Name -ErrorAction Stop
}
Get-Service -Name $appleService.Name | Select-Object Name, Status, StartType
```

默认本机通信端口可作辅助检查：

```powershell
Test-NetConnection -ComputerName 127.0.0.1 -Port 27015 -InformationLevel Quiet
```

返回 `True` 仅表示端口可连接，不能证明监听者一定是 Apple 服务，更不能证明手机已信任或 AFC 可读；使用自定义 usbmux 地址的环境需检查其实际地址。

若服务启动失败或很快停止，记录服务错误码，在事件查看器“Windows 日志 → 系统”查看对应时间的 Service Control Manager 事件，并检查安全软件拦截记录。按 A 修复组件；有企业策略拦截时交由管理员处理，不通过反复重启服务掩盖错误，也不把关闭全部安全防护作为修复方案。

### C. USB 驱动缺失、绑定错误或设备状态异常

1. 先换一条支持数据传输的线，直接连接电脑 USB 口，再换端口验证；充电正常不能证明数据线正常。参见 [Apple 连接排错](https://support.apple.com/zh-cn/108643)。
2. 打开设备管理器，找到接入手机后出现的 Apple/iPhone 设备，查看“常规”中的设备状态与错误码，以及“驱动程序”中的提供商、版本。不要仅根据黄色叹号就认定应重装 AMDS。
3. 优先通过 Windows Update 或设备管理器更新驱动；没有匹配驱动时可先检查菜单 4，再使用菜单 5 的包内 538 驱动。保留整个驱动目录中的 INF、CAT、SYS 和 DLL，不单独复制一个 SYS。
4. 若已安装驱动但设备绑定异常，可仅对确认属于这台 iPhone 的设备执行“卸载设备”，首次不勾选删除驱动程序包，然后重新连接、扫描硬件改动，必要时重启。不要卸载 USB 主控制器或批量删除其他设备的驱动。

上述更新和重新安装操作见[微软设备管理器驱动说明](https://support.microsoft.com/en-us/windows/update-drivers-through-device-manager-in-windows-ec62f46c-ff14-c91d-eead-d7126dc1f7b6)。

高级用户在确认来源、系统架构和硬件匹配后，可在管理员 PowerShell 中安装已完整解压的驱动。下面的 `C:\AppleUsbDriver` 是示例目录，必须替换为实际路径：

```powershell
Get-AuthenticodeSignature -LiteralPath 'C:\AppleUsbDriver\appleusb.cat' |
    Select-Object Status, @{Name='Signer'; Expression={$_.SignerCertificate.Subject}}
# 确认 CAT 签名有效且来源可信后，再执行安装；Windows 还会检查目录内文件匹配。
pnputil.exe /add-driver 'C:\AppleUsbDriver\AppleUsb.inf' /install
```

CAT 签名有效不能单独证明驱动适合当前硬件。`pnputil` 成功加入驱动仓库，也不等于设备已经选用该驱动；`/install` 不会强制覆盖排名更高的驱动。返回 `259` 时，表示没有当前匹配的设备，或设备已经使用更优驱动；重新插拔后再检查实际绑定和状态，不应把它当作安装包损坏。部分新版 Windows 会在已报告“设备已绑定”或“设备为最新版”后，对另一设备返回 `87`；助手只在至少确认一项这类状态时将该次操作标记为“部分完成”，不记录手机实例 ID，仍需通过真实媒体读取验收。参见[微软 PnPUtil 参数说明](https://learn.microsoft.com/en-us/windows-hardware/drivers/devtest/pnputil-command-syntax)和[返回值说明](https://learn.microsoft.com/zh-cn/windows-hardware/drivers/devtest/pnputil-return-values)。

参考项目的 486.0.0.0 并非应强制使用的版本；本机实际使用 538.0.0.0。网络共享驱动不作为相册读取失败的优先修复目标。

### D. 驱动更新后失效

如果故障紧随驱动更新出现，在对应 Apple USB 设备的“属性 → 驱动程序”中检查“回退驱动程序”是否可用，回退后重新连接并验证。按钮不可用时，先记录当前版本和错误信息，再按 C 使用已知兼容的官方驱动恢复；不要直接清空驱动仓库。回退操作参见[微软驱动恢复说明](https://support.microsoft.com/en-us/windows/update-drivers-through-device-manager-in-windows-ec62f46c-ff14-c91d-eead-d7126dc1f7b6)。

若更新前后都无法连接，不能仅凭驱动日期较新就认定更新导致故障，应继续区分服务、线材和信任问题。

### E. 信任授权失效或 AFC 服务无法启动

先解锁 iPhone，重新插线；iTunes 如显示“继续”，先完成电脑端提示，再在手机上确认信任。若误点“不信任”、提示不再出现或反复无效，可按 Apple 说明进入“设置 → 通用 → 传输或还原 iPhone → 还原 → 还原位置与隐私”，然后重新连接并授权。

这会重置受信任电脑及相关隐私授权，其他应用可能需要重新申请权限；选择的是“还原位置与隐私”，不是“抹掉所有内容和设置”。具体步骤见 [Apple 信任设置说明](https://support.apple.com/zh-cn/109054)。不将批量删除电脑配对记录或还原手机作为常规自动操作。

验收分两步：先让 USB 枚举发现设备，再让本应用读取真实相册。前一步成功不代表后一步成功。

### F. 服务和驱动正常，但应用读取失败

关闭重复运行的本应用实例，完整解压当前便携包，运行“检查依赖.cmd”；DLL 或启动入口检查失败时优先重新解压完整包。启动异常查看 `launcher.log`、`startup.log` 和 `bootstrap-stderr.log`，默认目录为 `%LOCALAPPDATA%\PhoneMediaDesktop\Logs\`，不可写时使用 `%TEMP%\PhoneMediaDesktop\Logs\`。

若依赖检查通过、手机可见，而应用仍提示 AFC 失败，先按 E 检查信任；仍失败时记录错误发生时间和界面提示，提供诊断日志继续定位，不循环卸载驱动。只有读取到真实媒体且缩略图、高清图片能打开，才可确认相册链路恢复。无需发送媒体文件、完整手机 ID 或系统完整诊断包。

### G. 安装失败、等待重启或没有管理员权限

核验官方安装文件签名，记录失败步骤及安装器错误信息。若提示另一个安装正在运行，先等待其结束；若要求重启，保存工作后由用户重启，再重新检查服务与设备。没有管理员权限或被组织策略阻止时，请管理员安装对应组件。

安装器退出码和系统重启提示必须一起检查；通用“安装失败”不能直接归因于 USB 驱动。不要删除系统安装缓存、关闭驱动签名验证或自动重启电脑。安装恢复后从 A/B 的服务检查开始，最终仍以真实相册读取验收。
