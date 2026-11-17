/** 关闭确认：脚本运行中关闭控制台时由主进程推 close-request，这里做二次确认。 */
import { useEffect, useRef } from "react";

interface ConfirmCloseDialogProps {
  open: boolean;
  busy: boolean;
  error: string | null;
  scriptName: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}

export function ConfirmCloseDialog({
  open,
  busy,
  error,
  scriptName,
  onCancel,
  onConfirm,
}: ConfirmCloseDialogProps) {
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  /** 只记录一次打开前的焦点：busy/onCancel 变化不再触发清理与重新记录，避免恢复目标漂移。 */
  const restoreFocusRef = useRef<HTMLElement | null>(null);
  /** 键盘监听只随 open 重建，用最新值 ref 读取 busy/onCancel，避免依赖抖动。 */
  const latestRef = useRef({ busy, onCancel });
  latestRef.current = { busy, onCancel };

  useEffect(() => {
    if (!open) return;
    restoreFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    return () => {
      const target = restoreFocusRef.current;
      restoreFocusRef.current = null;
      if (target?.isConnected) target.focus();
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (latestRef.current.busy) return;
        event.preventDefault();
        latestRef.current.onCancel();
        return;
      }
      if (event.key !== "Tab") return;
      const root = dialogRef.current;
      if (root === null) return;
      const focusables = Array.from(root.querySelectorAll<HTMLElement>("button:not([disabled])"));
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const current = document.activeElement;
      if (event.shiftKey && (current === first || current === root)) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && current === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  if (!open) return null;

  return (
    <div className="console-dialog-scrim">
      <div
        ref={dialogRef}
        className="console-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="automation-close-title"
        aria-describedby="automation-close-text"
      >
        <span className="eyebrow">SCRIPT RUNNING</span>
        <h2 className="console-dialog-title" id="automation-close-title">
          脚本仍在运行
        </h2>
        <p className="console-dialog-text" id="automation-close-text">
          {scriptName === null ? "当前脚本" : "「" + scriptName + "」"}仍在执行。关闭窗口会立即停止脚本，未读取完的输出将丢失。
        </p>
        {error !== null ? (
          <p className="console-dialog-error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="console-dialog-actions">
          <button ref={cancelRef} type="button" className="button" onClick={onCancel} disabled={busy}>
            继续运行
          </button>
          <button type="button" className="button console-stop-button is-solid" onClick={onConfirm} disabled={busy}>
            {busy ? "正在停止…" : "停止脚本并关闭"}
          </button>
        </div>
      </div>
    </div>
  );
}
