/**
 * 系统“打开方式”收到安装包（.apk / .hap / 鸿蒙 .app）后，决定现在安装、继续等设备列表，还是给中文提示。
 *
 * 冷启动时主进程会先把请求缓冲到渲染层 ready，此时设备列表可能还没回来；
 * 这里最多等 20 秒，并在设备列表就绪后留 1.5 秒给自动选中当前设备。
 */
import type { DeviceInfo } from "../../shared/contract";

export const APK_OPEN_DEVICE_GRACE_MS = 1500;
export const APK_OPEN_DEVICE_WAIT_MS = 20_000;

export type InstallPackageKind = "android" | "harmony";

export type ApkOpenDecision =
  | { action: "install" }
  | { action: "wait" }
  | { action: "reject"; message: string };

/** 根据文件后缀判断安装包类型；缺省按 Android APK 处理以兼容既有调用。 */
export function packageKindFromPath(filePath?: string | null): InstallPackageKind {
  if (typeof filePath !== "string") return "android";
  const lower = filePath.trim().toLowerCase();
  if (lower.endsWith(".hap") || lower.endsWith(".app")) {
    return "harmony";
  }
  return "android";
}

/** 只有真实可用的匹配设备才能作为安装目标；其余设备给出针对性中文提示。 */
export function apkOpenRejectMessage(
  device: DeviceInfo | null,
  packageKind: InstallPackageKind = "android",
): string {
  if (packageKind === "harmony") {
    if (device === null) {
      return "请先连接并在左侧选择一台 HarmonyOS 设备，再打开鸿蒙安装包。";
    }
    switch (device.kind) {
      case "iphone":
        return "当前选中的是 iPhone，.hap / .app 只能安装到 HarmonyOS 设备。";
      case "android":
        return "当前选中的是 Android 手机，.hap / .app 只能安装到 HarmonyOS 设备。";
      case "wpd":
        return "当前连接的是 Windows 手机通道，.hap / .app 只能安装到 HarmonyOS 设备。";
      case "harmony":
        return "当前 HarmonyOS 设备还没有准备好，请稍后重试。";
      default:
        return "当前设备不支持安装 HarmonyOS 安装包。";
    }
  }
  if (device === null) {
    return "请先连接并在左侧选择一台 Android 手机，再打开 APK 安装包。";
  }
  switch (device.kind) {
    case "iphone":
      return "当前选中的是 iPhone，APK 只能安装到 Android 手机。";
    case "harmony":
      return "当前选中的是 HarmonyOS 设备，APK 只能安装到 Android 手机。";
    case "wpd":
      return "当前连接的是 Windows 手机通道，APK 只能安装到 Android 手机。";
    case "android":
      return "当前 Android 设备还没有准备好，请稍后重试。";
    default:
      return "当前设备不支持安装 Android APK。";
  }
}

export function decideApkOpen(
  device: DeviceInfo | null,
  deviceListReady: boolean,
  waitedMs: number,
  packagePath?: string,
): ApkOpenDecision {
  const packageKind = packageKindFromPath(packagePath);
  if (device !== null && device.kind === packageKind && device.identifier.trim().length > 0) {
    return { action: "install" };
  }
  if (!deviceListReady) {
    return waitedMs < APK_OPEN_DEVICE_WAIT_MS
      ? { action: "wait" }
      : { action: "reject", message: "读取设备列表超时，请稍后重试。" };
  }
  if (waitedMs < APK_OPEN_DEVICE_GRACE_MS) {
    return { action: "wait" };
  }
  return { action: "reject", message: apkOpenRejectMessage(device, packageKind) };
}
