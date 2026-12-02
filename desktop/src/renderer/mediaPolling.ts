/**
 * 媒体列表轮询间隔策略。
 *
 * 自动档只改变「下一次媒体列表请求」的间隔，不改变设备状态轮询（固定 2 秒），
 * 也不改变窗口隐藏时完全停止轮询的既有行为。
 *
 * 预览（图片/视频详情）不参与计算：打开详情只是一次按项缓存的读取，
 * 不应让手机侧的新内容更晚出现在列表里，因此预览打开不改变刷新节奏。
 */
import type { AppPreferences } from "./settings/preferences";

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
}

/**
 * 计算下一次媒体列表轮询的间隔。
 *
 * 自动档：列表有变化或刚回到前台时 3 秒；静置 15 秒后 5 秒；静置 1 分钟后
 * 10 秒。固定档：严格使用用户选择的间隔。预览打开不改变以上任何结果。
 */
export function resolveMediaPollInterval(
  preferences: AppPreferences,
  context: MediaPollContext,
): number {
  if (!preferences.autoMediaRefresh) {
    return preferences.mediaPollIntervalMs;
  }
  const idleMs = Number.isFinite(context.idleMs) ? Math.max(0, context.idleMs) : 0;
  return idleMs < AUTO_MEDIA_POLL_SETTLE_MS
    ? AUTO_MEDIA_POLL_ACTIVE_MS
    : idleMs < AUTO_MEDIA_POLL_DEEP_IDLE_MS
      ? AUTO_MEDIA_POLL_RECENT_MS
      : AUTO_MEDIA_POLL_IDLE_MS;
}
