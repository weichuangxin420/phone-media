/** 运行控制面板：从预设目录选择脚本、填写脚本输入、运行/停止按钮、设备能力提示与错误反馈。 */
import { useId, type ChangeEvent } from "react";
import type { AutomationScriptOption, AutomationState } from "../../../shared/contract";
import type { AutomationBusy } from "../hooks/useAutomationSession";
import {
  EXPECTED_TEXT_MAX_LENGTH,
  GOODS_IDS_MAX_LENGTH,
  MULTILANG_TARGETS_MAX_LENGTH,
  scriptDisplayName,
  scriptSupportsExpectedTextInput,
  scriptSupportsGoodsInput,
  scriptSupportsMultilangTargetsInput,
} from "../format";
import { NextGlyph, PlayGlyph, StopGlyph, WarningGlyph } from "./AutomationGlyphs";
import { AUTOMATION_NEXT_SHORTCUT_LABEL } from "../shortcuts";

interface ScriptPanelProps {
  scriptPath: string | null;
  goodsIds: string;
  expectedText: string;
  multilangTargets: string;
  scripts: AutomationScriptOption[];
  scriptsLoading: boolean;
  scriptsError: string | null;
  state: AutomationState | null;
  busy: AutomationBusy;
  available: boolean;
  error: string | null;
  onSelectScript: (path: string) => void;
  onGoodsIdsChange: (value: string) => void;
  onExpectedTextChange: (value: string) => void;
  onMultilangTargetsChange: (value: string) => void;
  onReloadScripts: () => void;
  onRun: () => void;
  onStop: () => void;
  onNext: () => void;
  onDismissError: () => void;
}

export function ScriptPanel({
  scriptPath,
  goodsIds,
  expectedText,
  multilangTargets,
  scripts,
  scriptsLoading,
  scriptsError,
  state,
  busy,
  available,
  error,
  onSelectScript,
  onGoodsIdsChange,
  onExpectedTextChange,
  onMultilangTargetsChange,
  onReloadScripts,
  onRun,
  onStop,
  onNext,
  onDismissError,
}: ScriptPanelProps) {
  const selectId = useId();
  const pickerNoteId = useId();
  const goodsInputId = useId();
  const expectedTextInputId = useId();
  const multilangTargetsInputId = useId();
  const device = state?.device ?? null;
  const supported = device?.supported === true;
  const isRunning = state?.status === "running";
  const isStopping = state?.status === "stopping";
  const busyNow = busy !== null;
  const scriptSelected = scriptPath !== null && scriptPath.length > 0;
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
  const canNext =
    state?.status === "running" && state.awaitingNext === true && busy === null;
  const goodsInputSupported = scriptSelected && scriptSupportsGoodsInput(scriptPath);
  const expectedTextSupported = scriptSelected && scriptSupportsExpectedTextInput(scriptPath);
  const multilangTargetsSupported = scriptSelected && scriptSupportsMultilangTargetsInput(scriptPath);
  const canEditInputs = available && !isRunning && !isStopping && !busyNow && scriptSelected;

  let placeholder = "请选择脚本";
  if (!available) placeholder = "脚本列表不可用";
  else if (scriptsLoading) placeholder = "正在读取脚本列表…";
  else if (scriptsError !== null) placeholder = "脚本列表读取失败";
  else if (scripts.length === 0) placeholder = "暂无可选脚本";
  else if (scriptSelected && !selectedInList) placeholder = "当前脚本不在预设列表中";
  const selectValue = selectedInList && scriptPath !== null ? scriptPath : "";
  const showEmptyNote = available && !scriptsLoading && scriptsError === null && scripts.length === 0;
  const hasPickerNote = scriptsError !== null || showEmptyNote;
  const showDeviceWarning = device !== null && !device.supported;

  const handleSelect = (event: ChangeEvent<HTMLSelectElement>) => {
    onSelectScript(event.target.value);
  };

  const handleGoodsChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    onGoodsIdsChange(event.target.value);
  };

  const handleExpectedTextChange = (event: ChangeEvent<HTMLInputElement>) => {
    onExpectedTextChange(event.target.value);
  };

  const handleMultilangTargetsChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    onMultilangTargetsChange(event.target.value);
  };

  const runLabel = isRunning ? "运行中" : busy === "starting" ? "正在启动…" : "运行";
  const stopLabel = busy === "stopping" || isStopping ? "正在停止…" : "停止";
  const nextLabel = busy === "next" ? "正在继续…" : "下一步";

  return (
    <section className="console-panel script-panel" aria-labelledby="automation-script-heading">
      <h2 className="eyebrow" id="automation-script-heading">
        运行控制
      </h2>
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
                {scriptDisplayName(option.name)}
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
      {goodsInputSupported || expectedTextSupported || multilangTargetsSupported ? (
        <div className="script-options">
          {goodsInputSupported ? (
            <div className="script-option-row">
              <label className="script-picker-label" htmlFor={goodsInputId}>
                商品 goodsId
              </label>
              <textarea
                id={goodsInputId}
                className="script-option-input script-option-textarea"
                value={goodsIds}
                onChange={handleGoodsChange}
                placeholder="多个用逗号、空格或换行分隔"
                rows={3}
                maxLength={GOODS_IDS_MAX_LENGTH}
                disabled={!canEditInputs}
                spellCheck={false}
                autoComplete="off"
              />
            </div>
          ) : null}
          {expectedTextSupported ? (
            <div className="script-option-row">
              <label className="script-picker-label" htmlFor={expectedTextInputId}>
                OCR 目标
              </label>
              <input
                id={expectedTextInputId}
                className="script-option-input"
                type="text"
                value={expectedText}
                onChange={handleExpectedTextChange}
                placeholder="如：后天达"
                maxLength={EXPECTED_TEXT_MAX_LENGTH}
                disabled={!canEditInputs}
                spellCheck={false}
                autoComplete="off"
              />
            </div>
          ) : null}
          {multilangTargetsSupported ? (
            <div className="script-option-row">
              <label className="script-picker-label" htmlFor={multilangTargetsInputId}>
                目标国家/语言
              </label>
              <textarea
                id={multilangTargetsInputId}
                className="script-option-input script-option-textarea"
                value={multilangTargets}
                onChange={handleMultilangTargetsChange}
                placeholder="如：哈萨克斯坦:俄语, 蒙古:蒙古语（留空默认中→英→马来→日→俄→泰→蒙→老）"
                rows={3}
                maxLength={MULTILANG_TARGETS_MAX_LENGTH}
                disabled={!canEditInputs}
                spellCheck={false}
                autoComplete="off"
              />
            </div>
          ) : null}
        </div>
      ) : null}
      <div className="script-actions">
        <button type="button" className="button button-primary console-run-button" onClick={onRun} disabled={!canRun}>
          <PlayGlyph />
          {runLabel}
        </button>
        <button
          type="button"
          className="button console-next-button"
          onClick={onNext}
          disabled={!canNext}
          title={`通知等待中的脚本继续下一步（快捷键：${AUTOMATION_NEXT_SHORTCUT_LABEL}）`}
          aria-keyshortcuts="ArrowRight"
        >
          <NextGlyph />
          {nextLabel}
          {canNext ? (
            <kbd className="console-shortcut-hint" aria-hidden="true">
              {AUTOMATION_NEXT_SHORTCUT_LABEL}
            </kbd>
          ) : null}
        </button>
        <button type="button" className="button console-stop-button" onClick={onStop} disabled={!canStop}>
          <StopGlyph />
          {stopLabel}
        </button>
      </div>
      {showDeviceWarning ? (
        <div className="script-meta">
          <span className="script-warning">
            <WarningGlyph />
            当前设备不支持脚本执行（仅 Android / iPhone）
          </span>
        </div>
      ) : null}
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
