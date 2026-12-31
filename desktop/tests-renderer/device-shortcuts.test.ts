import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { deviceQuickShortcut, isEditableShortcutTarget, supportsDeviceQuickShortcuts, type DeviceQuickShortcutInput } from "../src/renderer/deviceShortcuts.ts";
import {
  formatScreenshotShortcut,
  shortcutError,
  shortcutFromEvent,
} from "../src/renderer/settings/screenshotShortcut.ts";

const BASE: DeviceQuickShortcutInput = {
  key: "",
  code: "",
  screenshotShortcut: "F3",
  repeat: false,
  metaKey: false,
  ctrlKey: false,
  altKey: false,
  shiftKey: false,
  composing: false,
  overlayOpen: false,
  editableTarget: false,
  mirrorActive: false,
};

test("主窗口允许鸿蒙、Android 和两种 iPhone 通道使用截屏与粘贴", () => {
  for (const kind of ["harmony", "android", "iphone", "wpd"] as const) {
    assert.equal(supportsDeviceQuickShortcuts(kind), true);
  }
  assert.equal(supportsDeviceQuickShortcuts("unsupported"), false);
});

test("默认仅 F3 触发，改键或停用后原按键不再截屏", () => {
  assert.equal(deviceQuickShortcut({ ...BASE, key: "F3" }), "screenshot");
  assert.equal(deviceQuickShortcut({ ...BASE, key: "F3", ctrlKey: true }), null);
  assert.equal(deviceQuickShortcut({ ...BASE, key: "F3", screenshotShortcut: "F8" }), null);
  assert.equal(deviceQuickShortcut({ ...BASE, key: "F8", screenshotShortcut: "F8" }), "screenshot");
  assert.equal(deviceQuickShortcut({ ...BASE, key: "F3", screenshotShortcut: null }), null);
  assert.equal(deviceQuickShortcut({ ...BASE, key: "v", ctrlKey: true, screenshotShortcut: null }), "paste");
});

test("组合键按所有修饰键精确匹配，改键仍遵守主窗口的防误触条件", () => {
  const shot = { ...BASE, key: "S", code: "KeyS", ctrlKey: true, shiftKey: true, screenshotShortcut: "Ctrl+Shift+S" };
  assert.equal(deviceQuickShortcut(shot), "screenshot");
  assert.equal(deviceQuickShortcut({ ...shot, key: "s", code: "" }), "screenshot");
  for (const patch of [
    { altKey: true }, { ctrlKey: false }, { metaKey: true }, { shiftKey: false },
    { overlayOpen: true }, { editableTarget: true }, { repeat: true }, { composing: true }, { mirrorActive: true },
  ]) {
    assert.equal(deviceQuickShortcut({ ...shot, ...patch }), null);
  }
});

test("录入时还原 Option 字符与上排数字，按平台显示修饰键", () => {
  const option = shortcutFromEvent({ ...BASE, key: "å", code: "KeyA", altKey: true });
  assert.equal(option, "Alt+A");
  const shifted = shortcutFromEvent({ ...BASE, key: "!", code: "Digit1", shiftKey: true, metaKey: true });
  assert.equal(shifted, "Shift+Meta+1");
  assert.equal(formatScreenshotShortcut(shifted, true), "⇧⌘1");
  assert.equal(formatScreenshotShortcut("Ctrl+Alt+Shift+S", false), "Ctrl+Alt+Shift+S");
  assert.equal(formatScreenshotShortcut("Meta+F8", false), "Win+F8");
  assert.equal(formatScreenshotShortcut("F3", true), "F3");
});

test("拒绝裸字符、导航键、保留快捷键和畸形组合，允许常用截屏组合", () => {
  for (const name of ["A", "Shift+S", "7", "Enter", "ArrowLeft", "Tab", "Escape", "Ctrl+V", "Meta+C",
    "Alt+F4", "Ctrl+Q", "Meta+W", "Ctrl+Shift+V", "Shift+Meta+Z", "F0", "F25", "Alt+Alt+S", "Ctrl+"]) {
    assert.ok(shortcutError(name), name);
  }
  for (const name of ["F1", "F24", "Shift+F3", "Ctrl+Alt+A", "Shift+Meta+S", "Ctrl+Shift+S", "Alt+8"]) {
    assert.equal(shortcutError(name), null, name);
  }
});

test("Cmd/Ctrl+V 触发粘贴，其他组合键与单独 V 不触发", () => {
  assert.equal(deviceQuickShortcut({ ...BASE, key: "v", metaKey: true }), "paste");
  assert.equal(deviceQuickShortcut({ ...BASE, key: "v", ctrlKey: true }), "paste");
  assert.equal(deviceQuickShortcut({ ...BASE, key: "V", metaKey: true }), "paste");
  assert.equal(deviceQuickShortcut({ ...BASE, key: "v" }), null);
  assert.equal(deviceQuickShortcut({ ...BASE, key: "c", metaKey: true }), null);
  assert.equal(deviceQuickShortcut({ ...BASE, key: "Enter" }), null);
});

test("投屏开启、重复按键、弹层、输入控件与输入法组合时都不触发", () => {
  const f3 = { ...BASE, key: "F3" };
  assert.equal(deviceQuickShortcut({ ...f3, mirrorActive: true }), null);
  assert.equal(deviceQuickShortcut({ ...f3, overlayOpen: true }), null);
  assert.equal(deviceQuickShortcut({ ...f3, editableTarget: true }), null);
  assert.equal(deviceQuickShortcut({ ...f3, repeat: true }), null);
  assert.equal(deviceQuickShortcut({ ...f3, composing: true }), null);
  const paste = { ...BASE, key: "v", metaKey: true };
  assert.equal(deviceQuickShortcut({ ...paste, mirrorActive: true }), null);
  assert.equal(deviceQuickShortcut({ ...paste, overlayOpen: true }), null);
  assert.equal(deviceQuickShortcut({ ...paste, editableTarget: true }), null);
  assert.equal(deviceQuickShortcut({ ...paste, repeat: true }), null);
  assert.equal(deviceQuickShortcut({ ...paste, composing: true }), null);
});

test("可编辑目标识别覆盖 input/textarea/select/contenteditable 与普通节点", () => {
  assert.equal(isEditableShortcutTarget({ tagName: "INPUT" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "TEXTAREA" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "SELECT" }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isEditableShortcutTarget({ tagName: "BUTTON" }), false);
  assert.equal(isEditableShortcutTarget({ tagName: "DIV", isContentEditable: false }), false);
  assert.equal(isEditableShortcutTarget(null), false);
});

const contractSource = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
const preloadSource = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");

test("契约、preload 与主进程成套提供未投屏粘贴 IPC 与 sidecar 方法", () => {
  assert.match(contractSource, /pasteClipboardToDevice: "pmd:paste-clipboard-to-device"/);
  assert.match(contractSource, /clipboardWatchSet: "clipboard\.watch\.set"/);
  assert.match(contractSource, /export interface PasteClipboardRequest \{\s*deviceKey: string;\s*\}/);
  assert.match(contractSource, /pasteClipboardToDevice\(request: PasteClipboardRequest\): Promise<void>;/);
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.pasteClipboardToDevice, request\) as Promise<void>/);
  assert.match(mainSource, /IPC\.pasteClipboardToDevice/);
  assert.match(mainSource, /assertMainWindowSender\(event\);/);
  assert.match(mainSource, /SIDECAR_METHODS\.clipboardWatchSet/);
  assert.match(mainSource, /async function handlePasteClipboardToDevice/);
});

test("主进程只按 deviceKey 接收请求并读取系统剪贴板，不把文字经渲染层传入", () => {
  const handler = mainSource.slice(mainSource.indexOf("async function handlePasteClipboardToDevice"), mainSource.indexOf("function validateApkPath"));
  assert.match(handler, /expectNonEmptyString\(record\.deviceKey/);
  assert.doesNotMatch(handler, /record\.text/);
  assert.match(handler, /ensureClipboardWatchForManualPaste\(\)/);
  assert.match(handler, /watchClipboard\.act\(\{ deviceKey, sessionId \}, "paste"\)/);
  const watchStart = mainSource.indexOf("const watchClipboard = new MirrorClipboard");
  const writeRemoteStart = mainSource.indexOf("writeRemote: async", watchStart);
  const writeRemote = mainSource.slice(writeRemoteStart, mainSource.indexOf("isCurrent: (context)", writeRemoteStart));
  assert.match(writeRemote, /SIDECAR_METHODS\.clipboardWatchSet/);
  assert.match(writeRemote, /checkedClipboardText\(text\)/);
});

test("iPhone 未投屏 Cmd+V 走主进程读剪贴板与 ios.clipboard 常驻会话，不再提示需先投屏", () => {
  assert.match(contractSource, /iosClipboardEnsure: "ios\.clipboard\.ensure"/);
  assert.match(contractSource, /iosClipboardPaste: "ios\.clipboard\.paste"/);
  assert.match(contractSource, /iosClipboardStop: "ios\.clipboard\.stop"/);
  assert.doesNotMatch(appSource, /iPhone 需先开启投屏后才能粘贴文字。/);
  const pasteBody = appSource.slice(appSource.indexOf("const pasteClipboardShortcut"), appSource.indexOf("const copySelected ="));
  assert.match(pasteBody, /!supportsDeviceQuickShortcuts\(device\.kind\)/);

  const handlerStart = mainSource.indexOf("async function handlePasteClipboardToDevice");
  const handler = mainSource.slice(handlerStart, mainSource.indexOf("function validateApkPath", handlerStart));
  assert.doesNotMatch(handler, /iPhone 需先开启投屏后才能粘贴文字。/);
  assert.match(handler, /device\.kind === "iphone" \|\| device\.kind === "wpd"/);
  assert.match(handler, /await handlePasteToIosWithoutMirror\(deviceKey\);/);

  const iosStart = mainSource.indexOf("async function handlePasteToIosWithoutMirror");
  const iosBody = mainSource.slice(iosStart, mainSource.indexOf("/** 已按哪组画面尺寸调整过投屏窗口", iosStart));
  assert.match(iosBody, /readSystemClipboardText\(\)/);
  assert.match(iosBody, /checkedClipboardText\(text\)/);
  assert.doesNotMatch(iosBody, /record\.text/);
  assert.match(iosBody, /ensureIosClipboardSession\(\{ force: true, strict: true \}\)/);
  assert.match(iosBody, /SIDECAR_METHODS\.iosClipboardPaste/);
  assert.match(iosBody, /\{ deviceKey, text, paste: true \}/);

  // 生命周期互斥：开始投屏、停止投屏、切设备、sidecar 退出、应用退出都释放常驻会话。
  const startMirror = mainSource.slice(mainSource.indexOf("async function handleStartMirror"), mainSource.indexOf("async function handleMirrorStatus"));
  assert.match(startMirror, /stopIosClipboardSession\(\)/);
  const selectDevice = mainSource.slice(mainSource.indexOf("async function handleSelectDevice"), mainSource.indexOf("async function handleSetIphoneChannel"));
  assert.match(selectDevice, /stopIosClipboardSession\(\)/);
  const shutdown = mainSource.slice(mainSource.indexOf("async function shutdownAndExit"), mainSource.indexOf("async function handleStartupFailure"));
  assert.match(shutdown, /stopIosClipboardSession\(\)/);
  const processGone = mainSource.slice(mainSource.indexOf("function handleSidecarProcessGone"), mainSource.indexOf("function handleSidecarProcessGone") + 400);
  assert.match(processGone, /resetIosClipboardSessionLocal\(\)/);
  assert.match(mainSource, /SIDECAR_METHODS\.iosClipboardEnsure/);
  assert.match(mainSource, /SIDECAR_METHODS\.iosClipboardStop/);
});

test("HarmonyOS 未投屏 Cmd+V 走主进程读剪贴板与 harmony.clipboard.paste，不接收渲染层文字", () => {
  assert.match(contractSource, /harmonyClipboardPaste: "harmony\.clipboard\.paste"/);
  const sidecarSource = readFileSync(new URL("../src/electron/sidecar.ts", import.meta.url), "utf8");
  assert.match(sidecarSource, /\[SIDECAR_METHODS\.harmonyClipboardPaste\]: 50_000/);
  const handlerStart = mainSource.indexOf("async function handlePasteClipboardToDevice");
  const handler = mainSource.slice(handlerStart, mainSource.indexOf("function validateApkPath", handlerStart));
  assert.match(handler, /device\.kind === "harmony"/);
  assert.match(handler, /await handlePasteToHarmonyWithoutMirror\(deviceKey\);/);
  assert.match(handler, /粘贴文字到手机目前仅支持 Android、iPhone 与 HarmonyOS 设备。/);

  const helperStart = mainSource.indexOf("function assertHarmonyDeviceReady(");
  const helperBody = mainSource.slice(helperStart, mainSource.indexOf("async function handlePasteToHarmonyWithoutMirror", helperStart));
  assert.match(helperBody, /hdc usb 调试已连接/);
  assert.match(helperBody, /device\.kind !== "harmony"/);

  const harmonyStart = mainSource.indexOf("async function handlePasteToHarmonyWithoutMirror");
  const harmonyBody = mainSource.slice(harmonyStart, mainSource.indexOf("/** 已按哪组画面尺寸调整过投屏窗口", harmonyStart));
  assert.match(harmonyBody, /readSystemClipboardText\(\)/);
  assert.match(harmonyBody, /checkedClipboardText\(text\)/);
  assert.doesNotMatch(harmonyBody, /record\.text/);
  assert.match(harmonyBody, /assertHarmonyDeviceReady\(deviceKey, "粘贴文字"\);[\s\S]*?harmonyClipboardManualChain\.then\(async \(\) => \{\s*assertHarmonyDeviceReady\(deviceKey, "粘贴文字"\);/);
  assert.match(harmonyBody, /SIDECAR_METHODS\.harmonyClipboardPaste/);
  assert.match(harmonyBody, /\{ deviceKey, text \},\s*50_000/);
  assert.match(appSource, /粘贴文字到手机目前仅支持 Android、iPhone 与 HarmonyOS 设备。/);
});

test("鸿蒙截图在请求前和写剪贴板前核对设备，不走相册写入", () => {
  const handler = mainSource.slice(mainSource.indexOf("async function handleCaptureScreen("), mainSource.indexOf("async function handlePasteClipboardToDevice("));
  const guard = 'assertHarmonyDeviceReady(deviceKey, "截图")';
  assert.match(handler, /targetDevice\?\.kind === "harmony"/);
  assert.ok(handler.indexOf(guard) >= 0 && handler.indexOf(guard) < handler.indexOf("SIDECAR_METHODS.deviceCaptureScreen"));
  assert.ok(handler.lastIndexOf(guard) > handler.indexOf("fsPromises.readFile("));
  assert.ok(handler.lastIndexOf(guard) < handler.indexOf("await clipboard.write("));
  assert.match(handler, /deviceSelectionEpoch !== selectionEpoch \|\| lastDevicesSnapshot\?\.activeKey !== deviceKey/);
  assert.match(handler, /const expiresAtMs = Date\.now\(\) \+ 20_000/);
  assert.match(handler, /targetDevice\?\.kind === "harmony" \? \{ deviceKey, expiresAtMs \}/);
  const gallery = mainSource.slice(mainSource.indexOf("async function saveCapturedScreenToGallery("), mainSource.indexOf("async function handleCaptureScreen("));
  assert.match(gallery, /if \(kind === "harmony"\)\s*return \{ saved: false/);
  assert.match(gallery, /if \(kind !== "android"\)\s*return \{ saved: false/);
});

test("设备轮询和手动切换都在写入主进程设备缓存前检查请求代次", () => {
  const start = mainSource.indexOf("async function handleListDevices(");
  const select = mainSource.indexOf("async function handleSelectDevice(");
  const end = mainSource.indexOf("async function handleSetIphoneChannel(");
  for (const handler of [mainSource.slice(start, select), mainSource.slice(select, end)]) {
    const guard = handler.indexOf("if (epoch !== deviceSelectionEpoch)");
    assert.ok(guard > handler.indexOf("await requireSidecar().request"));
    assert.ok(guard < handler.indexOf("return rememberDevicesSnapshot("));
  }
  assert.match(mainSource.slice(select, end), /\+\+deviceSelectionEpoch[\s\S]*?devicesSelect[\s\S]*?deviceSelectionEpoch \+= 1/);
});

test("仅对已超时截屏的迟到响应释放预览令牌", () => {
  const client = readFileSync(new URL("../src/electron/sidecar.ts", import.meta.url), "utf8");
  assert.match(client, /expiredCaptures\.add\(requestId\)/);
  assert.match(client, /expiredCaptures\.delete\(requestId\)[\s\S]*?isPreviewToken\(frame\.result\.token\)[\s\S]*?mediaReleasePreview/);
  assert.match(client, /expiredCaptures\.clear\(\)/);
});

test("未投屏 F3 主进程对 iPhone 走常驻会话截图并复用剪贴板写入与令牌释放", () => {
  const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
  const start = mainSource.indexOf("async function handleCaptureScreen(");
  assert.ok(start > 0, "handleCaptureScreen exists");
  const body = mainSource.slice(start, mainSource.indexOf("async function handlePasteClipboardToDevice(", start));
  assert.match(body, /isIosTarget/);
  assert.match(body, /SIDECAR_METHODS\.iosScreenshotCapture/);
  assert.match(body, /SIDECAR_METHODS\.deviceCaptureScreen/);
  assert.match(body, /isPngImageBytes/);
  assert.match(body, /clipboard\.write/);
  assert.match(body, /releaseSidecarPreviewToken/);
});

test("主窗口快捷键接线：仅未投屏非输入非模态时触发 F3/Cmd+V", () => {
  assert.match(appSource, /import \{ deviceQuickShortcut, isEditableShortcutTarget, supportsDeviceQuickShortcuts \} from "\.\/deviceShortcuts"/);
  assert.match(appSource, /overlayOpen: settingsOpen \|\| qrToolOpen \|\| iosInstallTarget !== null \|\| previewRef\.current !== null/);
  assert.match(appSource, /mirrorActive: mirrorOnRef\.current/);
  assert.match(appSource, /screenshotShortcut: preferences\.screenshotShortcut/);
  assert.match(appSource, /void captureScreenShortcut\(\)/);
  assert.match(appSource, /void pasteClipboardShortcut\(\)/);
  const f3Start = appSource.indexOf("const captureScreenShortcut = useCallback");
  const f3Body = appSource.slice(f3Start, appSource.indexOf("const pasteClipboardShortcut", f3Start));
  assert.match(f3Body, /window\.desktop\.captureScreen\(\{\s*deviceKey,\s*saveToGallery: preferences\.screenshotToGallery,\s*\}\)/);
  assert.match(f3Body, /!supportsDeviceQuickShortcuts\(device\.kind\)/);
  assert.doesNotMatch(f3Body, /仅支持 Android 与 iPhone/);
  assert.doesNotMatch(appSource, /iPhone 需先开启投屏后才能使用 F3 截屏/);
  assert.match(appSource, /window\.desktop\.pasteClipboardToDevice\(\{ deviceKey \}\)/);
  assert.match(appSource, /import \{ captureScreenFeedback \} from "\.\/captureFeedback"/);
  assert.match(f3Body, /captureScreenFeedback\(result\)/);
  assert.match(appSource, /"电脑文字已粘贴到手机。"/);
  const deps = appSource.slice(appSource.indexOf("/* 键盘交互 */"), appSource.indexOf("/* 供 --self-check"));
  assert.match(deps, /captureScreenShortcut/);
  assert.match(deps, /pasteClipboardShortcut/);
  assert.match(deps, /preferences\.screenshotShortcut/);
  assert.match(deps, /iosInstallTarget/);
});
