/** 控制台底栏：本机执行边界与关闭提示。 */
import type { AutomationState } from "../../../shared/contract";

interface ConsoleFooterProps {
  state: AutomationState | null;
  running: boolean;
}

export function ConsoleFooter({ state, running }: ConsoleFooterProps) {
  const finishedWithError = state?.status === "failed";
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
        {running ? "关闭窗口会停止正在运行的脚本" : finishedWithError ? "错误信息已保留在控制台中" : "窗口关闭后，本次日志不会保留"}
      </span>
    </footer>
  );
}
