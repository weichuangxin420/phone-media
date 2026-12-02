/**
 * 投屏手机声音：从本机 token 保护的 /audio/<token> 端点读取裸 PCM（s16le 交织），
 * 用 Web Audio 按到达节奏排队播放。
 *
 * 协议：16 字节头（magic "PMDA"、版本、格式、采样率、声道）+ 连续 PCM 帧。
 * 音频只是投屏的附加通道：任何失败都只停下来并回报，不影响画面。
 */

export const AUDIO_HEADER_BYTES = 16;
export const AUDIO_MAGIC = "PMDA";
export const AUDIO_VERSION = 1;
export const AUDIO_FORMAT_S16LE = 1;
/** 排队超前超过该值就丢掉整块，避免画面掉帧时声音越积越晚。 */
const MAX_LEAD_SECONDS = 0.5;
/** 队列跟不上时重新对齐到当前时间之后，避免连续爆音。 */
const UNDERRUN_LEAD_SECONDS = 0.05;
const UNDERRUN_RESET_SECONDS = 0.02;

export interface PcmStreamHeader {
  sampleRate: number;
  channels: number;
}

export interface PcmAudioStats {
  state: "connecting" | "playing" | "stopped" | "failed";
  sampleRate: number;
  channels: number;
  /** 已播放的 PCM 块数。 */
  packets: number;
  /** 已接收的 PCM 载荷字节数（不含头）。 */
  bytes: number;
  /** 因排队过深而丢弃的字节数。 */
  droppedBytes: number;
  /** 当前排程超前量（毫秒），负数表示队列已空。 */
  leadMs: number;
  muted: boolean;
}

export interface PcmAudioOptions {
  muted?: boolean;
  onStats?: (stats: PcmAudioStats) => void;
  /** 连接/解码失败（本机不会自动重连）。 */
  onError?: (message: string) => void;
  /** 服务端主动结束音频流（例如手机侧音频断开），区别于用户/会话切换触发的 stop。 */
  onEnded?: () => void;
  log?: (message: string) => void;
}

export interface PcmAudioHandle {
  stop: () => void;
  setMuted: (muted: boolean) => void;
}

/** 解析并校验 16 字节流头；不合法时返回 null（调用方按不可用处理）。 */
export function parsePcmHeader(bytes: Uint8Array): PcmStreamHeader | null {
  if (bytes.length < AUDIO_HEADER_BYTES) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, AUDIO_HEADER_BYTES);
  let magic = "";
  for (let i = 0; i < 4; i += 1) magic += String.fromCharCode(view.getUint8(i));
  if (magic !== AUDIO_MAGIC) return null;
  if (view.getUint16(4, false) !== AUDIO_VERSION) return null;
  if (view.getUint16(6, false) !== AUDIO_FORMAT_S16LE) return null;
  const sampleRate = view.getUint32(8, false);
  const channels = view.getUint32(12, false);
  if (sampleRate < 8000 || sampleRate > 192000) return null;
  if (channels < 1 || channels > 2) return null;
  return { sampleRate, channels };
}

/** 把交织的 s16le 字节拆成每个声道的 Float32 采样；尾部不足一帧的字节忽略。 */
export function deinterleavePcm(bytes: Uint8Array, channels: number): Float32Array<ArrayBuffer>[] {
  const frameBytes = channels * 2;
  const frames = Math.floor(bytes.length / frameBytes);
  const out: Float32Array<ArrayBuffer>[] = [];
  for (let channel = 0; channel < channels; channel += 1) out.push(new Float32Array(frames));
  const view = new DataView(bytes.buffer, bytes.byteOffset, frames * frameBytes);
  let offset = 0;
  for (let frame = 0; frame < frames; frame += 1) {
    for (let channel = 0; channel < channels; channel += 1) {
      out[channel]![frame] = view.getInt16(offset, true) / 32768;
      offset += 2;
    }
  }
  return out;
}

/**
 * 连接音频端点并持续播放；返回的句柄用于停止与静音。
 * 失败只通过 onError 回报，不抛出（音频不能影响投屏画面）。
 */
export function playPcmAudio(url: string, options: PcmAudioOptions = {}): PcmAudioHandle {
  // 前缀必须是 "mirror."：主进程只把这种 console 行写进 mirror.log 供诊断。
  const log = options.log ?? ((message: string) => console.info("mirror.audio " + message));
  const abort = new AbortController();
  let stopped = false;
  let muted = options.muted === true;
  let state: PcmAudioStats["state"] = "connecting";
  let context: AudioContext | null = null;
  let gain: GainNode | null = null;
  let header: PcmStreamHeader | null = null;
  let nextStart = 0;
  let packets = 0;
  let receivedBytes = 0;
  let droppedBytes = 0;

  const currentStats = (): PcmAudioStats => ({
    state,
    sampleRate: header?.sampleRate ?? 0,
    channels: header?.channels ?? 0,
    packets,
    bytes: receivedBytes,
    droppedBytes,
    leadMs: context && nextStart > 0 ? Math.round((nextStart - context.currentTime) * 1000) : 0,
    muted,
  });

  let statsTicks = 0;
  const stopTimer = window.setInterval(() => {
    statsTicks += 1;
    const stats = currentStats();
    options.onStats?.(stats);
    // 每 5 秒落一行到 mirror.log：出现「有画面没声音」时先确认音频通道是否在走。
    if (statsTicks % 5 === 0 && stats.state === "playing") {
      log(
        "stats packets=" + stats.packets + " bytes=" + stats.bytes +
        " droppedBytes=" + stats.droppedBytes + " leadMs=" + stats.leadMs +
        " muted=" + (stats.muted ? 1 : 0),
      );
    }
  }, 1000);

  const finish = (nextState: PcmAudioStats["state"], message?: string): void => {
    if (stopped && nextState !== "failed") return;
    stopped = true;
    state = nextState;
    window.clearInterval(stopTimer);
    abort.abort();
    options.onStats?.(currentStats());
    if (context) {
      void context.close().catch(() => undefined);
      context = null;
      gain = null;
    }
    if (message) {
      log(message);
      if (nextState === "failed") options.onError?.(message);
      else if (nextState === "stopped") options.onEnded?.();
    }
  };

  const ensureContext = (parsed: PcmStreamHeader): AudioContext => {
    if (context) return context;
    context = new AudioContext({ sampleRate: parsed.sampleRate, latencyHint: "interactive" });
    gain = context.createGain();
    gain.gain.value = muted ? 0 : 1;
    gain.connect(context.destination);
    void context.resume().catch(() => undefined);
    return context;
  };

  const schedule = (pcm: Uint8Array): void => {
    if (!context || !gain || !header) return;
    const frameBytes = header.channels * 2;
    const frames = Math.floor(pcm.length / frameBytes);
    if (frames <= 0) return;
    const usableBytes = frames * frameBytes;
    const lead = nextStart > 0 ? nextStart - context.currentTime : 0;
    if (nextStart > 0 && lead > MAX_LEAD_SECONDS) {
      droppedBytes += usableBytes;
      return;
    }
    if (nextStart > 0 && lead < UNDERRUN_RESET_SECONDS) {
      nextStart = context.currentTime + UNDERRUN_LEAD_SECONDS;
    }
    if (nextStart === 0) nextStart = context.currentTime + UNDERRUN_LEAD_SECONDS;
    const frame = deinterleavePcm(pcm.subarray(0, usableBytes), header.channels);
    const buffer = context.createBuffer(header.channels, frames, header.sampleRate);
    for (let channel = 0; channel < header.channels; channel += 1) {
      buffer.copyToChannel(frame[channel]!, channel);
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(gain);
    source.start(nextStart);
    nextStart += frames / header.sampleRate;
    packets += 1;
  };

  const run = async (): Promise<void> => {
    try {
      const response = await fetch(url, { cache: "no-store", signal: abort.signal });
      if (!response.ok || response.body === null) {
        throw new Error("HTTP " + response.status);
      }
      const reader = response.body.getReader();
      let pending: Uint8Array = new Uint8Array(0);
      for (;;) {
        const { done, value } = await reader.read();
        if (done || stopped) break;
        if (value) {
          const merged = new Uint8Array(pending.length + value.length);
          merged.set(pending);
          merged.set(value, pending.length);
          pending = merged;
        }
        if (!header) {
          if (pending.length < AUDIO_HEADER_BYTES) continue;
          header = parsePcmHeader(pending.subarray(0, AUDIO_HEADER_BYTES));
          if (!header) throw new Error("音频流头不合法");
          pending = pending.slice(AUDIO_HEADER_BYTES);
          ensureContext(header);
          state = "playing";
          log("start sampleRate=" + header.sampleRate + " channels=" + header.channels);
        }
        const frameBytes = header.channels * 2;
        const usable = pending.length - (pending.length % frameBytes);
        if (usable <= 0) continue;
        receivedBytes += usable;
        schedule(pending.subarray(0, usable));
        pending = pending.slice(usable);
      }
      finish("stopped", "audio stream ended");
    } catch (error: unknown) {
      if (stopped) return;
      const detail = error instanceof Error ? error.message : String(error);
      finish("failed", "audio failed: " + detail);
    }
  };

  void run();

  return {
    stop: () => {
      if (stopped) return;
      finish("stopped");
    },
    setMuted: (next: boolean) => {
      muted = next;
      if (gain) gain.gain.value = next ? 0 : 1;
      options.onStats?.(currentStats());
    },
  };
}
