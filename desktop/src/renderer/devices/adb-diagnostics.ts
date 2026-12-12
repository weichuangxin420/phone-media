import type { AdbDiagnostics } from "../../shared/contract";

const FALLBACK_CONFLICT_TEXT =
  "检测到其他 ADB 工具冲突，请关闭其他 adb/手机助手后重试。";

/** 只在 adbConflict 为真时返回可展示文案；旧版 sidecar 没有 diagnostics 时返回 null。 */
export function adbConflictText(
  diagnostics: AdbDiagnostics | null | undefined,
): string | null {
  if (!diagnostics?.adbConflict) return null;
  const message = diagnostics.adbConflictMessage?.trim();
  return message && message.length > 0 ? message : FALLBACK_CONFLICT_TEXT;
}
