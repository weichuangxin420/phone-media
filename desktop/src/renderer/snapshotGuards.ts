/**
 * 设备/媒体快照的请求代际与设备 key 校验（纯函数，便于单测）。
 *
 * 设备轮询、手动切换设备和媒体重试可能并发：先发出、后返回的请求会把已经
 * 切换到的设备或媒体回退成旧状态。所有响应落地前必须同时确认：
 * 1. 它仍属于最新一次请求（代际号）；
 * 2. 设备快照不能覆盖等待中的手动选择，媒体快照必须仍属于当前 activeKey。
 */

/** 响应仍属于最新一次请求时才允许落地。 */
export function isLatestRequest(requestSeq: number, latestSeq: number): boolean {
  return requestSeq === latestSeq;
}

export interface DeviceSnapshotGate {
  /** 发起该请求时分配的代际号。 */
  requestSeq: number;
  /** 当前最新代际号。 */
  latestSeq: number;
  /** 正在等待结果的设备 key；没有手动选择时为 null。 */
  pendingDeviceKey: string | null;
  /** 响应里的 activeKey。 */
  snapshotActiveKey: string | null;
  /** 响应里当前仍存在的设备 key 列表。 */
  snapshotDeviceKeys: readonly string[];
}

/**
 * 设备快照是否可以落地。
 * 旧代际直接丢弃；手动选择尚未完成时，只接受已经切到目标设备的快照，
 * 否则轮询响应会把 activeKey 回退到切换前的设备。
 */
export function shouldApplyDeviceSnapshot(gate: DeviceSnapshotGate): boolean {
  if (!isLatestRequest(gate.requestSeq, gate.latestSeq)) {
    return false;
  }
  const pending = gate.pendingDeviceKey;
  if (pending === null) {
    return true;
  }
  // 选择目标已从设备列表消失（拔线/断开）时允许快照落地，避免界面卡在幻影设备上。
  if (!gate.snapshotDeviceKeys.includes(pending)) {
    return true;
  }
  return gate.snapshotActiveKey === pending;
}

export interface MediaSnapshotGate {
  requestSeq: number;
  latestSeq: number;
  /** 发起请求时固定的设备 key。 */
  requestedDeviceKey: string;
  /** 响应到达时的当前 activeKey。 */
  currentDeviceKey: string | null;
  /** 响应自带的 deviceKey。 */
  snapshotDeviceKey: string | null;
}

/**
 * 媒体快照是否可以落地。
 * retryMedia 会固定发起时的 deviceKey；切设备后旧响应即使是最新代际也不能写进新设备。
 */
export function shouldApplyMediaSnapshot(gate: MediaSnapshotGate): boolean {
  if (!isLatestRequest(gate.requestSeq, gate.latestSeq)) {
    return false;
  }
  if (gate.currentDeviceKey === null || gate.requestedDeviceKey !== gate.currentDeviceKey) {
    return false;
  }
  return gate.snapshotDeviceKey === gate.requestedDeviceKey;
}
