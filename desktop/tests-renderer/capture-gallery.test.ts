import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  CAPTURE_COPIED_MESSAGE,
  CAPTURE_GALLERY_FALLBACK_ERROR_MESSAGE,
  CAPTURE_GALLERY_SAVED_MESSAGE,
  CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE,
  captureGalleryUnsupported,
  captureScreenFeedback,
} from "../src/renderer/captureFeedback.ts";

const contractSource = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
const preloadSource = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
const sidecarSource = readFileSync(new URL("../src/electron/sidecar.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");
const mirrorSource = readFileSync(new URL("../src/renderer/mirror/MirrorWindow.tsx", import.meta.url), "utf8");
const settingsSource = readFileSync(new URL("../src/renderer/settings/SettingsPage.tsx", import.meta.url), "utf8");

test("截图提示：未请求相册时保持原有剪贴板成功文案", () => {
  assert.deepEqual(captureScreenFeedback({ ok: true }), {
    message: CAPTURE_COPIED_MESSAGE,
    tone: "success",
  });
  assert.deepEqual(captureScreenFeedback({ ok: false }), {
    message: "截图失败，请重试。",
    tone: "error",
  });
});

test("截图提示：相册保存成功明确告知已存入手机相册", () => {
  assert.deepEqual(captureScreenFeedback({ ok: true, gallery: { saved: true } }), {
    message: CAPTURE_GALLERY_SAVED_MESSAGE,
    tone: "success",
  });
});

test("截图提示：相册失败仍保留剪贴板成功信息并带中文原因", () => {
  const feedback = captureScreenFeedback({
    ok: true,
    gallery: { saved: false, error: "手机相册未收录刚保存的截图，请稍后重试。" },
  });
  assert.equal(feedback.tone, "error");
  assert.match(feedback.message, /已复制到剪贴板/);
  assert.match(feedback.message, /未能存入手机相册/);
  assert.match(feedback.message, /手机相册未收录刚保存的截图/);
  const blank = captureScreenFeedback({ ok: true, gallery: { saved: false } });
  assert.equal(blank.tone, "error");
  assert.ok(blank.message.includes(CAPTURE_GALLERY_FALLBACK_ERROR_MESSAGE));
  const iphone = captureScreenFeedback(captureGalleryUnsupported(CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE));
  assert.equal(iphone.tone, "error");
  assert.match(iphone.message, /已复制到剪贴板/);
  assert.match(iphone.message, /iPhone 不支持写入手机相册/);
});

test("契约、preload 和 IPC 暴露截图保存选项与相册结果", () => {
  assert.match(contractSource, /deviceCaptureScreenSaveGallery: "device\.capture-screen\.save-gallery"/);
  assert.match(contractSource, /export interface CaptureScreenRequest \{\s*deviceKey: string;\s*\/\*\*[\s\S]*?\*\/\s*saveToGallery\?: boolean;\s*\}/);
  assert.match(contractSource, /export interface CaptureGalleryResult \{\s*saved: boolean;\s*error\?: string;\s*\}/);
  assert.match(contractSource, /captureScreen\(request: CaptureScreenRequest\): Promise<CaptureScreenResult>;/);
  assert.match(preloadSource, /captureScreen: \(request: CaptureScreenRequest\): Promise<CaptureScreenResult> =>/);
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.captureScreen, request\) as Promise<CaptureScreenResult>/);
  assert.match(mainSource, /handleIpc\(IPC\.captureScreen, \(_event, request\) => invokeWithChineseError\("获取屏幕截图失败，请稍后重试。", \(\) => handleCaptureScreen\(request\)\)\)/);
});

test("相册开关不绑定固定按键，文案注明 iPhone 限制", () => {
  const start = settingsSource.indexOf("截图同时存入手机相册");
  assert.doesNotMatch(settingsSource, /F3 截图|按 F3/);
  assert.ok(start > 0, "settings page has gallery switch label");
  const section = settingsSource.slice(Math.max(0, start - 300), start + 1200);
  assert.match(section, /role="switch"/);
  assert.match(section, /aria-checked=\{preferences\.screenshotToGallery\}/);
  assert.match(section, /onChange\(\{ screenshotToGallery: !preferences\.screenshotToGallery \}\)/);
  assert.match(section, /iPhone 和鸿蒙设备暂不支持写入相册/);
  assert.match(settingsSource, /\{preferences\.screenshotToGallery \? "已开启" : "已关闭"\}/);
});

test("主窗口 F3 请求携带偏好，投屏窗口 Android 截屏同样携带", () => {
  const appStart = appSource.indexOf("const captureScreenShortcut = useCallback");
  assert.ok(appStart > 0);
  const appFn = appSource.slice(appStart, appSource.indexOf("const pasteClipboardShortcut", appStart));
  assert.match(appFn, /window\.desktop\.captureScreen\(\{\s*deviceKey,\s*saveToGallery: preferences\.screenshotToGallery,\s*\}\)/);
  assert.match(appFn, /captureScreenFeedback\(result\)/);
  assert.match(appFn, /pushToast\(feedback\.message, feedback\.tone\)/);
  const mirrorStart = mirrorSource.indexOf("const capture = useCallback");
  assert.ok(mirrorStart > 0);
  const mirrorFn = mirrorSource.slice(mirrorStart, mirrorSource.indexOf("const dismissCompletedRecording", mirrorStart));
  assert.match(mirrorFn, /window\.desktop\.captureScreen\(\{\s*deviceKey,\s*saveToGallery: preferences\.screenshotToGallery,\s*\}\)/);
  assert.match(mirrorFn, /captureGalleryUnsupported\(CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE\)/);
  assert.match(mirrorFn, /captureScreenFeedback\(result\)/);
  assert.ok(mirrorSource.includes("../captureFeedback"));
});

test("主进程校验保存选项，先写剪贴板再调用 sidecar 存相册并保留预览释放", () => {
  const saveStart = mainSource.indexOf("async function saveCapturedScreenToGallery");
  assert.ok(saveStart > 0);
  const handlerStart = mainSource.indexOf("async function handleCaptureScreen(");
  assert.ok(handlerStart > saveStart);
  const handlerEnd = mainSource.indexOf("async function handlePasteClipboardToDevice", handlerStart);
  const handler = mainSource.slice(handlerStart, handlerEnd);
  const saveFn = mainSource.slice(saveStart, handlerStart);
  assert.match(handler, /"saveToGallery" in record && typeof record\.saveToGallery !== "boolean"/);
  assert.match(handler, /throw new Error\("截图保存选项不正确。"\)/);
  assert.match(handler, /const saveToGallery = record\.saveToGallery === true;/);
  assert.match(handler, /if \(saveToGallery\)\s*gallery = await saveCapturedScreenToGallery\(deviceKey, targetDevice\?\.kind, isIosTarget, capture\.token\)/);
  assert.ok(handler.indexOf("await clipboard.write(") < handler.indexOf("saveCapturedScreenToGallery("), "clipboard must be written before gallery save");
  assert.match(handler, /finally \{\s*await releaseSidecarPreviewToken\(capture\.token\);\s*\}/);
  assert.match(handler, /return gallery === undefined \? \{ ok: true \} : \{ ok: true, gallery \};/);
  assert.match(saveFn, /if \(isIosTarget\)\s*return \{ saved: false, error: "iPhone 不支持写入手机相册。" \};/);
  assert.match(saveFn, /if \(kind !== "android"\)\s*return \{ saved: false, error: "当前设备不支持将截图存入手机相册。" \};/);
  assert.match(saveFn, /SIDECAR_METHODS\.deviceCaptureScreenSaveGallery, \{ deviceKey, token, saveToGallery: true \}, 40_000/);
  assert.match(saveFn, /raw\.saved !== true/);
  assert.match(saveFn, /catch \(error\) \{\s*return \{ saved: false, error: captureGalleryErrorText\(error\) \};\s*\}/);
  assert.match(sidecarSource, /SIDECAR_METHODS\.deviceCaptureScreenSaveGallery\]: 45_000/);
});
