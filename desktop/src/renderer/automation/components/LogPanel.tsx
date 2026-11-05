/** 流式日志面板：等宽字体、跟随滚动、上滚暂停跟随、有界缓冲丢弃提示。 */
import { useEffect, useMemo, useRef, useState } from "react";
import { formatBytes } from "../format";
import { LOG_MAX_BYTES, LOG_MAX_LINES, type LogStream } from "../hooks/useLogStream";
import { ArrowDownGlyph } from "./AutomationGlyphs";

interface LogPanelProps {
  logs: LogStream;
  running: boolean;
}

/** 距底部该像素内视为“在底部”，恢复自动跟随；避免像素级抖动反复切换。 */
const FOLLOW_THRESHOLD_PX = 24;

export function LogPanel({ logs, running }: LogPanelProps) {
  const entries = logs.entries;
  const [following, setFollowing] = useState(true);
  const followingRef = useRef(true);
  const viewRef = useRef<HTMLDivElement | null>(null);
  const totalBytes = useMemo(
    () => entries.reduce((sum, entry) => sum + entry.bytes, 0),
    [entries],
  );

  const scrollToBottom = () => {
    const node = viewRef.current;
    if (node !== null) {
      node.scrollTop = node.scrollHeight;
    }
  };

  useEffect(() => {
    followingRef.current = following;
  }, [following]);

  /* 跟随模式下新日志到达时贴底；不使用平滑滚动，避免 reduced-motion 与高频输出抖动。 */
  useEffect(() => {
    if (followingRef.current) {
      scrollToBottom();
    }
  }, [entries]);

  const handleScroll = () => {
    const node = viewRef.current;
    if (node === null) return;
    const atBottom = node.scrollHeight - node.scrollTop - node.clientHeight <= FOLLOW_THRESHOLD_PX;
    if (atBottom !== followingRef.current) {
      followingRef.current = atBottom;
      setFollowing(atBottom);
    }
  };

  const resumeFollow = () => {
    followingRef.current = true;
    setFollowing(true);
    scrollToBottom();
  };

  const hasEntries = entries.length > 0;

  return (
    <section className="console-panel log-panel" aria-labelledby="automation-log-heading">
      <div className="log-head">
        <h2 className="eyebrow" id="automation-log-heading">
          运行日志
        </h2>
        {running ? (
          <span className="log-live">
            <span className="console-status-dot" data-tone="running" />
            LIVE
          </span>
        ) : null}
        <span className="log-count">
          {entries.length} / {LOG_MAX_LINES} 行 · {formatBytes(totalBytes)} / {formatBytes(LOG_MAX_BYTES)}
        </span>
        {logs.droppedLines > 0 ? (
          <span className="log-drop" title="超出 600 行 / 256KB 上限后，较早的日志已被移除">
            已丢弃 {logs.droppedLines} 行较早输出
          </span>
        ) : null}
        <span className="topbar-spacer" />
        <button type="button" className="button log-clear" onClick={logs.reset} disabled={!hasEntries}>
          清空日志
        </button>
      </div>
      <div
        ref={viewRef}
        className="log-view"
        onScroll={handleScroll}
        tabIndex={0}
        role="log"
        aria-live="off"
        aria-label="脚本运行输出"
      >
        {hasEntries ? (
          <div className="log-lines">
            {entries.map((entry) => (
              <div className="log-line" data-stream={entry.stream} key={entry.id}>
                <span className="log-seq" aria-hidden="true">
                  {entry.stream === "system" ? "·" : entry.seq}
                </span>
                <span className="log-text">{entry.text.length === 0 ? " " : entry.text}</span>
              </div>
            ))}
          </div>
        ) : (
          <div className="log-empty">
            <span className="log-empty-display">无输出</span>
            <p className="log-empty-text">
              {running ? "脚本正在运行，输出会实时出现在这里。" : "选择脚本并运行后，输出会实时出现在这里。"}
            </p>
          </div>
        )}
      </div>
      {!following && hasEntries ? (
        <button type="button" className="log-resume" onClick={resumeFollow}>
          跟随已暂停 · 回到底部
          <ArrowDownGlyph />
        </button>
      ) : null}
    </section>
  );
}
