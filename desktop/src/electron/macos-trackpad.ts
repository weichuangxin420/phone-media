import type { MirrorTrackpadBounds } from "../shared/contract.ts";

export interface NativeTrackpadStats {
  physicalEvents: number;
  momentumDropped: number;
  endedEvents: number;
}
export interface NativeTrackpadFilter {
  start(handle: Buffer, x: number, y: number, width: number, height: number): void;
  stop(): void;
  stats(): NativeTrackpadStats;
}

export function normalizeTrackpadBounds(raw: unknown): MirrorTrackpadBounds {
  if (typeof raw !== "object" || raw === null) throw new Error("触控板画面范围不正确。");
  const bounds = raw as Record<string, unknown>;
  for (const key of ["x", "y", "width", "height"] as const) {
    const value = bounds[key];
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > 20000
      || ((key === "width" || key === "height") && value === 0)) throw new Error("触控板画面范围不正确。");
  }
  return { x: bounds.x as number, y: bounds.y as number, width: bounds.width as number, height: bounds.height as number };
}

/** 不读取其它应用事件；生命周期与投屏会话绑定。加载失败不影响画面/普通控制。 */
export class MacosTrackpadFilter {
  private native: NativeTrackpadFilter | null = null;
  private active = false;
  private readonly platform: string;
  private readonly load: () => NativeTrackpadFilter;
  constructor(platform: string, load: () => NativeTrackpadFilter) { this.platform = platform; this.load = load; }
  configure(enabled: boolean, handle: Buffer, bounds: MirrorTrackpadBounds): boolean {
    if (!enabled || this.platform !== "darwin") { this.stop(); return false; }
    this.native ??= this.load();
    try {
      this.native.start(handle, bounds.x, bounds.y, bounds.width, bounds.height);
      this.active = true;
      return true;
    } catch (error) { this.stop(); throw error; }
  }
  stop(): void { this.native?.stop(); this.active = false; }
  stats(): NativeTrackpadStats | null { return this.active ? this.native!.stats() : null; }
}
