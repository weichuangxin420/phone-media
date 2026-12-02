import type { MirrorInputEvent, MirrorInputRequest, MirrorSessionInfo } from "../../shared/contract";

const CONTROL_QUEUE_LIMIT = 8;

function isTrackpadRelease(event: MirrorInputEvent): boolean {
  return event.type === "scroll" && event.finish !== undefined ||
    event.type === "touch" && event.scrollGesture === true && (event.action === "up" || event.action === "cancel");
}

export function continuousInput(session: MirrorSessionInfo | null): boolean {
  return session?.deviceKind === "iphone" || (session?.deviceKind === "android" && session.transport === "h264");
}

/** 合并相邻 MOVE，优先保留抬手。普通触控的 DOWN 不因触控板松手而丢弃。 */
export function appendControlRequest(queue: MirrorInputRequest[], request: MirrorInputRequest): boolean {
  const event = request.event;
  // 原生松手/取消比还未发送的轨迹优先。不要为了播放历史位移而推迟抬手。
  if (isTrackpadRelease(event)) {
    let alreadyQueued = false;
    for (let i = queue.length - 1; i >= 0; i--) {
      const item = queue[i];
      if (item.sessionId !== request.sessionId || item.deviceKey !== request.deviceKey || item.seq >= request.seq) continue;
      const pending = item.event;
      if (pending.type !== event.type) continue;
      if (isTrackpadRelease(pending)) alreadyQueued = true;
      const oldMotion = pending.type === "scroll" && pending.budgetMs !== undefined ||
        pending.type === "touch" && pending.scrollGesture && pending.action === "move";
      if (oldMotion) queue.splice(i, 1);
    }
    // 同一会话在队首已有收尾，它后面的这个手势也尚未执行；保留更早的收尾和无关输入的次序。
    if (alreadyQueued) return true;
    if (queue.length > CONTROL_QUEUE_LIMIT) return false;
    queue.push(request); // 普通输入之外的一个保留名额，不淘汰按键或鼠标 UP。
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
    else if (event.type === "touch" && (event.action === "up" || event.action === "cancel")) {
      const key = queue.findIndex((item) => item.event.type !== "touch" && !isTrackpadRelease(item.event));
      if (key >= 0) queue.splice(key, 1);
      else return false;
    } else return false;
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
