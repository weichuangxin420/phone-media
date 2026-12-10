/**
 * iOS 安装事件归属判定：主进程给每次安装生成 installId，对话框只消费自己的事件。
 *
 * 事件可能先于 installIosApp 的返回值到达；此时 installId 仍为 null，但 busy
 * 已经置位，允许接收并绑定第一个事件。空闲时忽略任何事件，避免旧安装串台。
 */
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
