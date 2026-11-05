/** 运行控制面板：脚本选择、运行/停止按钮、设备能力提示与错误反馈。 */
import type { AutomationState } from "../../../shared/contract";
import type { AutomationBusy } from "../hooks/useAutomationSession";
import { splitScriptPath, suffixHint } from "../format";
import { PlayGlyph, ScriptGlyph, StopGlyph, WarningGlyph } from "./AutomationGlyphs";

interface ScriptPanelProps {
  scriptPath: string | null;
  state: AutomationState | null;
  busy: AutomationBusy;
  available: boolean;
  suffixes: string[];
  error: string | null;
  onChoose: () => void;
  onRun: () => void;
  onStop: () => void;
  onDismissError: () => void;
}

export function ScriptPanel({
  scriptPath,
  state,
  busy,
  available,
  suffixes,
  error,
  onChoose,
  onRun,
  onStop,
  onDismissError,
}: ScriptPanelProps) {
  const device = state?.device ?? null;
  const supported = device?.supported === true;
  const isRunning = state?.status === "running";
  const isStopping = state?.status === "stopping";
  const busyNow = busy !== null;
  const script = scriptPath === null || scriptPath.length === 0 ? null : splitScriptPath(scriptPath);
  const canChoose = available && !isRunning && !isStopping && !busyNow;
  const canRun = script !== null && supported && available && !isRunning && !isStopping && !busyNow;
  const canStop = available && isRunning && !busyNow;

  const runLabel = isRunning ? "运行中" : busy === "starting" ? "正在启动…" : "运行";
  const stopLabel = busy === "stopping" || isStopping ? "正在停止…" : "停止";

  return (
    <section className="console-panel script-panel" aria-labelledby="automation-script-heading">
      <div className="panel-heading">
        <h2 className="eyebrow" id="automation-script-heading">
          运行控制
        </h2>
        <span className="panel-caption">{suffixHint(suffixes)}，工作目录为脚本所在目录</span>
      </div>
      <div className="script-row">
        <div className={"script-file" + (script === null ? " is-empty" : "")}>
          <span className="script-file-icon" aria-hidden="true">
            <ScriptGlyph />
          </span>
          <span className="script-file-copy">
            <span className="script-file-name" title={script?.name ?? "尚未选择脚本"}>
              {script?.name ?? "尚未选择脚本"}
            </span>
            <span className="script-file-path" title={scriptPath ?? ""}>
              {script?.dir ?? "选择一个本地脚本后，即可在当前设备上运行"}
            </span>
          </span>
          {script !== null ? <span className="script-file-tag">LOCAL</span> : null}
        </div>
        <div className="script-actions">
          <button type="button" className="button" onClick={onChoose} disabled={!canChoose}>
            {busy === "choosing" ? "选择中…" : "选择脚本…"}
          </button>
          <button type="button" className="button button-primary console-run-button" onClick={onRun} disabled={!canRun}>
            <PlayGlyph />
            {runLabel}
          </button>
          <button type="button" className="button console-stop-button" onClick={onStop} disabled={!canStop}>
            <StopGlyph />
            {stopLabel}
          </button>
        </div>
      </div>
      <div className="script-meta">
        {device !== null && !device.supported ? (
          <span className="script-warning">
            <WarningGlyph />
            当前设备不支持脚本执行（仅 Android / iPhone）
          </span>
        ) : null}
        <span className="script-hint">
          注入 PHONE_DEVICE_PLATFORM / PHONE_DEVICE_ID / PHONE_DEVICE_NAME 等环境变量；脚本以当前用户权限在本机运行。
        </span>
      </div>
      {error !== null ? (
        <div className="console-error" role="alert">
          <span className="console-error-text">{error}</span>
          <button type="button" className="console-error-dismiss" onClick={onDismissError}>
            关闭提示
          </button>
        </div>
      ) : null}
    </section>
  );
}
