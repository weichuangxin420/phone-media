/** Timestamped Annex-B H.264 from the token-protected USB video endpoint. */
export const MAX_VIDEO_PACKET = 8 * 1024 * 1024;

export interface VideoStats {
  decoded: number;
  displayed: number;
  dropped: number;
  decodeFps: number;
  displayFps: number;
  /** 从流里读出的包数（含关键帧与因等待关键帧被丢弃的包）。 */
  packets: number;
  /** 读出的载荷字节数（不含 12 字节包头）。 */
  bytes: number;
  /** 观测到的解码队列峰值（decodeQueueSize）。 */
  queueMax: number;
  /** 因解码队列持续积压而重置解码器的次数。 */
  resets: number;
}

export function avcCodec(data: Uint8Array): string | null {
  for (let i = 0; i + 7 < data.length; i += 1) {
    if (data[i] !== 0 || data[i + 1] !== 0) continue;
    const start = data[i + 2] === 1 ? i + 3 : data[i + 2] === 0 && data[i + 3] === 1 ? i + 4 : -1;
    if (start >= 0 && (data[start]! & 31) === 7) {
      return "avc1." + Array.from(data.slice(start + 1, start + 4), (value) => value.toString(16).padStart(2, "0")).join("");
    }
  }
  return null;
}

export function packetHeader(data: Uint8Array): { key: boolean; timestamp: number; size: number } {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  const high = view.getUint32(0);
  const size = view.getUint32(8);
  if (size === 0 || size > MAX_VIDEO_PACKET) throw new Error("视频帧大小不正确。");
  const timestamp = (high & 0x3fffffff) * 4294967296 + view.getUint32(4);
  if (!Number.isSafeInteger(timestamp)) throw new Error("视频时间戳不正确。");
  return { key: (high & 0x40000000) !== 0, timestamp, size };
}

class StreamBytes {
  private chunks: Uint8Array[] = [];
  private offset = 0;
  private available = 0;

  private reader: ReadableStreamDefaultReader<Uint8Array>;

  constructor(reader: ReadableStreamDefaultReader<Uint8Array>) { this.reader = reader; }

  async read(size: number): Promise<Uint8Array> {
    while (this.available < size) {
      const { value, done } = await this.reader.read();
      if (done) throw new Error("视频通道已结束，请重新连接。");
      if (value.length + this.available > MAX_VIDEO_PACKET + 1024 * 1024) throw new Error("视频缓冲超出限制。");
      this.chunks.push(value);
      this.available += value.length;
    }
    const result = new Uint8Array(size);
    let written = 0;
    while (written < size) {
      const first = this.chunks[0]!;
      const count = Math.min(size - written, first.length - this.offset);
      result.set(first.subarray(this.offset, this.offset + count), written);
      written += count;
      this.offset += count;
      if (this.offset === first.length) {
        this.chunks.shift();
        this.offset = 0;
      }
    }
    this.available -= size;
    return result;
  }
}

export function playH264(
  canvas: HTMLCanvasElement,
  url: string,
  callbacks: { ready: () => void; error: (message: string) => void; stats: (stats: VideoStats) => void },
): () => void {
  const abort = new AbortController();
  let disposed = false;
  let decoder: VideoDecoder | null = null;
  let pending: VideoFrame | null = null;
  let raf = 0;
  let ready = false;
  let needsKey = true;
  let decoded = 0;
  let displayed = 0;
  let dropped = 0;
  let packets = 0;
  let receivedBytes = 0;
  let queueMax = 0;
  let resets = 0;
  let previousDecoded = 0;
  let previousDisplayed = 0;
  let previousAt = performance.now();
  const context = canvas.getContext("2d", { alpha: false, desynchronized: true });
  const timer = window.setInterval(() => {
    const now = performance.now();
    const seconds = (now - previousAt) / 1000;
    const stats = {
      decoded,
      displayed,
      dropped,
      decodeFps: (decoded - previousDecoded) / seconds,
      displayFps: (displayed - previousDisplayed) / seconds,
      packets,
      bytes: receivedBytes,
      queueMax,
      resets,
    };
    canvas.dataset.decodedFrames = String(decoded);
    canvas.dataset.displayedFrames = String(displayed);
    canvas.dataset.displayFps = stats.displayFps.toFixed(1);
    canvas.dataset.droppedFrames = String(dropped);
    canvas.dataset.videoPackets = String(packets);
    canvas.dataset.videoBytes = String(receivedBytes);
    canvas.dataset.decodeQueueMax = String(queueMax);
    canvas.dataset.decoderResets = String(resets);
    callbacks.stats(stats);
    previousAt = now;
    previousDecoded = decoded;
    previousDisplayed = displayed;
  }, 1000);

  const paint = () => {
    raf = 0;
    const frame = pending;
    pending = null;
    if (!frame) return;
    try {
      if (!disposed && context) {
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth;
          canvas.height = frame.displayHeight;
        }
        context.drawImage(frame, 0, 0);
        displayed += 1;
        if (!ready) {
          ready = true;
          callbacks.ready();
        }
      }
    } finally { frame.close(); }
  };

  void (async () => {
    try {
      if (!context || typeof VideoDecoder === "undefined") throw new Error("当前客户端不支持高清投屏，请更新客户端。");
      decoder = new VideoDecoder({
        output: (frame) => {
          if (disposed || document.hidden) { frame.close(); return; }
          decoded += 1;
          if (pending) { pending.close(); dropped += 1; }
          pending = frame;
          if (!raf) raf = requestAnimationFrame(paint);
        },
        error: () => {
          if (!disposed) callbacks.error("视频解码失败，请重新连接或切换画质。");
        },
      });
      const response = await fetch(url, { signal: abort.signal, cache: "no-store" });
      if (!response.ok || !response.body) throw new Error("无法接收投屏画面，请重新连接。");
      const bytes = new StreamBytes(response.body.getReader());
      const initial = await bytes.read(12);
      if (new DataView(initial.buffer).getUint32(0) !== 0x68323634) throw new Error("投屏视频格式不正确。");
      let codec: string | null = null;
      while (!disposed) {
        const header = packetHeader(await bytes.read(12));
        const data = await bytes.read(header.size);
        if (disposed) break;
        packets += 1;
        receivedBytes += header.size;
        if (document.hidden) {
          if (decoder.state === "configured") decoder.reset();
          needsKey = true;
          dropped += 1;
          continue;
        }
        // A reconnect can deliver a whole GOP in one HTTP read. Yield to the
        // decoder instead of treating this normal burst as a broken/slow stream.
        // Only a decoder that remains stuck for 250ms forces keyframe recovery.
        const queueStarted = performance.now();
        while (!disposed && decoder.decodeQueueSize >= 4 && performance.now() - queueStarted < 250) {
          await new Promise<void>((resolve) => {
            const current = decoder!;
            const done = () => { window.clearTimeout(timeout); current.removeEventListener("dequeue", done); resolve(); };
            const timeout = window.setTimeout(done, 25);
            current.addEventListener("dequeue", done, { once: true });
          });
        }
        if (disposed) break;
        if (decoder.decodeQueueSize > queueMax) queueMax = decoder.decodeQueueSize;
        if (decoder.decodeQueueSize >= 4) {
          decoder.reset();
          needsKey = true;
          resets += 1;
        }
        if (needsKey && !header.key) { dropped += 1; continue; }
        if (header.key) {
          const nextCodec = avcCodec(data);
          if (!nextCodec) throw new Error("投屏视频缺少解码配置。");
          if (nextCodec !== codec || decoder.state !== "configured") {
            let config: VideoDecoderConfig = { codec: nextCodec, optimizeForLatency: true, hardwareAcceleration: "prefer-hardware" };
            if (!(await VideoDecoder.isConfigSupported(config)).supported) {
              config = { codec: nextCodec, optimizeForLatency: true };
              if (!(await VideoDecoder.isConfigSupported(config)).supported) throw new Error("当前设备的视频格式无法解码，请切换画质。");
            }
            if (disposed) break;
            decoder.configure(config);
            codec = nextCodec;
          }
          needsKey = false;
        }
        decoder.decode(new EncodedVideoChunk({ type: header.key ? "key" : "delta", timestamp: header.timestamp, data }));
      }
    } catch (failure) {
      if (!disposed && !abort.signal.aborted) callbacks.error(failure instanceof Error ? failure.message : "无法解码投屏画面。");
    }
  })();

  return () => {
    disposed = true;
    abort.abort();
    window.clearInterval(timer);
    if (raf) cancelAnimationFrame(raf);
    pending?.close();
    pending = null;
    if (decoder && decoder.state !== "closed") decoder.close();
  };
}
