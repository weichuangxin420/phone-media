/**
 * 「小工具 → 二维码解析」纯逻辑与静态接线测试。
 * 覆盖剪贴板响应校验（PNG data URL 形状/尺寸/字节数）、URL 白名单分类、
 * canvas 像素上限，以及 main/preload/App 的关键安全接线。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  QR_CLIPBOARD_MAX_BYTES,
  QR_CLIPBOARD_MAX_EDGE,
  QR_CLIPBOARD_MAX_PIXELS,
  QR_CLIPBOARD_PNG_PREFIX,
  QR_DECODE_MAX_EDGE,
  QR_DECODE_MAX_PIXELS,
  QR_EXTERNAL_URL_MAX_LENGTH,
  classifyQrContent,
  fitQrDecodeSize,
  isQrClipboardPngDataUrl,
  isQrClipboardSizeAllowed,
  parseQrClipboardReadResult,
  safeQrExternalUrl,
  shouldAutoOpenQrUrl,
} from "../src/shared/qr-tool.ts";

const PNG_BYTES = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function validImage(overrides: Record<string, unknown> = {}) {
  return {
    dataUrl: QR_CLIPBOARD_PNG_PREFIX + PNG_BYTES.toString("base64"),
    width: 640,
    height: 480,
    bytes: PNG_BYTES.length,
    ...overrides,
  };
}

const VALID_IMAGE = validImage();

test("有效的 PNG data URL 剪贴板结果通过校验并只保留白名单字段", () => {
  const parsed = parseQrClipboardReadResult({
    kind: "image",
    image: { ...VALID_IMAGE, extra: "should-not-leak" },
  });
  assert.deepEqual(parsed, { kind: "image", image: VALID_IMAGE });
  assert.deepEqual(parseQrClipboardReadResult({ kind: "empty" }), { kind: "empty" });
  assert.deepEqual(parseQrClipboardReadResult({ kind: "too_large", width: 9000, height: 10 }), {
    kind: "too_large",
    width: 9000,
    height: 10,
  });
  // 原始 Blob 字节数已超限时主进程拿不到尺寸，可用 null 表示。
  assert.deepEqual(parseQrClipboardReadResult({ kind: "too_large", width: null, height: null }), {
    kind: "too_large",
    width: null,
    height: null,
  });
});

test("剪贴板响应形状非法一律返回 null（不信任跨进程数据）", () => {
  assert.equal(parseQrClipboardReadResult(null), null);
  assert.equal(parseQrClipboardReadResult("image"), null);
  assert.equal(parseQrClipboardReadResult([]), null);
  assert.equal(parseQrClipboardReadResult({}), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: null }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "unknown" }), null);

  // 只允许 PNG data URL；jpeg、裸 base64、非法 base64、长度非 4 倍数都不行。
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ dataUrl: "data:image/jpeg;base64,AAAA" }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ dataUrl: "AAAA" }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ dataUrl: QR_CLIPBOARD_PNG_PREFIX + "!!!!" }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ dataUrl: QR_CLIPBOARD_PNG_PREFIX + "AAA" }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ dataUrl: QR_CLIPBOARD_PNG_PREFIX + "AAAA", bytes: 3 }) })?.kind, "image");

  // 声明字节数必须与实际 base64 解码长度一致。
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ bytes: VALID_IMAGE.bytes + 1 }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ bytes: 0 }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ bytes: QR_CLIPBOARD_MAX_BYTES + 1 }) }), null);

  // 尺寸/像素上限（与主进程共用同一套常量）。
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ width: 0 }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ width: -1 }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ width: QR_CLIPBOARD_MAX_EDGE + 1 }) }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "image", image: validImage({ width: 4096, height: 4096 }) }), null);
  assert.equal(
    parseQrClipboardReadResult({ kind: "image", image: validImage({ width: 4000, height: 4000 }) })?.kind,
    "image",
  );
  assert.equal(parseQrClipboardReadResult({ kind: "too_large", width: 0, height: 0 }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "too_large", width: -5, height: null }), null);
  assert.equal(parseQrClipboardReadResult({ kind: "too_large", width: 12.5, height: 12 }), null);
});

test("isQrClipboardPngDataUrl 按 base64 形状和字节数判定", () => {
  assert.equal(isQrClipboardPngDataUrl(VALID_IMAGE.dataUrl, VALID_IMAGE.bytes), true);
  assert.equal(isQrClipboardPngDataUrl(VALID_IMAGE.dataUrl, VALID_IMAGE.bytes + 1), false);
  assert.equal(isQrClipboardPngDataUrl("data:image/png;base64,", 0), false);
  assert.equal(isQrClipboardPngDataUrl(QR_CLIPBOARD_PNG_PREFIX + "AAAA", 3), true);
  assert.equal(isQrClipboardPngDataUrl(QR_CLIPBOARD_PNG_PREFIX + "AA==", 1), true);
  assert.equal(isQrClipboardSizeAllowed(QR_CLIPBOARD_MAX_EDGE, Math.floor(QR_CLIPBOARD_MAX_PIXELS / QR_CLIPBOARD_MAX_EDGE)), true);
  assert.equal(isQrClipboardSizeAllowed(QR_CLIPBOARD_MAX_EDGE, Math.floor(QR_CLIPBOARD_MAX_PIXELS / QR_CLIPBOARD_MAX_EDGE) + 1), false);
  assert.equal(isQrClipboardSizeAllowed(QR_CLIPBOARD_MAX_EDGE + 1, 1), false);
  assert.equal(isQrClipboardSizeAllowed(0, 1), false);
});

test("safeQrExternalUrl 只放行 trim 后的 http/https URL", () => {
  assert.equal(safeQrExternalUrl("https://example.com/path?q=1#top"), "https://example.com/path?q=1#top");
  assert.equal(safeQrExternalUrl("  http://example.com  "), "http://example.com/");
  assert.equal(safeQrExternalUrl("HTTPS://EXAMPLE.COM/A"), "https://example.com/A");
  assert.equal(safeQrExternalUrl(" https://example.com\n"), "https://example.com/");
  assert.equal(safeQrExternalUrl("https://例子.测试/路径"), "https://xn--fsqu00a.xn--0zwm56d/%E8%B7%AF%E5%BE%84");

  for (const rejected of [
    "",
    "   ",
    "javascript:alert(1)",
    "JavaScript:alert(document.cookie)",
    "javascript://example.com/%0aalert(1)",
    "file:///etc/passwd",
    "data:text/html,<script>alert(1)</script>",
    "mailto:someone@example.com",
    "ftp://example.com/a",
    "smb://server/share",
    "open -a Calculator",
    "www.example.com",
    "https://",
    "http://",
    "https://example.com/a\nb",
    "https://user:pass@example.com/",
    "not a url https://example.com",
  ]) {
    assert.equal(safeQrExternalUrl(rejected), null, JSON.stringify(rejected));
  }
});

test("safeQrExternalUrl 限制长度并拒绝内部空白/控制字符", () => {
  const prefix = "https://example.com/";
  const atLimit = prefix + "a".repeat(QR_EXTERNAL_URL_MAX_LENGTH - prefix.length);
  assert.equal(atLimit.length, QR_EXTERNAL_URL_MAX_LENGTH);
  assert.equal(safeQrExternalUrl(atLimit), atLimit);
  assert.equal(safeQrExternalUrl(atLimit + "a"), null);
  assert.equal(safeQrExternalUrl("https://example.com/a\u0000b"), null);
  assert.equal(safeQrExternalUrl("https://example.com/a\u007fb"), null);
});

test("classifyQrContent 区分可打开链接与普通文本", () => {
  const url = classifyQrContent("  https://example.com/x  ");
  assert.equal(url.kind, "url");
  assert.equal(url.url, "https://example.com/x");
  const text = classifyQrContent("普通文本：你好，世界");
  assert.deepEqual(text, { kind: "text", url: null });
  assert.deepEqual(classifyQrContent("javascript:alert(1)"), { kind: "text", url: null });
  assert.deepEqual(classifyQrContent("smb://host/share"), { kind: "text", url: null });
});

test("shouldAutoOpenQrUrl 只放行通过白名单校验的 http/https 链接", () => {
  assert.equal(shouldAutoOpenQrUrl(classifyQrContent("https://example.com/a?b=1")), true);
  assert.equal(shouldAutoOpenQrUrl(classifyQrContent("http://127.0.0.1:8080/ok")), true);
  assert.equal(shouldAutoOpenQrUrl(classifyQrContent("普通文本：PMD")), false);
  for (const rejected of [
    "javascript:alert(1)",
    "file:///etc/passwd",
    "data:text/html,<script>alert(1)</script>",
    "mailto:user@example.com",
    "smb://server/share",
    "https://user:pass@example.com/",
  ]) {
    assert.equal(shouldAutoOpenQrUrl(classifyQrContent(rejected)), false, rejected);
  }
  assert.equal(shouldAutoOpenQrUrl({ kind: "url", url: "javascript:alert(1)" }), false);
  assert.equal(shouldAutoOpenQrUrl({ kind: "url", url: null }), false);
  assert.equal(shouldAutoOpenQrUrl({ kind: "text", url: "https://example.com/" }), false);
});

test("fitQrDecodeSize 按长边和总像素等比缩小", () => {
  assert.deepEqual(fitQrDecodeSize(320, 240), { width: 320, height: 240, scaled: false });
  assert.deepEqual(fitQrDecodeSize(1600, 1000), { width: 1600, height: 1000, scaled: false });

  const landscape = fitQrDecodeSize(3000, 2000);
  assert.deepEqual(landscape, { width: 1600, height: 1066, scaled: true });
  assert.ok(landscape !== null && landscape.width <= QR_DECODE_MAX_EDGE);

  const square = fitQrDecodeSize(1600, 1600);
  assert.ok(square !== null && square.scaled);
  assert.ok(square.width * square.height <= QR_DECODE_MAX_PIXELS);
  assert.ok(square.width <= QR_DECODE_MAX_EDGE && square.height <= QR_DECODE_MAX_EDGE);

  const tall = fitQrDecodeSize(100, 8192);
  assert.deepEqual(tall, { width: 19, height: 1600, scaled: true });

  assert.equal(fitQrDecodeSize(0, 100), null);
  assert.equal(fitQrDecodeSize(100, -1), null);
  assert.equal(fitQrDecodeSize(QR_CLIPBOARD_MAX_EDGE + 1, 1), null);
  assert.deepEqual(fitQrDecodeSize(4000, 4000), { width: 1414, height: 1414, scaled: true });
  assert.equal(fitQrDecodeSize(4001, 4000), null);
});

/* ---------- 静态接线：主进程 sender 校验、preload 桥、App 入口位置 ---------- */

const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
const preloadSource = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
const appSource = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");
const dialogSource = readFileSync(new URL("../src/renderer/tools/QrToolDialog.tsx", import.meta.url), "utf8");
const decodeSource = readFileSync(new URL("../src/renderer/tools/qr-decode.ts", import.meta.url), "utf8");

test("主进程二维码 IPC 只接受主窗口 sender，并在打开前再次校验 URL", () => {
  assert.match(
    mainSource,
    /handleIpc\(IPC\.qrReadClipboardImage, \(event\) => \{[\s\S]{0,200}?assertMainWindowSender\(event\);[\s\S]{0,300}?handleQrReadClipboardImage/,
  );
  assert.match(
    mainSource,
    /handleIpc\(IPC\.qrOpenExternal, \(event, url\) => \{[\s\S]{0,200}?assertMainWindowSender\(event\);[\s\S]{0,300}?handleQrOpenExternal\(url\)/,
  );
  assert.match(mainSource, /safeQrExternalUrl\(rawUrl\)/);
  assert.match(mainSource, /shell\.openExternal\(url\)/);
  assert.match(mainSource, /clipboard\.read\(\)/);
  // Electron 45 的 clipboard 是 W3C ClipboardItem 异步 API，没有 readImage。
  assert.doesNotMatch(mainSource, /clipboard\.readImage\(/);
  // 二维码处理不写日志。
  assert.doesNotMatch(mainSource.match(/function handleQrReadClipboardImage[\s\S]*?\n}/)?.[0] ?? "", /logLine|console\.|appendFile/);
});

test("preload 只把二维码 IPC 包成 invoke 薄封装", () => {
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.qrReadClipboardImage\) as Promise<QrClipboardReadResult>/);
  assert.match(preloadSource, /ipcRenderer\.invoke\(IPC\.qrOpenExternal, url\) as Promise<void>/);
});

test("顶栏小工具按钮位于 topbar-spacer 与投屏开关之间，且不受实验功能开关控制", () => {
  const spacer = appSource.indexOf('<div className="topbar-spacer" />');
  const trigger = appSource.indexOf('className="topbar-action qr-tool-trigger"');
  const mirror = appSource.indexOf("{mirrorEntryVisible ? (");
  assert.ok(spacer >= 0 && trigger > spacer && mirror > trigger, "顺序应为 spacer → 小工具 → 投屏");
  const snippet = appSource.slice(trigger - 120, trigger + 420);
  assert.doesNotMatch(snippet, /experimentalFeatures/);
  assert.match(snippet, /title="打开小工具"/);
  assert.match(snippet, /aria-label="打开小工具"/);
  assert.match(snippet, /<ToolsGlyph \/>/);
  assert.match(snippet, /aria-haspopup="dialog"/);
  // 弹窗自己处理 Esc/焦点时，App 的全局方向键/复制快捷键必须让路。
  assert.match(appSource, /if \(settingsOpen \|\| qrToolOpen\) \{/);
  assert.match(appSource, /\{qrToolOpen \? \(\s*<QrToolDialog[\s\S]*?onClose=\{closeQrTool\}[\s\S]*?\/>[\s\S]*?\) : null\}/);
});

test("弹窗具备 dialog 语义、aria-live、Esc/Tab 与 Cmd/Ctrl+V、失败提示", () => {
  assert.match(dialogSource, /role="dialog"/);
  assert.match(dialogSource, /aria-modal="true"/);
  assert.match(dialogSource, /aria-labelledby="qr-tool-title"/);
  assert.match(dialogSource, /role="status"/);
  assert.match(dialogSource, /aria-live="polite"/);
  assert.match(dialogSource, /id="qr-tool-title"[\s\S]{0,100}小工具/);
  assert.match(dialogSource, /id="qr-module-decode-title"[\s\S]{0,40}二维码解析/);
  assert.match(dialogSource, /event\.key === "Escape"/);
  assert.match(dialogSource, /event\.key\.toLowerCase\(\) === "v"/);
  assert.match(dialogSource, /event\.key !== "Tab"/);
  assert.match(dialogSource, /readQrClipboardImage\(\)/);
  assert.match(dialogSource, /openQrExternalUrl\(result\.classification\.url\)/);
  assert.match(dialogSource, /未识别到二维码/);
  assert.match(dialogSource, /剪贴板中没有图片/);
  assert.match(dialogSource, /用默认浏览器打开/);
  assert.match(dialogSource, /shouldAutoOpenQrUrl\(classification\)/);
  assert.match(dialogSource, /openQrExternalUrl\(classification\.url\)/);
  assert.match(dialogSource, /if \(requestSeqRef\.current === seq\) busyRef\.current = false;/);
  assert.match(dialogSource, /已识别链接并自动在默认浏览器中打开。/);
  assert.match(dialogSource, /识别成功，内容不是网页链接，仅显示为文本。/);
  assert.match(dialogSource, /http\/https 链接 · 已自动打开/);
  assert.match(dialogSource, /className="qr-paste-zone"/);
  assert.match(dialogSource, /"qr-output-grid"/);
  // 该组件只调用主进程剪贴板与打开浏览器，不访问 navigator.clipboard 读图。
  assert.doesNotMatch(dialogSource, /navigator\.clipboard\.read/);
});

test("解码用 canvas 限尺寸后交给 jsQR，并释放 canvas", () => {
  assert.match(decodeSource, /jsQR\(pixels\.data, size\.width, size\.height/);
  assert.match(decodeSource, /fitQrDecodeSize\(image\.naturalWidth, image\.naturalHeight\)/);
  assert.match(decodeSource, /drawImage\(image, 0, 0, size\.width, size\.height\)/);
  assert.match(decodeSource, /getImageData\(0, 0, size\.width, size\.height\)/);
  assert.match(decodeSource, /canvas\.width = 0/);
  assert.match(decodeSource, /new Image\(\)/);
  assert.match(decodeSource, /QrDecodeError/);
});
