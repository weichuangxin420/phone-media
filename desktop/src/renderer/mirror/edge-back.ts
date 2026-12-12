/**
 * Android 投屏的侧边滑动返回判定。
 *
 * 只负责纯几何判断，不依赖 DOM；MirrorWindow 在指针按下时记录起点，
 * 在抬起时决定是否改发系统返回键。iPhone 不走这里。
 */

/** 画面左右两侧各 6% 宽度视为边缘起手区。 */
export const ANDROID_EDGE_BACK_ZONE = 0.06;

/** 从边缘向画面中心至少滑过 18% 宽度才触发。 */
export const ANDROID_EDGE_BACK_MIN_DISTANCE = 0.18;

/** 超过 900ms 的慢速拖动不当作返回手势。 */
export const ANDROID_EDGE_BACK_MAX_DURATION_MS = 900;

export type AndroidEdgeBackSide = "left" | "right";

export interface AndroidEdgeBackStart {
  side: AndroidEdgeBackSide;
  x: number;
  y: number;
  startedAt: number;
}

function finiteUnit(value: number): boolean {
  return Number.isFinite(value) && value >= 0 && value <= 1;
}

/** 判断按下点是否落在左/右边缘起手区；中间区域返回 null。 */
export function androidEdgeBackStart(
  x: number,
  y: number,
  startedAt: number,
): AndroidEdgeBackStart | null {
  if (!finiteUnit(x) || !finiteUnit(y) || !Number.isFinite(startedAt)) {
    return null;
  }
  if (x <= ANDROID_EDGE_BACK_ZONE) {
    return { side: "left", x, y, startedAt };
  }
  if (x >= 1 - ANDROID_EDGE_BACK_ZONE) {
    return { side: "right", x, y, startedAt };
  }
  return null;
}

/**
 * 抬起时判断是否构成边缘返回：方向朝画面中心、横向位移足够、
 * 纵向偏移不过大，且手势没有拖得太慢。
 */
export function androidEdgeBackTriggered(
  start: AndroidEdgeBackStart,
  x: number,
  y: number,
  endedAt: number,
): boolean {
  if (!finiteUnit(x) || !finiteUnit(y) || !Number.isFinite(endedAt)) {
    return false;
  }
  const elapsed = endedAt - start.startedAt;
  if (elapsed < 0 || elapsed > ANDROID_EDGE_BACK_MAX_DURATION_MS) {
    return false;
  }
  const dx = start.side === "left" ? x - start.x : start.x - x;
  // 浮点减法可能把正好等于阈值的位移算成 0.17999999999999994。
  if (dx + 1e-9 < ANDROID_EDGE_BACK_MIN_DISTANCE) {
    return false;
  }
  const dy = Math.abs(y - start.y);
  return dy <= Math.max(0.06, dx * 0.6);
}
