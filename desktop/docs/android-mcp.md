# 手机投屏：AI / MCP（macOS / Windows）

Phone Media 内置 MCP 服务，无需另起后台进程。macOS 与 Windows 桌面端均支持，通过同一套配置操作当前选中且正在 **H.264 USB 投屏** 的真实手机。Windows 侧代码门禁已放开并新增系统 OCR helper，但本轮未在 Windows 真机验证。

- Android：需要允许 USB 调试以及 scrcpy 常驻控制就绪。
- iPhone：需要开启「iPhone 投屏控制」，CoreDevice USB 控制已连接（当前要求 iOS 27+ 和设备已准备好开发者镜像），并且能确认内屏为正向竖屏。截图从现有 USB 连接中的 CoreDevice 原始截图服务读取；不使用电脑截屏或剪贴板。MCP 不会自行启动控制、准备镜像或改用蓝牙。Windows 上 iPhone MCP 需要 CoreDevice H.264 投屏会话与 USB 控制可用。
- 旧 MJPEG 通道、HarmonyOS 及未能确认方向的 iPhone 不开放截图、文字识别或手势；Windows 支持 Android MCP，iPhone MCP 需要 CoreDevice H.264 会话与 USB 控制（代码门禁已放开，尚无 Windows 真机验证）。

## 开始与停止

1. 手动选中 Android 或 iPhone，在顶栏打开 USB 投屏；iPhone 等 USB 控制就绪后再调用。
2. 在「设置 → AI / MCP」启用 MCP，点击「复制 MCP 配置」。开关默认关闭，与实验功能开关独立。
3. 将配置导入支持 **Streamable HTTP** 和自定义 `Authorization` 请求头的本机 MCP 客户端。地址是 `http://127.0.0.1:31987/mcp`，请求头为 `Authorization: Bearer <本机令牌>`。复制内容包含令牌，不要粘贴到聊天、日志或共享配置中。
4. 用完在「设置 → AI / MCP」关闭开关。首页和投屏标题栏不显示 MCP 状态或操作按钮。关闭开关会停止本机监听、撤销本次授权并取消未完成的操作；已经在手机上发生的点击无法撤回。已关闭的设置在下次启动时仍为关闭。

从只支持 Android 的旧版升级后，即使旧开关是开启的，新版也要在设置里重新授权并复制新令牌。DSH 中保留原工具名和连接地址，替换 Bearer 即可。

## 三个工具

| 工具 | 参数和结果 |
| --- | --- |
| `phone_screenshot` | 无参数。返回原分辨率 PNG 和 `captureId`、`width`、`height`、`rotation`、`capturedAt`、`expiresInMs`。 |
| `phone_ocr` | 可选 `mode`：`accurate`（默认）或 `fast`。一次完成截图和本机系统 OCR 文字识别（macOS 为 Apple Vision，Windows 为 Windows.Media.Ocr；Windows 需安装简体中文 OCR 语言包），返回截图元数据、`items`（`text`、`confidence`、像素框 `box`、归一化框 `normalized`）和 `elapsedMs`；不返回图片。macOS 固定识别简体中文（zh-Hans）和英文（en-US），Windows 使用系统已安装语言。返回的 `captureId` 仍可继续用于 `phone_interact`，OCR 不消费它。 |
| `phone_interact` | 输入 `captureId`、`action`、`x`、`y`。`action` 支持 `tap`、`long_press`、`swipe`、`drag`，后两者必须提供 `endX` 和 `endY`；可指定 `durationMs`。回执表示手势已发送，是否成功打开目标应再次截图确认。 |

坐标以原始 PNG 左上角为 `(0, 0)`、右下角为 `(width-1, height-1)`，不要直接使用投屏窗口或被客户端缩放后的像素坐标。`phone_ocr` 的 `box` 使用同一套像素坐标，`normalized` 是同样左上角原点的 `0..1` 归一化框（不是 Vision 常见的左下角原点）。

`phone_ocr` 只在本机运行系统 OCR helper（macOS 为 `pmd-ocr`/Apple Vision，Windows 为 `pmd_ocr.ps1`/Windows.Media.Ocr；Windows OCR 不返回逐行置信度，`confidence` 固定 1.0，且依赖系统 OCR 语言包），最多返回 200 个条目、单条文字 2000 字符、结果 JSON 512 KiB；超过上限返回固定中文错误码。识别文字只出现在本次 MCP 响应里，不写日志、不写业务后端；截图和 OCR 仍可能含隐私，接入云端模型前须获得用户授权。首次调用可能因系统加载 Vision 模型明显变慢，之后会恢复。只接受最近一张截图，60 秒内使用，每张最多执行一个动作。切设备、关投屏、手动接管、检测到画面方向变化或 iPhone USB 控制重连后，需要重新截图。iPhone 手势超时后不再发送后续位移，仍尝试释放该次 AI 触点，不主动关闭用户的 USB 控制。关闭或取消时，已在发送的触控报文不能撤回。

示例：先截图，再基于画面识别目标位置（示例坐标不是固定按钮）。

```json
{"captureId":"<截图返回的 ID>","action":"swipe","x":500,"y":1800,"endX":500,"endY":650,"durationMs":400}
```

## 权限与排查

- 只监听本机 IPv4 loopback，拒绝无令牌、浏览器跨源和其他 Host。无设备选择、文件、剪贴板、文本输入或 shell 工具；MCP 调用 OCR helper 时只传入本次截图（macOS 走 stdin；Windows 由主进程写入临时 PNG，识别结束即删除；Windows 启动及每次识别前还会清扫 1 小时前遗留的 `pmd-ocr-*` 临时目录，删除失败只写脱敏日志），不读取其他文件。
- Phone Media 不向业务后端发送截图、OCR 文字或手势；接入的 AI 客户端若使用云模型，可能按其自身策略将截图或 OCR 结果送往云端。测试应使用不含敏感内容的页面。
- 「MCP 已就绪」只表示服务在监听。实际调用仍要求当前手机的投屏和控制通道已就绪。关闭本地「iPhone 投屏控制」也会阻止该 iPhone 的 MCP 请求。若截图失效，等页面滚动或切换稳定后重新截图；不要在结果未知时直接重试点击。
- 本机端口被占用时开关不会显示已开启。退出占用端口的其他实例后再重试，不需要为了连远程客户端把地址对外暴露。

开发回归：`npm run test:mcp`（2026-12-11 实测 24/24）验证实际 HTTP 与 MCP 客户端、三个工具、权限、取消、OCR 输出与错误，并静态断言 Windows PowerShell helper（WinRT OCR、边界框、JSON 与固定错误码）；`python3 -m unittest discover -s desktop/tests -p test_android_mcp.py` 验证截图校验、方向、坐标与触点释放；`python3 -m unittest discover -s desktop/tests -p test_ocr_helper.py` 用生成的英文 PNG 真实调用 macOS 的 `pmd-ocr`（Windows helper 无法在 macOS 执行）。它们不等于真机测试，验收时应在安全页面实际观察截图、OCR、点击和滑动结果，再关闭开关并验证端口不再接受连接。

[Android 只读评估题](android-mcp-evaluation.xml)用于检查 AI 客户端能否正确发现工具和理解图像回包；只在获授权且无敏感数据的测试画面使用，不要将真机画面交给未获授权的云端评估器。

## 验收记录

2026-11-18，在 macOS arm64 接入真实 Xiaomi 14，官方 MCP SDK 客户端列出两个工具，收到 1200×2670 PNG；设置列表滑动、点击打开子页、重复使用截图凭证被拒均有实测。签名后的 0.1.21 试用包复验默认关闭、截图、点击及关停；关停后连接被拒，测试期间未请求业务后端。触点取消、会话切换和旋转覆盖自动化回归，不据此宣称每种场景都通过真机测试。

2026-12-01，iPhone 扩展仅做静态 CR。未运行测试、未接真机、未验证截图服务在不同 iOS/DDI 组合的可用性。

2026-12-11，`phone_ocr` 在安装版 0.1.37 + 真实 vivo V2165A（Android 12，1080×2520 投屏）完成端到端：accurate 冷启动 wall 19,358 ms / helper 18,429 ms / 50 条，热调用 1,441 ms / 597 ms / 46 条，fast 1,018 ms / 190 ms / 13 条；同一 `captureId` 随后 `phone_interact`（tap 1,1）118 ms 返回 `completed:true`。MCP 三个工具通过官方 SDK 测试，helper 另用生成的 1200×500 英文 PNG 实测。首次调用会加载系统 Vision 模型，慢机器可能触发 helper 35 秒 / 工具 45 秒上限；本轮只验证一台 Android，iPhone 投屏 OCR 未真机（设备离线）。证据见 `artifacts/manual-test/ocr-20261211/report.md`。

2026-12-11，Windows iPhone CoreDevice 画面与控制共用同一 helper：`_mcp_ios_session` 在独立控制器未登记时复用 unified control channel；`worker.py` 在 Windows `video_mode` 下允许 `mcp_screenshot`/`mcp_touch`（macOS 仍禁用）。已有离线测试覆盖 unified ready 与 Windows video_mode 分支，但未在 Windows 真机验证。

2026-12-11，Windows 支持只完成代码与静态回归：MCP 平台门禁在 darwin/win32 放开、新增 `desktop/native/windows/pmd_ocr.ps1`（PowerShell 5.1 + Windows.Media.Ocr，缺简体中文语言包返回固定错误码）、主进程用临时 PNG 调用并在 finally 删除、`npm run test:mcp` 增加 Windows 路径/参数与 helper 静态断言。未在 Windows 主机执行 helper，也未验证 Windows 真机截图/OCR/手势；iPhone MCP 仍依赖 Windows CoreDevice H.264 会话与 USB 控制（由其他改动提供）。
