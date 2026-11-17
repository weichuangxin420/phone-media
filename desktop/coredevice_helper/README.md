# CoreDevice 独立辅助进程

此目录的 Python 代码按 GPL-3.0-or-later 提供，使用固定版本 `pymobiledevice3==11.52.1`，与媒体 Provider、Electron 主进程分进程通信，不在它们中导入第三方协议实现。分进程不是自动免除许可证义务；打包必须附带许可证、版本及对应源代码，不能直接复制闭源 Wormhole 二进制。

镜像准备为独立显式操作，默认只读取本机 Xcode 的 `/Library/Developer/DeveloperDiskImages/iOS_DDI/Restore`；不自动下载第三方镜像，不开启开发者模式、不重启手机、不替换已有镜像。个性化会向 Apple 的 `https://gs.apple.com/TSS/controller?action=2` 发送设备 ECID / 芯片参数 / nonce，须用户同意；请求保留 TLS 校验、超时和响应上限，不跟随重定向，不记录请求或签名正文。当前使用重启后失效的临时镜像。

只使用纯文本 primary representation：先读 metadata，不启用 AUTONOTIFY，不解析图片或富文本次级内容；修饰键先单独按下，再发字母，最终 all-up。辅助媒体会话无明确本会话 token 时只关闭自身连接，等待手机 RTCP 超时回收，不使用 stopAll。

构建、功能边界与真机验证状态见 [iOS USB 高级控制](../docs/ios-coredevice-control.md)。镜像准备成功不等于触控、中文输入和剪贴板已经全部通过。
