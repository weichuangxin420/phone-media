/**
 * 媒体列表轮询间隔策略。
 *
 * 自动档只改变「下一次媒体列表请求」的间隔，不改变设备状态轮询（固定 2 秒），
 * 也不改变窗口隐藏时完全停止轮询的既有行为。
 */
import type { AppPreferences } from "./settings/preferences";

/** 预览打开时媒体刷新不低于该间隔（与固定档的松弛规则共用）。 */
export const MEDIA_POLL_PREVIEW_RELAXED_MS = 7000;

/** 自动档：内容刚变化、或窗口刚回到前台时使用 3 秒。 */
export const AUTO_MEDIA_POLL_ACTIVE_MS = 3000;
/** 自动档：列表静置 15 秒后放慢到 5 秒。 */
export const AUTO_MEDIA_POLL_RECENT_MS = 5000;
/** 自动档：列表静置 60 秒后放慢到 10 秒。 */
export const AUTO_MEDIA_POLL_IDLE_MS = 10000;
/** 自动档从 3 秒降到 5 秒的静置时长。 */
export const AUTO_MEDIA_POLL_SETTLE_MS = 15_000;
/** 自动档从 5 秒降到 10 秒的静置时长。 */
export const AUTO_MEDIA_POLL_DEEP_IDLE_MS = 60_000;

export interface MediaPollContext {
  /** 距上一次观察到媒体列表变化（或窗口重新可见/聚焦）的毫秒数。 */
  idleMs: number;
  previewOpen: boolean;
}

/**
 * 计算下一次媒体列表轮询的间隔。
 *
 * 自动档：列表有变化或刚回到前台时 3 秒；静置 15 秒后 5 秒；静置 1 分钟后
 * 10 秒。预览打开时仍不低于 7 秒（若固定档选择 10 秒则保持 10 秒）。
 * 固定档：严格使用用户选择的间隔，预览打开时取 max(选择值, 7 秒)。
 */
export function resolveMediaPollInterval(
  preferences: AppPreferences,
  context: MediaPollContext,
): number {
  const previewFloor = context.previewOpen ? MEDIA_POLL_PREVIEW_RELAXED_MS : 0;
  if (!preferences.autoMediaRefresh) {
    return Math.max(preferences.mediaPollIntervalMs, previewFloor);
  }
  const idleMs = Number.isFinite(context.idleMs) ? Math.max(0, context.idleMs) : 0;
  const base =
    idleMs < AUTO_MEDIA_POLL_SETTLE_MS
      ? AUTO_MEDIA_POLL_ACTIVE_MS
      : idleMs < AUTO_MEDIA_POLL_DEEP_IDLE_MS
        ? AUTO_MEDIA_POLL_RECENT_MS
        : AUTO_MEDIA_POLL_IDLE_MS;
  return Math.max(base, previewFloor);
}
