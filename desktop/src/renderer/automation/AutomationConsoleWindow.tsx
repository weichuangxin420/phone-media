/** 自动化脚本控制台窗口根组件：单页 ?panel=automation 分流后挂载。 */
import { useEffect } from "react";
import { useAutomationSession } from "./hooks/useAutomationSession";
import { ConsoleHeader } from "./components/ConsoleHeader";
import { ConsoleHero } from "./components/ConsoleHero";
import { ScriptPanel } from "./components/ScriptPanel";
import { LogPanel } from "./components/LogPanel";
import { ConsoleFooter } from "./components/ConsoleFooter";
import { ConfirmCloseDialog } from "./components/ConfirmCloseDialog";
import { automationNextShortcutForEvent } from "./shortcuts";

export function AutomationConsoleWindow() {
  const session = useAutomationSession();
  const { closeRequested, cancelClose, requestClose, runScript, confirmClose, signalNext } = session;
  const canNext =
    session.state?.status === "running" && session.state.awaitingNext === true && session.busy === null;

  useEffect(() => {
    document.title = "自动化脚本 · Phone Media";
    document.body.dataset.panel = "automation";
    return () => {
      document.body.dataset.panel = "";
    };
  }, []);

  /* macOS hiddenInset 顶栏拖拽与红绿灯留白依赖 data-platform。 */
  useEffect(() => {
    const platform = session.environment?.platform;
    if (platform !== undefined && platform.length > 0) {
      document.body.dataset.platform = platform;
    }
  }, [session.environment]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (!event.defaultPrevented && automationNextShortcutForEvent(event, { blocked: closeRequested, canNext })) {
        event.preventDefault();
        void signalNext();
        return;
      }
      if (event.key === "Escape") {
        if (closeRequested) {
          cancelClose();
        } else {
          requestClose();
        }
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        if (closeRequested) return;
        event.preventDefault();
        void runScript();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [canNext, closeRequested, cancelClose, requestClose, runScript, signalNext]);

  const running = session.state?.status === "running" || session.state?.status === "stopping";

  return (
    <div className="console-shell">
      <ConsoleHeader state={session.state} available={session.available} />
      <main className="console-body">
        <ConsoleHero state={session.state} environment={session.environment} loading={session.loading} />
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
        <ConsoleFooter state={session.state} running={running} />
      </main>
      <ConfirmCloseDialog
        open={session.closeRequested}
        busy={session.closeBusy}
        error={session.closeError}
        scriptName={session.scriptName}
        onCancel={session.cancelClose}
        onConfirm={() => {
          void confirmClose();
        }}
      />
    </div>
  );
}
