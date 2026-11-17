/**
 * 投屏窗口的渲染统计纯函数。
 *
 * 只依赖数字计算，不碰 DOM / WebCodecs，便于用 node --test 直接覆盖：
 * 最近 5 秒窗口的帧率、掉帧计数、解码耗时百分位与尺寸清洗。
 * 非法的采样一律丢弃，不让异常值进入日志。
 */
import type { MirrorRenderStats } from "../../shared/contract.ts";

export type MirrorRenderTransport = MirrorRenderStats["transport"];

/** 渲染层固定每 5 秒上报一次，与主进程日志的统计窗口一致。 */
export const MIRROR_RENDER_WINDOW_MS = 5000;
/** 显示帧率上限：60fps 源经平滑后也不会超过这个值，超出视为异常。 */
export const MIRROR_RENDER_MAX_FPS = 240;
/** 解码耗时只保留最近 240 个样本（约 4 秒 60fps），避免无限增长。 */
export const MIRROR_DECODE_SAMPLE_LIMIT = 240;
/** 单帧解码耗时上限；超过视为探针异常，丢弃该样本。 */
export const MIRROR_MAX_DECODE_MS = 5000;
/** 首帧耗时上限；慢启动可以到十几秒，这里按 60 秒兜底。 */
export const MIRROR_MAX_FIRST_FRAME_MS = 60000;
/** 画布宽高上限，和保护性日志字段一致。 */
export const MIRROR_MAX_RENDER_DIMENSION = 16384;

function roundToTenth(value: number): number {
  return Math.round(value * 10) / 10;
}

/** 只保留有限、非负的耗时样本。 */
function validSamples(samples: readonly number[]): number[] {
  return samples.filter((value) => Number.isFinite(value) && value >= 0 && value <= MIRROR_MAX_DECODE_MS);
}

/** 最近秩百分位：样本为空返回 0，结果保留 1 位小数。 */
export function percentileMs(samples: readonly number[], ratio: number): number {
  const sorted = validSamples(samples).sort((left, right) => left - right);
  if (sorted.length === 0) return 0;
  const clamped = Number.isFinite(ratio) ? Math.min(1, Math.max(0, ratio)) : 0;
  const rank = Math.ceil(clamped * sorted.length) - 1;
  const index = Math.min(sorted.length - 1, Math.max(0, rank));
  return roundToTenth(sorted[index]);
}

/** 按窗口帧数和时长算显示 fps；非法输入返回 0，上限 240。 */
export function computeWindowFps(frames: number, windowMs: number): number {
  if (!Number.isFinite(frames) || !Number.isFinite(windowMs) || frames <= 0 || windowMs <= 0) return 0;
  const fps = (frames * 1000) / windowMs;
  if (!Number.isFinite(fps)) return 0;
  return roundToTenth(Math.min(MIRROR_RENDER_MAX_FPS, Math.max(0, fps)));
}

/** 解码耗时清洗：非有限、负数或超上限返回 null（主进程日志写 '-'）。 */
export function normalizeDecodeMs(value: number | null | undefined): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > MIRROR_MAX_DECODE_MS) return null;
  return roundToTenth(value);
}

/** 首帧耗时清洗：允许更大的上限，非法值返回 null。 */
export function normalizeFirstFrameMs(value: number | null | undefined): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0 || value > MIRROR_MAX_FIRST_FRAME_MS) return null;
  return roundToTenth(value);
}

/** 画布宽高清洗：非有限或非正数返回 0，超出上限夹到 16384。 */
export function normalizeRenderDimension(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 0;
  return Math.min(MIRROR_MAX_RENDER_DIMENSION, Math.round(value));
}

export interface RenderWindowInput {
  transport: MirrorRenderTransport;
  /** 窗口内新增显示帧数。 */
  frames: number;
  /** 窗口内丢弃/覆盖帧数。 */
  drops: number;
  /** 窗口时长（毫秒）。 */
  windowMs: number;
  decodeSamples: readonly number[];
  firstFrameMs?: number | null;
  width: number;
  height: number;
}

/**
 * 聚合一个上报窗口；完全没有帧、掉帧和解码样本时返回 null（不产生空日志）。
 * 画布尺寸非法同样返回 null，交由渲染层回退会话尺寸后再报。
 */
export function aggregateRenderWindow(input: RenderWindowInput): MirrorRenderStats | null {
  if (input.transport !== "h264" && input.transport !== "mjpeg") return null;
  const frames = Number.isFinite(input.frames) ? Math.max(0, Math.floor(input.frames)) : 0;
  const drops = Number.isFinite(input.drops) ? Math.max(0, Math.floor(input.drops)) : 0;
  const samples = validSamples(input.decodeSamples);
  const width = normalizeRenderDimension(input.width);
  const height = normalizeRenderDimension(input.height);
  if (frames <= 0 && drops <= 0 && samples.length === 0) return null;
  if (width <= 0 || height <= 0) return null;
  return {
    fps: computeWindowFps(frames, input.windowMs),
    firstFrameMs: normalizeFirstFrameMs(input.firstFrameMs ?? null),
    decodeP50Ms: samples.length > 0 ? percentileMs(samples, 0.5) : null,
    decodeP95Ms: samples.length > 0 ? percentileMs(samples, 0.95) : null,
    drops,
    width,
    height,
    transport: input.transport,
  };
}

export interface RenderWindowSnapshot {
  firstFrameMs?: number | null;
  width: number;
  height: number;
}

/** 渲染层使用的窗口累加器：note* 只改数字，flush 后重置，不触发 React 状态更新。 */
export class MirrorRenderWindow {
  private readonly transport: MirrorRenderTransport;
  private openedAt: number;
  private frames = 0;
  private drops = 0;
  private readonly decodeSamples: number[] = [];

  constructor(transport: MirrorRenderTransport, nowMs: number) {
    this.transport = transport;
    this.openedAt = Number.isFinite(nowMs) ? nowMs : 0;
  }

  noteFrame(count = 1): void {
    if (!Number.isFinite(count) || count <= 0) return;
    this.frames += Math.floor(count);
  }

  noteDrop(count = 1): void {
    if (!Number.isFinite(count) || count <= 0) return;
    this.drops += Math.floor(count);
  }

  noteDecode(ms: number | null | undefined): void {
    const value = normalizeDecodeMs(ms);
    if (value === null) return;
    // 有界：只保留最近 MIRROR_DECODE_SAMPLE_LIMIT 个样本。
    if (this.decodeSamples.length >= MIRROR_DECODE_SAMPLE_LIMIT) this.decodeSamples.shift();
    this.decodeSamples.push(value);
  }

  /** 丢弃当前窗口并从 nowMs 重新计时；进入推流后首行 fps 不被建连时间摊薄。 */
  reset(nowMs: number): void {
    this.openedAt = Number.isFinite(nowMs) ? nowMs : this.openedAt;
    this.frames = 0;
    this.drops = 0;
    this.decodeSamples.length = 0;
  }

  flush(nowMs: number, snapshot: RenderWindowSnapshot): MirrorRenderStats | null {
    const elapsed = Number.isFinite(nowMs) && Number.isFinite(this.openedAt) ? nowMs - this.openedAt : 0;
    const stats = aggregateRenderWindow({
      transport: this.transport,
      frames: this.frames,
      drops: this.drops,
      windowMs: elapsed,
      decodeSamples: this.decodeSamples,
      firstFrameMs: snapshot.firstFrameMs ?? null,
      width: snapshot.width,
      height: snapshot.height,
    });
    this.openedAt = Number.isFinite(nowMs) ? nowMs : this.openedAt;
    this.frames = 0;
    this.drops = 0;
    this.decodeSamples.length = 0;
    return stats;
  }
}
