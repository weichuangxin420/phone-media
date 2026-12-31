/**
 * 脚本选择器静态接线测试：预设目录 IPC 替换原生文件选择框、列表挂载加载、可访问 select 与样式、文档外的源码不再残留旧 API。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  describeStatus,
  scriptDisplayName,
  scriptSupportsGoodsInput,
  scriptSupportsMultilangTargetsInput,
} from "../src/renderer/automation/format.ts";
import {
  automationNextShortcutForEvent,
  isAutomationEditableTarget,
} from "../src/renderer/automation/shortcuts.ts";
import type { AutomationState } from "../src/shared/contract.ts";

const read = (relative: string): string =>
  readFileSync(new URL("../" + relative, import.meta.url), "utf8");

const contract = read("src/shared/contract.ts");
const preload = read("src/electron/preload.ts");
const mainSource = read("src/electron/main.ts");
const bridge = read("src/renderer/automation/bridge.ts");
const hook = read("src/renderer/automation/hooks/useAutomationSession.ts");
const scriptPanel = read("src/renderer/automation/components/ScriptPanel.tsx");
const consoleWindow = read("src/renderer/automation/AutomationConsoleWindow.tsx");
const automationPanel = read("src/renderer/automation/AutomationPanel.tsx");
const automationCss = read("src/renderer/styles/automation.css");
const panelCss = read("src/renderer/styles/automation-panel.css");
const sharedModule = read("src/shared/automation-scripts.ts");
const formatSource = read("src/renderer/automation/format.ts");

test("契约与 preload 用 automationListScripts 替换旧的自动化脚本选择 API", () => {
  assert.match(contract, /automationListScripts: "pmd:automation-list-scripts"/);
  assert.match(contract, /export interface AutomationScriptOption \{\s*\/\*\*[^\n]*\*\/\s*path: string;\s*\/\*\*[^\n]*\*\/\s*name: string;/s);
  assert.match(contract, /listAutomationScripts\(\): Promise<AutomationScriptOption\[\]>;/);
  assert.doesNotMatch(contract, /automationSelectScript|chooseAutomationScript/);
  assert.match(preload, /listAutomationScripts: \(\): Promise<AutomationScriptOption\[\]> =>/);
  assert.match(preload, /ipcRenderer\.invoke\(IPC\.automationListScripts\)/);
  assert.doesNotMatch(preload, /chooseAutomationScript|IPC\.automationSelectScript/);
});

test("主进程只从预设脚本目录列脚本并校验启动路径，不再弹原生选择框", () => {
  assert.match(mainSource, /from "\.\.\/shared\/automation-scripts";/);
  assert.match(mainSource, /listAutomationScripts,/);
  assert.match(mainSource, /resolveAutomationScriptPath,/);
  assert.match(mainSource, /function automationScriptDirectory\(\): string \{/);
  assert.match(mainSource, /RUNTIME_CONFIG\.loaded \|\| app\.isPackaged/);
  assert.match(mainSource, /path\.join\(app\.getAppPath\(\), "examples", "automation"\)/);
  assert.match(mainSource, /path\.join\(REPOSITORY_ROOT, "examples", "automation"\)/);
  assert.match(mainSource, /function handleListAutomationScripts\(\): AutomationScriptOption\[\] \{\s*return listAutomationScripts\(automationScriptDirectory\(\), automationScriptSuffixes\(\)\);/s);
  assert.match(mainSource, /return resolveAutomationScriptPath\(\s*scriptPathValue,\s*automationScriptDirectory\(\),\s*automationScriptSuffixes\(\),\s*\);/s);
  assert.match(mainSource, /handleIpc\(IPC\.automationListScripts, \(event\) => invokeWithChineseError\("读取脚本列表失败。", async \(\) => \{\s*assertAutomationConsoleSender\(event\);\s*return handleListAutomationScripts\(\);/s);
  assert.doesNotMatch(mainSource, /handleChooseAutomationScript|automationSelectScript|AUTOMATION_FILTER_NAME/);
});

test("共享模块执行 realpath 包含校验、普通文件/非符号链接、后缀与长度限制", () => {
  assert.match(sharedModule, /realpathSync\(/);
  assert.match(sharedModule, /lstatSync\(/);
  assert.match(sharedModule, /entry\.isSymbolicLink\(\)|isSymbolicLink\(\)/);
  assert.match(sharedModule, /AUTOMATION_MAX_SCRIPT_PATH_LENGTH = 4096/);
  assert.match(sharedModule, /AUTOMATION_MAX_SCRIPT_OPTIONS = 200/);
  assert.match(sharedModule, /isInsideDirectory\(root, resolved\)/);
  assert.match(sharedModule, /entry\.isFile\(\) && !entry\.name\.startsWith\("\."\)/);
  assert.match(sharedModule, /path\.relative\(root, candidate\)/);
});

test("渲染层 bridge 检查 listAutomationScripts，hook 挂载加载并保护新选择不被轮询覆盖", () => {
  assert.match(bridge, /typeof api\.listAutomationScripts === "function"/);
  assert.doesNotMatch(bridge, /chooseAutomationScript|chooseScript/);
  assert.match(bridge, /async listScripts\(\): Promise<AutomationScriptOption\[\]>/);
  assert.match(bridge, /window\.desktop\.listAutomationScripts\(\)/);
  assert.match(hook, /scripts: AutomationScriptOption\[\];/);
  assert.match(hook, /scriptsLoading: boolean;/);
  assert.match(hook, /scriptsError: string \| null;/);
  assert.match(hook, /selectScript\(path: string\): void;/);
  assert.match(hook, /reloadScripts\(\): Promise<void>;/);
  assert.match(hook, /automationBridge\.listScripts\(\)/);
  assert.match(hook, /void reloadScripts\(\);\s*return \(\) => \{/s);
  assert.match(hook, /activeNow \|\| scriptPathRef\.current === null/);
  assert.match(hook, /!activeNow && !nextScripts\.some\(\(option\) => option\.path === current\)/);
  assert.match(hook, /const next = path\.trim\(\);/);
  assert.doesNotMatch(hook, /chooseScript|automationBridge\.chooseScript|"choosing"/);
});

test("ScriptPanel 用带 label 的 select 替代按钮并覆盖加载/空/错误/禁用态", () => {
  assert.match(scriptPanel, /import \{ useId, type ChangeEvent \} from "react";/);
  assert.match(scriptPanel, /<label className="script-picker-label" htmlFor=\{selectId\}>\s*选择脚本\s*<\/label>/);
  assert.match(scriptPanel, /<select[\s\S]*?id=\{selectId\}[\s\S]*?className="script-select"[\s\S]*?onChange=\{handleSelect\}[\s\S]*?disabled=\{!canSelect\}/);
  assert.match(scriptPanel, /<option value="">\{placeholder\}<\/option>/);
  assert.match(scriptPanel, /scripts\.map\(\(option\) => \(\s*<option key=\{option\.path\} value=\{option\.path\}>/);
  assert.match(scriptPanel, /正在读取脚本列表…/);
  assert.match(scriptPanel, /脚本列表读取失败/);
  assert.match(scriptPanel, /暂无可选脚本/);
  assert.match(scriptPanel, /当前脚本不在预设列表中/);
  assert.match(scriptPanel, /scriptsError === null && scripts\.length === 0/);
  assert.match(scriptPanel, /className="script-picker-reload"/);
  assert.match(scriptPanel, /scriptsError !== null \? "重试" : "刷新"/);
  assert.match(scriptPanel, /const showReload = available && !scriptsLoading;/);
  assert.match(scriptPanel, /const canSelect =\s*available &&\s*!isRunning &&\s*!isStopping &&\s*!busyNow &&\s*!scriptsLoading &&\s*scriptsError === null &&\s*scripts\.length > 0;/);
  assert.doesNotMatch(scriptPanel, /script-file|script-row|script-hint|panel-caption|脚本来自预设目录/);
  assert.doesNotMatch(scriptPanel, /选择脚本…|onChoose|LOCAL/);
  for (const source of [consoleWindow, automationPanel]) {
    assert.match(source, /scripts=\{session\.scripts\}/);
    assert.match(source, /scriptsLoading=\{session\.scriptsLoading\}/);
    assert.match(source, /scriptsError=\{session\.scriptsError\}/);
    assert.match(source, /onSelectScript=\{session\.selectScript\}/);
    assert.match(source, /onReloadScripts=\{/);
    assert.doesNotMatch(source, /onChoose|chooseScript|suffixes=/);
  }
});

test("控制台为拼多多 OCR 脚本提供 goodsId 与 OCR 目标输入并精简多余 UI", () => {
  assert.match(formatSource, /const PDD_OCR_SCRIPT_NAME = "pdd_goods_ocr_search\.py";/);
  assert.match(formatSource, /export function scriptSupportsGoodsInput\(path: string \| null\): boolean/);
  assert.match(formatSource, /export function scriptSupportsExpectedTextInput\(path: string \| null\): boolean/);
  assert.match(contract, /goodsIds\?: string;/);
  assert.match(contract, /expectedText\?: string;/);
  assert.match(hook, /goodsIds: string;/);
  assert.match(hook, /expectedText: string;/);
  assert.match(hook, /setGoodsIds\(value: string\): void;/);
  assert.match(hook, /setExpectedText\(value: string\): void;/);
  assert.match(hook, /if \(scriptSupportsGoodsInput\(path\)\) \{[\s\S]*?request\.goodsIds = trimmedGoods;/);
  assert.match(hook, /if \(scriptSupportsExpectedTextInput\(path\)\) \{[\s\S]*?request\.expectedText = trimmedExpected;/);
  assert.match(scriptPanel, /const goodsInputSupported = scriptSelected && scriptSupportsGoodsInput\(scriptPath\);/);
  assert.match(scriptPanel, /const expectedTextSupported = scriptSelected && scriptSupportsExpectedTextInput\(scriptPath\);/);
  assert.match(scriptPanel, /<label className="script-picker-label" htmlFor=\{goodsInputId\}>\s*商品 goodsId\s*<\/label>/);
  assert.match(scriptPanel, /<textarea[\s\S]*?className="script-option-input script-option-textarea"[\s\S]*?rows=\{3\}[\s\S]*?maxLength=\{GOODS_IDS_MAX_LENGTH\}[\s\S]*?disabled=\{!canEditInputs\}/);
  assert.match(scriptPanel, /<label className="script-picker-label" htmlFor=\{expectedTextInputId\}>\s*OCR 目标\s*<\/label>/);
  assert.match(scriptPanel, /<input[\s\S]*?className="script-option-input"[\s\S]*?placeholder="如：后天达"[\s\S]*?maxLength=\{EXPECTED_TEXT_MAX_LENGTH\}[\s\S]*?disabled=\{!canEditInputs\}/);
  assert.doesNotMatch(scriptPanel, /script-goods-note|填写后通过 PDD_GOODS_IDS 传给脚本/);
  for (const source of [consoleWindow, automationPanel]) {
    assert.match(source, /goodsIds=\{session\.goodsIds\}/);
    assert.match(source, /expectedText=\{session\.expectedText\}/);
    assert.match(source, /onGoodsIdsChange=\{session\.setGoodsIds\}/);
    assert.match(source, /onExpectedTextChange=\{session\.setExpectedText\}/);
  }
  assert.match(automationCss, /\.script-option-input \{[^}]*height: 32px;/s);
  assert.match(automationCss, /textarea\.script-option-input \{[^}]*min-height: 66px;[^}]*resize: none;/s);
  assert.match(automationCss, /\.script-option-input:focus-visible \{[^}]*outline: 1px solid var\(--accent\);/s);
  assert.match(automationCss, /\.script-option-input:disabled \{[^}]*cursor: not-allowed;/s);
  assert.match(panelCss, /\.mirror-automation-panel textarea\.script-option-input \{[^}]*min-height: 56px;[^}]*font-size: 10\.5px;/s);
  assert.match(mainSource, /AUTOMATION_MAX_GOODS_IDS_LENGTH = 8000/);
  assert.match(mainSource, /AUTOMATION_MAX_EXPECTED_TEXT_LENGTH = 1000/);
  assert.match(mainSource, /runParams\.goodsIds = goodsIds;/);
  assert.match(mainSource, /runParams\.expectedText = expectedText;/);
  const sidecarSource = read("python/sidecar.py");
  assert.match(sidecarSource, /extra_env\["PDD_GOODS_IDS"\] = goods_text/);
  assert.match(sidecarSource, /extra_env\["PDD_EXPECTED_TEXT"\] = expected_text/);
  assert.match(sidecarSource, /extra_env\["PDD_MULTILANG_TARGETS"\] = multilang_text/);
  assert.match(formatSource, /const PDD_MULTILANG_SCRIPT_NAME = "pdd_multilang_history_visit\.py";/);
  assert.match(formatSource, /export const MULTILANG_TARGETS_MAX_LENGTH = 2000;/);
  assert.match(formatSource, /export function scriptSupportsMultilangTargetsInput\(path: string \| null\): boolean/);
  assert.match(contract, /multilangTargets\?: string;/);
  assert.match(mainSource, /AUTOMATION_MAX_MULTILANG_TARGETS_LENGTH = 2000/);
  assert.match(mainSource, /runParams\.multilangTargets = multilangTargets;/);
  assert.match(hook, /if \(scriptSupportsMultilangTargetsInput\(path\)\) \{[\s\S]*?request\.multilangTargets = trimmedTargets;/);
  assert.match(scriptPanel, /目标国家\/语言/);
  assert.match(scriptPanel, /placeholder="[^"]*留空默认中→英→马来→日→俄→泰→蒙→老[^"]*"/);
  assert.match(scriptPanel, /maxLength=\{MULTILANG_TARGETS_MAX_LENGTH\}/);
  for (const source of [consoleWindow, automationPanel]) {
    assert.match(source, /multilangTargets=\{session\.multilangTargets\}/);
    assert.match(source, /onMultilangTargetsChange=\{session\.setMultilangTargets\}/);
  }
  assert.match(read("../automation_backend.py"), /if extra_env:\s*env\.update\(extra_env\)/);
});

test("选择器样式含 focus-visible、禁用态与 420px 面板防溢出规则", () => {
  assert.match(automationCss, /\.script-picker \{[^}]*display: flex;[^}]*min-width: 0;[^}]*max-width: 640px;/s);
  assert.match(automationCss, /\.script-select \{[^}]*appearance: none;[^}]*min-width: 0;[^}]*text-overflow: ellipsis;/s);
  assert.match(automationCss, /\.script-select:focus-visible \{[^}]*outline: 1px solid var\(--accent\);/s);
  assert.match(automationCss, /\.script-select:disabled \{[^}]*cursor: not-allowed;/s);
  assert.match(automationCss, /\.script-picker-reload:focus-visible \{[^}]*outline: 1px solid var\(--accent\);/s);
  assert.match(automationCss, /\.script-picker-reload:disabled \{[^}]*cursor: not-allowed;/s);
  assert.match(automationCss, /\.script-picker-note \{[^}]*overflow-wrap: anywhere;/s);
  assert.match(panelCss, /\.mirror-shell \{\s*--mirror-automation-panel-width: 420px;/);
  assert.match(panelCss, /\.mirror-automation-panel \.script-picker \{[^}]*width: 100%;[^}]*max-width: none;/s);
  assert.match(panelCss, /\.mirror-automation-panel \.script-select \{[^}]*height: 30px;[^}]*font-size: 11px;/s);
  assert.match(panelCss, /\.mirror-automation-panel \.script-picker-reload \{[^}]*height: 30px;/s);
  assert.match(panelCss, /\.mirror-automation-panel \.script-picker-note \{[^}]*font-size: 9\.5px;/s);
});

test("下一步信号：契约、IPC、preload 与 sidecar 客户端一致", () => {
  assert.match(contract, /automationNext: "pmd:automation-next"/);
  assert.match(contract, /automationNext: "automation\.next"/);
  assert.match(contract, /awaitingNext: boolean;/);
  assert.match(contract, /signalAutomationNext\(\): Promise<AutomationState>;/);
  assert.match(preload, /signalAutomationNext: \(\): Promise<AutomationState> =>\s*ipcRenderer\.invoke\(IPC\.automationNext\) as Promise<AutomationState>/);
  const sidecarClient = read("src/electron/sidecar.ts");
  assert.match(sidecarClient, /\[SIDECAR_METHODS\.automationNext\]: 10_000/);
  assert.match(mainSource, /function createIdleAutomationState\(\): AutomationState \{[^}]*error: null,\s*awaitingNext: false,/s);
  assert.match(mainSource, /awaitingNext: raw\.awaitingNext === true/);
  assert.match(mainSource, /function handleSignalAutomationNext\(\): Promise<AutomationState> \{[\s\S]*?SIDECAR_METHODS\.automationNext[\s\S]*?setAutomationState\(state\);/);
  assert.match(mainSource, /handleIpc\(IPC\.automationNext, \(event\) => invokeWithChineseError\("发送下一步失败。", async \(\) => \{\s*assertAutomationConsoleSender\(event\);\s*return handleSignalAutomationNext\(\);/s);
  assert.match(mainSource, /当前没有等待继续的自动化脚本。/);
  assert.match(mainSource, /status: "failed", error: message, finishedAt: Date\.now\(\), awaitingNext: false/);
  assert.match(mainSource, /status: "failed",\s*error: "设备服务已中断，正在运行的脚本已结束。",\s*finishedAt: Date\.now\(\),\s*awaitingNext: false,/s);
  assert.match(read("python/sidecar.py"), /"automation\.next": handle_automation_next/);
  assert.match(read("../automation_backend.py"), /NEXT_SIGNAL_MARKER = "@@PMD_NEXT@@"/);
  assert.match(read("../automation_backend.py"), /NEXT_SIGNAL_COMMAND = "next"/);
});

test("下一步信号：bridge/hook 只在 running + awaitingNext 时发送并保护并发", () => {
  assert.match(bridge, /typeof api\.signalAutomationNext === "function"/);
  assert.match(bridge, /async signalNext\(\): Promise<AutomationState> \{/);
  assert.match(bridge, /window\.desktop\.signalAutomationNext\(\)/);
  assert.match(hook, /export type AutomationBusy = "starting" \| "stopping" \| "next" \| null;/);
  assert.match(hook, /signalNext\(\): Promise<void>;/);
  assert.match(
    hook,
    /const signalNext = useCallback\(async \(\) => \{[\s\S]*?busyRef\.current !== null \|\|[\s\S]*?current === null \|\|[\s\S]*?current\.status !== "running" \|\|[\s\S]*?current\.awaitingNext !== true[\s\S]*?changeBusy\("next"\);[\s\S]*?setError\(null\);[\s\S]*?await automationBridge\.signalNext\(\);[\s\S]*?applyState\(next\);[\s\S]*?setError\(sanitizeAutomationError\(caught\)\);[\s\S]*?changeBusy\(null\);[\s\S]*?\}, \[applyState, changeBusy\]\);/s,
  );
  assert.match(hook, /\n    signalNext,\n/);
});

test("下一步按钮、图标与状态接线，420px 面板三按钮不溢出", () => {
  assert.match(hook, /stateEventVersionRef\.current !== eventVersionBefore/);
  assert.match(hook, /hasNewerEvent && \(newerWaiting \|\| newerTerminal\)/);
  const glyphs = read("src/renderer/automation/components/AutomationGlyphs.tsx");
  assert.match(glyphs, /export function NextGlyph\(\)/);
  assert.match(scriptPanel, /import \{ NextGlyph, PlayGlyph, StopGlyph, WarningGlyph \} from "\.\/AutomationGlyphs";/);
  assert.match(scriptPanel, /onNext: \(\) => void;/);
  assert.match(scriptPanel, /const canNext =\s*state\?\.status === "running" && state\.awaitingNext === true && busy === null;/);
  assert.match(scriptPanel, /const nextLabel = busy === "next" \? "正在继续…" : "下一步";/);
  assert.match(scriptPanel, /<button\s*type="button"\s*className="button console-next-button"\s*onClick=\{onNext\}\s*disabled=\{!canNext\}/);
  assert.match(scriptPanel, /<NextGlyph \/>\s*\{nextLabel\}/);
  for (const source of [consoleWindow, automationPanel]) {
    assert.match(source, /onNext=\{\(\) => \{\s*void session\.signalNext\(\);\s*\}\}/);
  }
  assert.match(automationCss, /\.console-next-button \{[^}]*min-width: 92px;[^}]*justify-content: center;/s);
  assert.match(automationCss, /\.console-next-button:not\(:disabled\) \{[^}]*border-color: var\(--accent\);[^}]*color: var\(--accent-strong\);/s);
  assert.match(automationCss, /\.console-next-button:not\(:disabled\):hover \{[^}]*border-color: var\(--accent\);[^}]*background: var\(--accent-soft\);/s);
  assert.match(automationCss, /\.console-next-button:focus-visible \{[^}]*outline: 1px solid var\(--accent\);/s);
  assert.match(automationCss, /\.console-next-button:disabled \{[^}]*opacity: 0\.4;/s);
  assert.match(panelCss, /\.mirror-automation-panel \.console-run-button,\s*\.mirror-automation-panel \.console-next-button \{\s*min-width: 0;\s*flex: 1 1 64px;\s*\}/);
  assert.match(panelCss, /\.mirror-automation-panel \.script-actions \{[^}]*flex-wrap: wrap;[^}]*gap: 6px;/s);
  assert.match(panelCss, /\.mirror-automation-panel \.script-actions \.button \{[^}]*min-width: 0;[^}]*white-space: nowrap;/s);
});

test("describeStatus：运行中等待下一步显示 warning 与已运行时长", () => {
  const base: AutomationState = {
    status: "running",
    device: null,
    scriptPath: null,
    scriptName: null,
    exitCode: null,
    startedAt: 1_000,
    finishedAt: null,
    error: null,
    awaitingNext: false,
  };
  assert.deepEqual(describeStatus(base, 4_000), {
    label: "运行中",
    tone: "running",
    detail: "已运行 3.0 秒",
  });
  assert.deepEqual(
    describeStatus({ ...base, startedAt: 0 }, 0),
    { label: "运行中", tone: "running", detail: "已运行 0.0 秒" },
  );
  assert.deepEqual(
    describeStatus({ ...base, awaitingNext: true }, 4_000),
    { label: "等待下一步", tone: "warning", detail: "已运行 3.0 秒" },
  );
  assert.deepEqual(
    describeStatus({ ...base, awaitingNext: true, startedAt: null }, 4_000),
    { label: "等待下一步", tone: "warning", detail: null },
  );
  assert.deepEqual(
    describeStatus(
      { ...base, awaitingNext: false, status: "succeeded", exitCode: 0, finishedAt: 4_000 },
      4_000,
    ),
    { label: "完成", tone: "success", detail: "退出码 0 · 耗时 3.0 秒" },
  );
});

test("scriptDisplayName：内置脚本映射为中文，其余脚本安全原样返回并接入下拉/日志/弹窗", () => {
  assert.equal(scriptDisplayName("pdd_goods_ocr_search.py"), "拼多多商品搜索 OCR");
  assert.equal(
    scriptDisplayName("/Applications/Phone Media.app/Contents/Resources/app/examples/automation/pdd_goods_ocr_search.py"),
    "拼多多商品搜索 OCR",
  );
  assert.equal(
    scriptDisplayName("C:\\Phone Media\\resources\\app\\examples\\automation\\pdd_goods_ocr_search.py"),
    "拼多多商品搜索 OCR",
  );
  assert.equal(scriptDisplayName("pdd_multilang_history_visit.py"), "拼多多多语言历史浏览");
  assert.equal(
    scriptDisplayName("/tmp/examples/automation/pdd_multilang_history_visit.py"),
    "拼多多多语言历史浏览",
  );
  assert.equal(
    scriptDisplayName("D:\\examples\\automation\\pdd_multilang_history_visit.py"),
    "拼多多多语言历史浏览",
  );
  assert.equal(scriptDisplayName("custom_script.py"), "custom_script.py");
  assert.equal(scriptDisplayName("PDD_GOODS_OCR_SEARCH.PY"), "拼多多商品搜索 OCR");
  assert.equal(scriptDisplayName("PDD_MULTILANG_HISTORY_VISIT.PY"), "拼多多多语言历史浏览");
  assert.equal(scriptSupportsGoodsInput("C:\\scripts\\PDD_GOODS_OCR_SEARCH.PY"), true);
  assert.equal(scriptSupportsMultilangTargetsInput("C:\\scripts\\PDD_MULTILANG_HISTORY_VISIT.PY"), true);
  assert.match(mainSource, /trimmedGoods\.includes\("\\0"\)/);
  assert.match(mainSource, /trimmedExpected\.includes\("\\0"\)/);
  assert.match(mainSource, /trimmedMultilang\.includes\("\\0"\)/);
  assert.match(read("python/sidecar.py"), /"\\x00" in goods_text/);
  assert.match(read("python/sidecar.py"), /"\\x00" in expected_text/);
  assert.match(read("python/sidecar.py"), /"\\x00" in multilang_text/);
  assert.equal(scriptDisplayName("toString"), "toString");
  assert.equal(scriptDisplayName(""), "");
  assert.match(scriptPanel, /import \{[\s\S]*?scriptDisplayName,[\s\S]*?\} from "\.\.\/format";/);
  assert.match(
    scriptPanel,
    /scripts\.map\(\(option\) => \(\s*<option key=\{option\.path\} value=\{option\.path\}>\s*\{scriptDisplayName\(option\.name\)\}\s*<\/option>/,
  );
  assert.match(hook, /import \{[\s\S]*?scriptDisplayName,[\s\S]*?\} from "\.\.\/format";/);
  assert.match(hook, /const displayName = rawName === null \? "" : scriptDisplayName\(rawName\);/);
  assert.match(
    hook,
    /const displayScriptName =\s*rawScriptName === null \|\| rawScriptName\.length === 0 \? "" : scriptDisplayName\(rawScriptName\);/,
  );
});

test("下一步快捷键：→ 只在等待下一步且无输入焦点/修饰键/连发时触发", () => {
  const base = {
    key: "ArrowRight",
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    repeat: false,
    isComposing: false,
    target: null,
  };
  const ready = { blocked: false, canNext: true };
  assert.equal(automationNextShortcutForEvent(base, ready), true);
  assert.equal(automationNextShortcutForEvent({ ...base, key: "Enter" }, ready), false);
  assert.equal(automationNextShortcutForEvent(base, { ...ready, canNext: false }), false);
  assert.equal(automationNextShortcutForEvent(base, { ...ready, blocked: true }), false);
  for (const key of ["ctrlKey", "metaKey", "altKey", "shiftKey", "repeat", "isComposing"] as const) {
    assert.equal(automationNextShortcutForEvent({ ...base, [key]: true }, ready), false, key);
  }
  assert.equal(automationNextShortcutForEvent({ ...base, target: { tagName: "TEXTAREA" } }, ready), false);
  assert.equal(automationNextShortcutForEvent({ ...base, target: { tagName: "INPUT", isContentEditable: false } }, ready), false);
  // 运行时输入框被禁用但仍可能保留焦点，→ 仍可推进。
  assert.equal(automationNextShortcutForEvent({ ...base, target: { tagName: "TEXTAREA", disabled: true } }, ready), true);
  assert.equal(automationNextShortcutForEvent({ ...base, target: { tagName: "BUTTON" } }, ready), true);
  assert.equal(isAutomationEditableTarget({ tagName: "INPUT" }), true);
  assert.equal(isAutomationEditableTarget({ tagName: "INPUT", disabled: true }), false);
  assert.equal(isAutomationEditableTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isAutomationEditableTarget({ tagName: "BUTTON" }), false);
  assert.equal(isAutomationEditableTarget(null), false);
});

test("下一步快捷键：内嵌面板与独立控制台共用 →，按钮与 tooltip 显示提示", () => {
  assert.match(automationPanel, /import \{ automationNextShortcutForEvent \} from "\.\/shortcuts";/);
  assert.match(
    automationPanel,
    /const canNext =\s*session\.state\?\.status === "running" && session\.state\.awaitingNext === true && session\.busy === null;/
  );
  assert.match(
    automationPanel,
    /automationNextShortcutForEvent\(event, \{ blocked: session\.closeRequested, canNext \}\)[\s\S]*?event\.preventDefault\(\);[\s\S]*?void session\.signalNext\(\);/
  );
  assert.match(
    consoleWindow,
    /automationNextShortcutForEvent\(event, \{ blocked: closeRequested, canNext \}\)[\s\S]*?event\.preventDefault\(\);[\s\S]*?void signalNext\(\);/
  );
  assert.match(consoleWindow, /const \{ closeRequested, cancelClose, requestClose, runScript, confirmClose, signalNext \} = session;/);
  assert.match(scriptPanel, /import \{ AUTOMATION_NEXT_SHORTCUT_LABEL \} from "\.\.\/shortcuts";/);
  assert.match(scriptPanel, /title=\{`通知等待中的脚本继续下一步（快捷键：\$\{AUTOMATION_NEXT_SHORTCUT_LABEL\}）`\}/);
  assert.match(scriptPanel, /aria-keyshortcuts="ArrowRight"/);
  assert.match(scriptPanel, /\{canNext \? \(\s*<kbd className="console-shortcut-hint" aria-hidden="true">\s*\{AUTOMATION_NEXT_SHORTCUT_LABEL\}\s*<\/kbd>\s*\) : null\}/);
  assert.match(automationCss, /\.console-shortcut-hint \{[^}]*border: 1px solid currentColor;[^}]*border-radius: 4px;/s);
});
