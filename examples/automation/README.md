# 自动化脚本示例

本目录存放“自动化脚本”功能的示例脚本。应用会通过环境变量把当前选中的目标设备告诉脚本，脚本可以使用真实的 adb 或 libimobiledevice 命令操作自己的设备。

桌面端（`desktop/`）控制台只从本目录（安装版为应用包内的 `examples/automation/`）读取脚本列表，并在启动时再次校验路径位于该目录内；Tk 主应用仍可按绝对路径选择脚本。


## 在应用中使用

1. 用 USB 连接并授权一台 Android 或 iPhone；Windows 上通过 WPD 通道显示的 iPhone，以及 HarmonyOS 设备，不提供脚本执行。
2. 在设备列表中选中目标设备。
3. 点击主窗口顶栏或投屏窗口右侧 Dock 底部的“自动化脚本”按钮，在控制台面板/窗口的“选择脚本”下拉列表中选择本目录里的 `device_info.py`，然后点“运行”（投屏窗口存在时面板嵌入投屏窗口右侧；无投屏时为独立控制台窗口）。桌面端不再弹出系统原生文件选择框；列表只显示本目录顶层、当前平台后缀的普通文件（忽略以 `.` 开头的隐藏文件、子目录与符号链接，按文件名排序、最多 200 项，可点“刷新/重试”重新读取）。
4. 应用会用自带的 Python 解释器运行脚本，工作目录是脚本所在目录，并以流式方式显示输出；运行开始时目标设备已固定，中途切换设备不会改变本次运行的环境变量。
5. 需要提前结束时点“停止”，应用会终止脚本及其子进程。

桌面端脚本选择器状态：列表不可用显示「脚本列表不可用」，读取中显示「正在读取脚本列表…」，读取失败显示「脚本列表读取失败」并提供「重试」，目录为空显示「暂无可选脚本」，当前选择不在列表时显示「当前脚本不在预设列表中」。列表不可用、加载中、错误、空列表或运行/停止/忙碌时选择框禁用；刷新按钮在加载中隐藏，运行/停止/忙碌时禁用。

## 应用内运行验证（2026-10-23）

在 macOS 27.0.1 + 真实 Android 设备（Xiaomi 23127PN0CC，Android 16 / SDK 36）上，用本目录的 `verify_real_device.py` 通过真实 Tk 界面完成端到端验证：

```bash
python3 examples/automation/verify_real_device.py
```

脚本会真实打开应用与自动化控制台，共 42 项检查全部通过（约 8 秒）：

- 在控制台运行 `device_info.py`，状态“完成 · 退出码 0”，输出流式出现，型号 / Android 版本 / SDK 与独立 `adb shell getprop` 一致；
- 环境变量按“在终端手动运行”一节的约定注入，工作目录为脚本目录，解释器为应用解释器；
- 运行带子进程的脚本时点“停止”，状态变为“已停止”，根进程与子进程都退出且 `pgrep` 无残留，停止后可再次运行；
- 运行中关闭控制台（确认停止）或关闭应用，脚本都会被停止且无残留；
- 900+ 行输出后界面只保留 407 行并出现“已省略 502 行输出”，超过 4000 字符的单行被截断为 4000 字符加省略号；
- 尚未发现设备时“运行/停止”禁用、设备提示与后缀提示正确；无可用设备时的控件禁用状态同时由 `python3 app.py --smoke-test` 覆盖。

未验证：iPhone 真机（当前 `idevice_id -l` 为空）、Windows 主机与便携包。脚本使用的临时探测脚本会自动删除，结构化内存日志写入临时目录，不写用户正式日志。

## 在终端手动运行

应用注入的环境变量如下，手动运行时需要自己设置：

- 通用：`PHONE_DEVICE_PLATFORM`（`android` 或 `ios`）、`PHONE_DEVICE_ID`、`PHONE_DEVICE_NAME`、`PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`
- Android：`PHONE_DEVICE_SERIAL`、`ANDROID_SERIAL`
- iPhone：`PHONE_DEVICE_UDID`、`UDID`

macOS / Linux 终端（把尖括号里的值换成 `adb devices -l` 或 `idevice_id -l` 的真实结果）：

```bash
cd examples/automation
PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 device_info.py
```

```bash
PHONE_DEVICE_PLATFORM=ios \
PHONE_DEVICE_ID=<UDID> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_UDID=<UDID> \
UDID=<UDID> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 device_info.py
```

Windows PowerShell：

```powershell
cd examples\automation
$env:PHONE_DEVICE_PLATFORM = "android"
$env:PHONE_DEVICE_ID = "<SERIAL>"
$env:PHONE_DEVICE_NAME = "<设备名>"
$env:PHONE_DEVICE_SERIAL = "<SERIAL>"
$env:ANDROID_SERIAL = "<SERIAL>"
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONIOENCODING = "utf-8"
python device_info.py
```

终端里需要能直接执行 `adb`（Android）或 `idevice_id` / `ideviceinfo`（iPhone）。找不到 adb 时可设置 `PHONE_MEDIA_ADB` 指向 adb 的完整路径；iPhone 需要安装 libimobiledevice。

## device_info.py

- 只使用 Python 标准库，不依赖任何第三方包；
- Android：先执行 `adb devices -l` 确认目标序列号存在，再读取 `get-state` 和 `getprop` 的型号、厂商、品牌、Android 版本与 SDK 版本；
- iPhone：先执行 `idevice_id -l` 确认目标 UDID 存在，再用 `ideviceinfo -k` 读取设备名称、机型标识、iOS 版本与系统构建号；
- 设备未连接、未授权或工具缺失时打印真实错误并以非零退出码结束，不会返回模拟数据；
- 退出码：0 成功，1 工具或设备错误，2 环境变量缺失/平台值无效。

## pdd_goods_ocr_search.py（拼多多商品链接搜索 + OCR）

按 `goods_ids` 顺序逐个在拼多多 App 中搜索商品链接并识别当前页面文案，默认读取同目录的 `pdd_goods_ocr_search.config.json`：

```json
{
  "goods_ids": "991759644807\n1036716899861\n1017136735339",
  "expected_text": "后天达"
}
```

- `goods_ids`：拼多多 goodsId 列表。支持中英文逗号、空格、换行分隔的文本，也支持整数或由数字字符串/整数组成的数组；只接受纯数字，自动去重并保持顺序。
- `expected_text`：期望在商品页出现的文案；比较时统一全半角并忽略空白/零宽字符，任一 OCR 行或相邻行拼接后包含即视为命中。示例「后天达」只是占位，请按实际页面文案修改。
- 在应用控制台里选中本脚本（或 `pdd_product_browser.py`）会显示「商品 goodsId」输入框：填写后经 `PDD_GOODS_IDS` 覆盖配置里的 `goods_ids`（仍读取配置里的 `expected_text`），留空则使用同目录配置；运行前手机需解锁，拼多多 App 已打开并停在搜索输入页（搜索框可见）。
- 命令行可用 `--goods-ids`、`--expected-text`、`--config` 覆盖；对应的环境变量为 `PDD_GOODS_IDS`、`PDD_EXPECTED_TEXT`、`PDD_GOODS_OCR_CONFIG`。优先级：命令行 > 环境变量 > 配置文件。
- 其他参数：`--serial`（或 `PHONE_DEVICE_SERIAL` / `ANDROID_SERIAL`，只连接一台授权设备时可省略）、`--timeout`（每条商品页点击搜索后等待 OCR 命中的最长秒数，默认 15）、`--poll-interval`（两次 OCR 之间的等待秒数，默认 0.8）、`--verbose`（输出每次 OCR 的全部识别行）。adb 查找顺序与 `device_info.py` 相同，也可用 `PHONE_MEDIA_ADB` 指定。
- OCR 依赖 macOS 的 `pmd-ocr` helper。在 macOS 应用内运行且 helper 可用时，应用会自动注入 `PHONE_MEDIA_OCR`；手动运行时脚本会查找 `PHONE_MEDIA_OCR`、仓库 `desktop/native/pmd-ocr`、PATH 与安装版应用内的 helper。Windows 当前没有该 helper，未验证。
- 流程：清空搜索框 → 写入并校验 `https://mobile.yangkeduo.com/goods.html?goods_id=<id>` → 点顶部「搜索」→ 等待商品页 → 截图 OCR。命中立即停止并停在商品页；未命中按返回键回搜索页再搜下一条；全部未命中回到搜索页并以退出码 3 结束。
- 退出码：0 命中并停止，1 运行/设备/界面/OCR 错误，2 配置、参数或平台错误，3 全部未命中，130 被中断。
- 限制：只 OCR 当前可见屏，不滚动页面；OCR 可能漏识别小字或受弹层/动态页面影响；所有 goodsId 串行处理，命中后不会检查后续；每条未命中默认要等满 `--timeout` 秒（可调小）。
- 验证（2026-12-21，macOS 安装版 0.1.52 + 真实 Xiaomi 14 / Android 16）：3 个示例 goodsId 在验证时页面均未出现「后天达」，默认配置经隔离安装版控制台运行结果为全部未命中、退出码 3；用 2 个 goodsId + 预期「本店近期」验证第一条命中并停止、退出码 0，另一组 2 个 goodsId + 预期「预计7小时内发货」验证第一条未命中后返回搜索页并在第二条命中。拼多多页面发货文案会随商品和时间变化，请选择稳定出现的预期文案。

## pdd_product_browser.py（拼多多批量访问商详 / 首页循环，Appium）

两种模式，仅支持**真实 Android**：

- **goodsId 模式**：在应用控制台的「商品 goodsId」输入框中填写（选中本脚本或 `pdd_goods_ocr_search.py` 时显示；留空则读取同目录 `pdd_product_browser.config.json` 的 `goods_ids`）；脚本会按顺序在拼多多搜索框输入每个商品链接，进入商品详情页（`NewPageActivity`），停留后返回搜索页继续下一个。控制台输入通过环境变量 `PDD_GOODS_IDS` 传给脚本；也支持命令行 `--goods-ids "id1,id2"` / `--config 路径` 或环境变量 `PDD_GOODS_IDS` / `PDD_PRODUCT_BROWSER_CONFIG`（优先级：命令行 > 环境变量 > 配置文件，控制台输入相当于环境变量）。
- **首页循环模式**：`goods_ids` 留空或未提供时，保持原行为——在 Appium 驱动下点击拼多多首页商品、停留详情后返回首页、再向上滑动加载新商品（默认持续运行到手动停止）。

配置示例（默认文件 `pdd_product_browser.config.json`，`goods_ids` 留空即首页循环）：

```json
{
  "goods_ids": "991759644807\n1036716899861"
}
```

- `goods_ids`：拼多多 goodsId 列表，支持中英文逗号、空格、换行分隔的文本，也支持整数或数字字符串数组；只接受纯数字，自动去重并保持顺序。goodsId 模式按列表顺序处理，全部完成后回到搜索页；`--max-products` 大于 0 时只处理前 N 个。
- goodsId 模式会把手机从拼多多首页（点击顶部搜索入口）、搜索页或商详页引导到搜索页；若前台不是拼多多会尝试启动 App，仍无法进入搜索页时给出中文提示。首页循环模式仍要求手机已停在拼多多首页信息流。

前置条件（应用不会自动安装组件、不会启动 Appium Server，也不会联网下载依赖）：

- 手机已解锁并授权 USB 调试，拼多多已登录；需要可执行的 `adb`（查找顺序与 `device_info.py` 相同，也可用 `PHONE_MEDIA_ADB` 指定）。
- Appium Server 运行在 `--server` 指定的地址（默认 `http://127.0.0.1:4723`），且已安装 UiAutomator2 驱动。
- 运行本脚本的 Python 必须能导入 `appium`（Appium-Python-Client）与 `selenium`；应用自带 Python（尤其 Windows 便携包）默认不包含这些包，需要自行准备可导入它们的解释器或包装脚本。本目录未附带 `config.properties`，脚本也不读取它。旧版 Appium 0.48 + selenium 3.141 + urllib3 2.x 走 legacy 回退路径时，脚本会先将 `RemoteConnection` 连接超时显式设为 30 秒，避免默认 socket 哨兵对象导致池化连接报类型错误。
- 仅 Android：`PHONE_DEVICE_PLATFORM` 为 `ios` 或其他非 Android 值时直接给出中文错误并以退出码 1 结束，不校验序列号、不连接设备。

设备选择与参数：

- 优先级：命令行 `--udid` > 注入的 `PHONE_DEVICE_SERIAL` > 注入的 `ANDROID_SERIAL` > 自动发现唯一在线 Android。使用注入序列号时会先以 `adb -s <serial> get-state` 校验该设备在线；离线时报中文错误且不回退自动发现其他设备。
- `--max-products` 默认 `0`，表示持续循环浏览；设为正整数时在成功访问指定数量商品后结束。其他参数：`--server`、`--detail-seconds`（默认 0.5）、`--wait-timeout`（默认 6）、`--scroll-pause`（默认 1.5，实际等待不低于 1.5 秒）。
- 退出码：`0` 正常完成（goodsId 模式全部商品访问成功，或首页循环正常结束），`1` 运行/设备/Appium/界面错误或 goodsId 模式有商品失败（失败项记录后继续后续），`2` goodsId 配置/参数错误，`130` 收到中断/停止信号。
- 异常日志会对注入的序列号值与选中的 `--udid` 脱敏；自动发现有多台设备时只报识别到的台数，不列出序列号。
- 单测：`python3 -m unittest tests.test_pdd_product_browser`（缺少 Appium/Selenium 时整类跳过），覆盖平台守卫、设备优先级/在线校验、自动发现错误脱敏、`redact_device_ids`、旧版客户端连接超时兼容、goodsId 解析与输入优先级、默认参数与异常日志脱敏。
- 安装版验证状态：2026-12-23 曾随本地 0.1.52 构建打包并替换本机安装版，验证可在预设下拉列表选择并启动（无 Appium Server 时连接失败、退出码 1）；**goodsId 模式、真实 Appium Server 下的完整访问流程与 Windows 均未验证**。

## 更多说明

完整功能说明、脚本类型、环境变量表、自定义虚拟环境、日志上限、停止行为和验证状态见 [`docs/automation-scripts.md`](../../docs/automation-scripts.md)。
