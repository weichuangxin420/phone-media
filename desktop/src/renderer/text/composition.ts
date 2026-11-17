/**
 * 输入法组合（composition）判定（纯函数，便于单测）。
 *
 * 中文/日文输入法在候选词确认期间会触发 keydown；此时按键属于输入法，
 * 不能 preventDefault、不能触发发送，也不能劫持方向键。Chromium 在部分平台
 * 组合期间 event.isComposing 为 false，但 keyCode 固定为 229，需一并判断。
 */
export function isCompositionKeyEvent(isComposing: boolean, keyCode: number): boolean {
  return isComposing || keyCode === 229;
}
