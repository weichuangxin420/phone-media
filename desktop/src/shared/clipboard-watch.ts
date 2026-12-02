/** 无投屏时后台剪贴板同步的目标设备判定（纯函数，便于单测）。 */

export interface ClipboardWatchDeviceLike {
  key: string;
  kind: string;
  detail: string;
}

export interface ClipboardWatchSnapshotLike {
  activeKey: string | null;
  devices: ClipboardWatchDeviceLike[];
}

export interface ClipboardWatchConditions {
  /** 已有投屏会话：投屏自带同步，后台 watch 必须让位。 */
  mirrorActive: boolean;
  sidecarRunning: boolean;
  quitting: boolean;
}

/**
 * 返回应该跑后台剪贴板同步的设备 key；不该跑时返回 null。
 *
 * 只支持 Android 当前设备：iPhone 的剪贴板没有等价的低成本后台读取通道。
 * 未授权/离线设备跳过，避免每 3 秒重试一次注定失败的连接。
 */
export function clipboardWatchTarget(
  snapshot: ClipboardWatchSnapshotLike | null,
  conditions: ClipboardWatchConditions,
): string | null {
  if (conditions.quitting || !conditions.sidecarRunning || conditions.mirrorActive) return null;
  if (snapshot === null || snapshot.activeKey === null) return null;
  const device = snapshot.devices.find((item) => item.key === snapshot.activeKey);
  if (device === undefined || device.kind !== "android") return null;
  if (device.detail.includes("未授权") || device.detail.includes("离线")) return null;
  return device.key;
}
