Phone Media · Windows x64 iPhone USB 连接
交互安装默认使用 libusb0 + netmuxd 0.4.4，登录启动可以单独取消。仅支持一台正常模式的 VID_05AC&PID_12A8 iPhone。
请退出 Apple 设备和 iTunes，接入手机并解锁，按提示确认信任。安装驱动需要管理员权限，Apple 设备、iTunes 和照片导入可能无法使用。
未接手机时先安装组件，之后每分钟检查一次，出现一台支持的 iPhone 后绑定。可在 Phone Media 设置中点「检查 iPhone 驱动」。
静默安装需明确传入 /EnableIosUsbStack 并以管理员身份运行。/NoIosUsbLogin 关闭登录启动。
驱动安装失败时，请接回原手机并重新运行安装器。卸载时保持原手机连接，允许管理员操作，待恢复完成后再打开 Apple 设备。
仅监听 127.0.0.1:27015。组件安装目录为 %ProgramFiles%\Phone Media USB。无需修改系统安全策略。
