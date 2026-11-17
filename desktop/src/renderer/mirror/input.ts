import type { MirrorInputRequest, MirrorSessionInfo } from "../../shared/contract";

export function continuousInput(session: MirrorSessionInfo | null): boolean {
  return session?.deviceKind === "iphone" || (session?.deviceKind === "android" && session.transport === "h264");
}

/** 合并相邻 MOVE；任何积压都不把 UP 丢掉，也不丢掉与之配对的 DOWN。 */
export function appendControlRequest(queue: MirrorInputRequest[], request: MirrorInputRequest): boolean {
  const event = request.event;
  const last = queue.at(-1);
  if (event.type === "touch" && event.action === "move" && last?.event.type === "touch" && last.event.action === "move") {
    queue[queue.length - 1] = request;
    return true;
  }
  if (queue.length >= 8) {
    const move = queue.findIndex((item) => item.event.type === "touch" && item.event.action === "move");
    if (move >= 0) queue.splice(move, 1);
    else if (event.type === "touch" && (event.action === "up" || event.action === "cancel")) {
      const key = queue.findIndex((item) => item.event.type !== "touch");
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
