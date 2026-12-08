import type { MirrorTrackpadBounds, NativeTrackpadSample } from "../shared/contract.ts";

export interface NativeTrackpadStats {
  physicalEvents: number;
  momentumForwarded: number;
  endedEvents: number;
  inputDropped: number;
}
type WheelCallback = (phase: number, dx: number, dy: number, timestampMs: number, ageMs: number, x: number, y: number, momentum: boolean) => void;
export interface NativeTrackpadFilter {
  apiVersion: number;
  start(handle: Buffer, x: number, y: number, width: number, height: number, onWheel: WheelCallback): void;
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
  private receive?: (sample: Omit<NativeTrackpadSample, "sessionId">) => void;
  private readonly onWheel: WheelCallback = (kind, deltaX, deltaY, timestampMs, ageMs, x, y, momentum) => {
    const phase = kind === 0 ? "update" : kind === 1 ? "end" : kind === 2 ? "cancel" : null;
    if (!this.active || !phase || typeof momentum !== "boolean" || ![deltaX, deltaY, timestampMs, ageMs, x, y].every(Number.isFinite)
      || ageMs < 0 || x < 0 || x > 1 || y < 0 || y > 1) return;
    this.receive?.({ phase, deltaX, deltaY, timestampMs, capturedAtMs: Date.now() - ageMs, x, y, momentum });
  };
  constructor(platform: string, load: () => NativeTrackpadFilter) { this.platform = platform; this.load = load; }
  configure(enabled: boolean, handle: Buffer, bounds: MirrorTrackpadBounds, receive: NonNullable<MacosTrackpadFilter["receive"]>): boolean {
    if (!enabled || this.platform !== "darwin") { this.stop(); return false; }
    this.native ??= this.load();
    try {
      if (this.native.apiVersion !== 3) throw new Error("Incompatible trackpad addon");
      this.receive = receive;
      this.native.start(handle, bounds.x, bounds.y, bounds.width, bounds.height, this.onWheel);
      this.active = true;
      return true;
    } catch (error) { this.stop(); throw error; }
  }
  stop(): void { this.active = false; this.receive = undefined; this.native?.stop(); }
  stats(): NativeTrackpadStats | null { return this.active ? this.native!.stats() : null; }
}
