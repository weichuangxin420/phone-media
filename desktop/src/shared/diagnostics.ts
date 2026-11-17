/**
 * 诊断日志脱敏与打包。只由主进程调用；纯函数放在 shared 下便于单测。
 * 上传前必须替换当前设备 ID / 设备名 / 媒体文件名，再覆盖常见 UDID、长串 ID 与媒体扩展名。
 */

export interface DiagnosticLogFile {
  name: string;
  text: string;
}

export interface DiagnosticBundleMeta {
  generatedAt: string;
  appVersion: string;
  electronVersion: string;
  platform: string;
  arch: string;
  protocolVersion: number;
  activeDeviceKind?: string | null;
}

export const MAX_DIAGNOSTIC_BYTES = 2 * 1024 * 1024;
const REDACTED = "[已隐藏]";
const UDID_PATTERN = /\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16,}\b/g;
const LONG_ID_PATTERN = /\b[0-9A-Fa-f]{40,}\b/g;
const MEDIA_EXTENSION_PATTERN =
  /\.(?:jpe?g|png|heic|heif|dng|gif|webp|bmp|tiff?|mov|mp4|m4v|avi|mkv|webm|3gp|flv|wmv)$/i;
/* 文件名常被引号、括号或中英文标点包裹；先按这些分隔符切片，再逐段判断扩展名，
   不能只锚定整段空白分隔 token 的行尾。 */
const MEDIA_NAME_DELIMITER_PATTERN = /([\s"'\u0060\u201c\u201d\u2018\u2019，。！？；：、（）()\[\]{}<>《》【】,;:!?=|]+)/;

/** 判断一段（可能带句末句号）是否以媒体扩展名结尾；保留分隔符本身，避免整行误伤。 */
function isMediaNamePart(part: string): boolean {
  if (part.length === 0 || part.length > 512) {
    return false;
  }
  // 句末的 ASCII 句号不属于扩展名；去掉一个再判断，命中时整段（含句号）一起隐藏。
  const candidate = part.endsWith(".") ? part.slice(0, -1) : part;
  return candidate.length > 0 && MEDIA_EXTENSION_PATTERN.test(candidate);
}

function redactMediaNames(text: string): string {
  return text.split(MEDIA_NAME_DELIMITER_PATTERN).map((part) => (isMediaNamePart(part) ? REDACTED : part)).join("");
}

export function redactDiagnosticText(text: string, secrets: readonly string[]): string {
  let output = text;
  const uniqueSecrets = Array.from(
    new Set(secrets.map((secret) => secret.trim()).filter((secret) => secret.length >= 3)),
  ).sort((left, right) => right.length - left.length);
  for (const secret of uniqueSecrets) {
    output = output.split(secret).join(REDACTED);
  }
  output = output.replace(UDID_PATTERN, REDACTED);
  output = output.replace(LONG_ID_PATTERN, REDACTED);
  output = redactMediaNames(output);
  return output;
}

export function buildDiagnosticPayload(
  meta: DiagnosticBundleMeta,
  logs: readonly DiagnosticLogFile[],
  secrets: readonly string[],
): { json: string; bytes: number } {
  const payload = {
    schema: 1,
    meta,
    logs: logs.map((log) => ({
      name: log.name,
      text: redactDiagnosticText(log.text, secrets),
    })),
  };
  const json = JSON.stringify(payload, null, 2);
  const bytes = new TextEncoder().encode(json).length;
  if (bytes > MAX_DIAGNOSTIC_BYTES) {
    throw new Error("诊断日志超过 2 MB，请清理日志后重试。");
  }
  return { json, bytes };
}
