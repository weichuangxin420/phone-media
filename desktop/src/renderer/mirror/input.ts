import type { MirrorInputEvent, MirrorInputRequest, MirrorSessionInfo } from "../../shared/contract";

const CONTROL_QUEUE_LIMIT = 8;

function isTrackpadRelease(event: MirrorInputEvent): boolean {
  return event.type === "scroll" && event.finish !== undefined ||
    event.type === "touch" && event.scrollGesture === true && (event.action === "up" || event.action === "cancel") ||
    event.type === "native_scroll" && (event.phase === "end" || event.phase === "cancel");
}

export function continuousInput(session: MirrorSessionInfo | null): boolean {
  if (!session) return false;
  if (session.deviceKind === "iphone") return true;
  if (session.deviceKind !== "android") return false;
  if (session.controlTransport !== undefined) return session.controlTransport === "scrcpy";
  return session.transport === "h264";
}

/** 合并相邻 MOVE，优先保留抬手。普通触控的 DOWN 不因触控板松手而丢弃。 */
export function appendControlRequest(queue: MirrorInputRequest[], request: MirrorInputRequest): boolean {
  const event = request.event;
  // 原生松手/取消比还未发送的轨迹优先。不要为了播放历史位移而推迟抬手。
  if (isTrackpadRelease(event)) {
    const nativeRelease = event.type === "native_scroll" ? event : null;
    let alreadyQueued = false;
    for (let i = queue.length - 1; i >= 0; i--) {
      const item = queue[i];
      if (item.sessionId !== request.sessionId || item.deviceKey !== request.deviceKey || item.seq >= request.seq) continue;
      const pending = item.event;
      if (pending.type !== event.type) continue;
      if (nativeRelease?.phase === "cancel") {
        // 取消优先于还在排队的同一手势：清掉这次手势的 begin/change，
        // 但遇到更早的收尾就停——那是上一段手势，必须保留。
        if (isTrackpadRelease(pending)) break;
        queue.splice(i, 1);
        continue;
      }
      if (isTrackpadRelease(pending)) alreadyQueued = true;
      const oldMotion = pending.type === "scroll" && pending.budgetMs !== undefined ||
        pending.type === "touch" && pending.scrollGesture && pending.action === "move" ||
        pending.type === "native_scroll" && pending.phase !== "end" && pending.phase !== "cancel";
      if (oldMotion) queue.splice(i, 1);
    }
    // 同一会话在队首已有收尾，它后面的这个手势也尚未执行；保留更早的收尾和无关输入的次序。
    // native_scroll 的 end/cancel 是手势状态机的一部分（第一次 end 接惯性、第二次 end 释放），
    // 不能像普通 up 那样去重，否则第二次 end 会丢，设备端手势无法释放。
    if (alreadyQueued && nativeRelease === null) return true;
    // 普通输入之外保留一个收尾名额；原生滚动需要容纳连续的两次 end。
    const limit = nativeRelease === null ? CONTROL_QUEUE_LIMIT : CONTROL_QUEUE_LIMIT + 1;
    if (queue.length > limit) return false;
    queue.push(request);
    return true;
  }
  const last = queue.at(-1);
  if (event.type === "touch" && event.action === "move" && last?.event.type === "touch" && last.event.action === "move" &&
      event.scrollGesture === last.event.scrollGesture && last.sessionId === request.sessionId && last.deviceKey === request.deviceKey) {
    queue[queue.length - 1] = request;
    return true;
  }
  if (queue.length >= CONTROL_QUEUE_LIMIT && (queue.length > CONTROL_QUEUE_LIMIT ||
      queue.filter((item) => !isTrackpadRelease(item.event)).length >= CONTROL_QUEUE_LIMIT)) {
    const move = queue.findIndex((item) => item.event.type === "touch" && item.event.action === "move");
    if (move >= 0) queue.splice(move, 1);
    // 原生滚动的 change 可以丢（下一次 change 仍会带来新位移），但 end/cancel 不在淘汰范围。
    else {
      const nativeChange = queue.findIndex((item) =>
        item.event.type === "native_scroll" && item.event.phase === "change");
      if (nativeChange >= 0) queue.splice(nativeChange, 1);
      else if (event.type === "touch" && (event.action === "up" || event.action === "cancel")) {
        const key = queue.findIndex((item) => item.event.type !== "touch" && !isTrackpadRelease(item.event));
        if (key >= 0) queue.splice(key, 1);
        else return false;
      } else return false;
    }
  }
  queue.push(request);
  return true;
}

export function unicodeTextProblem(text: string): string | null {
  if (!text) return "请输入要发送的文字。";
  if (text.includes("\0")) return "文字不能包含空字符。";
  if (new TextEncoder().encode(text).length > 64 * 1024) return "文字不能超过 64 KB。";
  return null;
}
