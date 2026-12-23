/** 运行控制面板：从预设目录选择脚本、运行/停止按钮、设备能力提示与错误反馈。 */
import { useId, type ChangeEvent } from "react";
import type { AutomationScriptOption, AutomationState } from "../../../shared/contract";
import type { AutomationBusy } from "../hooks/useAutomationSession";
import { splitScriptPath, suffixHint } from "../format";
import { PlayGlyph, ScriptGlyph, StopGlyph, WarningGlyph } from "./AutomationGlyphs";

interface ScriptPanelProps {
  scriptPath: string | null;
  scripts: AutomationScriptOption[];
  scriptsLoading: boolean;
  scriptsError: string | null;
  state: AutomationState | null;
  busy: AutomationBusy;
  available: boolean;
  suffixes: string[];
  error: string | null;
  onSelectScript: (path: string) => void;
  onReloadScripts: () => void;
  onRun: () => void;
  onStop: () => void;
  onDismissError: () => void;
}

export function ScriptPanel({
  scriptPath,
  scripts,
  scriptsLoading,
  scriptsError,
  state,
  busy,
  available,
  suffixes,
  error,
  onSelectScript,
  onReloadScripts,
  onRun,
  onStop,
  onDismissError,
}: ScriptPanelProps) {
  const selectId = useId();
  const pickerNoteId = useId();
  const device = state?.device ?? null;
  const supported = device?.supported === true;
  const isRunning = state?.status === "running";
  const isStopping = state?.status === "stopping";
  const busyNow = busy !== null;
  const script = scriptPath === null || scriptPath.length === 0 ? null : splitScriptPath(scriptPath);
  const selectedInList =
    scriptPath !== null && scripts.some((option) => option.path === scriptPath);
  const canSelect =
    available &&
    !isRunning &&
    !isStopping &&
    !busyNow &&
    !scriptsLoading &&
    scriptsError === null &&
    scripts.length > 0;
  const canReload = available && !busyNow && !isRunning && !isStopping && !scriptsLoading;
  const showReload = available && !scriptsLoading;
  const canRun = selectedInList && supported && available && !isRunning && !isStopping && !busyNow;
  const canStop = available && isRunning && !busyNow;

  let placeholder = "请选择脚本";
  if (!available) placeholder = "脚本列表不可用";
  else if (scriptsLoading) placeholder = "正在读取脚本列表…";
  else if (scriptsError !== null) placeholder = "脚本列表读取失败";
  else if (scripts.length === 0) placeholder = "暂无可选脚本";
  else if (script !== null && !selectedInList) placeholder = "当前脚本不在预设列表中";
  const selectValue = selectedInList && scriptPath !== null ? scriptPath : "";
  const showEmptyNote = available && !scriptsLoading && scriptsError === null && scripts.length === 0;
  const hasPickerNote = scriptsError !== null || showEmptyNote;

  const handleSelect = (event: ChangeEvent<HTMLSelectElement>) => {
    onSelectScript(event.target.value);
  };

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
      <div className="script-picker">
        <label className="script-picker-label" htmlFor={selectId}>
          选择脚本
        </label>
        <div className="script-select-wrap">
          <select
            id={selectId}
            className="script-select"
            value={selectValue}
            onChange={handleSelect}
            disabled={!canSelect}
            aria-busy={scriptsLoading}
            aria-describedby={hasPickerNote ? pickerNoteId : undefined}
            title={scriptPath ?? undefined}
          >
            <option value="">{placeholder}</option>
            {scripts.map((option) => (
              <option key={option.path} value={option.path}>
                {option.name}
              </option>
            ))}
          </select>
          <span className="script-select-caret" aria-hidden="true">
            ▾
          </span>
        </div>
        {showReload ? (
          <button
            type="button"
            className="script-picker-reload"
            onClick={onReloadScripts}
            disabled={!canReload}
            title={scriptsError !== null ? "重新读取预设脚本目录" : "刷新预设脚本列表"}
          >
            {scriptsError !== null ? "重试" : "刷新"}
          </button>
        ) : null}
      </div>
      {scriptsError !== null ? (
        <p className="script-picker-note is-error" id={pickerNoteId} role="alert">
          {scriptsError}
        </p>
      ) : showEmptyNote ? (
        <p className="script-picker-note" id={pickerNoteId}>
          预设脚本目录 examples/automation 中暂无当前平台可用的脚本，可放入脚本后刷新。
        </p>
      ) : null}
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
              {script?.dir ?? "从上方列表选择脚本后，即可在当前设备上运行"}
            </span>
          </span>
          {script !== null ? <span className="script-file-tag">预设</span> : null}
        </div>
        <div className="script-actions">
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
          脚本来自预设目录 examples/automation；注入 PHONE_DEVICE_PLATFORM / PHONE_DEVICE_ID / PHONE_DEVICE_NAME 等环境变量；脚本以当前用户权限在本机运行。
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
