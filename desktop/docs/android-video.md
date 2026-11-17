# Android 投屏画质与帧率

2026-11-11：桌面端优先采用手机 MediaCodec → USB/ADB → H.264 → WebCodecs/canvas。Tk 主应用不变；macOS iPhone 后续改动见 [iOS USB 采集](ios-usb-capture.md)。

## 对比依据

本地 `wormhole-reversed/docs/PhoneMedia逐模块CR与Wormhole对比.md` 第 08 节及 `recovered/android/app/src/main/java/o000OooO/o0000O0.java` 显示，Wormhole 直接使用 MediaCodec 编码 AVC、独立视频 socket 和帧元数据。此前 Phone Media 的 H.264→JPEG→multipart img 多出一次有损压缩和两次桌面编解码；60Hz pacer 的重复发送也不能证明独立帧率。

本次采用公开开源的 [scrcpy 3.3.4 协议](https://github.com/Genymobile/scrcpy/blob/v3.3.4/doc/develop.md)，没有复制 Wormhole 二进制或反编译代码。固定 server SHA-256 来自[官方发布清单](https://github.com/Genymobile/scrcpy/releases/download/v3.3.4/SHA256SUMS.txt)：`8588238c9a5a00aa542906b6ec7e6d5541d9ffb9b5d0f6e1bc0e365e2303079e`。许可证与来源随安装包分发。

## 显示与资源约束

- `native` 使用设备尺寸，编码器对齐到 8 像素；1080p / 720p 按短边限制，均不放大原图，均以 60 fps 为上限。
- MediaCodec 的微秒 PTS 与关键帧标记原样传给客户端。Annex-B 关键帧带 SPS/PPS，解码配置读取实际 profile/level，遵循 [W3C AVC WebCodecs 规范](https://www.w3.org/TR/webcodecs-avc-codec-registration/)。画面不转 JPEG。
- 每包 ≤8 MiB；GOP ≤12 MiB / 120 包；每客户端 ≤8 包 / 12 MiB；慢客户端重新等待关键帧，避免带着缺失的参考帧继续解码。
- 渲染层最多 4 个在途解码包。正常 GOP 成簇交付时等待 `dequeue`，持续 250 ms 无容量才复位并等待关键帧。仅保留一个待绘制 VideoFrame，覆盖、绘制和关闭时均调用 `close()`；隐藏窗口跳过解码。
- 实际 canvas 绘制次数通过渲染性能采样记录；当前精简窗口已移除底栏帧率读数。后端每 10 秒记录 sourceFps、码流大小和客户端数，不记录画面或设备 ID。
- server 只经当前设备的 `adb -s` 启动，手机仅产生随机命名的临时 JAR 和 abstract socket；不安装 APK。只移除本会话创建的 ADB forward 与临时 JAR。画面只在 loopback 上交付；音频与 server 主动剪贴板监听关闭。

## 持续控制、输入与剪贴板（验证中）

新 H.264 会话在同一个 server 上建立独立的持久控制 socket，触控为 down / move / up / cancel，不再把每一段移动转换成单次 `adb shell input swipe`。旋转、失焦、停止和切换会话会释放触点；坐标绑定该会话编码尺寸与当前设备。

Unicode 文字通过 64 KiB 有界的 UTF-8 剪贴板包传输，等待 ACK 后读回确认；手动电脑→手机粘贴、手机→电脑复制和默认关闭的前台文字互通由主进程控制。启用时只建立基线，不立即覆盖原剪贴板；窗口失焦后停止互通，回到前台重新建立基线；不传图片/文件、不记录文字内容。旧 ADB 兼容通道仍只支持 ASCII。

真实 Android 已看到同一 pointer 的 down / move / up，以及完整中文 / emoji 剪贴板往返；但短距离拖动不能代替长按拖动验收。当前设备的搜狗输入法 / 浏览器对注入的粘贴按键有丢字，手动点击手机输入法粘贴可保留全文；**中文输入整体兼容性尚未通过**，持续连接、长时间剪贴板互通和更多输入法也未完成真机验收。

## 验证

离线测试覆盖 SPS 裁剪尺寸、短边档位、GOP 上限、慢客户端关键帧恢复、帧时间戳和长度检查，以及一整组 GOP 成簇到达时不会重复复位解码器。真机结果与具体限制记录在 `desktop/artifacts/manual-test/android-video-20261111/report.md`；单机结果不是所有设备的稳定帧率承诺。
