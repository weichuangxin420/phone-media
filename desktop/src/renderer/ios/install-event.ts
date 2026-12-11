/**
 * iOS 安装事件归属判定：主进程给每次安装生成 installId，对话框只消费自己的事件。
 *
 * 事件可能先于 installIosApp 的返回值到达；此时 installId 仍为 null，但 busy
 * 已经置位，允许接收并绑定第一个事件。空闲时忽略任何事件，避免旧安装串台。
 */
/**
 * WPD 不区分手机与 U 盘/移动硬盘，只有名称或详情里认出 Apple 设备才当作 iPhone。
 * 与 app.py 的 WPD Apple 排序使用同一组关键字。
 */
const IOS_INSTALL_WPD_LABEL = /apple|iphone|ipad/i;

function matchesIosInstallWpdLabel(
  deviceName: string | null | undefined,
  deviceDetail: string | null | undefined,
): boolean {
  return IOS_INSTALL_WPD_LABEL.test(`${deviceName ?? ""} ${deviceDetail ?? ""}`);
}

/**
 * 「安装 iOS 应用」入口：macOS 只对 iPhone 显示；Windows 对 iPhone 与名称/详情像
 * Apple 设备的 WPD 设备显示，后者点击时先引导切换到 AFC 通道（WPD 快照没有 UDID，
 * 不能直接安装）。非 Apple 的 WPD 设备（U 盘/移动硬盘）不显示入口。
 */
export function canInstallIosApp(
  platform: string | null | undefined,
  deviceKind: string | null | undefined,
  deviceName?: string | null,
  deviceDetail?: string | null,
): boolean {
  if (platform === "darwin") return deviceKind === "iphone";
  if (platform === "win32") {
    if (deviceKind === "iphone") return true;
    return deviceKind === "wpd" && matchesIosInstallWpdLabel(deviceName, deviceDetail);
  }
  return false;
}

/** Windows 的 WPD 设备需要先切到 AFC 通道，点击安装入口时应提示而不是打开对话框。 */
export function iosInstallNeedsAfc(
  platform: string | null | undefined,
  deviceKind: string | null | undefined,
): boolean {
  return platform === "win32" && deviceKind === "wpd";
}

export interface IosInstallEventGate {
  accept: boolean;
  installId: string | null;
}

export function gateIosInstallEvent(
  currentId: string | null,
  eventId: string,
  busy: boolean,
): IosInstallEventGate {
  if (currentId === null) {
    return busy ? { accept: true, installId: eventId } : { accept: false, installId: null };
  }
  return { accept: currentId === eventId, installId: currentId };
}
