/**
 * 脚本选择器静态接线测试：预设目录 IPC 替换原生文件选择框、列表挂载加载、可访问 select 与样式、文档外的源码不再残留旧 API。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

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
