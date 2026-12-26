const results = new Map([
  ["netmuxd", "驱动正常。libusb0 已绑定，netmuxd 已通过 USB 识别这台 iPhone。"],
  ["apple", "Apple USB 通道正常，已识别这台 iPhone。"],
  ["waiting", "组件已安装。请关闭 Apple 设备和 iTunes，连接并解锁一台 iPhone，等待约一分钟后再检查。"],
  ["disconnected", "未检测到支持的 iPhone。请检查数据线并解锁手机后重试。"],
  ["multiple", "请只连接一台 iPhone 后重试。"],
  ["binding", "USB 驱动绑定异常。请重新连接 iPhone，仍失败时重新运行安装器。"],
  ["stopped", "libusb0 已绑定，但 netmuxd 未监听。请退出 Apple 设备和 iTunes，重新打开 Phone Media。"],
  ["appleStopped", "Apple USB 服务未启动。请打开 Apple 设备或安装 Phone Media 的 iPhone 连接驱动。"],
  ["conflict", "本机 27015 端口被其他程序占用，请退出冲突的设备管理程序再试。"],
  ["missing", "USB 服务未识别这台 iPhone。请解锁手机、确认信任并重新连接。"],
  ["unsupported", "请在 Windows 安装版中检查驱动。"],
]);

export function driverResult(code: string): string {
  return results.get(code) ?? "未能完成驱动检查，请稍后重试。";
}
