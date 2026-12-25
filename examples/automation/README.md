# 自动化脚本示例

本目录只保留拼多多商品链接搜索 + OCR 示例脚本 `pdd_goods_ocr_search.py` 与同目录配置 `pdd_goods_ocr_search.config.json`。桌面端控制台只从本目录（安装版为应用包内的 `examples/automation/`）读取脚本列表，并在启动时再次校验路径位于该目录内。

## 在应用中使用

1. 用 USB 连接并授权一台真实 Android 设备，在设备列表中选中它；iPhone、Windows 的 WPD 设备及 HarmonyOS 不提供脚本执行。
2. 确认手机已解锁，拼多多 App 已打开并停在**搜索输入页**（顶部搜索框可见）；拼多多需已登录。
3. 在设置 → 实验功能中开启「显示实验入口」，再点主窗口顶栏或投屏窗口右侧 Dock 底部的「自动化脚本」入口。
4. 在「选择脚本」下拉列表中选择 `pdd_goods_ocr_search.py`。选中后会显示两个可选输入（留空都使用同目录配置文件）：
   - **商品 goodsId**：多行输入，多个 goodsId 用逗号、空格或换行分隔（只接受纯数字，自动去重保序）；填写后经环境变量 `PDD_GOODS_IDS` 覆盖配置里的 `goods_ids`。
   - **OCR 目标**：单行输入，期望在商品页出现的文案（如 `后天达`）；填写后经环境变量 `PDD_EXPECTED_TEXT` 覆盖配置里的 `expected_text`。
5. 点「运行」，输出会实时显示在下方日志区。命中目标文案即停止并停留在该商品页；未命中会按返回键回搜索页继续下一条；全部未命中则回到搜索页并以退出码 3 结束。
6. 需要提前结束时点「停止」，应用会终止脚本及其子进程；关闭应用也会兜底停止脚本。

运行本脚本需要已解锁并授权 USB 调试的真实 Android 设备、可用的 `adb`（可用 `PHONE_MEDIA_ADB` 指定）、macOS 的 `pmd-ocr` helper（应用内运行时通常自动注入 `PHONE_MEDIA_OCR`），以及 Phone Media 自带的 Android 只读控制剪贴板组件（`python/android_clipboard_watch.py` 与 `native/scrcpy-server.jar`）用于把商品链接以系统剪贴板粘贴进搜索框，不切换系统输入法（会把当前链接写入手机系统剪贴板）。脚本业务逻辑只用 Python 标准库，不依赖 Appium/Selenium；在安装版或仓库目录内运行时按相对位置自动查找组件，终端手动运行时可用 `PHONE_MEDIA_PYTHON_DIR` / `PMD_ANDROID_VIDEO_SERVER` 指定缺失路径。Windows 当前未验证。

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
- adb 查找与 `PHONE_MEDIA_ADB` 可指定 adb 路径；OCR helper 按 `PHONE_MEDIA_OCR`、仓库 `desktop/native/pmd-ocr`、PATH 与安装版应用内路径查找。
- 流程：清空搜索框旧内容 → 通过系统剪贴板粘贴并校验 `https://mobile.yangkeduo.com/goods.html?goods_id=<id>`（不切换输入法）→ 点顶部「搜索」→ 等待商品页 → 截图 OCR（不再单独预热 OCR）。命中立即停止并停在商品页；未命中按返回键回搜索页再搜下一条；全部未命中回到搜索页并以退出码 3 结束。
- 退出码：0 命中并停止，1 运行/设备/界面/OCR 错误，2 配置/参数/平台错误，3 全部未命中，130 被中断。
- 限制：只 OCR 当前可见屏，不滚动页面；OCR 可能漏识别小字或受弹层/动态页面影响；所有 goodsId 串行处理，命中后不会检查后续；每条未命中默认要等满 `--timeout` 秒（可调小）。页面发货文案会随商品和时间变化，请选择稳定出现的预期文案。
- 验证：2026-12-21 在 macOS 0.1.52 隔离安装版 + 真实 Xiaomi 14（Android 16）验证：默认配置 3 个示例 goodsId 均未出现「后天达」→ 退出码 3；用 2 个 goodsId + 预期「本店近期」验证第 1 条命中并停止（退出码 0），另一组 2 个 goodsId + 预期「预计7小时内发货」验证第 1 条未命中返回搜索页、第 2 条命中。2026-12-25 控制台精简并新增 OCR 目标输入；同日修复搜索框输入被中文输入法改写：改用控制-only 剪贴板通道粘贴、不切换输入法，并移除 OCR 预热。真实 Xiaomi 14（Android 16，当前输入法为搜狗中文且保持不变）实跑 1 个 goodsId + 预期「发货」：链接原样进入搜索框，商品页打开后第 1 次 OCR 命中「未发货秒退」，退出码 0，点击搜索后 6.6 秒；打包后的隔离安装版控制台以同一输入运行也退出码 0（无预热、经剪贴板粘贴）。Windows 与其他机型未验证。

## 在终端手动运行

应用注入的环境变量：`PHONE_DEVICE_PLATFORM`（`android` 或 `ios`）、`PHONE_DEVICE_ID`、`PHONE_DEVICE_NAME`、`PYTHONUNBUFFERED=1`、`PYTHONIOENCODING=utf-8`；Android 追加 `PHONE_DEVICE_SERIAL`、`ANDROID_SERIAL`，iPhone 追加 `PHONE_DEVICE_UDID`、`UDID`；macOS 且 helper 可用时追加 `PHONE_MEDIA_OCR`。

macOS / Linux 终端示例（替换尖括号内容）：

```bash
cd examples/automation
PHONE_DEVICE_PLATFORM=android \
PHONE_DEVICE_ID=<SERIAL> \
PHONE_DEVICE_NAME="<设备名>" \
PHONE_DEVICE_SERIAL=<SERIAL> \
ANDROID_SERIAL=<SERIAL> \
PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
python3 pdd_goods_ocr_search.py --goods-ids "991759644807,1036716899861" --expected-text "后天达"
```

完整功能说明、错误文案、停止行为与验证记录见 [docs/automation-scripts.md](../../docs/automation-scripts.md)。
