# 投屏模式适配 macOS 触控板：可行性与方案评估（2026-11-12）

> 本文前半部分保留 2026-11-12 对 0.1.15（协议 14）的历史评估；它不代表当前实现。2026-11-13 的 Android 常驻通道优化、协议 15 锚点和验证边界见第 8 节。iPhone 已有独立 CoreDevice 路线，本次不改变它。

## 1. 结论

**可行，且不需要改协议**：`scroll` 输入命令（`deltaX` / `deltaY`）在契约、IPC、sidecar、控制层都已存在，问题只在于**渲染层的滚轮到手势映射是按「鼠标滚轮档位」写的，不适配触控板的连续像素流**。

- 只做「触控板手感修正」（距离按比例、限速、单飞、横向、方向）：渲染层 + 控制层，估 1–1.5 人日，风险低。
- 想要「60fps 跟手、双指捏合缩放、真正的惯性」：必须换成设备内注入通道（scrcpy-server 那类），估 3–5 人日，涉及新增随包二进制/协议/安全复核，另算。
- iPhone 走蓝牙 HID，控制层已有 62.5Hz 插值触摸，理论上比 Android 更容易做顺滑，但**HID 配对本身仍未真机验证**，优先级排在 Android 之后。

## 2. 现状：为什么现在用触控板会「一跳一跳」

### 2.1 渲染层映射（`MirrorWindow.tsx` 1757–1800）

```
WHEEL_FLUSH_MS = 80, WHEEL_STEP_PX = 100
accum = clamp(accum + deltaY / 100, -4, 4)      // 首个事件起 80ms 后必 flush，不因后续事件顺延
flush → sendInput({ type:"scroll", deltaX:0, deltaY: clamp(accum,-1,1) })   // 任何 ≥1 都被压成 1
```

### 2.2 设备侧映射（`mirror_control.py` 380–399）

```
SCROLL_SWIPE_DURATION_MS = 120, MAX_SCROLL_RATIO = 0.45
input swipe centerX centerY → centerX centerY ∓ 0.45×高 120ms    // 一次 45% 屏高的整段手势
```

### 2.3 折算出来的实际手感

| 场景 | 现在发生什么 |
|---|---|
| 触控板轻滑一下（80ms 内累计 10–40px） | 100px 阈值一除就是 0.1–0.4，但 flush 时只要非零就按 0.45 屏高滑一次 → 放大 30–150 倍 |
| 触控板连续滑 1 秒 | 每 80ms 一批 → **12 次 × 45% 屏 ≈ 5.4 屏/秒**，且每次是独立手势（各带一次 fling） |
| 鼠标滚轮一格（deltaY≈100） | 一次 45% 屏，本身也偏大，但至少可预期 |
| 双指横滑 | **完全不响应**：`if (deltaY === 0) return` 且 `deltaX: 0` 写死 |
| 持续滚动 | 渲染层对 scroll 没有单飞保护，每次 flush 都 `void sendInput(...)`；侧车控制执行器 2 线程、单次 adb 约 120–200ms → 越滚越积压、延迟越滚越大 |

### 2.4 设备侧真实成本（真机 Xiaomi 14 / Android 16 / SDK 36 实测）

| 命令 | 实测 wall time |
|---|---|
| `adb shell true`（纯通道） | 20 ms |
| `input roll 0 0` | 60–110 ms |
| `input scroll --axis VSCROLL,0` | 60–90 ms |
| `input swipe … 40ms` | 120–150 ms |

结论：**每条 `input` 都要新起一次 Java 进程，稳定上限约 9–13 次/秒**。这就是「跟手」的硬天花板——60fps 逐帧注入在这条线上不可能，除非换注入通道（方案 C）。

## 3. macOS 触控板事件的事实与坑

1. Chromium 在 macOS 上把触控板两指滚动投成 `wheel`：`deltaMode=0`（像素）、delta 是小数、频率 60–120Hz，单次 |deltaY| 常见 1–12。
2. **没有 phase**：`NSEvent.phase` / `momentumPhase` 不暴露给网页。手指离开后系统会继续补一段惯性 wheel 事件，网页侧无法区分「手指还在动」和「惯性尾巴」——只能靠 delta 递减的启发式。
3. `ctrlKey + wheel` 是 macOS 的捏合缩放手势；当前被丢弃（对我们暂时无害，将来可映射捏合）。
4. 自然滚动方向：两指上滑 → `deltaY > 0` → 现有映射让手指从下往上滑 → 内容上移，**方向语义是对的**，但真正手感必须用真机+真触控板确认（我这里无法产生真实触控板手势）。
5. 鼠标滚轮 vs 触控板无法可靠区分；**不要**按设备类型分支，按「累计像素 + 限速」建模对两者都成立。

## 4. 方案

### 方案 A：重写滚轮→滚动映射（推荐先做，1 人日）

渲染层：
- 累计像素 `accumPx += deltaY`（不再除 100）；维护 `pending` 与 `inFlight`，**单飞**：上一笔返回前不再发新请求，只更新累计（自然合并）。
- 每笔距离 = `min(accumPx × sensitivity, 0.12 × 视口高)`，`sensitivity ≈ 1.0`（CSS px 对 CSS px）；发完扣减 `accumPx`。
- 空闲 120–160ms 且无在飞 → 收尾清零；不要「首事件起 80ms 必 flush」。
- 横向支持：`deltaX` 同法映射，超过 1.5 倍主轴时做轴锁定，避免斜向漂移。
- 换算成现有契约：`deltaY = stepPx / (0.45 × 视口高)`，再夹取到 ±1，控制层不用改也能立即见效。

控制层（同批小改）：
- 单笔 swipe 距离上限从「45% 屏高」降到「≤12% 屏高」，时长 60–80ms；滚动锚点从固定屏幕中心改为**最后一次指针位置**（更符合「我在看的地方在滚」）。

效果：1 秒连续滑动 = 约 8–12 笔小步，总位移≈手指位移×屏幕缩放比，不再 5.4 屏/秒；延迟不再累积。

### 方案 B：控制层改用 `input scroll --axis VSCROLL/HSCROLL`（+0.5 人日）

- Android 16 已实测支持 `input scroll --axis VSCROLL,<n>`（60–90ms/次），语义就是 ACTION_SCROLL：**不产生按下动作**，不会误触内容、不会触发长按，且天然支持横向（HSCROLL）与小数。
- 单位需要**真机标定**：在设置列表 / Chrome / 微信里注入若干单位，截图量内容位移，得到「每单位 ≈ 多少设备像素」，再换算成每笔的 axis 值。
- 兼容性：部分自绘视图/游戏不响应 ACTION_SCROLL，需要「先试 scroll，无位移回退 swipe」或设置页提供「兼容模式（滑动代替滚动）」开关。老 Android（<12）没有 `input scroll`，回退方案 A 的 swipe。

### 方案 C：设备内注入通道（想要 60fps / 捏合才需要，3–5 人日）

- 随包塞一个 scrcpy-server 式 jar，通过 `adb push` + `app_process` 起常驻进程，走 local socket 注入 MotionEvent：可 60–120Hz 连续 MOVE、真实双指捏合、双指手势。
- 代价：新增二进制与版本管理、自建协议、生命周期/崩溃清理、Windows 与 macOS 双端打包、安全复核（等价于自建一个远程输入通道，必须只监听本地且带 token）。诊断与日志也要另写一套。
- 不建议现在做；方案 A+B 的手感已经能覆盖「刷列表、看长截图」。

### iPhone（对应 `iphone_control.py` 245–249）

- 现状：`deltaY/500` 后夹 ±0.4 → 一次 20% 屏高、160ms 的插值滑动；同样是「一大步」模型。
- 已有能力：HID 触摸在同一手势内按 16ms 步长插值（62.5Hz），所以 iPhone 侧可以做到比 Android 更顺滑——但蓝牙 HID 配对仍未真机验证，建议等配对通过后再按方案 A 的累计模型重写这一处。

## 5. 验收方法（评估阶段已确认可行）

1. 纯函数单测：累计/限速/单飞合并/轴锁定/空闲收尾/方向/夹取（`tests-renderer`）。
2. CDP 合成 wheel 序列（真实事件通道，不是 mock 设备）：触控板慢滑（30×6px/300ms）、快扫（3×80px）、横滑、鼠标一格（100px），断言发出的 scroll 笔数、单笔大小、间隔，以及设备侧实际位移（截图差分 / `dumpsys`）。
3. 真机标定 `input scroll` 单位（设置列表、Chrome、微信各一次）。
4. **手感必须由你用真触控板验收**：自动化只能保证「距离比例、限速、无积压」，无法替代「顺不顺」的判断。

## 6. 风险与未验证

- 惯性尾巴：系统补的 momentum wheel 无法区分；用 `input scroll`（无 fling）时它反而接近自然惯性，但要防「总位移翻倍」——可对递减 delta 做阻尼或对单次连滑设总距离上限。
- 若用 swipe + 系统惯性，会和 Android 自己的 fling 叠成两次惯性 → 优先 axis scroll。
- 部分 App 忽略 ACTION_SCROLL、且没有回执可判断 → 只能回退或给开关。
- 触控板手感随 macOS「自然滚动」设置变化，必要时设置页加「滚动方向」开关（现在没有）。
- 未验证：其它 Android 机型/版本；iPhone 蓝牙 HID；Windows 触摸板（Windows 上的 precision touchpad 同样发 wheel，方案 A/B 可直接复用，但未在 Windows 安装版验证）。

## 7. 建议

先做 **A + B**（约 1.5 人日，含单测与真机标定），把「一跳一跳」变成「按手指距离连续小步滚动」；C 留作后续可选。iPhone 等蓝牙 HID 配对验证后再接。

## 8. 当前实现与验证（2026-11-13）

当前 Android H.264 已采用固定版本 scrcpy 3.3.4 的常驻控制 socket，不能再用前文逐次启动 `adb input` 的成本推断当前延迟。本次只优化 macOS 的 Android 触控板路径，不改变 Tk、iPhone CoreDevice 或蓝牙输入。

### 停手拖尾

- 渲染层 `TrackpadScrollPump` 最小间隔 16ms，真正等待控制队列完成后再发下一步；待发量最多两步（共 12.6% 屏），32ms 前的输入不补发。反向输入立即放弃旧方向积压，主轴锁定后丢弃副轴残量。
- 设备端仍以 8ms 最小间隔、每步最多 4.5% 屏连续移动；超过 60ms 的待发量丢弃。空闲 45ms 后结束，不再轮询后额外等待一个步进周期。
- 纵向用 `ACTION_CANCEL` 结束手势，避免 macOS wheel 惯性之后再叠加一次 Android fling；随后原子发送 `ACTION_UP`，是因为固定版本 scrcpy 的 pointer 表只在 UP 时删除触点。依据：[Android MotionEvent](https://developer.android.com/reference/android/view/MotionEvent#ACTION_CANCEL)、[scrcpy 3.3.4 Controller](https://github.com/Genymobile/scrcpy/blob/v3.3.4/server/src/main/java/com/genymobile/scrcpy/control/Controller.java)、[PointersState](https://github.com/Genymobile/scrcpy/blob/v3.3.4/server/src/main/java/com/genymobile/scrcpy/control/PointersState.java)。
- 失焦、切设备、会话变化、鼠标接管和关闭清理定时器与待发量，释放滚动租约，不能释放其它租约的触点。

### 左右滑动

- 轴锁定比较同单位 CSS 像素，而非先除以不同的屏宽/高，避免竖屏把轻微横向漂移错误放大。
- 协议 15 为 `scroll` 增加成对可选的 `x/y`，渲染层、主进程、preload、sidecar 同步；省略时仍为屏幕中心。起点固定在鼠标所指区域，避免指向顶部轮播却拖动屏幕中间的列表；同一次设备手势内不随鼠标移动跳点。
- 横向有效拖动正常 UP，让轮播/分页吸附；净横移不足 2.5% 屏宽时取消，避免极小漂移触发点击。不能把所有横向手势都 CANCEL，否则部分轮播会回弹。

### 已做检查与边界

- TypeScript 类型检查通过；前端纯函数测试 189 项通过（其中触控板 27 项），后端离线测试 463 项通过，另外 13 项真实设备测试未自动运行。覆盖单飞、突发/过期、反向、取消、恢复、横向轴锁定、锚点校验与传递、CANCEL/UP、租约和线程退出。离线 socket 测试不等于手机交互测试。
- macOS 0.1.16（协议 15）已重新构建安装，ad-hoc 深度签名检查通过，包内无 Python 缓存。当前安装版 Android 控制与 sidecar 源码逐字节一致。
- 在真实 Xiaomi 14 / Android 16 的安装版上，纵向原生滚轮能移动列表，随后再次观察列表布局位置不再移动；反向滚轮能返回。普通鼠标横向拖动将商品图从第 1 张切到第 2 张。
- 本机自动化工具尝试左右滚轮时，控制统计未出现对应 scroll 请求，因此没有用这项结果断言触控板翻页通过或失败；真实双指横滑与物理停手手感仍待用户确认。
- macOS 惯性 wheel 不提供可靠的 DOM phase/momentumPhase，本次没有声称屏蔽系统惯性，也没有实现捏合缩放。Windows 原生安装版、其它 Android 机型与 iPhone 输入未在本轮做真机回归。

证据与旧版本备份位于被忽略的 `desktop/artifacts/manual-test/android-trackpad-20261112.ijbAka/`，不包含文案草稿正文、设备 ID 或业务操作。
