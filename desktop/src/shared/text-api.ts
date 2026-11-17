/**
 * 「传输文字」后端地址规则：设置页只填域名（origin），
 * 文案与诊断日志使用同一域名下固定路径，避免用户把路径/查询串写进地址栏。
 */

export const DEFAULT_TEXT_API_ORIGIN = "http://hanshousang-hss.test.net";
export const TEXT_API_MESSAGE_PATH = "/msg";
export const TEXT_API_LOGS_PATH = "/logs";
export const MAX_TEXT_API_ORIGIN_LENGTH = 512;

export function normalizeTextApiOrigin(value: unknown): string {
  if (typeof value !== "string") {
    throw new Error("后端域名格式不正确。");
  }
  const trimmed = value.trim();
  if (trimmed.length === 0) {
    throw new Error("请输入后端域名。");
  }
  if (trimmed.length > MAX_TEXT_API_ORIGIN_LENGTH) {
    throw new Error("后端域名过长。");
  }
  if (/\s/.test(trimmed)) {
    throw new Error("后端域名不能包含空格。");
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("后端域名格式不正确，请填写完整地址，例如 https://example.com。");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("后端域名只支持 http 或 https。");
  }
  if (parsed.username !== "" || parsed.password !== "") {
    throw new Error("后端域名不能包含账号或密码。");
  }
  if (parsed.search !== "" || parsed.hash !== "") {
    throw new Error("后端域名不能包含查询参数或锚点。");
  }
  const pathname = parsed.pathname;
  if (pathname !== "" && pathname !== "/" && pathname !== "/msg" && pathname !== "/msg/") {
    throw new Error("后端域名只填写域名和端口，不要带 /msg 之外的路径。");
  }
  return parsed.origin;
}

export function resolveTextApiOrigin(value: unknown): string {
  try {
    return normalizeTextApiOrigin(value);
  } catch {
    return DEFAULT_TEXT_API_ORIGIN;
  }
}

export function textApiMessageUrl(origin: string, identifier: string): string {
  return normalizeTextApiOrigin(origin) + TEXT_API_MESSAGE_PATH + "/" + encodeURIComponent(identifier);
}

export function textApiLogsUrl(origin: string): string {
  return normalizeTextApiOrigin(origin) + TEXT_API_LOGS_PATH;
}
