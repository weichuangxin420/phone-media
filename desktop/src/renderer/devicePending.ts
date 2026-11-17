/**
 * 「设备已枚举但 activeKey 为空」的兜底展示（纯函数，便于单测）。
 *
 * 主进程/Provider 偶尔会出现设备已在列表里、但暂时没有可读取的媒体通道。
 * 如果一直按骨架屏处理，用户会以为界面卡死；超时后必须给出可重试的提示，
 * 但不伪造任何设备或媒体数据。
 */

export const DEVICE_PENDING_TIMEOUT_MS = 9000;

export interface DevicePendingGate {
  deviceCount: number;
  activeKey: string | null;
  devicesError: string | null;
  /** 等待时间是否已超过 DEVICE_PENDING_TIMEOUT_MS。 */
  timedOut: boolean;
}

export function shouldShowDevicePending(gate: DevicePendingGate): boolean {
  return (
    gate.deviceCount > 0 &&
    gate.activeKey === null &&
    gate.devicesError === null &&
    gate.timedOut
  );
}
