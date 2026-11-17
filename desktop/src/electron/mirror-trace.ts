/**
 * 投屏会话的性能汇总（纯函数）。
 *
 * 主进程在会话开始时创建一份 trace，随状态轮询与渲染层每 5 秒的统计更新，
 * 会话结束时压成一行 `mirror-summary` 写进 artifacts/logs/mirror.log。
 * 只累计标量：不保存帧数据、不保存设备 ID、不保存媒体名。
 *
 * 单独成模块的原因：main.ts 依赖 Electron，无法在 node:test 下加载；
 * 这里的累计与格式化逻辑没有副作用，可直接被 desktop/tests 覆盖。
 */

export type MirrorTraceTransport = "mjpeg" | "h264";

export interface MirrorSessionTrace {
  /** 会话请求发起时间（Date.now()，毫秒）。 */
  readonly startedAt: number;
  /** 首帧耗时：从请求发起到第一次在状态里看到 frames>0。 */
  firstFrameMs: number | null;
  /** 手机侧累计采集帧数（取自 mirror.status）。 */
  frames: number;
  /** 手机侧最近一次上报的源帧率（mirror.status 的 sourceFps）。 */
  sourceFps: number | null;
  readonly transport: MirrorTraceTransport;
  readonly quality: string;
  /** 渲染层上报的 5 秒窗口样本数。 */
  renderSamples: number;
  /** 渲染层窗口里出现过的最低 fps（掉帧的信号）。 */
  minFps: number | null;
  /** 渲染层窗口里出现过的最大解码 p95（毫秒）。 */
  maxDecodeP95Ms: number | null;
  /** 渲染层累计丢弃帧数。 */
  drops: number;
}

export interface MirrorTraceRenderSample {
  fps: number;
  decodeP95Ms: number | null;
  drops: number;
}

const MAX_QUALITY_CHARS = 16;
const MAX_REASON_CHARS = 16;
/** 与渲染层 metrics.ts 的上限一致：超过这个值的分位数视为异常输入，不参与汇总。 */
const MAX_TRACE_DECODE_MS = 5000;
/** 渲染层 fps 的理论上限（240），超出视为异常输入。 */
const MAX_TRACE_FPS = 240;

function isFinitePositive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function sanitizeTag(value: string, fallback: string, maxChars: number): string {
  const trimmed = value.trim().toLowerCase();
  return /^[a-z0-9][a-z0-9-]{0,23}$/.test(trimmed) ? trimmed.slice(0, maxChars) : fallback;
}

export function createMirrorSessionTrace(
  startedAt: number,
  transport: string,
  quality: string,
): MirrorSessionTrace {
  return {
    startedAt: Number.isFinite(startedAt) ? startedAt : 0,
    firstFrameMs: null,
    frames: 0,
    sourceFps: null,
    transport: transport === "h264" ? "h264" : "mjpeg",
    quality: sanitizeTag(quality, "unknown", MAX_QUALITY_CHARS),
    renderSamples: 0,
    minFps: null,
    maxDecodeP95Ms: null,
    drops: 0,
  };
}

/** 更新手机侧上报的累计帧数与源帧率；非法值直接忽略。 */
export function noteMirrorTraceStatus(
  trace: MirrorSessionTrace,
  frames: number,
  sourceFps: number | null,
): void {
  if (Number.isFinite(frames)) trace.frames = Math.max(trace.frames, Math.floor(frames));
  if (isFinitePositive(sourceFps) && sourceFps <= MAX_TRACE_FPS) trace.sourceFps = sourceFps;
}

/** 记录首帧耗时；已经记录过则保持不变（渲染层重连不应改写）。 */
export function noteMirrorTraceFirstFrame(trace: MirrorSessionTrace, elapsedMs: number): void {
  if (trace.firstFrameMs !== null) return;
  if (!Number.isFinite(elapsedMs) || elapsedMs < 0) return;
  trace.firstFrameMs = Math.round(elapsedMs);
}

/** 合并一个渲染层 5 秒窗口样本：样本数、最低 fps、最大解码 p95、累计丢帧。 */
export function noteMirrorTraceRender(
  trace: MirrorSessionTrace,
  sample: MirrorTraceRenderSample,
): void {
  trace.renderSamples += 1;
  if (isFinitePositive(sample.fps) && sample.fps <= MAX_TRACE_FPS) {
    trace.minFps = trace.minFps === null ? sample.fps : Math.min(trace.minFps, sample.fps);
  }
  const decode = sample.decodeP95Ms;
  if (typeof decode === "number" && Number.isFinite(decode) && decode >= 0 && decode <= MAX_TRACE_DECODE_MS) {
    trace.maxDecodeP95Ms = trace.maxDecodeP95Ms === null ? decode : Math.max(trace.maxDecodeP95Ms, decode);
  }
  if (Number.isFinite(sample.drops) && sample.drops > 0) {
    trace.drops += Math.floor(sample.drops);
  }
}

function formatOptional(value: number | null, digits: number): string {
  return value === null ? "-" : value.toFixed(digits);
}

/**
 * 压成一行 `reason=… totalMs=… firstFrameMs=… frames=… fps=…`，字段顺序固定，
 * 便于 `grep mirror-summary` 后直接比对。
 */
export function formatMirrorSessionSummary(
  trace: MirrorSessionTrace,
  endedAt: number,
  reason: string,
): string {
  const totalMs = Math.max(0, Math.round(endedAt - trace.startedAt));
  return [
    "reason=" + sanitizeTag(reason, "unknown", MAX_REASON_CHARS),
    "totalMs=" + totalMs,
    "firstFrameMs=" + (trace.firstFrameMs === null ? "-" : String(trace.firstFrameMs)),
    "frames=" + trace.frames,
    "sourceFps=" + formatOptional(trace.sourceFps, 1),
    "transport=" + trace.transport,
    "quality=" + trace.quality,
    "renderSamples=" + trace.renderSamples,
    "minFps=" + formatOptional(trace.minFps, 1),
    "maxDecodeP95Ms=" + formatOptional(trace.maxDecodeP95Ms, 1),
    "drops=" + trace.drops,
  ].join(" ");
}
