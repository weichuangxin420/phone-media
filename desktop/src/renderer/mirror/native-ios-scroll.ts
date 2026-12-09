/**
 * iPhone 原生双指滚动：把 macOS 原生触控板已经归一化为 DOM 滚轮方向的
 * 位移交给 CoreDevice 控制后端，由手机自己完成滚动和惯性，不再合成 HID 触摸。
 *
 * 与后端的时序约定：
 * - 第一帧 push 立即发 begin，并携带首帧位移；
 * - 后续位移按 20ms 合并成 change；
 * - 松手立即发 end（end 的位移恒为 0），本地继续保留手势状态等待惯性；
 *   80ms 内的 momentum change 继续按 change 透传，不重新 begin；
 *   首次 end 后安静满 80ms 再发第二次 end 收尾——后端把第一次 end 当作进入惯性，
 *   第二次释放。手指仍按住但暂无位移时不会伪造 end。
 * - 失焦/关窗/设备丢失/dispose 立即 cancel，不等待 80ms；
 * - momentum 只出现在 change，begin/end/cancel 都不带。
 */

import type { MirrorControlState, MirrorInputEvent } from "../../shared/contract.ts";

/** 合并窗口：与 60–120Hz 触控板事件对齐，既跟手又不会逐事件打 IPC。 */
export const NATIVE_IOS_SCROLL_COALESCE_MS = 20;
/** 停手/惯性结束后保留手势的时长；超时补第二次 end。 */
export const NATIVE_IOS_SCROLL_IDLE_MS = 80;
/** 与主进程 normalizeMirrorInputEvent 的单帧位移上限保持一致。 */
export const NATIVE_IOS_SCROLL_MAX_DELTA = 4_000;

export type NativeIOSScrollEvent = Extract<MirrorInputEvent, { type: "native_scroll" }>;

export interface NativeIOSScrollPoint {
  x: number;
  y: number;
}

export interface NativeIOSScrollOptions {
  now(): number;
  canSend(): boolean;
  send(event: NativeIOSScrollEvent): void;
  setTimer(callback: () => void, delayMs: number): number;
  clearTimer(id: number): void;
}

function clamp(value: number, limit: number): number {
  if (value > limit) return limit;
  if (value < -limit) return -limit;
  return value;
}

function clampUnit(value: number | undefined, fallback: number): number {
  if (value === undefined || !Number.isFinite(value)) return fallback;
  return Math.min(1, Math.max(0, value));
}

function hasPending(x: number, y: number): boolean {
  return x !== 0 || y !== 0;
}

/** 只有 iPhone CoreDevice 且后端明确上报能力时才使用原生滚动；其余情况保持合成触摸。 */
export function nativeIOSScrollSupported(
  deviceKind: string | null | undefined,
  control: Pick<MirrorControlState, "transport" | "nativeScroll"> | null | undefined,
): boolean {
  return deviceKind === "iphone" && control?.transport === "coredevice" && control.nativeScroll === true;
}

/**
 * 单飞的原生滚动发送器。它不做任何触摸模拟：begin/change/end/cancel
 * 全部由调用方经 send 原样交给控制通道。
 */
export class NativeIOSScroll {
  private active = false;
  /** 第一次 end 已发出，正在等待系统惯性或第二次 end。 */
  private handoff = false;
  private disposed = false;
  private point: NativeIOSScrollPoint = { x: .5, y: .5 };
  private pendingX = 0;
  private pendingY = 0;
  private pendingMomentum = false;
  private lastSentAt = -Infinity;
  private coalesceTimer: number | null = null;
  private idleTimer: number | null = null;
  private readonly options: NativeIOSScrollOptions;

  constructor(options: NativeIOSScrollOptions) {
    this.options = options;
  }

  /** 手势是否仍在设备端保持（包括第一次 end 之后的惯性窗口）。 */
  get dragging(): boolean {
    return this.active;
  }

  /**
   * 并入一帧 DOM 滚轮方向位移。anchor 是画面内的归一化位置；
   * momentum 只会写进 change，begin 不带。
   */
  push(deltaX: number, deltaY: number, anchor?: NativeIOSScrollPoint, momentum = false): void {
    if (this.disposed) return;
    if (!Number.isFinite(deltaX) || !Number.isFinite(deltaY)) return;
    const dx = clamp(deltaX, NATIVE_IOS_SCROLL_MAX_DELTA);
    const dy = clamp(deltaY, NATIVE_IOS_SCROLL_MAX_DELTA);
    if (!hasPending(dx, dy)) return;
    const now = this.options.now();
    const point = {
      x: clampUnit(anchor?.x, this.point.x),
      y: clampUnit(anchor?.y, this.point.y),
    };
    if (!this.active) {
      if (!this.options.canSend()) return;
      this.begin(dx, dy, point, now);
      return;
    }
    if (!this.options.canSend()) {
      this.cancelNow();
      return;
    }
    if (this.handoff && !momentum) {
      // 松手后的等待窗口里又来了非惯性位移：上一段已经结束，先释放再起新手势。
      this.release();
    }
    if (!this.active) {
      if (!this.options.canSend()) return;
      this.begin(dx, dy, point, now);
      return;
    }
    // 惯性继续沿用同一手势：不重新 begin，也不清掉 handoff。
    this.point = point;
    this.pendingX = clamp(this.pendingX + dx, NATIVE_IOS_SCROLL_MAX_DELTA);
    this.pendingY = clamp(this.pendingY + dy, NATIVE_IOS_SCROLL_MAX_DELTA);
    if (momentum) this.pendingMomentum = true;
    // 只在实际发出 end 后启动 80ms 收尾计时；手指按住不动时 macOS 不会发
    // update，不能把“没有事件”误判成松手。
    if (this.handoff) this.armIdle();
    this.scheduleChange(now);
  }

  /**
   * 明确结束：首次调用立即发 end 并等惯性；已有 end 时立即发第二次 end
   * 释放手势。cancelled=true 用于失焦/关窗/设备丢失，立即 cancel。
   */
  finish(cancelled = false): void {
    if (!this.active) {
      this.clearTimers();
      return;
    }
    if (cancelled || !this.options.canSend()) {
      this.cancelNow();
      return;
    }
    if (this.handoff) {
      this.release();
      return;
    }
    const now = this.options.now();
    this.clearCoalesceTimer();
    // 还没合并的位移先作为 change 送出，end 本身不带位移。
    this.flushChange(now);
    if (!this.active) return;
    this.emit("end", this.point, 0, 0, false);
    this.handoff = true;
    this.armIdle();
  }

  /** 与 IOSScrollDrag 一致的清理入口：cancel=true 取消，否则按普通结束。 */
  clear(cancel = true): boolean {
    const active = this.active;
    if (!active) {
      this.clearTimers();
      return false;
    }
    this.finish(cancel);
    return active;
  }

  dispose(): void {
    if (this.disposed) return;
    this.cancelNow();
    this.disposed = true;
  }

  private begin(dx: number, dy: number, point: NativeIOSScrollPoint, now: number): void {
    this.active = true;
    this.handoff = false;
    this.point = point;
    this.pendingX = 0;
    this.pendingY = 0;
    this.pendingMomentum = false;
    this.clearTimers();
    this.lastSentAt = now;
    this.emit("begin", point, dx, dy, false);
  }

  private scheduleChange(now: number): void {
    if (this.disposed || !this.active || !hasPending(this.pendingX, this.pendingY)) return;
    const due = this.lastSentAt + NATIVE_IOS_SCROLL_COALESCE_MS;
    if (now >= due) {
      this.clearCoalesceTimer();
      this.flushChange(now);
      return;
    }
    if (this.coalesceTimer !== null) return;
    this.coalesceTimer = this.options.setTimer(() => {
      this.coalesceTimer = null;
      this.flushChange(this.options.now());
    }, due - now);
  }

  private flushChange(now: number): void {
    if (!this.active || !hasPending(this.pendingX, this.pendingY)) return;
    if (!this.options.canSend()) {
      this.cancelNow();
      return;
    }
    const dx = clamp(this.pendingX, NATIVE_IOS_SCROLL_MAX_DELTA);
    const dy = clamp(this.pendingY, NATIVE_IOS_SCROLL_MAX_DELTA);
    const momentum = this.pendingMomentum;
    this.pendingX = 0;
    this.pendingY = 0;
    this.pendingMomentum = false;
    this.lastSentAt = now;
    this.emit("change", this.point, dx, dy, momentum);
  }

  private armIdle(): void {
    this.clearIdleTimer();
    this.idleTimer = this.options.setTimer(() => {
      this.idleTimer = null;
      this.onIdle();
    }, NATIVE_IOS_SCROLL_IDLE_MS);
  }

  private onIdle(): void {
    if (!this.active || this.disposed) return;
    if (!this.options.canSend()) {
      this.cancelNow();
      return;
    }
    if (!this.handoff) {
      // 手指可能仍按住（macOS 只在位移非零时发 update）：这里不能伪造 end。
      return;
    }
    // 第一次 end 之后的惯性窗口已经安静下来：第二次 end 释放。
    this.release();
  }

  /** 第二次 end 并清空状态。 */
  private release(): void {
    if (!this.active) return;
    const point = this.point;
    this.reset();
    this.emit("end", point, 0, 0, false);
  }

  /** 立即 cancel；即使 canSend 已经变 false 也要尝试把释放送达。 */
  private cancelNow(): void {
    const active = this.active;
    const point = this.point;
    this.reset();
    if (active) this.emit("cancel", point, 0, 0, false);
  }

  private reset(): void {
    this.active = false;
    this.handoff = false;
    this.pendingX = 0;
    this.pendingY = 0;
    this.pendingMomentum = false;
    this.clearTimers();
  }

  private clearTimers(): void {
    this.clearCoalesceTimer();
    this.clearIdleTimer();
  }

  private clearCoalesceTimer(): void {
    if (this.coalesceTimer !== null) {
      this.options.clearTimer(this.coalesceTimer);
      this.coalesceTimer = null;
    }
  }

  private clearIdleTimer(): void {
    if (this.idleTimer !== null) {
      this.options.clearTimer(this.idleTimer);
      this.idleTimer = null;
    }
  }

  private emit(
    phase: NativeIOSScrollEvent["phase"],
    point: NativeIOSScrollPoint,
    deltaX: number,
    deltaY: number,
    momentum: boolean,
  ): void {
    this.options.send({
      type: "native_scroll",
      phase,
      x: clampUnit(point.x, .5),
      y: clampUnit(point.y, .5),
      deltaX,
      deltaY,
      ...(momentum && phase === "change" ? { momentum: true as const } : {}),
    });
  }
}
