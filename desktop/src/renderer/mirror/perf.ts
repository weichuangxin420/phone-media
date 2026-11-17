/**
 * 渲染层投屏性能采样（自包含，不依赖 React）。
 *
 * 设计目标：回答「画面到底多快、卡在哪」而不是逐帧刷日志。
 * - 默认每 5 秒聚合一行；start/stop/画质切换时立即冲掉当前窗口。
 * - 输入往返样本最多保留 300 个，历史快照最多 60 条，内存有界。
 * - 输出走 console.info，行格式与 sidecar 的 key=value 风格一致。
 * - window.__PMD_MIRROR_PERF__ 暴露采样器，方便运行态用 DevTools 读快照。
 */
import type { VideoStats } from "./h264";

export type MirrorTransport = "h264" | "mjpeg";

export interface MirrorPerfSample {
  seq: number;
  windowMs: number;
  reason: string;
  transport: MirrorTransport;
  frames: number;
  fps: number;
  firstFrameMs: number | null;
  inputN: number;
  inputP50Ms: number;
  inputP95Ms: number;
  inputMaxMs: number;
  inputDropped: number;
  decoded: number;
  displayed: number;
  dropped: number;
  decodeFps: number;
  displayFps: number;
  queueMax: number;
  resets: number;
  videoKbps: number;
}

export interface MirrorPerfSamplerOptions {
  /** 聚合窗口，默认 5000 ms。 */
  windowMs?: number;
  /** 输入耗时样本上限，默认 300。 */
  maxSamples?: number;
  /** 历史快照上限，默认 60。 */
  historyLimit?: number;
  /** 行输出，默认 console.info。 */
  log?: (line: string) => void;
  /** 单调时钟（毫秒），默认 performance.now。 */
  now?: () => number;
}

export function percentileNearestRank(samples: readonly number[], ratio: number): number {
  if (samples.length === 0) return 0;
  const sorted = [...samples].sort((left, right) => left - right);
  const clamped = Math.min(1, Math.max(0, ratio));
  const rank = Math.min(sorted.length, Math.max(1, Math.ceil(clamped * sorted.length)));
  return sorted[rank - 1]!;
}

export function formatMirrorPerfLine(sample: MirrorPerfSample): string {
  const firstFrame = sample.firstFrameMs === null ? "-" : sample.firstFrameMs.toFixed(1);
  return [
    "mirror.render stats",
    "seq=" + sample.seq,
    "windowMs=" + Math.round(sample.windowMs),
    "reason=" + sample.reason,
    "transport=" + sample.transport,
    "frames=" + sample.frames,
    "fps=" + sample.fps.toFixed(1),
    "firstFrameMs=" + firstFrame,
    "inputN=" + sample.inputN,
    "inputP50Ms=" + sample.inputP50Ms.toFixed(1),
    "inputP95Ms=" + sample.inputP95Ms.toFixed(1),
    "inputMaxMs=" + sample.inputMaxMs.toFixed(1),
    "inputDropped=" + sample.inputDropped,
    "decoded=" + sample.decoded,
    "displayed=" + sample.displayed,
    "dropped=" + sample.dropped,
    "decodeFps=" + sample.decodeFps.toFixed(1),
    "displayFps=" + sample.displayFps.toFixed(1),
    "queueMax=" + sample.queueMax,
    "resets=" + sample.resets,
    "videoKbps=" + sample.videoKbps,
  ].join(" ");
}

interface VideoWindow {
  decoded: number;
  displayed: number;
  dropped: number;
  queueMax: number;
  resets: number;
  decodeFps: number;
  displayFps: number;
  bytes: number;
}

const EMPTY_VIDEO_WINDOW: VideoWindow = {
  decoded: 0,
  displayed: 0,
  dropped: 0,
  queueMax: 0,
  resets: 0,
  decodeFps: 0,
  displayFps: 0,
  bytes: 0,
};

export class MirrorPerfSampler {
  private readonly windowMs: number;

  private readonly maxSamples: number;

  private readonly historyLimit: number;

  private readonly logLine: (line: string) => void;

  private readonly now: () => number;

  private timer: ReturnType<typeof setInterval> | null = null;

  private transport: MirrorTransport = "mjpeg";

  private startedAt: number | null = null;

  private windowStartedAt = 0;

  private seq = 0;

  private frames = 0;

  private firstFrameMs: number | null = null;

  private inputDropped = 0;

  private inputSamples: number[] = [];

  private videoBaseline: VideoStats | null = null;

  private video: VideoWindow = { ...EMPTY_VIDEO_WINDOW };

  private readonly history: MirrorPerfSample[] = [];

  constructor(options: MirrorPerfSamplerOptions = {}) {
    this.windowMs = Math.max(250, options.windowMs ?? 5000);
    this.maxSamples = Math.max(8, options.maxSamples ?? 300);
    this.historyLimit = Math.max(1, options.historyLimit ?? 60);
    this.logLine = options.log ?? ((line) => console.info(line));
    this.now = options.now ?? (() => performance.now());
  }

  /** 开始（或切换画质后重启）采样；已有窗口会先按 restart 冲掉。 */
  start(transport: MirrorTransport): void {
    if (this.timer !== null) this.flush("restart");
    this.transport = transport;
    this.startedAt = this.now();
    this.windowStartedAt = this.startedAt;
    this.frames = 0;
    this.firstFrameMs = null;
    this.inputDropped = 0;
    this.inputSamples = [];
    this.videoBaseline = null;
    this.video = { ...EMPTY_VIDEO_WINDOW };
    if (typeof setInterval === "function") {
      this.timer = setInterval(() => {
        this.flush("window");
      }, this.windowMs);
    }
  }

  /** 停止采样并冲掉最后一个窗口；空窗口不输出。 */
  stop(): void {
    this.flush("stop");
    if (this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
    this.startedAt = null;
  }

  /** 渲染层每画出一帧（MJPEG 的 onLoad / H.264 的首帧与 stats.displayed 增量）调用一次。 */
  noteFrame(count = 1): void {
    if (this.startedAt === null) return;
    if (count <= 0) return;
    this.frames += count;
    if (this.firstFrameMs === null) this.firstFrameMs = this.now() - this.startedAt;
  }

  /** 一次操作往返（IPC/网络 + 设备响应）的毫秒数。 */
  noteInput(ms: number): void {
    if (!Number.isFinite(ms) || ms < 0) return;
    this.inputSamples.push(ms);
    if (this.inputSamples.length > this.maxSamples) this.inputSamples.shift();
  }

  noteDropped(count = 1): void {
    if (count > 0) this.inputDropped += count;
  }

  /** 喂入 h264.ts 的累计统计，窗口内取增量；队列取窗口峰值。 */
  feedVideoStats(stats: VideoStats): void {
    if (this.startedAt === null) return;
    const baseline = this.videoBaseline;
    const delta = baseline === null
      ? { decoded: stats.decoded, displayed: stats.displayed, dropped: stats.dropped,
          resets: stats.resets, bytes: stats.bytes }
      : { decoded: stats.decoded - baseline.decoded, displayed: stats.displayed - baseline.displayed,
          dropped: stats.dropped - baseline.dropped, resets: stats.resets - baseline.resets,
          bytes: stats.bytes - baseline.bytes };
    this.videoBaseline = { ...stats };
    this.video = {
      decoded: Math.max(0, delta.decoded),
      displayed: Math.max(0, delta.displayed),
      dropped: Math.max(0, delta.dropped),
      queueMax: Math.max(this.video.queueMax, stats.queueMax),
      resets: Math.max(0, delta.resets),
      decodeFps: stats.decodeFps,
      displayFps: stats.displayFps,
      bytes: Math.max(0, delta.bytes),
    };
  }

  /** 立即生成并输出一个窗口；空窗口返回 null 且不写日志。 */
  flush(reason = "window"): MirrorPerfSample | null {
    if (this.startedAt === null) return null;
    const now = this.now();
    const elapsed = Math.max(1, now - this.windowStartedAt);
    const samples = this.inputSamples;
    const inputN = samples.length;
    const sample: MirrorPerfSample = {
      seq: this.seq + 1,
      windowMs: elapsed,
      reason,
      transport: this.transport,
      frames: this.frames,
      fps: (this.frames * 1000) / elapsed,
      firstFrameMs: this.firstFrameMs,
      inputN,
      inputP50Ms: percentileNearestRank(samples, 0.5),
      inputP95Ms: percentileNearestRank(samples, 0.95),
      inputMaxMs: samples.length === 0 ? 0 : Math.max(...samples),
      inputDropped: this.inputDropped,
      decoded: this.video.decoded,
      displayed: this.video.displayed,
      dropped: this.video.dropped,
      decodeFps: this.video.decodeFps,
      displayFps: this.video.displayFps,
      queueMax: this.video.queueMax,
      resets: this.video.resets,
      videoKbps: Math.round((this.video.bytes * 8) / elapsed),
    };
    const meaningful = sample.frames > 0 || sample.inputN > 0 || sample.inputDropped > 0
      || sample.decoded > 0 || sample.displayed > 0;
    // 窗口从 flush 这一刻重新计时，避免定时器漂移累积。
    this.windowStartedAt = now;
    this.frames = 0;
    this.inputDropped = 0;
    this.inputSamples = [];
    this.video = { ...EMPTY_VIDEO_WINDOW };
    if (!meaningful) return null;
    this.seq = sample.seq;
    this.emit(sample);
    return sample;
  }

  snapshot(): MirrorPerfSample | null {
    return this.history.length === 0 ? null : { ...this.history[this.history.length - 1]! };
  }

  /** 最近 60 个窗口（最旧在前）的副本。 */
  recent(): MirrorPerfSample[] {
    return this.history.map((sample) => ({ ...sample }));
  }

  private emit(sample: MirrorPerfSample): void {
    this.history.push(sample);
    while (this.history.length > this.historyLimit) this.history.shift();
    try {
      this.logLine(formatMirrorPerfLine(sample));
    } catch {
      // 日志失败不能影响投屏。
    }
  }
}

interface MirrorPerfWindow extends Window {
  __PMD_MIRROR_PERF__?: MirrorPerfSampler;
}

/** 创建采样器并挂到 window，供运行态 DevTools 读取。 */
export function installMirrorPerf(options: MirrorPerfSamplerOptions = {}): MirrorPerfSampler {
  const sampler = new MirrorPerfSampler(options);
  if (typeof window !== "undefined") {
    (window as MirrorPerfWindow).__PMD_MIRROR_PERF__ = sampler;
  }
  return sampler;
}
