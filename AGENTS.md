# AGENTS.md

## 沟通与文件规范

- 面向用户的说明、界面文案和项目文档优先使用简体中文。
- 文本文件统一按 UTF-8 读取和保存。
- 修改前先阅读本文件与 `README.md`，不要让实现、README 和本文件互相矛盾。
- 项目必须连接真实手机工作，不添加或回退到 mock、演示媒体、随机设备数据。

## 项目定位

这是一个基于 Python/Tkinter 的 Windows、macOS 桌面应用，用 USB 管理手机最近媒体，并提供 Android 应用内镜像：

- iPhone：通过 `libimobiledevice` 的 AFC/DCIM 通道读取照片和视频，不要求安装手机 App。
- Android：通过 ADB 查询 MediaStore、拉取媒体，并通过 scrcpy 协议镜像和控制手机，不要求安装手机 App。
- HarmonyOS：通过官方 HDC 和 Media Library/`mediatool` 读取照片与视频，不要求安装手机 App；产品已明确不做鸿蒙投屏或控制。
- 所有媒体处理均在本机完成，不上传媒体或文件名；只有用户主动使用“传输文字”功能时，才把输入文字和当前手机 ID 发送到指定后端。
- 当前重点是稳定读取、低内存、快速预览和多设备切换，不要为了视觉效果牺牲这些目标。

## 当前交接快照（2026-08-21）

### 代码与运行状态

- 项目绝对路径：`/Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop`。
- 当前代码版本：`0.5.2`，定义在 `app.py` 的 `APP_VERSION`；该版本新增 `assets/app-icon.png` 项目图标，主窗口加载时缩放到最多 256×256 的 Tk 图像以控制常驻内存，Windows 便携构建会一并复制该资源。
- 此目录已初始化 Git，远程仓库为 `weichuangxin420/iphone-media-desktop`，默认分支为 `main`；修改时仍需保留用户已有改动，并保持改动小而可验证。
- 当前 macOS 实例由用户图形会话中的临时 LaunchAgent 后台托管，任务标签为 `com.phone-media-desktop`。它没有配置 KeepAlive，关闭应用后不应自动重启。
- 检查后台实例：`launchctl print gui/$(id -u)/com.phone-media-desktop`。
- 停止后台实例：`launchctl remove com.phone-media-desktop`。重新提交前先检查并移除旧标签，禁止同时启动两个实例争抢 AFC/ADB/scrcpy 连接。
- 当前后台启动方式为：

```bash
launchctl submit \
  -l com.phone-media-desktop \
  -o "$HOME/Library/Logs/PhoneMediaDesktop/app.log" \
  -e "$HOME/Library/Logs/PhoneMediaDesktop/app.log" \
  -- /Library/Frameworks/Python.framework/Versions/3.14/bin/python3 \
  /Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop/app.py
```

- 应用输出日志：`~/Library/Logs/PhoneMediaDesktop/app.log`；结构化内存日志：`~/Library/Logs/PhoneMediaDesktop/memory.jsonl`。
- Windows 便携包目录里仍是旧的 `0.2.0`、`0.2.1` 测试包，不包含当前 `0.5.2` 的全部修复；再次交付 Windows 包前必须重新构建和真机验证。

### 最近完成的 Android 镜像修复

- 高画质档位提升为最高 30 FPS、1440 长边、16 Mbps；这是上限配置，不代表所有设备或静态页面都会持续产生 30 个不同画面。
- scrcpy 子进程按右侧 Canvas 实际尺寸缩放，然后通过自定义二进制协议向主进程发送无损 RGB；协议额外保留 scrcpy 原始画面尺寸，用于触控坐标换算。
- 主进程复用同一个 `ImageTk.PhotoImage` 和 Canvas image item，只保留一个待显示帧。不要恢复每帧 JPEG 编解码、全分辨率管道传输或 Canvas item 重建。
- 输入延迟的关键修复在 `mirror_worker.py`：`ScrcpyClient.frames()` 会在生成器 yield 期间持有 `frame_condition`，导致缩放或管道写入稍慢时阻塞解码并积压旧视频。当前实现只在锁内快照 `latest_frame` 引用与 `frame_counter`，释放锁后才缩放、转 RGB 和写管道，从而只追踪最新画面。
- 普通英文、数字和常用 ASCII 符号通过带 `metastate` 的 Android 原生 keycode 输入；非 ASCII 字符继续通过 scrcpy `input_text`；`Command+V` / `Ctrl+V` 继续通过 scrcpy clipboard 协议粘贴。
- 键盘输入前必须让镜像 Canvas 获得焦点。应用的复制、粘贴快捷键和方向键卡片选择不能被镜像按键处理误吞。

### Android APK 拖放安装

- 仅当前选中 Android 时显示“拖入 APK 安装到此设备”，iPhone 和 HarmonyOS 不暴露安装能力。
- 文件拖放由 `tkinterdnd2` 提供，依赖固定为 `0.6.2`；主窗口使用 `TkinterDnD.Tk`，依赖缺失时仍可退回普通 Tk 启动，但 APK 拖放不可用。
- 一次只接受一个本地 `.apk` 文件，后台通过 `adb -s <serial> install -r <path>` 安装，不把 APK 读入 Python 内存。
- 开始安装时必须固定当前设备 key，安装过程中切换设备不能改变目标。应用关闭或目标设备确认断开时，应终止仍在运行的安装子进程。
- 安装成功必须同时满足 ADB 返回码为 0 且输出含独立的 `Success` 行；失败时把最后一行有效 ADB 错误反馈给用户。

### 传输文字前端

- “传输文字”模块位于“最近项目”标题上方，提供单行输入框及“发送”“获取”按钮，只有存在当前真实设备 ID 时才启用。
- 获取使用 `GET http://hanshousang-charles_goods_data.test.net/msg/{device_id}`；发送使用同一路径的 `POST`，UTF-8 JSON 请求体固定为 `{"message":"..."}`。
- 设备 ID 必须作为 URL path segment 百分号编码；不得在查询参数、日志或 UI 错误中额外复制完整设备 ID。
- 网络请求必须在后台线程执行，超时 15 秒；单次文案上限 64 KB，响应上限 256 KB，不得让后端响应无界进入内存。
- 获取响应兼容 UTF-8 纯文本，以及带 `message`、`msg`、`text` 或字符串 `data` 字段的 JSON。后端未完成时只做模拟测试，不主动请求测试域名。
- 获取成功后自动把完整响应文案复制到系统剪贴板；剪贴板写入失败不能丢失已获取文案，应保留输入框内容并给出轻量提示。
- “传输文字”输入框内按键盘上方向键时，将插入光标移动到文字最前面；该绑定不得影响媒体列表或 Android 镜像的方向键处理。
- 文案草稿按设备保留；请求开始时固定设备 key 和 ID，安装/媒体切换类似地防止切换设备后把旧响应写进新设备输入框。
- 媒体仍不上传。“传输文字”功能会发送用户输入文字和当前手机 ID；当前域名为明文 HTTP，后端迁移到 HTTPS 前不得宣称传输加密或用于敏感文字。

### 最近验证结果

- 已通过：

```bash
python3 -m py_compile app.py afc_backend.py mirror_worker.py memory_diagnostics.py
python3 app.py --smoke-test
```

- Android APK 拖放安装已通过本地针对性检查：带空格路径和 `file://` URI 解析、ADB `Success`/`Failure` 分支、拖入时固定目标设备，以及关闭时终止安装子进程。当前未提供真实 APK，因此仍需在真机上拖入一个实际安装包确认系统安装界面和设备策略。
- `0.4.3` 的 iPhone 公共有界缓存继承修复已通过真机验证：AFC 成功读取最近 100 项（80 张图片、20 个视频），`media_updated` 为 `error=false`，缩略图和最近图片磁盘预取继续运行。
- `0.4.4` 的设备文案前端已通过无网络模拟检查：GET/POST 方法、设备 ID path 编码、UTF-8 JSON 请求体、纯文本/JSON 响应解析、按钮启用条件和每设备草稿均符合约定；后端尚未开发，因此未请求真实域名。
- `0.4.4` 已重新提交当前 macOS 图形实例并通过真实 Android 非请求回归：只运行一个主实例，成功连接当前设备并读取最近 100 项（43 张图片、57 个视频），`media_updated` 为 `error=false`，设备文案请求保持未触发。
- `0.4.5` 的焦点修复已通过真实 Tk 针对性检查：输入框获得焦点后切换到媒体画布成功，卡片单击会立即触发焦点转移，发送和获取按钮均不参与焦点遍历，发送按钮不再绘制焦点环。
- `0.4.5` 已重新提交当前 macOS 图形实例并通过真实 iPhone 回归：仅运行一个主实例，AFC 成功读取最近 100 项（80 张图片、20 个视频），`media_updated` 为 `error=false`。
- `0.4.6` 的设备文案发送按钮样式已通过 Tk 属性检查：常态为白底黑字、灰色边框，按下态保持中性色，且不参与焦点遍历。
- `0.4.8` 的“传输文字”模块已通过 Tk 布局与剪贴板模拟检查：模块排在“最近项目”标题之前，获取响应继续写回输入框并自动复制，测试未改写真实系统剪贴板。
- `0.4.9` 的输入框上方向键已通过 Tk 针对性检查：光标从文本末尾移动到第 0 位，并清除原有选区；绑定仅存在于“传输文字”输入框。
- `0.5.0` 的 100 卡片合成对照中，修改前初次布局约 97.5 ms、同步调用 100 次缩略图渲染并驻留 100 个 PhotoImage；修改后初次布局约 69.5 ms、初始渲染为 0，每个 Tk 回调最多渲染 6 个，测试窗口完整预加载区最终驻留 8 个，滚到底部后旧窗口图片全部释放。
- `0.5.0` 的真实 Android 只读性能检查连续执行 4 次最近媒体查询，每次均返回 100 项；首次约 1.71 秒，后续三次平均约 1.33 秒，合计只有 2 次静态 `getprop`、4 次 MediaStore 查询、0 次重复 `adb devices`。同样流程旧实现会额外执行 4 次设备查询和 6 次重复 `getprop`。
- `0.5.0` 最终 macOS 实例真实 Android 回归读取 100 项（40 张图片、60 个视频），`media_updated` 为 `error=false`；当前窗口逐批从 18 增至 30 个 PhotoImage 后保持有界，线程数 2–3、UI 队列为 0，未记录内存告警。
- `0.5.1` 的 macOS 图片复制快路径只适用于无需 EXIF 转向的 JPEG/PNG；必须保留带方向图片、HEIC 及系统写入异常时的 Pillow 解码和 PNG 剪贴板回退，禁止为追求速度改变最终方向或降低画质。
- `0.5.1` 使用不会覆盖系统通用剪贴板的命名 `NSPasteboard` 对三张真实缓存 JPEG 做配对检查，旧链路完整耗时约 250/178/271 ms，原始编码直写约 73/108/81 ms，约提升 1.65–3.44 倍；一张 1200×2670 样本的主 Python 进程峰值 RSS 增量由约 43.3 MB 降至 2.6 MB。
- `0.5.1` 最终 macOS 单实例已重新连接真实 iPhone，连续媒体刷新均成功返回 100 项（80 张图片、20 个视频）；缓存预取结束后主进程 RSS 采样回落到约 107–134 MB，线程数为 2、UI 队列为 0，未记录内存告警。为避免覆盖用户剪贴板，本轮实际复制写入使用命名测试剪贴板验证；通用剪贴板需用户在界面按一次 `Command+C` 做最终主观确认。
- `0.5.2` 项目图标已基于用户提供的原图修整为边缘更圆滑的 macOS 风格透明 PNG，四角 alpha 为 0，运行时缩放为 256×256 `PhotoImage`；图标加载、语法检查和 smoke test 均通过。最终 macOS 单实例启动版本为 `0.5.2`，真实设备媒体刷新成功返回 100 项且日志未出现图标加载错误。
- 真实 Android USB 设备的受控滑动测试中，收到 91 个回调帧，跨度 5.56 秒，回调约 16.2 FPS，中位间隔约 58.9 ms；显示帧为 `423x940`，scrcpy 控制坐标为 `648x1440`。这次测试证明尺寸和控制坐标分离正确、连接稳定，但不是设备持续 30 FPS 的证明。
- 2026-08-17 的结构化日志显示：连接一台 Android、加载最近 100 项、未打开预览和镜像时，主进程 RSS 约 59–60 MB，线程数 2–3，UI 队列为 0–1；本次运行记录的峰值 RSS 约 347 MB，未出现此前 7–12 GB 的无界增长。
- 输入延迟修复通过 ASCII/Shift/中文分流单元检查和真实设备动态画面测试；如果用户仍反馈延迟，先区分“控制命令到达慢”和“命令已到达但画面回显旧”。建议给控制命令和最新解码帧增加单调时钟诊断，禁止用提高无界队列或降低清晰度掩盖问题。

### 已知观察与后续注意事项

- 在当前设备的动态页面上，实际变化帧约 16–19 FPS，UI 回调队列没有积压。继续追求更高实际帧率时，应分别测量设备编码输出、SDK 解码计数、子进程输出和 Tk 渲染，不要直接把问题归因于 UI。
- 在同一 Python 进程同时导入 PyAV 与 OpenCV 时，macOS 曾输出两套 `libavdevice` 的 Objective-C 类重复警告；目前没有确认它导致崩溃，但若出现视频/镜像随机崩溃，应优先隔离这两个原生依赖或统一 FFmpeg 版本。
- `app.log` 中偶尔出现 `MallocStackLogging: can't turn off malloc stack logging because it was not enabled`，这是 macOS 子进程环境警告，不能单凭该行判定内存泄漏；以内存结构化日志的 RSS 趋势、对象数量、线程和子进程为准。
- 当前高画质模式的主流程已经避免旧帧积压，但仍应让用户主观复测键盘输入。任何进一步调整都必须同时覆盖快速输入、中文粘贴、鼠标点击/滑动、镜像关闭以及设备突然断开。

## 已确认的产品基线

### 设备与刷新

- 支持同时连接多台 iPhone、Android 和 HarmonyOS 设备，并在左侧同一个“设备”模块内展示和切换；不要再拆出独立的“切换设备”模块。
- 每台设备独立保留媒体列表、单选项、滚动位置、磁盘缓存和连接会话。
- 只高频刷新当前设备：iPhone/Android 常规状态每 3 秒读取一次按时间倒序排列的最近 100 个图片和视频；HarmonyOS 和 Android 镜像打开时仍每 3 秒检查连接，但完整媒体列表每 9 秒读取一次以避免周期性卡顿。
- 列表内容未变化时不得重建全部卡片或重解码缩略图。
- 当前设备短暂探测不到时保留约 15 秒重试窗口，避免 iPhone AFC/lockdown 瞬时抖动导致自动断开。
- 确认设备断开后及时停止预览、镜像及子进程，并释放卡片、图片、线程和设备会话。
- 列表有内容时默认单选第一项；左右方向键切换卡片单选并保证目标卡片滚动到可见区域。
- 不显示搜索栏、手动刷新按钮、“如何连接 iPhone”按钮、卡片勾选框和冗余导入/复制按钮。

### 媒体卡片

- 卡片采用紧凑、窄而偏长的矩形布局，宽度随可用区域响应式变化，一行尽量容纳更多卡片。
- 缩略图区域保持稳定比例；真实照片和视频封面必须完整可辨，避免不必要的大块空白、裁切或拉伸变形。
- 卡片只保留文件名、相对时间、大小；视频可额外显示时长/视频标识。
- 单击卡片执行单选，再次单击可取消；双击直接打开高清媒体详情。
- 视频卡片优先显示视频约 0.5 秒处的真实画面，不使用纯色播放图标代替封面。
- 缩略图按当前屏和下一屏懒加载，向下滚动后必须继续触发新一批读取。

### 高清预览与复制

- 图片详情只展示图片本身，按真实宽高比显示；预览窗口尽量匹配媒体尺寸，但必须限制在当前屏幕可用区域内。
- 图片支持双击或滚轮缩放，放大后支持鼠标拖动。
- 预览左右两侧保留半透明导航按钮，同时支持左右方向键。
- 详情导航以当前媒体在实时列表中的位置为准，与卡片当前单选状态无关。
- 位于边界继续切换时不循环，使用轻量 toast 提示；详情打开期间刷新出更近的新媒体后，应能继续向前切换到新媒体。
- 视频进入详情后默认暂停，播放速度默认严格为 1.0 倍。
- 视频控制条保持简洁一致，至少支持播放/暂停、进度拖动、静音和 0.5× 至 2× 倍速；倍速必须同时影响画面时钟和音频。
- `Command+C` / `Ctrl+C` 复制当前详情媒体或列表单选媒体，成功后显示小 toast。
- 图片复制高清图像；视频复制完整原文件并保留文件名，超过 150 MB 时明确拒绝并提示。
- Android 没有单选媒体时，复制快捷键改为复制当前手机屏幕截图；有单选媒体时仍优先复制媒体。
- 当前选中 Android 时允许把单个 `.apk` 文件拖入主窗口，并自动安装到拖入时固定的目标设备；不得把 APK 安装能力暴露给 iPhone 或 HarmonyOS。
- “最近项目”上方显示“传输文字”输入框和“发送”“获取”按钮；接口始终绑定当前选中的真实手机 ID，切换设备时保存各自草稿并隔离异步响应。

### Android 镜像

- 镜像嵌在主窗口右侧，不新开系统窗口，也不覆盖或替换左侧媒体模块。
- 打开镜像时扩展窗口；关闭后尽量恢复之前的窗口位置、大小和状态。
- 为实际显示区域保留适度像素余量即可，不传输远高于窗口显示需求的原生全分辨率帧；维持正确宽高比，最大限度减少黑边，不能通过拉伸消除黑边。
- 镜像支持鼠标点击和滑动控制手机。
- 点击镜像使画布获得键盘焦点；普通可打印字符和常用编辑/导航键必须通过 scrcpy 控制通道输入当前 Android 设备，同时保留应用已有的 Command/Ctrl 快捷键。
- 点击镜像后，`Command+V` / `Ctrl+V` 将电脑剪贴板文本通过 scrcpy 控制通道粘贴到手机当前输入框；不要改用会破坏中文和空格的 `adb shell input text`。
- `Command+C` / `Ctrl+C` 继续执行媒体或镜像截图复制，不将复制快捷键重映射成粘贴。
- 鼠标/触控板事件必须按指针所在区域分发：右侧镜像手势不得滚动左侧文件列表，左侧滚轮不得误操作手机。
- 文件列表和镜像的滚动/滑动灵敏度分别调校，不共享一个粗暴的倍率。
- 镜像帧只保留“最近一帧”，UI 来不及消费时覆盖旧帧，严禁无界排队。
- 不得通过 `ScrcpyClient.frames()` 持锁处理画面；只在 `frame_condition` 锁内取得最新 ndarray 引用和计数，缩放、色彩转换及管道写入必须在释放锁后执行，避免视频积压导致控制回显延迟。
- 普通 ASCII 字符优先发送带修饰状态的 Android 原生 keycode；非 ASCII 文本继续通过 scrcpy 文本输入，剪贴板粘贴继续使用 scrcpy clipboard 协议。
- 镜像画布应复用已有 `PhotoImage` 和 Canvas image item；尺寸不变时不要每帧删除并重建 Tk 图像对象。
- 当前高画质档位为最高 30 FPS、1440 长边采集和 16 Mbps；子进程与主进程之间使用按实际画布尺寸生成的无损 RGB 帧，同时在帧协议中保留 scrcpy 原始控制坐标。不要重新加入每帧 JPEG 编码/解码，也不要让主进程对每帧重复执行大图缩放。

### HarmonyOS 媒体

- 只实现图片/视频列表、缩略图、高清预览、复制和导出；不要给 HarmonyOS 显示 Android 投屏按钮，也不要把 HDC 强行接到 scrcpy。
- 设备发现使用官方 `hdc list targets -v`，多设备命令必须带 `-t <identifier>`；`Unauthorized` 只能提示用户在设备端授权，不能当作可读设备。
- HDC 查找顺序包含 `PHONE_MEDIA_HDC`、应用内工具目录、PATH、HarmonyOS SDK 环境变量和 DevEco Studio 常见目录。Windows 便携包当前不内置 HDC。
- 优先使用 API 21 起开放的 `/mnt/data/<uid>/media_fuse/Photo/` 及其子目录，只在设备端排序/截断候选并返回最近 100 项。当前 API 24 真机的 HDC shell 会错误解析 `find -exec ... \;`，已验证可用形式是 `find -print0 | xargs -0 stat ... | sort | head`，不要改回逐文件子命令或 `find -exec`。
- 若直接媒体路径不可用，回退到 `mediatool list all` 获取 URI；读取单个资源时执行 `mediatool recv` 导出到 `/data/local/tmp/phone-media-desktop-*`，随后 `hdc file recv`，并在 `finally` 中删除设备端临时文件。
- 鸿蒙读取必须保持只读：禁止调用 `mediatool delete`、`hdc file send` 或对相册路径执行 `rm`。唯一允许删除的是由本应用命名并创建的 `/data/local/tmp/phone-media-desktop-*` 临时导出文件。
- `mediatool` 可能在首次导出前不给出媒体大小。缩略图生成必须先在设备端 `stat` 并执行图片 30 MB、视频 60 MB 和批次 96 MB 上限，不能盲目把未知大小视频拉入内存。
- 鸿蒙缓存按设备隔离，缓存键以稳定媒体 URI/ID 为主，避免首次读取到文件大小后改变缓存键并重复下载。
- 鸿蒙稳定缓存文件旁必须保存来源大小和修改时间元数据；命中缓存前同时校验媒体 ID、来源版本和本地文件大小。同一 URI/路径内容变化时使旧缓存失效，但 `mediatool` 首次从未知大小补齐为已知大小时不得重复下载。
- `mediatool` 输出 `[FAIL]`、`query issue failed` 或其他执行错误时必须向 UI 报告读取失败，不能返回“受支持的空相册”。缩略图传输发生临时超时/断连时清除本次尝试标记，并由 UI 在 30 秒退避后重试。
- HarmonyOS Provider 只能继承通用媒体/有界磁盘缓存抽象，禁止继承 Android Provider；Android 截图、ADB 与 scrcpy 能力必须通过真实 Android Provider 类型判断。
- HDC/媒体库扫描成本高于 ADB MediaStore，完整列表刷新间隔保持至少 9 秒；列表结果仍只保留 100 项，UI 未变化时不重建卡片。
- 2026-08-20 已在真实 HarmonyOS API 24 USB 设备上完成授权与验证：读取最近 100 项（当时为 89 张图片、11 个视频），文件大小均已取得；真实图片缩略图生成、高清预览拉取及大小校验通过。
- 同一真机连续执行 4 次最近媒体刷新，进程 RSS 采样为约 `43.8 -> 43.4 -> 36.2 -> 36.3 MB`，没有随刷新增长。首次/后续列表读取约 2.4/2.1 秒，完整媒体刷新仍保持 9 秒。
- 该 API 24 真机的 `mediatool list all` 返回 `query issue failed`，因此真机验证覆盖的是 API 21+ 直接媒体路径；`mediatool` 回退已做官方格式解析检查，但仍需在支持该命令的另一台真实设备上验证后才能宣称全链路通过。

## 缓存与性能硬约束

项目曾出现 Python 进程占用 7–12 GB 内存的问题。任何修改都必须把内存上界和及时释放视为正确性要求，而非可选优化。

- 最近前 5 张高频图片缓存在磁盘，不把高清原图长期保存在内存。
- 缩略图和高清媒体磁盘缓存必须按设备隔离，并同时设置容量、文件数和过期淘汰策略。
- 高清图片只在详情/复制真正需要时解码；关闭详情或切换媒体后释放 `PIL.Image`、`ImageTk.PhotoImage` 和相关引用。
- 快速切换详情时最多保留一个正在执行的读取和一个最新待处理请求，旧结果到达时必须丢弃。
- 视频封面优先交给短生命周期 FFmpeg 子进程生成，不为缩略图让 OpenCV 长期持有视频解码器。
- 视频播放结束、切换媒体、关闭详情或设备断开时，必须停止解码线程、释放 `VideoCapture` 并终止音频子进程。
- 镜像读取线程、视频线程、刷新线程和 UI 回调队列都必须有界，窗口关闭后不能继续持有 Tk 对象或大图。
- 不连接设备时不得预分配大图、启动镜像/视频解码器或持续创建后台线程。
- 不要依赖 Python GC 最终释放大对象；在生命周期结束点显式断开引用、关闭句柄和子进程。
- 新增缓存前优先使用有上限的磁盘缓存；只有渲染当前画面所需的对象可以短暂驻留内存。
- 保留 `memory_diagnostics.py` 的 5 秒采样和滚动日志。日志只记录大小、数量、线程和进程指标，不记录媒体文件名或内容。

内存日志默认路径：

- macOS：`~/Library/Logs/PhoneMediaDesktop/memory.jsonl`
- Windows：`%LOCALAPPDATA%\PhoneMediaDesktop\Logs\memory.jsonl`
- Linux：`~/.local/state/phone-media-desktop/memory.jsonl`

## 代码结构

- `app.py`：Tkinter UI、媒体模型、iPhone/Android/HarmonyOS Provider、多设备状态、预览、复制和缓存调度。
- `afc_backend.py`：只读的 iPhone AFC 封装、设备发现和设备名称读取。
- `mirror_worker.py`：独立 Android 镜像子进程，负责 scrcpy 解码、最新帧输出和控制命令。
- `memory_diagnostics.py`：跨平台主/子进程内存采样、告警与日志轮转。
- `requirements.txt`：Python 依赖。
- `scripts/build_windows_portable.sh`：构建 Windows x64 便携测试包并集成运行时、ADB、FFmpeg 和 libimobiledevice 运行库。
- `scripts/build_macos_helper.sh`：构建 macOS 相关辅助组件。

Provider 与 UI 之间保持抽象边界。设备相关操作通过 `MediaProvider`/具体 Provider 完成，不要在卡片或预览控件里直接拼 ADB、AFC 命令。跨线程结果统一投递回 Tk 主线程，后台线程不得直接操作 Tk 控件。

## iOS 能力边界与“虫洞投屏”调研结论

当前应用只实现 iPhone 最近媒体访问，没有实现 iPhone 投屏或远程控制。不要把 AFC 当作投屏/触控通道。

对 Wormhole（虫洞投屏）的公开资料调研表明：

- 它是闭源商业产品，公开支持 Windows/macOS 与 iOS/Android，具有文件传输、剪贴板、Android 键位映射和多设备连接；未发现可直接集成的公开 SDK。
- 官方更新记录明确出现过 iOS AirPlay、蓝牙配对和 AssistiveTouch；还写过跳过蓝牙后只能投屏、不能控制。
- 因此合理的技术判断是将 iOS 画面和控制拆成两条通道：AirPlay/有线投屏负责画面，蓝牙 HID 配合 AssistiveTouch 负责鼠标/触控。该结构是根据公开记录得出的推断，不是虫洞官方架构说明。
- GitHub 上 `wormhole-app/wormhole` 是另一款文件传输工具，与虫洞投屏无关。

如果后续增加 iPhone 能力，建议顺序是：

1. 先做“只投屏不控制”的独立原型，优先评估 AirPlay 接收端。
2. 再独立验证蓝牙 HID + AssistiveTouch 的点击、拖动、滚动和键盘输入。
3. 最后才与现有媒体、多设备和窗口布局合并。

不要未经单独技术验证，就承诺纯 Python、AFC 或 USB 一条连接可以完成 iPhone 投屏和控制。iPhone 剪贴板双向同步目前明确暂缓，不属于当前范围。

参考资料：

- Wormhole 官网：<https://er.run/>
- Wormhole 更新记录：<https://er.run/release>
- Apple 辅助触控与指针设备：<https://support.apple.com/zh-cn/111775>
- Apple AirPlay 屏幕镜像：<https://support.apple.com/zh-cn/102661>

## 开发、验证与发布

在项目根目录运行：

```bash
python3 -m pip install -r requirements.txt
python3 app.py
```

每次修改至少执行：

```bash
python3 -m py_compile app.py afc_backend.py mirror_worker.py memory_diagnostics.py
python3 app.py --smoke-test
```

涉及设备连接时再执行对应的真机检查：

```bash
idevice_id -l
adb devices -l
hdc list targets -v
```

验证 UI/缓存/资源生命周期时应覆盖：无设备空闲、设备接入、自动刷新、多设备切换、长列表滚动、快速切换高清预览、视频播放/倍速/关闭、Android 镜像打开/关闭、APK 拖放安装及安装中切换/断开设备、设备突然断开和应用退出。

不要用长时间启动应用代替静态审查。内存问题优先通过代码生命周期、日志和短时间可控真机验证排查；若启动程序进行测试，结束后确认 Python、FFmpeg、ffplay 和镜像子进程均已退出。

Windows 包可以通过以下脚本构建：

```bash
./scripts/build_windows_portable.sh
```

Windows 的 iPhone 功能除了包内的 `libimobiledevice` 运行库，还依赖系统安装 Apple Devices 或 Apple 官方 iTunes 带来的 Apple Mobile Device Support 驱动；应用包无法完全替代该 USB 系统驱动。HarmonyOS 功能当前还要求用户安装 DevEco Studio/HarmonyOS SDK，或通过 `PHONE_MEDIA_HDC` 提供 `hdc.exe`。
