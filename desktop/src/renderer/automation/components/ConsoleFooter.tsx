/** 控制台底栏：本机执行边界与关闭提示。 */
import type { AutomationState } from "../../../shared/contract";

interface ConsoleFooterProps {
  state: AutomationState | null;
  running: boolean;
  /** 嵌入投屏窗口时，收起面板不会停止脚本/丢日志；只有关闭投屏窗口才会。 */
  embedded?: boolean;
}

export function ConsoleFooter({ state, running, embedded = false }: ConsoleFooterProps) {
  const finishedWithError = state?.status === "failed";
  const runningHint = embedded ? "关闭投屏窗口会停止正在运行的脚本；收起面板不会中断" : "关闭窗口会停止正在运行的脚本";
  const idleHint = finishedWithError
    ? "错误信息已保留在控制台中"
    : embedded
      ? "收起面板不会中断运行；关闭投屏窗口后日志不保留"
      : "窗口关闭后，本次日志不会保留";
  return (
    <footer className="console-footer">
      <span className="console-footer-meta">
        本机执行
        <span className="console-footer-sep" />
        输出上限 600 行 / 256KB
        <span className="console-footer-sep" />
        媒体与文件名不上传
      </span>
      <span className={"console-footer-hint" + (running ? " is-danger" : "")}>
        {running ? runningHint : idleHint}
      </span>
    </footer>
  );
}
