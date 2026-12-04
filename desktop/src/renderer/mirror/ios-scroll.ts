/**
 * iOS 投屏的触控板滚动：把 wheel 的 CSS 像素增量累计成一次连续的触摸拖动。
 *
 * iPhone 的控制通道借助 HID 触摸模拟：DOWN 落在光标所在位置，之后以
 * 约 16–18ms 节奏向反方向 MOVE。macOS 精确滚动在系统报告松手时释放；没有 phase 的
 * 鼠标滚轮用空闲计时兜底。滚动量以画面比例累计，触点顶到边缘时原地抬手、
 * 重新起手；精确滚动只用下一帧仍有效的位移，在同一行或列续接。
 *
 * 与 Android 的 scroll 语义对齐：增量 1.0 = 一格画面；正 deltaY 表示内容向上
 * 滚（手指向上拖），正 deltaX 表示内容向左滚（手指向左拖）。
 */

import { softLimitScroll, TRACKPAD_LIVE_MAX_AGE_MS } from "./trackpad.ts";

/** 兼容滚轮的发送节奏。 */
export const IOS_SCROLL_STEP_MS = 16;
/** CoreDevice 每两个 HID 报文至少隔 16.67ms，原生帧额外给 USB 写入留余量。 */
export const IOS_SCROLL_LIVE_STEP_MS = 18;
/** 单步最多 6% 画面，避免一帧跳太远被系统当成无效位移。 */
export const IOS_SCROLL_STEP_MAX = 0.06;
/** 原生精确帧使用渐进限幅，小于 helper 的单次位移上限（12%）。 */
export const IOS_SCROLL_LIVE_STEP_MAX = 0.11;
/** 停手多久后抬手；留一点余量，120Hz 触控板的两个事件间隔不会触发误抬手。 */
export const IOS_SCROLL_IDLE_MS = 80;
/** 触控板待发送位移最多存两帧；Windows 普通滚轮仍保留旧行为。 */
export const IOS_SCROLL_LIVE_MAX_AGE_MS = TRACKPAD_LIVE_MAX_AGE_MS;
// CoreDevice 起手需发送 CONTACT 和 MOVE；两者之间至少留一个 60 Hz HID 间隔。
const IOS_SCROLL_LIVE_START_RESERVE_MS = Math.ceil(1000 / 60);
const IOS_SCROLL_LIVE_SAMPLES_MAX = 8;
/** 待发滚动量上限（画面比例），与 Android 常驻通道的积压上限同量级。 */
export const IOS_SCROLL_PENDING_MAX = 0.35;
/** 触点在中心 ±42% 内移动，离边缘至少保留 8%。 */
export const IOS_SCROLL_MARGIN = 0.42;
/** 小于这个量视为没有待发滚动。 */
export const IOS_SCROLL_EPSILON = 1e-4;

export interface IOSScrollPoint {
  x: number;
  y: number;
}

interface IOSScrollSample extends IOSScrollPoint {
  capturedAt: number;
}

export type IOSScrollTouchAction = "down" | "move" | "up" | "cancel";

export interface IOSScrollDragOptions {
  live?: boolean;
  now(): number;
  canSend(): boolean;
  /** 原生 MOVE 由同一帧携带起点和终点，不单独排队 DOWN。 */
  send(action: IOSScrollTouchAction, point: IOSScrollPoint, remainingMs?: number, scrollFrom?: IOSScrollPoint): void;
  setTimer(callback: () => void, delayMs: number): number;
  clearTimer(id: number): void;
}

function finite(value: number): number {
  return Number.isFinite(value) ? value : 0;
}

function clamp(value: number, limit: number): number {
  if (value > limit) return limit;
  if (value < -limit) return -limit;
  return value;
}

function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return .5;
  return Math.min(1, Math.max(0, value));
}

/** 触点限制在可拖动区域，避免落在屏幕最边缘时系统忽略这次触摸。 */
function clampPoint(point: IOSScrollPoint): IOSScrollPoint {
  const low = .5 - IOS_SCROLL_MARGIN;
  const high = .5 + IOS_SCROLL_MARGIN;
  return {
    x: Math.min(high, Math.max(low, clampUnit(point.x))),
    y: Math.min(high, Math.max(low, clampUnit(point.y))),
  };
}

function hasPending(pending: IOSScrollPoint): boolean {
  return Math.abs(pending.x) >= IOS_SCROLL_EPSILON || Math.abs(pending.y) >= IOS_SCROLL_EPSILON;
}

function samePoint(a: IOSScrollPoint, b: IOSScrollPoint): boolean {
  return a.x === b.x && a.y === b.y;
}

/** 长滑碰边时只重置被阻挡的主方向，横向轮播留在原行、纵向列表留在原列。 */
function resumeTrack(point: IOSScrollPoint, next: IOSScrollPoint, dx: number, dy: number): IOSScrollPoint | null {
  const blockedX = dx !== 0 && next.x === point.x;
  const blockedY = dy !== 0 && next.y === point.y;
  if (!samePoint(point, next) &&
      !(blockedX && Math.abs(dx) >= 4 * Math.abs(dy)) &&
      !(blockedY && Math.abs(dy) >= 4 * Math.abs(dx))) return null;
  return { x: blockedX ? .5 : point.x, y: blockedY ? .5 : point.y };
}

/**
 * 单飞、可取消的拖动手势。外部只需要 push 滚动增量，类自己负责起手、
 * 分步移动、边缘重按与停手抬手。
 */
export class IOSScrollDrag {
  private active = false;
  private pending: IOSScrollPoint = { x: 0, y: 0 };
  private liveSamples: IOSScrollSample[] = [];
  private point: IOSScrollPoint = { x: .5, y: .5 };
  private lastInputAt = -Infinity;
  private lastStepAt = -Infinity;
  private timer: { id: number; due: number } | null = null;
  // 原生模式表示已入队过滚动帧，实际有无触点由设备端判断。
  private touching = false;
  private disposed = false;
  private readonly options: IOSScrollDragOptions;

  constructor(options: IOSScrollDragOptions) {
    this.options = options;
  }

  /** 手势是否还在屏幕上按着（用于鼠标接管时判断要不要取消）。 */
  get dragging(): boolean {
    return this.active;
  }

  /**
   * 并入一次 wheel 增量。delta 与 anchor 都是画面比例（CSS 像素除以画面尺寸），
   * anchor 是光标在画面内的归一化位置。
   */
  push(deltaX: number, deltaY: number, anchor?: IOSScrollPoint, ageMs = 0): void {
    if (this.disposed) return;
    const dx = finite(deltaX);
    const dy = finite(deltaY);
    if (dx === 0 && dy === 0) return;
    if (this.options.live && (!Number.isFinite(ageMs) || ageMs < 0 || ageMs >= IOS_SCROLL_LIVE_MAX_AGE_MS)) return;
    const now = this.options.now();
    if (!this.active || now - this.lastInputAt > IOS_SCROLL_IDLE_MS) {
      // 定时器被挂起或上一段手势已超时：先抬起旧触点再重新起手，不接旧积压。
      if (this.active) this.finish();
      if (!this.begin(anchor, now)) return;
    }
    this.lastInputAt = now;
    if (this.options.live) {
      this.dropStale(now);
      // 独立保存采样时间，阻塞后丢弃旧样本而不是让一个旧样本拖累整批新位移。
      for (const sample of this.liveSamples) {
        if (sample.x * dx < 0) sample.x = 0;
        if (sample.y * dy < 0) sample.y = 0;
      }
      this.liveSamples = this.liveSamples.filter((sample) => sample.x !== 0 || sample.y !== 0);
      if (this.liveSamples.length === IOS_SCROLL_LIVE_SAMPLES_MAX) this.liveSamples.shift();
      this.liveSamples.push({ x: clamp(dx, 1), y: clamp(dy, 1), capturedAt: now - ageMs });
      if (now - this.lastStepAt >= IOS_SCROLL_LIVE_STEP_MS) {
        // 原生事件已在渲染线程；起手和不用等节拍的新帧无需绕 setTimeout(0)。
        this.clearTimer();
        this.tick();
      } else {
        this.schedule();
      }
      return;
    }
    // 反向输入先把旧方向的积压清零，避免先抵消再响应。
    if (this.pending.x * dx < 0) this.pending.x = 0;
    if (this.pending.y * dy < 0) this.pending.y = 0;
    this.pending.x = clamp(this.pending.x + dx, IOS_SCROLL_PENDING_MAX);
    this.pending.y = clamp(this.pending.y + dy, IOS_SCROLL_PENDING_MAX);
    this.schedule();
  }

  /** macOS 明确松手：丢掉还未发的 MOVE，不等空闲计时器。 */
  finish(cancelled = false): void {
    this.endGesture(cancelled ? "cancel" : "up");
  }

  /**
   * 取消当前手势：cancel=true 用于失焦/控制关闭，让设备丢掉这次触摸；
   * 否则按普通抬手结束。返回是否真的有手势被取消。
   */
  clear(cancel = true): boolean {
    const active = this.active;
    this.finish(cancel);
    return active;
  }

  dispose(): void {
    this.disposed = true;
    this.clear(true);
  }

  private begin(anchor: IOSScrollPoint | undefined, now: number): boolean {
    if (!this.options.canSend()) return false;
    this.active = true;
    this.point = clampPoint(anchor ?? { x: .5, y: .5 });
    this.pending = { x: 0, y: 0 };
    this.lastInputAt = now;
    this.lastStepAt = -Infinity;
    if (!this.options.live) this.touchDown();
    return true;
  }

  private touchDown(): void {
    this.touching = true;
    this.options.send("down", this.point);
  }

  private endGesture(action: "up" | "cancel"): void {
    if (!this.active) return;
    this.active = false;
    this.pending = { x: 0, y: 0 };
    this.liveSamples = [];
    this.clearTimer();
    if (this.touching) this.options.send(action, this.point);
    this.touching = false;
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      this.options.clearTimer(this.timer.id);
      this.timer = null;
    }
  }

  private dropStale(now: number): void {
    const reserve = this.touching ? 0 : IOS_SCROLL_LIVE_START_RESERVE_MS;
    this.liveSamples = this.liveSamples.filter(({ capturedAt }) =>
      now - capturedAt < IOS_SCROLL_LIVE_MAX_AGE_MS - reserve);
  }

  private liveDelta(): IOSScrollPoint {
    return this.liveSamples.reduce(({ x, y }, sample) => ({ x: x + sample.x, y: y + sample.y }), { x: 0, y: 0 });
  }

  private schedule(): void {
    if (this.disposed || !this.active) return;
    if (!this.options.canSend()) {
      this.endGesture("cancel");
      return;
    }
    const now = this.options.now();
    const due = Math.max(now, hasPending(this.options.live ? this.liveDelta() : this.pending)
      ? this.lastStepAt + (this.options.live ? IOS_SCROLL_LIVE_STEP_MS : IOS_SCROLL_STEP_MS)
      : this.lastInputAt + IOS_SCROLL_IDLE_MS);
    // 新 MOVE 可以抢占原来仅用于抬手的 80ms 定时器。
    if (this.timer !== null) {
      if (this.timer.due === due) return;
      this.options.clearTimer(this.timer.id);
    }
    const id = this.options.setTimer(() => {
      this.timer = null;
      this.tick();
    }, due - now);
    this.timer = { id, due };
  }

  private tick(): void {
    if (this.disposed || !this.active) return;
    if (!this.options.canSend()) {
      this.endGesture("cancel");
      return;
    }
    const now = this.options.now();
    if (this.options.live) this.dropStale(now);
    const pending = this.options.live ? this.liveDelta() : this.pending;
    if (!hasPending(pending)) {
      if (now - this.lastInputAt >= IOS_SCROLL_IDLE_MS) this.finish();
      else this.schedule();
      return;
    }
    const { x: stepX, y: stepY } = this.options.live
      ? softLimitScroll({ x: clamp(pending.x, 1), y: clamp(pending.y, 1) }, { width: 1, height: 1 }, IOS_SCROLL_LIVE_STEP_MAX)
      : { x: clamp(pending.x, IOS_SCROLL_STEP_MAX), y: clamp(pending.y, IOS_SCROLL_STEP_MAX) };
    const remainingMs = this.options.live
      ? IOS_SCROLL_LIVE_MAX_AGE_MS - (now - Math.min(...this.liveSamples.map(({ capturedAt }) => capturedAt)))
      : undefined;
    this.liveSamples = [];
    this.pending = { x: pending.x - stepX, y: pending.y - stepY };
    if (this.options.live || !hasPending(this.pending)) this.pending = { x: 0, y: 0 };
    const shift = (point: IOSScrollPoint) => clampPoint({ x: point.x - stepX, y: point.y - stepY });
    let from = this.point;
    let next = shift(from);
    const resume = this.options.live
      ? resumeTrack(from, next, stepX, stepY)
      : samePoint(next, from) ? { x: .5, y: .5 } : null;
    if (resume !== null) {
      if (this.touching) this.options.send("up", this.point);
      const released = this.touching;
      this.touching = false;
      from = this.point = resume;
      next = shift(from);
      // UP 消耗一帧，让下一帧的新位移来续滑，不把过期的重按塞在 UP 后。
      if (this.options.live && released) next = from;
      else if (!this.options.live) this.touchDown();
    }
    if (!samePoint(next, from)) {
      this.point = next;
      if (this.options.live) {
        this.options.send("move", next, remainingMs, from);
        this.touching = true;
      } else {
        this.options.send("move", next);
      }
    }
    this.lastStepAt = now;
    this.schedule();
  }
}
