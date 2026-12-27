/**
 * 「小工具 → 二维码解析」的共享纯逻辑。
 *
 * Electron 主进程用它限制剪贴板图片与默认浏览器链接，渲染层用同一套规则复核
 * IPC 返回；不依赖 Electron、DOM 或 Node，可由 renderer 单测直接导入。
 */

/** 剪贴板图片的硬上限：超过时主进程直接返回 too_large，不编码 PNG。 */
export const QR_CLIPBOARD_MAX_EDGE = 8192;
export const QR_CLIPBOARD_MAX_PIXELS = 16_000_000;
export const QR_CLIPBOARD_MAX_BYTES = 24 * 1024 * 1024;

/** 交给 jsQR 的画布上限：更大的图片先等比缩小，避免解码阻塞/内存暴涨。 */
export const QR_DECODE_MAX_EDGE = 1600;
export const QR_DECODE_MAX_PIXELS = 2_000_000;

/** 允许用默认浏览器打开的 URL 最大长度；主进程打开前会再次校验。 */
export const QR_EXTERNAL_URL_MAX_LENGTH = 4096;

export const QR_CLIPBOARD_PNG_PREFIX = "data:image/png;base64,";

export interface QrClipboardImage {
  /** 只允许 PNG data URL；由主进程读取系统剪贴板图片后经 nativeImage.toPNG() 生成，不含路径。 */
  dataUrl: string;
  width: number;
  height: number;
  bytes: number;
}

export type QrClipboardReadResult =
  | { kind: "image"; image: QrClipboardImage }
  | { kind: "empty" }
  | { kind: "too_large"; width: number | null; height: number | null };

export interface QrDecodeSize {
  width: number;
  height: number;
  scaled: boolean;
}

export interface QrContentClassification {
  kind: "url" | "text";
  /** 交给默认浏览器打开的安全 URL；kind === "text" 时为 null。 */
  url: string | null;
}

function isPositiveSafeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

function isPositiveSafeIntegerOrNull(value: unknown): value is number | null {
  return value === null || isPositiveSafeInteger(value);
}

export function isQrClipboardSizeAllowed(width: number, height: number): boolean {
  return (
    Number.isInteger(width) &&
    Number.isInteger(height) &&
    width > 0 &&
    height > 0 &&
    width <= QR_CLIPBOARD_MAX_EDGE &&
    height <= QR_CLIPBOARD_MAX_EDGE &&
    width * height <= QR_CLIPBOARD_MAX_PIXELS
  );
}

/** 校验 PNG data URL 的前缀、base64 形状与声明的字节数（防止伪造/超大载荷）。 */
export function isQrClipboardPngDataUrl(dataUrl: string, bytes: number): boolean {
  if (typeof dataUrl !== "string" || typeof bytes !== "number") return false;
  if (!Number.isSafeInteger(bytes) || bytes <= 0 || bytes > QR_CLIPBOARD_MAX_BYTES) return false;
  if (!dataUrl.startsWith(QR_CLIPBOARD_PNG_PREFIX)) return false;
  const base64 = dataUrl.slice(QR_CLIPBOARD_PNG_PREFIX.length);
  if (base64.length === 0 || base64.length % 4 !== 0) return false;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(base64)) return false;
  const padding = base64.endsWith("==") ? 2 : base64.endsWith("=") ? 1 : 0;
  return (base64.length / 4) * 3 - padding === bytes;
}

export function isValidQrClipboardImage(value: unknown): value is QrClipboardImage {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  const { dataUrl, width, height, bytes } = record;
  if (typeof dataUrl !== "string" || typeof bytes !== "number") return false;
  if (typeof width !== "number" || typeof height !== "number") return false;
  if (!isQrClipboardSizeAllowed(width, height)) return false;
  return isQrClipboardPngDataUrl(dataUrl, bytes);
}

/**
 * 校验主进程返回的剪贴板图片结果，并只保留白名单字段。
 * 返回 null 表示响应形状不合法（调用方显示中文错误，不信任未知字段）。
 */
export function parseQrClipboardReadResult(value: unknown): QrClipboardReadResult | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (record.kind === "empty") return { kind: "empty" };
  if (record.kind === "too_large") {
    const width = record.width;
    const height = record.height;
    if (!isPositiveSafeIntegerOrNull(width) || !isPositiveSafeIntegerOrNull(height)) return null;
    return { kind: "too_large", width, height };
  }
  if (record.kind === "image") {
    const image = record.image;
    if (!isValidQrClipboardImage(image)) return null;
    return {
      kind: "image",
      image: { dataUrl: image.dataUrl, width: image.width, height: image.height, bytes: image.bytes },
    };
  }
  return null;
}

/**
 * 把剪贴板图片缩到可安全交给 canvas + jsQR 的尺寸；尺寸非法时返回 null。
 * 长边 ≤ QR_DECODE_MAX_EDGE，总像素 ≤ QR_DECODE_MAX_PIXELS，等比缩小。
 */
export function fitQrDecodeSize(width: number, height: number): QrDecodeSize | null {
  if (!isQrClipboardSizeAllowed(width, height)) return null;
  const longest = Math.max(width, height);
  const pixelScale = Math.sqrt(QR_DECODE_MAX_PIXELS / (width * height));
  const scale = Math.min(1, QR_DECODE_MAX_EDGE / longest, pixelScale);
  if (scale >= 1) return { width, height, scaled: false };
  return {
    width: Math.max(1, Math.floor(width * scale)),
    height: Math.max(1, Math.floor(height * scale)),
    scaled: true,
  };
}

/**
 * 只有 trim 后完整文本是一个 http/https URL 时才返回可交给系统浏览器的 URL；
 * javascript:、file:、data:、mailto:、命令文本等一律返回 null。
 * 主进程 shell.openExternal 之前会再调用一次本函数（不信任渲染层传入）。
 */
export function safeQrExternalUrl(text: string): string | null {
  const value = text.trim();
  if (value.length === 0 || value.length > QR_EXTERNAL_URL_MAX_LENGTH) return null;
  /* URL 解析器会静默吞掉 C0 控制字符/换行；这里直接拒绝，避免“看似链接实为命令”。 */
  if (/[\u0000-\u001f\u007f-\u009f]/.test(value)) return null;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return null;
  if (url.hostname.length === 0) return null;
  if (url.username !== "" || url.password !== "") return null;
  return url.href;
}

export function classifyQrContent(text: string): QrContentClassification {
  const url = safeQrExternalUrl(text);
  return url === null ? { kind: "text", url: null } : { kind: "url", url };
}

/** 仅当分类结果与安全白名单校验同时通过时，才允许粘贴识别后自动用默认浏览器打开。 */
export function shouldAutoOpenQrUrl(
  classification: QrContentClassification,
): classification is { kind: "url"; url: string } {
  return (
    classification.kind === "url"
    && typeof classification.url === "string"
    && safeQrExternalUrl(classification.url) !== null
  );
}
