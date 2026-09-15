# Windows WPD 媒体通道

> **状态：已实现并真机验证，但刻意未启用——这是验证产物，不是已交付的功能。**
>
> 默认情况下这条通道不会生效：读取媒体需要 SYSTEM 身份，而 `WPD_SYSTEM_HELPER`
> 默认关闭。只有显式设置该环境变量并具备管理员权限时才会启用。之所以停在
> "验证通过但不开启"，是因为启用它意味着要在用户机器上注册系统级组件，而当前
> 实现的提权方式还有未解决的本地提权面（见下文"交付前必须解决的已知限制"）。
>
> 换句话说：**Windows 用户当前拿到的仍然是 AFC 一条通道**。这份文档记录的是
> "这条路走得通、代价是多少"的确定结论，供将来决定是否启用时参考。

Windows 上读取 iPhone 相册的第二条通道，作为 `libimobiledevice`/AFC 之外的后备。
macOS 完全不受影响，仍走 `afc_backend.py`。

## 这条通道解决什么

macOS 上 iPhone 相册走 `libimobiledevice` 的 AFC/DCIM，已通过真机验证。在目标
Windows 机器上，AFC 这条路枚举不到设备，`Netaapl` 驱动也处于 Disabled / 代码 32。
Windows 自带的 **Windows Portable Devices（WPD）** 接口能枚举到同一台 iPhone，
因此作为第二条通道接入。

WPD 是 Windows 上访问便携设备的系统接口，本身属于系统组件，不需要安装手机 App，
也不需要额外驱动——Apple USB 驱动提供设备节点，WPD 在其上暴露相册对象。

## 核心约束：只有 SYSTEM 能读到媒体

这是实测结论，不是猜测，也是这条通道当前所有设计取舍的来源。在本机（Windows 11
26200，`EnableLUA = 0`）上：

| 操作 | 当前登录身份 | SYSTEM |
| --- | --- | --- |
| `GetDevices` 枚举设备 | ✅ 成功 | ✅ 成功 |
| `IPortableDevice::Open`（带访问位） | ❌ `E_ACCESSDENIED` | ✅ 成功 |
| `EnumObjects` / 读媒体 | ❌ 拒绝 | ✅ 成功 |

补充事实：

- 设备节点本身**没有**被 DACL 挡住；被拒的是 `Open`。
- 用 `DESIRED_ACCESS = 0` 能打开一个无权限句柄，但它的第一次 `EnumObjects` 同样
  失败——**对 SYSTEM 也失败**。所以这不是一条可用的绕行路径。
- `RemovableStorageDevices` 策略在包括 WPD GUID 在内的设备接口上设了
  `Deny_Write = 1`，由 `WpdUpFltr` 强制执行；没有 `Deny_Read` / `Deny_All`。
- SSH 会话的令牌是网络登录令牌，含 `S-1-5-2` 但没有 `S-1-5-4`。这与设备节点
  权限是两回事，排查时不要把两者混为一谈。

**结论：普通身份下枚举设备可用，读取媒体必须提权。** 因此 `list` / `read` /
`thumbnail` 会以 `access_denied`（退出码 4）快速失败，而不是挂起——这是设计如此。

## 架构

```
app.py  WpdMediaProvider（BoundedDiskCacheMediaProvider 子类）
          │
wpd_backend.py  WpdHelper（客户端）/ SystemTaskRunner（提权）
          │
native/windows/WpdHelper.cs → bin/wpd/wpd-helper.exe（独立进程）
          │
      WPD COM API → Apple iPhone
```

助手做成**独立进程**而不是进程内 COM 调用，原因有两条：媒体访问需要 SYSTEM 身份，
隔离到独立进程后主程序不必整体提权；同时这与项目已有的 adb / hdc 外部命令惯例一致。

`WpdMediaProvider` 只在 Windows 上、且 `libimobiledevice` 一台设备都没看到时才接入。
AFC 能看见设备时仍然优先走 AFC。

### 关键实现细节

- **对象 ID 不稳定**：WPD 的 object id 是会话范围的。缓存指纹以 `item.id` 为键，
  所以 `_item_id` 优先用 `WPD_OBJECT_PERSISTENT_UNIQUE_ID`，取不到才退回 object id。
- **每个对象暴露两个资源**（原图 + 小 JPEG 缩略图，magic `ffd8ffe0`）。选择依据是
  **按字节数与 `WPD_OBJECT_SIZE` 比对**，而不是猜 `WPD_RESOURCE_ATTRIBUTE_*`
  属性键。
- **日期用冒号**：`2026/09/02:15:06:04.000`，需要
  `TryParseExact("yyyy/MM/dd:HH:mm:ss.fff")`。
- **iOS 26 没有 `DCIM` 节点**：DCIM 是可选的中间层，存储根目录是回退路径。实测
  `media_root_is_dcim=False`，回退路径工作正常。
- **相册返回顺序是任意的**，不能按"前 N 个就是最新的"截断。

## 构建

不依赖 Visual Studio，也不依赖 Windows SDK，只用系统自带工具链：

1. `csc.exe`（`%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\`）编译源码里内联的
   类型库导入器；
2. 用 `LoadTypeLibEx` + `ITypeLibImporterNotifySink` + `TypeLibConverter` 从系统自带的
   `portabledeviceapi.dll` 现场生成 `Interop.PortableDeviceApiLib.dll`（相当于内联的
   `tlbimp.exe`）；
3. 再编译 `WpdHelper.cs`，链接上一步的互操作程序集。

```powershell
scripts\build_windows_wpd_helper.ps1 -OutputDirectory bin\wpd
```

输出刻意放在 `bin\wpd\` 子目录：`windows_build_helpers.verify()` 会 glob `bin\*.dll`
并逐个用 `ctypes.CDLL` 加载，而互操作程序集是**托管**程序集，放在 `bin\` 下会让构建
校验以"不是有效的 Win32 应用程序"失败。

`build_windows_portable.ps1` 会自动调用这个脚本。

### 两个构建期坑

- 类型库转换器会对无法封送的参数（例如 `IPortableDeviceValues.GetBufferValue`）以及
  OLE 自动化的一堆 `tagCA*` 结构体发出 `NOTIF_CONVERTWARNING`。这些是**告警不是错误**，
  但它走 stderr，而 PowerShell 5.1 会把原生命令的 stderr 包装成 `NativeCommandError`，
  在 `$ErrorActionPreference = 'Stop'` 下直接变成终止错误。构建脚本里的 `Invoke-Tool`
  统一把 stderr 并入输出流并在调用期间把 `ErrorActionPreference` 放回 `Continue`，
  以真实退出码判定成败。
- COM 互操作里 `LPWSTR* + size_is(count)` 会被类型库导入器折叠成 `out String`。必须
  手工声明为
  `[In, Out, MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr, SizeParamIndex = N)] string[]`
  并配合 `ref uint` 计数。声明错误会导致 `mscorlib.ni.dll` 里
  `0xC0000005` 访问冲突。

## 输出约定

助手在 **stdout 上只输出一个 JSON 对象**，其余一律走 stderr。退出码：

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 2 | 没有设备 |
| 3 | 设备上没有媒体 |
| 4 | 拒绝访问（需要 SYSTEM） |
| 5 | 找不到对象 |
| 6 | 读取失败 |
| 64 | 用法错误 |
| 70 | 内部错误 |

`wpd_backend.py` 把 `ok:false` 里的 `code` 映射成 `WpdAccessDeniedError` /
`WpdDeviceUnavailableError` 等异常，并贴回对应退出码。

## 提权：`WPD_SYSTEM_HELPER`

**默认关闭，且经确认暂时保持关闭。** 设置 `WPD_SYSTEM_HELPER=1` 后，`SystemTaskRunner` 会用一次性 SYSTEM
计划任务运行助手：写入暂存 `.cmd` → `schtasks /create ... /ru SYSTEM` → `/run` →
轮询结果 → `/delete`。每次调用都注册并注销，不在系统里留下常驻任务。

- 需要管理员权限。
- 失败时退回当前身份，让错误码说话，不静默假装成功。
- **设备枚举不走这条路**：`devices` 在任何身份下都能成功，而发现设备是每几秒一次的
  轮询动作，不能每次都付一遍计划任务的注册开销。所以 `_invoke_devices` 直接
  `subprocess.run`。

实测单次调用开销：完整一轮（建任务 → 12 个相册扫描 → 6 张缩略图 → 读一个对象 →
删任务）约 **5.5 秒**，其中计划任务本身的开销约 **1.6 秒**。因此应用侧应当批量调用
——一次 `list_media` 连缩略图一起取回，而不是每张图起一个进程。

### ⚠️ 交付前必须解决的已知限制

暂存目录在**用户可写的 TEMP** 下（`%TEMP%\iphone-media-desktop\wpd-helper`），而
SYSTEM 会执行该目录中的 `.cmd`。这构成本地权限提升面。正式方案应改为常驻服务，
或在安装时注册固定路径（不可被普通用户改写）的计划任务。当前的实现只适合受控的
验证环境。

## 性能实测

iPhone，12 个相册、5236 个媒体对象：

| 操作 | 耗时 |
| --- | --- |
| `devices` | 51 ms |
| `list --limit 300`（应用真实用量） | 约 1.4 s |
| `list --limit 40` + 12 张缩略图 | 约 5.9 s |
| read PNG 513,830 B | 107 ms |
| read MP4 48,653,277 B | 约 1.5 s（≈32 MB/s） |
| `resources` | 73 ms |
| `thumbnail` 单张 | 约 1.5 s（含一次完整调用开销） |

耗时主要在缩略图上，不在枚举上。

## 验证覆盖

已在本机 Windows + 真实 iPhone 上验证：

- 构建通过，`version` 自检通过；
- 当前身份：`devices` 成功，`list` 以 `access_denied`（rc=4）在约 90 ms 内失败；
- SYSTEM 身份：`list` 返回 12 个相册 / 5236 项，20/20 带 `persistent_id`，缩略图
  全部为有效 JPEG；
- `read` 图片与视频，字节数与 `WPD_OBJECT_SIZE` 一致，`is_original=true`；
- `resources` 返回 2 个资源，`read` 选中 index 0（原图）；
- Python 客户端：异常映射、ISO 日期解析、SYSTEM 计划任务路径、真实退出码；
- 清理后计划任务残留 0、暂存文件 0；
- macOS 回归：`python3 app.py --smoke-test` 通过，AFC 路径未改动。

**尚未验证**（不要当成已通过）：

- Windows 便携包端到端启动后的真机读取（本轮验的是助手与 Python 客户端，不是打包产物）；
- 多台设备同时连接时的选择；
- 真实用户 GUI 交互下的表现，以及配对/信任弹窗场景；
- 非 SYSTEM 的普通管理员在**其他**权限配置下能否读取（本机 `EnableLUA = 0`，
  没有过滤令牌，所以"非提权管理员"这一档从未被实际测量过）；
- 常驻服务形态的提权方案。
