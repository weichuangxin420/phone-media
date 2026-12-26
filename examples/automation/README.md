# 自动化脚本示例

本目录提供两个拼多多示例脚本，以及 OCR 脚本的同目录配置：

- `pdd_multilang_history_visit.py`：中文 → 老挝语（App 语言 `ภาษาไทย`）→ 蒙古语（`Монгол`）依次访问历史浏览第一个商品。
- `pdd_goods_ocr_search.py` + `pdd_goods_ocr_search.config.json`：按 goodsId 列表搜索商品链接并用 OCR 查找预期文案。

桌面端控制台只从本目录（安装版为应用包内的 `examples/automation/`）读取脚本列表，并在启动时再次校验路径位于该目录内。

## 「下一步」步进（两个脚本通用）

- 在 Phone Media 自动化控制台运行时，后端注入 `PHONE_MEDIA_AUTOMATION_CONTROL=1` 并为脚本提供可写 stdin。每个用户步骤前脚本打印「等待下一步：…」和一行控制标记 `@@PMD_NEXT@@`，随后等待控制台「下一步」按钮信号；收到信号才执行该步骤。
- 控制台状态显示「等待下一步」，只有此时「下一步」按钮可点；点击后状态恢复运行，脚本执行一步并在下一个步骤前再次等待。停止按钮始终可用。`@@PMD_NEXT@@` 控制行不会出现在日志里。
- 用户步骤之间不再用固定延时推进；页面加载、UI 切换、OCR 重试等属于步骤内部的条件轮询，仍会自动等待到条件满足或超时。
- 直接在终端运行：不设置 `PHONE_MEDIA_AUTOMATION_CONTROL` 时，TTY 下按 Enter 继续；非交互 stdin（重定向/CI）自动继续。也可设置 `PHONE_MEDIA_AUTOMATION_CONTROL=1` 并自行向 stdin 逐行写入 `next` 模拟控制台。

## 在应用中使用

1. 用 USB 连接并授权一台真实 Android 设备，在设备列表中选中它；iPhone、Windows 的 WPD 设备及 HarmonyOS 不提供脚本执行。
2. 确认手机已解锁并登录拼多多。两个脚本都只操作真实 Android 手机上的拼多多 App。
3. 在设置 → 实验功能中开启「显示实验入口」，再点主窗口顶栏或投屏窗口右侧 Dock 底部的「自动化脚本」入口。
4. 在「选择脚本」下拉列表中选择脚本：
   - `pdd_multilang_history_visit.py`：无需额外输入，直接在手机任意拼多多页面点击「运行」，之后每一步点「下一步」。
   - `pdd_goods_ocr_search.py`：手机需先停在拼多多搜索页（顶部搜索框可见）；界面显示两个可选输入（留空都使用同目录配置）：
     - **商品 goodsId**：多行输入，多个 goodsId 用逗号、空格或换行分隔（只接受纯数字，自动去重保序）；填写后经环境变量 `PDD_GOODS_IDS` 覆盖配置里的 `goods_ids`。
     - **OCR 目标**：单行输入，期望在商品页出现的文案（如 `后天达`）；填写后经环境变量 `PDD_EXPECTED_TEXT` 覆盖配置里的 `expected_text`。
5. 点「运行」，输出实时显示在下方日志区；每当脚本停下时状态为「等待下一步」，点一次「下一步」执行一步。完成后显示退出码与耗时。
6. 需要提前结束时点「停止」，应用会终止脚本及其子进程；关闭应用也会兜底停止脚本。

两个脚本都只用 Python 标准库、`adb` 与 `uiautomator dump`，不依赖 Appium/Selenium。`pdd_multilang_history_visit.py` 不需要 OCR helper 或剪贴板组件；`pdd_goods_ocr_search.py` 还需要 macOS 的 `pmd-ocr` helper（应用内通常自动注入 `PHONE_MEDIA_OCR`）与 Phone Media 自带的 Android 只读控制剪贴板组件（`python/android_clipboard_watch.py` 与 `native/scrcpy-server.jar`，用于把商品链接粘贴进搜索框、不切换系统输入法，会写入手机剪贴板；可用 `PHONE_MEDIA_PYTHON_DIR` / `PMD_ANDROID_VIDEO_SERVER` 指定缺失路径）。Windows 当前未验证。

## pdd_multilang_history_visit.py（多语言切换 + 历史浏览第一个商品）

效果：在拼多多 App 中先用中文打开历史浏览第一个商品，再切到老挝语（`ภาษาไทย`）打开历史浏览第一个商品，最后切到蒙古语（`Монгол`）打开历史浏览第一个商品；结束时手机停留在蒙古语商品详情页。

- 起始状态：手机可停在拼多多任意正常页面、任意 App 语言（中文 / English / ภาษาไทย / Монгол）。脚本先进入个人中心；若当前不是中文界面，会先切换为中文。
- 地区/语言操作：进入个人中心 →「设置」→「国家与地区/语言/币种」（各语言界面均识别）→ 地区页选择国家/语言 → 点「确定/OK/ตกลง」等待 App 重启到首页。
- 阶段 1（中文）：个人中心 →「历史浏览」→ 打开历史浏览第一个商品。
- 阶段 2（老挝语）：返回个人中心 → 设置 → 地区页选择「老挝」和「ภาษาไทย」（按用户确认的目标，不是第 4 项 `ภาษาลาว`）→ 确定 → 进入泰语个人中心（`คุณ`）→「ประวัติ」→ 打开历史浏览第一个商品。
- 阶段 3（蒙古语）：返回个人中心 → 设置 → 地区页先把语言切到 `English` 并确定（App 当前泰语界面的国家/地区列表只显示一项且无法滚动，需借 English 界面选择国家）→ 进入 `You` / `Settings` / `Country/Region, Language, Currency` → 选择 `Mongolia` 与 `Монгол` → 确定 → 进入蒙语个人中心（`Профайл`）→「Түүх」→ 打开历史浏览第一个商品。
- 「历史浏览第一个商品」定义：历史浏览页面中日期分组（今天/日期）下方的第一条商品行；顶部横向推荐卡片（若出现）不点。
- 依赖：真实 Android 设备（已解锁、USB 调试授权）、可用 `adb`（`PHONE_MEDIA_ADB` 或 PATH/应用注入）、拼多多已登录；不需要 OCR helper。支持设备分辨率按 UI 比例换算，当前只在 1200×2670 的 Xiaomi 14 / Android 16 上验证。
- 退出码：`0` 三阶段完成，`1` 运行（设备/ADB/界面）错误，`2` 参数/平台错误，`130` 被中断。
- 验证（2026-12-26）：真实 Xiaomi 14（Android 16，1200×2670）自动推进（非交互 stdin）从蒙古语界面启动，完整跑通「切换中文 → 中文历史第一个商品 → 切老挝语 + 历史第一个商品 → 经 English 切蒙古语 + 历史第一个商品」，退出码 0，共等待 28 个步骤；隔离安装版控制台逐次点击「下一步」的验证见 [desktop/docs/automation-scripts.md](../../desktop/docs/automation-scripts.md) H 层。

## pdd_goods_ocr_search.py（拼多多商品链接搜索 + OCR）

按 `goods_ids` 顺序逐个在拼多多 App 中搜索商品链接并识别当前页面文案，默认读取同目录的 `pdd_goods_ocr_search.config.json`：

```json
{
  "goods_ids": "991759644807\n1036716899861\n1017136735339",
  "expected_text": "后天达"
}
```

- `goods_ids`：拼多多 goodsId 列表，支持中英文逗号、空格、换行分隔的文本，也支持整数或由数字字符串/整数组成的数组；只接受纯数字，去重并保持顺序。
- `expected_text`：期望在商品页出现的文案；比较时统一全半角并忽略空白/零宽字符，任一 OCR 行或相邻行拼接后包含即视为命中。示例「后天达」只是占位，请按实际页面文案修改。
- 输入优先级：命令行 `--goods-ids` / `--expected-text` / `--config` > 环境变量 `PDD_GOODS_IDS` / `PDD_EXPECTED_TEXT` / `PDD_GOODS_OCR_CONFIG` > 配置文件；控制台两个输入框分别等价于设置对应的环境变量。
- 其他参数：`--serial`（或 `PHONE_DEVICE_SERIAL` / `ANDROID_SERIAL`，只连接一台授权设备时可省略）、`--timeout`（每条商品页点击搜索后等待 OCR 命中的最长秒数，默认 15）、`--poll-interval`（两次 OCR 之间的等待秒数，默认 0.8）、`--verbose`（输出每次 OCR 的全部识别行）。
- 流程：等待「下一步」→ 检查搜索页/准备剪贴板通道 → 对每个 goodsId 等待「下一步」后清空搜索框旧内容、经系统剪贴板粘贴并校验 `https://mobile.yangkeduo.com/goods.html?goods_id=<id>`（不切换输入法）→ 点顶部「搜索」→ 等待商品页 → 截图 OCR（不预热）。命中立即停止并停在商品页；未命中等待「下一步」后按返回键回搜索页再进入下一个 goodsId；全部未命中则等「下一步」回到搜索页并以退出码 3 结束。
- 退出码：0 命中并停止，1 运行/设备/界面/OCR 错误，2 配置/参数/平台错误，3 全部未命中，130 被中断。
- 限制：只 OCR 当前可见屏，不滚动页面；OCR 可能漏识别小字或受弹层/动态页面影响；所有 goodsId 串行处理，命中后不会检查后续；每条未命中默认要等满 `--timeout` 秒（可调小）。页面发货文案会随商品和时间变化，请选择稳定出现的预期文案。
- 验证：2026-12-21 在 macOS 0.1.52 隔离安装版 + 真实 Xiaomi 14（Android 16）验证：默认配置 3 个示例 goodsId 均未出现「后天达」→ 退出码 3；用 2 个 goodsId + 预期「本店近期」验证第 1 条命中并停止（退出码 0），另一组 2 个 goodsId + 预期「预计7小时内发货」验证第 1 条未命中返回搜索页、第 2 条命中。2026-12-25 改用控制-only 剪贴板通道粘贴、不切换输入法并移除 OCR 预热，真机 1 个 goodsId + 预期「发货」首次 OCR 命中「未发货秒退」，退出码 0。2026-12-26 加入「下一步」步进（共 42 项单测）；隔离安装版控制台逐次点击「下一步」运行验证见 [desktop/docs/automation-scripts.md](../../desktop/docs/automation-scripts.md) H 层。Windows 与其他机型未验证。

## 在终端手动运行

应用注入的环境变量：`PHONE_DEVICE_PLATFORM`（`android` 或 `ios`）、`PHONE_DEVICE_ID`、`PHONE_DEVICE_NAME`、`PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`、`PHONE_MEDIA_AUTOMATION_CONTROL=1`；Android 追加 `PHONE_DEVICE_SERIAL`、`ANDROID_SERIAL`，iPhone 追加 `PHONE_DEVICE_UDID`、`UDID`；macOS 且 helper 可用时追加 `PHONE_MEDIA_OCR`。

macOS / Linux 终端示例（替换尖括号内容；终端交互下按 Enter 继续，或重定向 stdin 自动继续）：

```bash
cd examples/automation
PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 pdd_multilang_history_visit.py --serial <SERIAL>

PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 pdd_goods_ocr_search.py --goods-ids "991759644807,1036716899861" --expected-text "后天达"
```

完整功能说明、错误文案、停止行为与验证记录见 [docs/automation-scripts.md](../../docs/automation-scripts.md)。
