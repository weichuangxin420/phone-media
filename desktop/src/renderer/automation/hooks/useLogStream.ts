/** 有界日志缓冲：最多 600 行 / 256KB，超出丢弃最早的行并统计丢弃数。 */
import { useCallback, useMemo, useRef, useState } from "react";
import type { AutomationStream } from "../../../shared/contract";

export const LOG_MAX_LINES = 600;
export const LOG_MAX_BYTES = 256 * 1024;
export const LOG_MAX_LINE_CHARS = 4000;

const textEncoder = new TextEncoder();

export interface LogEntry {
  /** 渲染层自增 id：主进程 seq 每次运行从 1 重新编号，跨运行不能拿 seq 当 React key。 */
  id: number;
  seq: number;
  stream: AutomationStream;
  text: string;
  /** UTF-8 字节数 + 换行，用于 256KB 上限。 */
  bytes: number;
}

export interface LogStream {
  entries: LogEntry[];
  droppedLines: number;
  append(event: { seq: number; stream: AutomationStream; line: string }): void;
  reset(): void;
}

export function useLogStream(): LogStream {
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [droppedLines, setDroppedLines] = useState(0);
  const entriesRef = useRef<LogEntry[]>([]);
  const droppedRef = useRef(0);
  const pendingRef = useRef<LogEntry[]>([]);
  const frameRef = useRef<number | null>(null);
  const nextIdRef = useRef(1);

  const flush = useCallback(() => {
    frameRef.current = null;
    const pending = pendingRef.current;
    if (pending.length === 0) return;
    pendingRef.current = [];
    const merged = entriesRef.current.concat(pending);
    let totalBytes = 0;
    for (const entry of merged) totalBytes += entry.bytes;
    let cut = 0;
    while (
      cut < merged.length - 1 &&
      (merged.length - cut > LOG_MAX_LINES || totalBytes > LOG_MAX_BYTES)
    ) {
      totalBytes -= merged[cut].bytes;
      cut += 1;
    }
    const trimmed = cut > 0 ? merged.slice(cut) : merged;
    if (cut > 0) {
      droppedRef.current += cut;
      setDroppedLines(droppedRef.current);
    }
    entriesRef.current = trimmed;
    setEntries(trimmed);
  }, []);

  const scheduleFlush = useCallback(() => {
    if (pendingRef.current.length >= 400) {
      flush();
      return;
    }
    if (frameRef.current === null) {
      frameRef.current = window.requestAnimationFrame(flush);
    }
  }, [flush]);

  const append = useCallback(
    (event: { seq: number; stream: AutomationStream; line: string }) => {
      const text =
        event.line.length > LOG_MAX_LINE_CHARS
          ? event.line.slice(0, LOG_MAX_LINE_CHARS) + "…"
          : event.line;
      nextIdRef.current += 1;
      pendingRef.current.push({
        id: nextIdRef.current,
        seq: event.seq,
        stream: event.stream,
        text,
        bytes: textEncoder.encode(text).length + 1,
      });
      scheduleFlush();
    },
    [scheduleFlush],
  );

  const reset = useCallback(() => {
    if (frameRef.current !== null) {
      window.cancelAnimationFrame(frameRef.current);
      frameRef.current = null;
    }
    pendingRef.current = [];
    entriesRef.current = [];
    droppedRef.current = 0;
    setEntries([]);
    setDroppedLines(0);
  }, []);

  return useMemo(
    () => ({ entries, droppedLines, append, reset }),
    [entries, droppedLines, append, reset],
  );
}
