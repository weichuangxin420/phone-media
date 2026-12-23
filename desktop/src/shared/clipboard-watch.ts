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

export interface IosClipboardConditions {
  /** 已有投屏会话或正在启动投屏：投屏控制通道优先，常驻会话必须让位。 */
  mirrorActive: boolean;
  sidecarRunning: boolean;
  quitting: boolean;
}

/**
 * 返回应该预热未投屏 iPhone 剪贴板常驻会话的设备 key；不该预热时返回 null。
 *
 * 与 Android 的后台双向同步不同，iPhone 常驻会话只服务手动 Cmd(Ctrl)+V 写入，
 * 不在后台读取手机剪贴板、不改动电脑剪贴板。开发者镜像/系统版本等前置条件由
 * sidecar 在建连时校验并给出退避，这里只按设备类型与连接状态做粗筛。
 */
export function iosClipboardTarget(
  snapshot: ClipboardWatchSnapshotLike | null,
  conditions: IosClipboardConditions,
): string | null {
  if (conditions.quitting || !conditions.sidecarRunning || conditions.mirrorActive) return null;
  if (snapshot === null || snapshot.activeKey === null) return null;
  const device = snapshot.devices.find((item) => item.key === snapshot.activeKey);
  if (device === undefined) return null;
  if (device.kind !== "iphone" && device.kind !== "wpd") return null;
  const detail = device.detail.toLowerCase();
  if (detail.includes("offline") || detail.includes("离线") || detail.includes("未信任")) return null;
  return device.key;
}
