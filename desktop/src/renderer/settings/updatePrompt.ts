/**
 * 启动时自动检查更新与更新提示弹窗的纯逻辑（不依赖 DOM，便于单测）。
 *
 * 「跳过此版本」只保存在本机渲染层 localStorage，不影响设置页手动检查更新，
 * 也不会阻止更高版本再次提醒。
 */
import type { EnvironmentInfo } from "../../shared/contract.ts";
import {
  isNewerVersion,
  parseVersion,
  type UpdateCheckResult,
} from "../../shared/update.ts";

export const UPDATE_PROMPT_STORAGE_KEY = "phone-media.update-prompt.v1";

export function parseSkippedUpdateVersion(raw: string | null): string | null {
  if (raw === null || raw.trim() === "") {
    return null;
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return null;
    }
    const value = (parsed as Record<string, unknown>).skippedVersion;
    if (typeof value !== "string" || parseVersion(value) === null) {
      return null;
    }
    return value;
  } catch {
    return null;
  }
}

export function serializeSkippedUpdateVersion(version: string | null): string {
  const skippedVersion =
    typeof version === "string" && parseVersion(version) !== null ? version : null;
  return JSON.stringify({ skippedVersion });
}

function storage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function loadSkippedUpdateVersion(): string | null {
  const store = storage();
  if (store === null) {
    return null;
  }
  try {
    return parseSkippedUpdateVersion(store.getItem(UPDATE_PROMPT_STORAGE_KEY));
  } catch {
    return null;
  }
}

export function saveSkippedUpdateVersion(version: string | null): void {
  const store = storage();
  if (store === null) {
    return;
  }
  try {
    store.setItem(UPDATE_PROMPT_STORAGE_KEY, serializeSkippedUpdateVersion(version));
  } catch {
    /* 隐私模式或存储异常时静默降级：当前会话仍可生效。 */
  }
}

export function shouldAutoCheckUpdate(
  environment: Pick<EnvironmentInfo, "platform" | "selfCheck"> | null,
  checkAvailable: boolean,
): boolean {
  if (!checkAvailable || environment === null || environment.selfCheck === true) {
    return false;
  }
  return environment.platform === "darwin" || environment.platform === "win32";
}

function hasActionableUpdate(result: UpdateCheckResult | null): result is UpdateCheckResult {
  return result !== null && result.updateAvailable && result.asset !== null;
}

export function shouldShowUpdateBadge(
  result: UpdateCheckResult | null,
  skippedVersion: string | null,
): boolean {
  if (!hasActionableUpdate(result)) {
    return false;
  }
  return skippedVersion === null || isNewerVersion(result.latestVersion, skippedVersion);
}

export function shouldShowUpdatePrompt(
  result: UpdateCheckResult | null,
  skippedVersion: string | null,
  dismissedInSession: boolean,
): boolean {
  if (dismissedInSession) {
    return false;
  }
  return shouldShowUpdateBadge(result, skippedVersion);
}

export function formatUpdateSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "";
  }
  if (bytes >= 1024 * 1024) {
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }
  if (bytes >= 1024) {
    return Math.round(bytes / 1024) + " KB";
  }
  return Math.round(bytes) + " B";
}

export function formatUpdatePublishedAt(value: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) {
    return value;
  }
  return date.toLocaleDateString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}
