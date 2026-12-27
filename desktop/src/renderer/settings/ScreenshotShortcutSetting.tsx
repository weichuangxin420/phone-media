import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { isCompositionKeyEvent } from "../text/composition";
import {
  DEFAULT_SCREENSHOT_SHORTCUT,
  formatScreenshotShortcut,
  shortcutError,
  shortcutFromEvent,
} from "./screenshotShortcut";

interface Props {
  value: string | null;
  isMac: boolean;
  onChange: (shortcut: string | null) => void;
}

export function ScreenshotShortcutSetting({ value, isMac, onChange }: Props) {
  const recordButton = useRef<HTMLButtonElement>(null);
  const [recording, setRecording] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = value === null ? "已停用" : formatScreenshotShortcut(value, isMac);

  useEffect(() => {
    if (!recording) return;
    // 切换到其它应用后，回到本窗口的第一次按键不应被误录。
    const cancel = () => setRecording(false);
    window.addEventListener("blur", cancel);
    return () => window.removeEventListener("blur", cancel);
  }, [recording]);

  function applyShortcut(next: string | null) {
    setRecording(false);
    // 停用和恢复按钮会随偏好变化卸载，先把焦点交给始终存在的录入按钮。
    recordButton.current?.focus({ preventScroll: true });
    onChange(next);
  }

  function record(event: KeyboardEvent<HTMLButtonElement>) {
    if (!recording || event.key === "Tab") return;
    event.stopPropagation();
    if (isCompositionKeyEvent(event.nativeEvent.isComposing, event.keyCode)) return;
    event.preventDefault();
    if (event.repeat) return;
    if (event.key === "Escape") {
      setRecording(false);
      return;
    }
    if (["Control", "Shift", "Alt", "Meta", "AltGraph"].includes(event.key)) return;
    const next = shortcutFromEvent(event);
    const problem = shortcutError(next);
    if (problem) {
      setError(problem);
      return;
    }
    applyShortcut(next);
  }

  return (
    <div className="settings-row settings-shortcut-row">
      <div className="settings-label">
        <span className="settings-label-text">截屏到剪贴板</span>
        <span id="screenshot-shortcut-help" className="settings-help" role="status">
          {recording
            ? "按下功能键或组合键，按 Esc 取消。"
            : "主窗口和投屏窗口共用，输入文字时不触发。"}
        </span>
        {recording && error ? <span className="settings-input-error" role="alert">{error}</span> : null}
      </div>
      <div className="settings-shortcut-controls">
        <button
          type="button"
          className="settings-shortcut-record"
          ref={recordButton}
          aria-label={recording ? "取消录入截屏快捷键" : `修改截屏快捷键，当前${label}`}
          aria-describedby="screenshot-shortcut-help"
          aria-pressed={recording}
          onClick={(event) => {
            event.currentTarget.focus();
            setError(null);
            setRecording(!recording);
          }}
          onBlur={() => setRecording(false)}
          onKeyDown={record}
        >
          {recording ? "等待按键…" : <><kbd>{label}</kbd>{value === null ? "设置" : "修改"}</>}
        </button>
        {value !== null && (
          <button
            type="button"
            className="settings-action"
            aria-label="停用截屏快捷键"
            onClick={() => applyShortcut(null)}
          >
            停用
          </button>
        )}
        {value !== DEFAULT_SCREENSHOT_SHORTCUT && (
          <button
            type="button"
            className="settings-action"
            onClick={() => applyShortcut(DEFAULT_SCREENSHOT_SHORTCUT)}
          >
            恢复 {DEFAULT_SCREENSHOT_SHORTCUT}
          </button>
        )}
      </div>
    </div>
  );
}
