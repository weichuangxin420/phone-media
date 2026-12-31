/**
 * 投屏窗口内的自动化脚本面板（同窗模式）。
 *
 * 复用独立控制台的会话状态机与脚本/日志组件，但不创建新窗口：
 * 收起面板只隐藏界面，脚本继续运行、日志继续累积；关闭投屏窗口才会确认停止脚本。
 */
import { useEffect, useState } from "react";
import { CloseIcon } from "../mirror/MirrorIcons";
import { useAutomationSession } from "./hooks/useAutomationSession";
import { ScriptPanel } from "./components/ScriptPanel";
import { automationNextShortcutForEvent } from "./shortcuts";
import { LogPanel } from "./components/LogPanel";
import { ConsoleFooter } from "./components/ConsoleFooter";
import { ConfirmCloseDialog } from "./components/ConfirmCloseDialog";
import { DeviceGlyph, TerminalGlyph } from "./components/AutomationGlyphs";
import { describeStatus, kindLabel } from "./format";

interface AutomationPanelProps {
  visible: boolean;
  /** 设置页覆盖在面板上方时暂停面板快捷键，避免 Esc 误收起被遮住的面板。 */
  shortcutsEnabled: boolean;
  onClose: () => void;
  onRunningChange?: (running: boolean) => void;
  onDialogOpenChange?: (open: boolean) => void;
}

const PANEL_SELECTOR = ".mirror-automation-panel";

export function AutomationPanel({
  visible,
  shortcutsEnabled,
  onClose,
  onRunningChange,
  onDialogOpenChange,
}: AutomationPanelProps) {
  const session = useAutomationSession();
  const [now, setNow] = useState(() => Date.now());
  const running = session.state?.status === "running" || session.state?.status === "stopping";
  const status = describeStatus(session.state, now);
  const device = session.state?.device ?? null;
  const canNext =
    session.state?.status === "running" && session.state.awaitingNext === true && session.busy === null;

  useEffect(() => {
    if (session.state?.status !== "running") return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [session.state?.status]);

  useEffect(() => {
    onRunningChange?.(running);
  }, [onRunningChange, running]);

  useEffect(() => {
    onDialogOpenChange?.(session.closeRequested);
  }, [onDialogOpenChange, session.closeRequested]);

  useEffect(() => {
    if (!visible || !shortcutsEnabled) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return;
      if (automationNextShortcutForEvent(event, { blocked: session.closeRequested, canNext })) {
        event.preventDefault();
        void session.signalNext();
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        if (session.closeRequested) return;
        event.preventDefault();
        void session.runScript();
        return;
      }
      if (event.key !== "Escape" || session.closeRequested) return;
      const target = event.target;
      if (!(target instanceof HTMLElement) || target.closest(PANEL_SELECTOR) === null) return;
      event.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [canNext, onClose, session.closeRequested, session.runScript, session.signalNext, shortcutsEnabled, visible]);

  return (
    <>
      <aside
        className="mirror-automation-panel"
        hidden={!visible}
        aria-label="自动化脚本"
        data-panel-open={visible ? "true" : "false"}
      >
        <header className="automation-panel-head">
          <div className="brand">
            <span className="brand-mark console-brand-mark" aria-hidden="true">
              <TerminalGlyph />
            </span>
            <span className="brand-title">自动化脚本</span>
            <span className="brand-badge">CONSOLE</span>
          </div>
          <span className="topbar-spacer" />
          <button
            type="button"
            className="automation-panel-close"
            aria-label="收起脚本面板"
            title="收起脚本面板（不会停止运行中的脚本）"
            onClick={onClose}
          >
            <CloseIcon />
          </button>
        </header>
        <div className="automation-panel-status">
          {!session.available ? <span className="console-offline">桌面端未接入</span> : null}
          <div
            className="console-device-chip"
            data-supported={device === null ? "none" : device.supported ? "yes" : "no"}
            title={device === null ? "尚未检测到选中的手机" : device.name}
          >
            <span className="console-device-glyph" aria-hidden="true">
              <DeviceGlyph kind={device?.kind ?? "unsupported"} />
            </span>
            <span className="console-device-name">{device?.name ?? "未检测到设备"}</span>
            <span className="console-device-kind">{device === null ? "USB" : kindLabel(device.kind)}</span>
          </div>
          <div className="console-status" data-tone={status.tone} role="status" aria-live="polite">
            <span className="console-status-dot" data-tone={status.tone} />
            <span className="console-status-label">{status.label}</span>
            {status.detail !== null ? (
              <span className="console-status-detail">· {status.detail}</span>
            ) : null}
          </div>
        </div>
        <main className="automation-panel-body">
          <ScriptPanel
            scriptPath={session.scriptPath}
            goodsIds={session.goodsIds}
            expectedText={session.expectedText}
            multilangTargets={session.multilangTargets}
            scripts={session.scripts}
            scriptsLoading={session.scriptsLoading}
            scriptsError={session.scriptsError}
            state={session.state}
            busy={session.busy}
            available={session.available}
            error={session.error}
            onSelectScript={session.selectScript}
            onGoodsIdsChange={session.setGoodsIds}
            onExpectedTextChange={session.setExpectedText}
            onMultilangTargetsChange={session.setMultilangTargets}
            onReloadScripts={() => {
              void session.reloadScripts();
            }}
            onRun={() => {
              void session.runScript();
            }}
            onStop={() => {
              void session.stopScript();
            }}
            onNext={() => {
              void session.signalNext();
            }}
            onDismissError={session.dismissError}
          />
          <LogPanel logs={session.logs} running={running} />
          <ConsoleFooter state={session.state} running={running} embedded />
        </main>
      </aside>
      <ConfirmCloseDialog
        open={session.closeRequested}
        busy={session.closeBusy}
        error={session.closeError}
        scriptName={session.scriptName}
        onCancel={session.cancelClose}
        onConfirm={() => {
          void session.confirmClose();
        }}
      />
    </>
  );
}
