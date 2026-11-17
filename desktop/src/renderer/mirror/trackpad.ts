/**
 * 投屏触控板滚动换算（macOS + Android）。
 *
 * 背景：旧实现把每个 wheel 事件压成 ±1 的一次 `input swipe`（120ms 滑 45% 屏高），
 * 触控板每秒 60–120 个事件，于是每步都是独立手势并各自带 fling，实测过冲
 * 30–150 倍。而设备端每条 adb input 都要新起一个 Java 进程，稳定上限约
 * 9–13 次/秒，逐事件注入本身也不成立。
 *
 * 把 wheel 的 CSS 像素增量按宽/高比例切成有界的步长，再换算成控制通道的
 * 归一化增量（1.0 = 0.45 屏）；纯计算与可注入时钟的单飞发送器都在这里。
 */

/** 与 `desktop/python/mirror_control.py` 的 MAX_SCROLL_RATIO 对齐：1.0 表示 0.45 屏。 */
export const TRACKPAD_SCROLL_RATIO = 0.45;
/** 单步最多 0.14 归一化单位，即 6.3% 屏；不是 14% 屏。 */
export const TRACKPAD_MAX_STEP = 0.14;
/** 小于 0.004 归一化单位（0.18% 屏，900px 高时约 1.6px）不单独发一步。 */
export const TRACKPAD_MIN_STEP = 0.004;
/** 主轴比副轴大 1.4 倍以上时只走主轴，避免触控板斜滑变成对角乱跳。 */
export const TRACKPAD_AXIS_LOCK = 1.4;
/** 旧 swipe 通道累计上限 2 归一化单位，即 0.9 屏；实时通道另限两步。 */
export const TRACKPAD_MAX_CARRY = 2;

/**
 * 发送节奏（毫秒）。
 *
 * scrcpy 常驻控制通道（h264）一条 scroll 只需 ~0.2ms，可以按刷新率逐帧发送，
 * 手指停下时不会出现「攒一批再跳一下」；旧 MJPEG / adb 通道每条 scroll 是一次
 * 120ms 的 `input swipe`，必须保持 140ms 的单飞节奏，否则侧车输入队列会被
 * 撑满并丢弃。
 */
export const TRACKPAD_STEP_INTERVAL_H264_MS = 16;
export const TRACKPAD_STEP_INTERVAL_SWIPE_MS = 140;
/** 常驻通道只保留两帧的输入预算；停手或阻塞后不追赶过时位移。 */
export const TRACKPAD_LIVE_MAX_AGE_MS = 32;
export const TRACKPAD_LIVE_CARRY_STEPS = 2;

/** 按当前会话的传输通道挑发送节奏；未知通道一率按较慢的 swipe 路径处理。 */
export function trackpadStepInterval(transport: string | null | undefined): number {
  return transport === "h264" ? TRACKPAD_STEP_INTERVAL_H264_MS : TRACKPAD_STEP_INTERVAL_SWIPE_MS;
}

export interface TrackpadCarry {
  /** 还未发送的滚动量，单位是画面上的 CSS 像素。 */
  x: number;
  y: number;
}

export interface TrackpadViewport {
  /** 画面实际显示区域的 CSS 尺寸（不是设备分辨率）。 */
  width: number;
  height: number;
}

export interface TrackpadStep {
  /** 归一化增量，正数表示内容向上/向左滚，与 mirror_control 的语义一致。 */
  deltaX: number;
  deltaY: number;
}

function finite(value: number): number {
  return Number.isFinite(value) ? value : 0;
}

function usableViewport(viewport: TrackpadViewport): boolean {
  return (
    Number.isFinite(viewport.width) &&
    Number.isFinite(viewport.height) &&
    viewport.width > 0 &&
    viewport.height > 0
  );
}

function clamp(value: number, limit: number): number {
  if (value > limit) return limit;
  if (value < -limit) return -limit;
  return value;
}

/** 四舍五入到 4 位小数；归一化增量本来就只需要这个精度。 */
function round(value: number): number {
  return Math.round(value * 10000) / 10000;
}

/**
 * wheel 的 deltaMode 归一化：Chromium 触控板给的是像素（0），个别设备给行（1）
 * 或页（2）；都折算成 CSS 像素，后续换算才对得上画面尺寸。
 */
export function wheelDeltaCss(
  delta: number,
  deltaMode: number,
  viewportHeight: number,
): number {
  const value = finite(delta);
  if (deltaMode === 1) return value * 16;
  if (deltaMode === 2) return value * Math.max(finite(viewportHeight), 1);
  return value;
}

/**
 * 把一次 wheel 增量并进累计器。越界时整体截断而不是清零，避免猛滑之后立刻
 * 丢掉方向；旧通道截断上限按画面尺寸换算成 0.9 屏。
 */
export function accumulateScroll(
  carry: TrackpadCarry,
  deltaXCss: number,
  deltaYCss: number,
  viewport: TrackpadViewport,
): TrackpadCarry {
  const width = usableViewport(viewport) ? viewport.width : 0;
  const height = usableViewport(viewport) ? viewport.height : 0;
  const limitX = width > 0 ? TRACKPAD_MAX_CARRY * TRACKPAD_SCROLL_RATIO * width : 2000;
  const limitY = height > 0 ? TRACKPAD_MAX_CARRY * TRACKPAD_SCROLL_RATIO * height : 2000;
  return {
    x: clamp(finite(carry.x) + finite(deltaXCss), limitX),
    y: clamp(finite(carry.y) + finite(deltaYCss), limitY),
  };
}

/** 实时通道不保存长队列，反向输入也不先抵扣旧方向的积压。 */
export function accumulateLiveScroll(
  carry: TrackpadCarry,
  deltaXCss: number,
  deltaYCss: number,
  viewport: TrackpadViewport,
): TrackpadCarry {
  const next = accumulateScroll({
    x: deltaXCss * carry.x < 0 ? 0 : carry.x,
    y: deltaYCss * carry.y < 0 ? 0 : carry.y,
  }, deltaXCss, deltaYCss, viewport);
  if (!usableViewport(viewport)) return { x: 0, y: 0 };
  const budget = TRACKPAD_SCROLL_RATIO * TRACKPAD_MAX_STEP * TRACKPAD_LIVE_CARRY_STEPS;
  return { x: clamp(next.x, budget * viewport.width), y: clamp(next.y, budget * viewport.height) };
}

/**
 * 取一步：限幅、轴锁定、换算成归一化增量，返回剩余累计量。
 * 还不够一步（或画面尺寸无效）时返回 null，调用方保留累计量等下一次。
 */
export function takeScrollStep(
  carry: TrackpadCarry,
  viewport: TrackpadViewport,
): { step: TrackpadStep; rest: TrackpadCarry } | null {
  if (!usableViewport(viewport)) return null;

  const spanX = TRACKPAD_SCROLL_RATIO * viewport.width;
  const spanY = TRACKPAD_SCROLL_RATIO * viewport.height;
  let normalizedX = finite(carry.x) / spanX;
  let normalizedY = finite(carry.y) / spanY;
  let dropX = false;
  let dropY = false;

  // 判手指方向必须用同一单位的 CSS 像素；竖屏宽高不同，先归一化再
  // 比较会把相同的轻微横向漂移放大两倍，误判成左右翻页。
  if (Math.abs(finite(carry.x)) >= Math.abs(finite(carry.y)) * TRACKPAD_AXIS_LOCK) {
    normalizedY = 0;
    dropY = true;
  } else if (Math.abs(finite(carry.y)) >= Math.abs(finite(carry.x)) * TRACKPAD_AXIS_LOCK) {
    normalizedX = 0;
    dropX = true;
  }

  if (Math.max(Math.abs(normalizedX), Math.abs(normalizedY)) < TRACKPAD_MIN_STEP) {
    return null;
  }

  normalizedX = clamp(normalizedX, TRACKPAD_MAX_STEP);
  normalizedY = clamp(normalizedY, TRACKPAD_MAX_STEP);

  return {
    step: { deltaX: round(normalizedX), deltaY: round(normalizedY) },
    rest: {
      // 用取整后的值回算消耗量，避免累计器与真正发出去的量慢慢对不上。
      x: dropX ? 0 : finite(carry.x) - round(normalizedX) * spanX,
      y: dropY ? 0 : finite(carry.y) - round(normalizedY) * spanY,
    },
  };
}

export interface TrackpadPumpOptions {
  transport: string | null | undefined;
  now(): number;
  viewport(): TrackpadViewport;
  canSend(): boolean;
  send(step: TrackpadStep): Promise<void>;
  setTimer(callback: () => void, delayMs: number): number;
  clearTimer(id: number): void;
}

/** 单飞、可取消的发送器；实时通道优先新输入，不在停手后播放长队列。 */
export class TrackpadScrollPump {
  private carry: TrackpadCarry = { x: 0, y: 0 };
  private lastInputAt = -Infinity;
  private lastSentAt = -Infinity;
  private inFlight = false;
  private timer: number | null = null;
  private disposed = false;
  private readonly live: boolean;
  private readonly interval: number;
  private readonly options: TrackpadPumpOptions;

  constructor(options: TrackpadPumpOptions) {
    this.options = options;
    this.live = options.transport === "h264";
    this.interval = trackpadStepInterval(options.transport);
  }

  push(x: number, y: number): void {
    if (this.disposed || !this.options.canSend()) return;
    const now = this.options.now();
    if (this.live && now - this.lastInputAt > TRACKPAD_LIVE_MAX_AGE_MS) this.carry = { x: 0, y: 0 };
    this.lastInputAt = now;
    this.carry = (this.live ? accumulateLiveScroll : accumulateScroll)(this.carry, x, y, this.options.viewport());
    this.schedule();
  }

  /** 返回是否有近期手势，用于失焦/鼠标接管时取消设备端滚动。 */
  clear(): boolean {
    const active = this.inFlight || this.options.now() - this.lastInputAt < 100;
    this.carry = { x: 0, y: 0 };
    this.lastInputAt = -Infinity;
    if (this.timer !== null) this.options.clearTimer(this.timer);
    this.timer = null;
    return active;
  }

  dispose(): void { this.disposed = true; this.clear(); }

  private schedule(): void {
    if (this.disposed || this.inFlight || this.timer !== null) return;
    if (!hasScrollCarry(this.carry, this.options.viewport())) return;
    const delay = Math.max(0, this.interval - (this.options.now() - this.lastSentAt));
    this.timer = this.options.setTimer(() => { this.timer = null; void this.flush(); }, delay);
  }

  private async flush(): Promise<void> {
    if (this.disposed || !this.options.canSend()
      || (this.live && this.options.now() - this.lastInputAt > TRACKPAD_LIVE_MAX_AGE_MS)) {
      this.clear();
      return;
    }
    const next = takeScrollStep(this.carry, this.options.viewport());
    if (!next) return;
    this.carry = next.rest;
    this.lastSentAt = this.options.now();
    this.inFlight = true;
    try { await this.options.send(next.step); }
    catch { this.clear(); }
    finally { this.inFlight = false; this.schedule(); }
  }
}

/** 累计量是否还有值得发出去的动作（用于决定什么时候停止补发循环）。 */
export function hasScrollCarry(
  carry: TrackpadCarry,
  viewport: TrackpadViewport,
): boolean {
  if (!usableViewport(viewport)) return false;
  return (
    Math.abs(finite(carry.x)) >= TRACKPAD_SCROLL_RATIO * viewport.width * TRACKPAD_MIN_STEP ||
    Math.abs(finite(carry.y)) >= TRACKPAD_SCROLL_RATIO * viewport.height * TRACKPAD_MIN_STEP
  );
}
