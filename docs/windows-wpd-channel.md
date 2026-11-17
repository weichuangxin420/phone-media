# Windows WPD 媒体通道

> **状态：已启用，真机验证通过。**
>
> Windows 上读取媒体需要 SYSTEM 身份，所以应用会在首次打开相册时注册一个
> **固定路径**的 SYSTEM 计划任务（`PhoneMediaDesktopWpdHelper`）。注册需要管理员
> 权限；注册不了就退回当前身份，并把原因写进设备详情交给界面显示，不静默失败。
> 设置 `WPD_SYSTEM_HELPER=0` 可以显式关掉这条路径。
>
> SYSTEM 侧执行的永远是安装目录里同一个 `wpd-bridge.exe`，它不接受调用方拼出来
> 的命令行，只读一个请求文件，而请求文件能表达的只是 `wpd-helper.exe` 的参数。
> **残余风险依然存在**：计划任务指向安装目录，能改写安装目录的非管理员用户可以
> 替换这个二进制。这是权衡后明确接受的，不是遗漏，详见"提权"一节。

Windows 上读取 iPhone 相册的通道。macOS 完全不受影响，仍走 `afc_backend.py`。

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
          ├─ WpdHelper（客户端，普通身份）→ bin/wpd/wpd-helper.exe
          │        用于 devices 这类不需要提权的调用
          │
          └─ BridgeTaskRunner（提权）
               │  写 request.txt（token + 参数向量）
               ▼
          PhoneMediaDesktopWpdHelper（SYSTEM 计划任务）
               │  只指向固定路径的 bin/wpd/wpd-bridge.exe
               ▼
          wpd-bridge.exe 读请求文件 → 校验 → 起 wpd-helper.exe
               │  写 out-<token>.json / err-<token>.txt / code-<token>.txt
               ▼
          WPD COM API → Apple iPhone
```

助手做成**独立进程**而不是进程内 COM 调用，原因有两条：媒体访问需要 SYSTEM 身份，
隔离到独立进程后主程序不必整体提权；同时这与项目已有的 adb / hdc 外部命令惯例一致。

中间再夹一层 `wpd-bridge.exe` 的原因见"提权"一节：计划任务的命令行里不能有任何
随调用变化的东西，否则 SYSTEM 执行的就成了调用方写出来的内容。

`WpdMediaProvider` 只在 Windows 上接入。桌面端（Electron）在 Windows 建好 Provider 后默认把 iPhone 通道设为 `WPD`，因此即使 `libimobiledevice` 能看到设备也优先 WPD；设置页「iPhone 连接通道」可以切回 `AFC`。为避免把 U 盘、共享盘这类 WPD 设备当成 iPhone，`WPD` 模式只有在枚举结果里认出 Apple 设备（名称 / 描述 / 厂商含 apple / iphone / ipad）时才使用 WPD，否则回落到 AFC。`afc` 模式先走 AFC，AFC 为空时再尝试 WPD；`auto`（Tk 主应用与未设置偏好的路径）保持历史行为：AFC 能看见设备时优先 AFC，看不到才接 WPD。macOS 不涉及这条分支。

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

启动器 `wpd-bridge.exe` 自己另有一套退出码，含义与助手的不同：

| 码 | 含义 |
| --- | --- |
| 0 | 成功（应答文件里带着助手的真实退出码） |
| 64 | 用法错误（没带 `--request`） |
| 65 | 请求文件不可读或格式不合法 |
| 66 | 请求指向被禁止的目标（`forbidden_target`） |
| 67 | 助手在 300 s 内没跑完 |
| 70 | 内部错误 |

它成功时**不把助手的退出码当成自己的**：助手非 0 的退出码会原样写进
`code-<token>.txt` 交给客户端判断，启动器本身返回 0。

## 提权：固定路径的 SYSTEM 计划任务

首次打开相册时，`system_channel_status()` 会看那条计划任务有没有按当前安装路径注册
好；没有就注册一次（`schtasks /create /ru SYSTEM`，需要管理员权限）。注册结果在本
进程内缓存，之后每次调用只读一次任务 XML 做比对，不再重复注册。设置
`WPD_SYSTEM_HELPER=0` 可以整条关掉。

单次调用的往返：

1. 客户端把 `token + 参数向量`写进 bridge 目录的 `request.txt`；
2. `schtasks /run`；
3. `wpd-bridge.exe` 读走请求文件并**立即删除**（不可重放），再起 `wpd-helper.exe`；
4. 助手结束后写 `out-<token>.json` / `err-<token>.txt` / `code-<token>.txt`，退出码
   文件**最后写**，它的出现就是完成信号；
5. 客户端读走三个文件，然后在 `finally` 里把四个文件都删干净。

为什么中间要夹一层 `wpd-bridge.exe`：早先的做法是把一个现写的 `.cmd` 放进用户可写
的 TEMP，让 SYSTEM 去执行它——那等于"能写 TEMP 的人就能以 SYSTEM 执行任意代码"。
现在计划任务只指向一个固定二进制，SYSTEM 侧执行的永远是它；请求文件最多只能要求
用自选的参数去跑 `wpd-helper.exe`，而这条路被三层限制收窄：

- 请求里的 `argv[0]` 必须是 `wpd-helper.exe`，指向别的可执行文件直接拒绝；
- `--out` / `--thumb-dir` 落在 Windows、Program Files、ProgramData、System 目录或
  盘符根时拒绝（退出码 66）；其余位置放行，因为导出目录是用户自己选的，可能在
  任何地方；
- 参数里不允许出现控制字符。

失败一律写成结构化响应（`ok:false` + `code`），不静默。

**残余风险（明确接受，不是遗漏）**：计划任务指向安装目录。如果安装目录对非管理员
可写，这样的用户就能替换 `wpd-bridge.exe`，并在任务下次运行时拿到 SYSTEM 权限。
把启动器放到 `ProgramData` 这类仅管理员可写的位置可以关掉这个口子，权衡后没有采用。
相比旧方案仍是净改善：旧方案不需要对安装目录有任何写权限就能利用。

- 需要管理员权限；注册不了就退回当前身份，并把原因交给界面显示，不静默假装成功。
- **设备枚举不走这条路**：`devices` 在任何身份下都能成功，而发现设备是每几秒一次的
  轮询动作，不能每次都付一遍计划任务的开销。所以 `_invoke_devices` 直接
  `subprocess.run`。
- 应用退出**不会**注销这个任务：它按安装路径固定注册，下次启动直接复用。想清掉就
  `schtasks /delete /tn PhoneMediaDesktopWpdHelper /f`。

实测单次调用开销：完整一轮（建任务 → 12 个相册扫描 → 6 张缩略图 → 读一个对象 →
删任务）约 **5.5 秒**，其中计划任务本身的开销约 **1.6 秒**。因此应用侧应当批量调用
——一次 `list_media` 连缩略图一起取回，而不是每张图起一个进程。

## 性能实测

助手层，iPhone，12 个相册：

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

经过完整提权链路的应用层实测（普通用户身份、由应用自己注册任务）：

| 操作 | 耗时 | 结果 |
| --- | --- | --- |
| `list_media`（300 项，含 48 张缩略图一起取回） | 8.5 s | 253 图 / 47 视频，300/300 有 `persistent_id` 和日期 |
| `ensure_thumbnails` | 14 ms | 48/48 命中，缩略图都已在 `list_media` 时落盘 |
| `thumbnail()` 240×160 | 0–14 ms | 图片、视频都是 RGB 240×160 |
| `preview_file` 原图 6,369,601 B | 468 ms | 字节数与设备声明一致，1206×2622 |
| `download` 1 项 | — | 0 错误 |

`list_media` 这 8.5 s 里包含一次计划任务往返和 48 张缩略图的取回；紧跟其后的
`ensure_thumbnails` 因此是 0 级耗时。**这句是设计意图，不是巧合**：一次调用批量取回，
不要每张图起一个进程。

## 验证覆盖

已在本机 Windows + 真实 iPhone 上验证：

- 构建通过，`version` 自检通过；
- 当前身份：`devices` 成功，`list` 以 `access_denied`（rc=4）在约 90 ms 内失败；
- SYSTEM 身份：`list` 返回 12 个相册，20/20 带 `persistent_id`，缩略图全部为有效
  JPEG；
- `read` 图片与视频，字节数与 `WPD_OBJECT_SIZE` 一致，`is_original=true`；
- `resources` 返回 2 个资源，`read` 选中 index 0（原图）；
- Python 客户端：异常映射、ISO 日期解析、真实退出码；
- **固定路径启动器**（`wpd-bridge.exe`）：`argv[0]` 校验生效、越界 `--out` 被拒
  （rc=66 且目标文件确实没被创建）、请求文件被读走后不再存在、响应文件不残留；
- **首次运行自动注册**：以普通用户身份、先删掉计划任务，再跑 provider 层——应用
  自己把任务注册了出来，全程 `system_channel_status()` 为可用，`list_media` 返回
  300 项（253 图 / 47 视频），48/48 缩略图能被 PIL 解码，原图 `preview_file`、
  `download` 全部通过，`failures=[]`；
- **路径含空格**：把启动器和 bridge 目录都换成带空格的路径再跑一遍，同样全绿——
  `schtasks /tr` 里的引号在存储后是保留的；
- 清理后计划任务残留 0、暂存文件 0；
- **应用自己的选择逻辑**：`build_provider()` → `AutoMediaProvider` 自行挑到
  `WpdMediaProvider`（设备详情「USB · WPD 媒体通道」），300 项的 id 前缀全是 `wpd:`，
  缩略图 240×160 RGB；
- **界面展示**：用户在桌面上实际运行，相册与缩略图显示正常；
- macOS 回归：`python3 app.py --smoke-test` 通过，AFC 路径未改动。

**尚未验证**（不要当成已通过）：

- Windows 便携包端到端启动后的真机读取——桌面那轮用的是 0.6.9 的运行时加上当前
  源码，外加一个只为绕开该旧包 `pi_heif` 安装位置问题的临时启动垫片，不是打包产物
  跑出来的；
- 配对/信任弹窗等交互场景；
- 多台设备同时连接时的选择；
- 非 SYSTEM 的普通管理员在**其他**权限配置下能否读取（本机 `EnableLUA = 0`，
  没有过滤令牌，所以"非提权管理员"这一档从未被实际测量过）；
- 设备上报的对象总数在会话之间会变（实测见过 5236 与 2612 两个值，相册数都是 12）。
  原因未定，见下一节。

## 已知问题

### 对象总数在会话之间会变

同一台手机、同一个驱动栈，WPD 报出来的媒体对象总数出现过 5236 和 2612 两个值，
相册数始终是 12；2612 这个值在连续四次轮询里稳定。两种可能：

1. 用户确实删了媒体；
2. 手机锁屏时 iOS 对对象树做了裁剪。

**如果是第 2 种，这是一个正确性问题**：应用会把不完整的库当成完整的缓存下来，用户
看到的相册会缺项，而且不会自愈。下一次枚举前需要能区分"设备真的少了东西"和"这次
只看见一部分"。在拿到证据之前不做猜测性修补。

### 冷启动第一次枚举很慢

首次枚举实测 146 s，而界面的刷新间隔是 3 s。慢的是冷启动那一次（驱动栈 + 对象树
预热），之后是秒级。待定：把首次枚举放到后台并让界面显示"正在读取手机…"，而不是
按固定间隔反复发起。
