import type { DeviceInfo } from "../shared/contract";

/**
 * 设备列表的可见性判断（纯函数，便于单测）。
 *
 * DeviceInfo 没有独立的 state 字段，离线状态只体现在 detail 文案里：
 * HarmonyOS 掉线后 HDC 仍会枚举到它（detail 为 `HarmonyOS · HDC Offline`），
 * Android 的 ADB 离线状态是 `Android · ADB offline`。这些设备已经无法读取，
 * 不应该出现在侧栏里（用户 2026-12-01 反馈）。
 *
 * 未授权 / 等待授权不在此列：它们仍需要用户到手机上点允许，必须保持可见。
 */
export function isOfflineDevice(device: Pick<DeviceInfo, "detail">): boolean {
  const detail = (device.detail ?? "").toLowerCase();
  return detail.includes("offline") || detail.includes("离线");
}

/** 侧栏只展示当前可读取的设备；离线设备保留在 Provider 列表里供自动切回。 */
export function visibleDevices(devices: DeviceInfo[]): DeviceInfo[] {
  return devices.filter((device) => !isOfflineDevice(device));
}
