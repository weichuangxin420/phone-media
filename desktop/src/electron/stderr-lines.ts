/**
 * stderr 分块按行切分（纯函数）。
 *
 * sidecar 的 stderr 以任意大小、任意边界到达：一"块"可能只到半行，也可能一次带很多行。
 * 这里把拼接、切行、去空白、截断与残留上限集中处理，便于单测覆盖；
 * 调用方（SidecarClient）负责落盘与逐行回调。
 */

/** 单行上限：只保留开头，避免超长行把日志撑爆。 */
export const MAX_STDERR_LINE_CHARS = 500;
/** 未以换行结尾的残留片段上限：超过就丢弃，绝不让缓冲无界增长。 */
export const MAX_STDERR_REMAINDER_CHARS = 4 * 1024;

export interface StderrLineSplit {
  /** 本次能确定的完整行：已 trim、跳过空行、超长行截断。 */
  lines: string[];
  /** 末尾不完整的片段，留给下一个 chunk 拼接。 */
  remainder: string;
}

export function splitStderrLines(remainder: string, chunk: string): StderrLineSplit {
  const parts = (remainder + chunk).split("\n");
  // split 的最后一段可能是不完整行：留到下一块，超上限直接丢弃。
  let nextRemainder = parts.pop() ?? "";
  if (nextRemainder.length > MAX_STDERR_REMAINDER_CHARS) nextRemainder = "";
  const lines: string[] = [];
  for (const rawLine of parts) {
    const line = rawLine.trim();
    if (line.length === 0) continue;
    lines.push(line.length > MAX_STDERR_LINE_CHARS ? line.slice(0, MAX_STDERR_LINE_CHARS) : line);
  }
  return { lines, remainder: nextRemainder };
}
