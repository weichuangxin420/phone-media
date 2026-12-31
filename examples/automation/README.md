# 自动化脚本示例

本目录提供两个拼多多示例脚本，以及 OCR 脚本的同目录配置：

- `pdd_multilang_history_visit.py`：支持切换到拼多多任意国家/地区与语言（中文作跳板），按顺序访问各语言历史浏览第一个商品；留空默认 中文 → 英语 → 马来语 → 日语 → 俄语 → 泰语 → 蒙古语 → 老挝语（单个语言自动套用对应默认国家，见下）。
- `pdd_goods_ocr_search.py` + `pdd_goods_ocr_search.config.json`：按 goodsId 列表搜索商品链接并用 OCR 查找预期文案。

桌面端控制台只从本目录（安装版为应用包内的 `examples/automation/`）读取脚本列表，并在启动时再次校验路径位于该目录内。

## 「下一步」步进（两个脚本通用）

- 在 Phone Media 自动化控制台运行时，后端注入 `PHONE_MEDIA_AUTOMATION_CONTROL=1` 并为脚本提供可写 stdin。每个用户步骤前脚本打印「等待下一步：…」和一行控制标记 `@@PMD_NEXT@@`，随后等待控制台「下一步」按钮信号；收到信号才执行该步骤。
- 控制台状态显示「等待下一步」，只有此时「下一步」按钮可点；点击或按 **→（右方向键）** 后状态恢复运行，脚本执行一步并在下一个步骤前再次等待。停止按钮始终可用。`@@PMD_NEXT@@` 控制行不会出现在日志里。
- 用户步骤之间不再用固定延时推进；页面加载、UI 切换、OCR 重试等属于步骤内部的条件轮询，仍会自动等待到条件满足或超时。
- 直接在终端运行：不设置 `PHONE_MEDIA_AUTOMATION_CONTROL` 时，TTY 下按 Enter 继续；非交互 stdin（重定向/CI）自动继续。也可设置 `PHONE_MEDIA_AUTOMATION_CONTROL=1` 并自行向 stdin 逐行写入 `next` 模拟控制台。

## 在应用中使用

1. 用 USB 连接并授权一台真实 Android 设备，在设备列表中选中它；iPhone、Windows 的 WPD 设备及 HarmonyOS 不提供脚本执行。
2. 确认手机已解锁并登录拼多多。两个脚本都只操作真实 Android 手机上的拼多多 App。
3. 在设置 → 实验功能中开启「显示实验入口」，再点主窗口顶栏或投屏窗口右侧 Dock 底部的「自动化脚本」入口。
4. 在「选择脚本」下拉列表中选择脚本（桌面端界面显示为中文名称，底层 `.py` 文件名保持不变；其它自定义脚本原样显示文件名）：
   - **拼多多多语言历史浏览**（`pdd_multilang_history_visit.py`）：在手机任意拼多多页面点击「运行」；2026-12-31 起只在跳转商详前（打开历史浏览第一个商品前）等待，点「下一步」或按 → 推进（默认 8 项共 8 次），中间的切回中文、切换国家/语言、打开历史浏览自动完成。界面显示可选输入框 **目标国家/语言**（留空默认 `中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语`，填写后经环境变量 `PDD_MULTILANG_TARGETS` 覆盖）。
     - 格式：逗号（中英文）、分号、顿号或换行分隔，支持 `国家:语言`、`国家/语言`（如 `哈萨克斯坦:Русский, 蒙古:Монгол`、`越南:Tiếng Việt`）、单个语言别名（如 `俄语`、`哈萨克语`、`English`、`中文`）或单个中文国家名（自动选该国非中/英本地语言）。
     - 严格按填写顺序执行：仅当列表包含「中文」时访问中文历史浏览，否则中文只作为切换跳板。
     - 默认语言对应国家/地区：中文与英语不切换国家；马来语→马来西亚（`Bahasa Melayu`）、日语→日本（`日本語`）、俄语→哈萨克斯坦（`Русский`）、泰语→泰国（`ภาษาไทย`）、蒙古语→蒙古（`Монгол`）、老挝语→老挝（`ພາສາລາວ`）。泰语与老挝语是两个独立选项。
   - **拼多多商品搜索 OCR**（`pdd_goods_ocr_search.py`）：手机需先停在拼多多搜索页（顶部搜索框可见）；界面显示两个可选输入（留空都使用同目录配置）：
     - **商品 goodsId**：多行输入，多个 goodsId 用逗号、空格或换行分隔（只接受纯数字，自动去重保序）；填写后经环境变量 `PDD_GOODS_IDS` 覆盖配置里的 `goods_ids`。
     - **OCR 目标**：单行输入，期望在商品页出现的文案（如 `后天达`）；填写后经环境变量 `PDD_EXPECTED_TEXT` 覆盖配置里的 `expected_text`。
5. 点「运行」，输出实时显示在下方日志区；每当脚本停下时状态为「等待下一步」，点一次「下一步」或按 →（右方向键）执行一步。完成后显示退出码与耗时。
6. 需要提前结束时点「停止」，应用会终止脚本及其子进程；关闭应用也会兜底停止脚本。

两个脚本都只用 Python 标准库、`adb` 与 `uiautomator dump`，不依赖 Appium/Selenium。两者都依赖 macOS 的 `pmd-ocr` helper（应用内通常自动注入 `PHONE_MEDIA_OCR`）；`pdd_goods_ocr_search.py` 还需要 Phone Media 自带的 Android 只读控制剪贴板组件（`python/android_clipboard_watch.py` 与 `native/scrcpy-server.jar`，用于把商品链接粘贴进搜索框、不切换系统输入法，会写入手机剪贴板；可用 `PHONE_MEDIA_PYTHON_DIR` / `PMD_ANDROID_VIDEO_SERVER` 指定缺失路径）。Windows OCR 当前未验证。

## pdd_multilang_history_visit.py（任意国家/语言切换 + 历史浏览第一个商品）

效果：按目标列表顺序在拼多多 App 中以**中文**作为切换跳板，依次切换国家/地区与语言并打开各语言「历史浏览」日期分组下的第一个商品；结束时手机停留在最后一个目标的商品详情页。仅当目标列表包含「中文」时才会访问中文历史浏览。

- 起始状态：手机可停在拼多多任意正常页面、任意 App 语言。脚本利用几何结构定位底部最右 tab（个人中心）、右上角设置、设置页第 6 行（国家/地区与语言）与地区页两行/确认按钮，无需全量翻译字典即可切回中文跳板。
- 国家/地区选择（中文界面）：打开国家弹层后通过 `pmd-ocr` 滚动识别中文国家名并精确点击（优先精确匹配，避免「中国」误中港澳台、「蒙古」误中内蒙古），随后在地区页 XML 回读确认。
- 语言选择：先尝试 OCR 直接命中（适合 `中文`、`English` 与拉丁语系）；对于 Apple Vision（`zh-Hans`/`en-US`）未覆盖的小语种文字（如俄语、哈萨克语、泰语、老挝语、蒙古语等），基于 OCR 实测的 `中文`/`English` 行距动态探测第 3 行及后续行，并回读地区页 `uiautomator` XML 原文精准确认。
- 输入优先级：命令行 `--targets` > 环境变量 `PDD_MULTILANG_TARGETS` > 默认列表（`中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语`）；控制台「目标国家/语言」输入框等价于 `PDD_MULTILANG_TARGETS`。
- 步进与提速（2026-12-31）：每个目标只保留 1 个 `NextStepper` 等待（跳转商详前点击历史第一个商品），默认 8 项共 8 次；控制台等待时可按 →。内部减少重复界面读取：复用个人中心/设置/地区/历史页结构、弹层复用地区页缓存坐标、确认复用最近地区页，去掉历史点击后的重复商品页等待，缩短固定 sleep、dump 重试降至 2 次；页面切换校验、国家 OCR 滚动、小语种语言探测及地区页 XML 回读仍保留。
- 已知 App 限制：部分国家的可选语言由拼多多服务端决定（例如 2026-12-29 实测 `韩国` 仅提供 `中文` / `English`）；如目标语言不存在，脚本会报错并列出实际看到的语言。
- 「历史浏览第一个商品」定义：历史浏览页面中日期分组（今天/日期）下方的第一条商品行；顶部横向推荐卡片（若出现）不点。
- 依赖：真实 Android 设备（已解锁、USB 调试授权）、可用 `adb`（`PHONE_MEDIA_ADB` 或 PATH/应用注入）、macOS `pmd-ocr` helper（`PHONE_MEDIA_OCR` 或应用/仓库内置路径；仅跑纯「中文」且手机已在中文时可不依赖）、拼多多已登录。当前只在 1200×2670 的 Xiaomi 14 / Android 16 上验证。
- 退出码：`0` 全部目标完成，`1` 运行（设备/ADB/OCR/界面）错误，`2` 参数/平台错误，`130` 被中断。
- 验证：
  - 2026-12-29（任意国家/语言升级）：真实 Xiaomi 14（Android 16，1200×2670）命令行以 `--targets "哈萨克斯坦:Русский, 蒙古:Монгол"` 从俄语界面启动，跳过中文历史、经动态行距选中 `Русский` 并打开俄语历史第一条商品，再切回中文跳板 → OCR 第 2 页命中 `蒙古` → 选中 `Монгол` 并打开蒙语历史第一条商品，退出码 0（2 分 35 秒，21 次等待信号）；隔离安装版控制台 CDP 验证「目标国家/语言」与 OCR 输入框切换显隐、`PDD_MULTILANG_TARGETS` 注入、「下一步」步进、无 `@@PMD_NEXT@@` 泄漏、0 console error（收尾 `"中文"` 场景因手机预发环境商详返回「网络不太顺畅」而退出码 1，已退回中文历史页）。
  - 2026-12-26（历史默认三阶段）：真实 Xiaomi 14 自动推进与隔离安装版控制台逐次点击「下一步」均完整跑通中文 → 老挝语（`ภาษาไทย`）→ 蒙古语（`Монгол`），见 [desktop/docs/automation-scripts.md](../../desktop/docs/automation-scripts.md) H 层。
  - 2026-12-31（默认顺序调整，先离线后真机）：默认列表改为 8 项；单测覆盖顺序、默认国家映射、完整运行顺序及老挝国家语言列表第 4 行 `ພາສາລາວ` 探测（38 项通过，含「中/英」简称解析）。
  - 2026-12-31（提速、→ 快捷键与真机修正）：每目标仅保留跳转商详前 1 次下一步（默认 8 项共 8 次），精简重复读取/等待与固定 sleep；控制台内嵌面板与独立控制台支持按 → 推进。真机：最终安装版投屏内嵌面板用 → 连续完成默认 8 项中前 6 项（中文→英语→马来语→日语→俄语→泰语），第 7 项开始时手机被用户切到抖音而退出；命令行走完整 8 项前 7 项通过，第 8 项暴露老挝语 App 实际选项为 `ພາສາລາວ`（不是泰文 `ภาษาลาว`），修正后老挝语单项 41.8 秒通过（1 次下一步）。8 种语言均已分别/顺序真机跑通，最终版一次连续 8 项整轮未完成（6/8 后用户接管手机）。详见 [验证报告](../../desktop/artifacts/manual-test/multilang-speed-next-20261231/report.md)（ignored）。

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
python3 pdd_multilang_history_visit.py --serial <SERIAL> --targets "哈萨克斯坦:Русский, 蒙古:Монгол"

PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 pdd_goods_ocr_search.py --goods-ids "991759644807,1036716899861" --expected-text "后天达"
```

完整功能说明、错误文案、停止行为与验证记录见 [docs/automation-scripts.md](../../docs/automation-scripts.md)。
