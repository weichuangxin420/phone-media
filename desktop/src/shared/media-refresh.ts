import type { DeviceKind, MediaSnapshot } from "./contract";

export function canFilterIosScreenshots(platform?: string, kind?: DeviceKind): boolean {
  return platform === "win32" && (kind === "iphone" || kind === "wpd");
}

export function normalizeScreenshotScan(
  raw: unknown, matches: number,
): NonNullable<MediaSnapshot["screenshotScan"]> {
  const { total, pending, skipped } = (raw ?? {}) as Record<string, unknown>;
  const valid = (n: unknown): n is number =>
    typeof n === "number" && Number.isSafeInteger(n) && n >= 0 && n <= 300;
  if (!valid(total) || !valid(pending) || !valid(skipped) || pending + skipped + matches > total) {
    throw new Error("截图进度格式不正确。");
  }
  return { total, pending, skipped };
}

/** 检查时间与实际扫描时间分离；缓存命中不能伪装成一次新扫描。 */
export function normalizeScannedAt(value: unknown, now: number): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 && value <= now ? value : null;
}

function age(timestamp: number, now: number): string {
  const seconds = Math.max(0, Math.round((now - timestamp) / 1000));
  if (seconds < 3) return "刚刚";
  if (seconds < 60) return seconds + " 秒前";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes + " 分钟前";
  return Math.floor(minutes / 60) + " 小时前";
}

export function formatMediaRefresh(checkedAt: number | null, now: number): string {
  // React 的显示时钟每 5 秒更新，可能落后于刚收到的结果；不能把这几秒的
  // 正常差值当成“尚未检查”。真正的未来时间已在主进程接收边界拒绝。
  const checked = normalizeScannedAt(checkedAt, Number.MAX_SAFE_INTEGER);
  if (checked === null) return "等待首次检查";
  const clock = Number.isFinite(now) ? now : checked;
  return "上次检查 " + age(checked, clock);
}
