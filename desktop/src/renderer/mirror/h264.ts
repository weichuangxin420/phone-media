/** Timestamped Annex-B H.264 / HEVC from the token-protected USB video endpoint. */
export const MAX_VIDEO_PACKET = 8 * 1024 * 1024;
export const STREAM_MAGIC_H264 = 0x68323634;
export const STREAM_MAGIC_HEVC = 0x68657663;

export type H264DisplayQuality = "native" | "1080p" | "720p";

export interface H264DisplaySize {
  width: number;
  height: number;
  /** 显示尺寸相对解码帧的线性比例；native 或已小于目标时为 1。 */
  scale: number;
}

/**
 * Windows iPhone 的画质只在渲染端缩放：短边对齐 1080/720，保持宽高比，
 * 长边向下取偶数，与原生采集 helper 的几何规则一致。解码和 USB 采集仍为原生画面。
 */
export function fitH264DisplaySize(
  width: number,
  height: number,
  quality: H264DisplayQuality = "native",
): H264DisplaySize {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return { width: 0, height: 0, scale: 1 };
  }
  const target = quality === "1080p" ? 1080 : quality === "720p" ? 720 : null;
  if (target === null || Math.min(width, height) <= target) {
    return { width, height, scale: 1 };
  }
  const evenFloor = (value: number): number => Math.max(2, Math.floor(value / 2) * 2);
  const scaled = width >= height
    ? { width: evenFloor((width * target) / height), height: target }
    : { width: target, height: evenFloor((height * target) / width) };
  return { ...scaled, scale: scaled.width / width };
}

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

export function annexBNals(data: Uint8Array): Uint8Array[] {
  const nals: Uint8Array[] = [];
  let nalStart = -1;
  let i = 0;
  while (i < data.length) {
    if (
      i + 2 < data.length &&
      data[i] === 0 &&
      data[i + 1] === 0 &&
      (data[i + 2] === 1 || (i + 3 < data.length && data[i + 2] === 0 && data[i + 3] === 1))
    ) {
      const prefixLen = data[i + 2] === 1 ? 3 : 4;
      if (nalStart >= 0 && i > nalStart) {
        nals.push(data.subarray(nalStart, i));
      }
      nalStart = i + prefixLen;
      i = nalStart;
      continue;
    }
    i += 1;
  }
  if (nalStart >= 0 && nalStart < data.length) {
    nals.push(data.subarray(nalStart));
  }
  return nals;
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

function hevcRbsp(nal: Uint8Array): Uint8Array {
  const out: number[] = [];
  let i = 2;
  while (i < nal.length) {
    if (i + 2 < nal.length && nal[i] === 0 && nal[i + 1] === 0 && nal[i + 2] === 3) {
      out.push(0, 0);
      i += 3;
    } else {
      out.push(nal[i]!);
      i += 1;
    }
  }
  return Uint8Array.from(out);
}

/** ISO/IEC 14496-15 §A.3.3.1 WebCodecs HEVC codec string from Annex-B SPS. */
export function hevcCodec(data: Uint8Array): string | null {
  for (const nal of annexBNals(data)) {
    if (nal.length < 15 || ((nal[0]! >> 1) & 0x3f) !== 33) continue;
    const rb = hevcRbsp(nal);
    if (rb.length < 13) continue;
    let pos = 0;
    const readBits = (count: number): number => {
      let value = 0;
      for (let k = 0; k < count; k += 1) {
        const byteIndex = pos >> 3;
        if (byteIndex >= rb.length) return 0;
        value = value * 2 + ((rb[byteIndex]! >> (7 - (pos & 7))) & 1);
        pos += 1;
      }
      return value;
    };
    readBits(4); // sps_video_parameter_set_id
    readBits(3); // sps_max_sub_layers_minus1
    readBits(1); // sps_temporal_id_nesting_flag
    const profileSpace = readBits(2);
    const tierFlag = readBits(1);
    const profileIdc = readBits(5);
    const pcfHigh = readBits(16);
    const pcfLow = readBits(16);
    const cifBytes: string[] = [];
    for (let b = 0; b < 6; b += 1) {
      cifBytes.push(readBits(8).toString(16).toUpperCase().padStart(2, "0"));
    }
    const levelIdc = readBits(8);

    const pcf = ((pcfHigh << 16) | pcfLow) >>> 0;
    let rev = 0;
    let x = pcf;
    for (let k = 0; k < 32; k += 1) {
      rev = ((rev << 1) | (x & 1)) >>> 0;
      x >>>= 1;
    }
    const psChar = profileSpace > 0 ? ["", "A", "B", "C"][profileSpace] ?? "" : "";
    const tierChar = tierFlag ? "H" : "L";
    let cifHex = cifBytes.join("");
    while (cifHex.length > 2 && cifHex.endsWith("00")) {
      cifHex = cifHex.slice(0, -2);
    }
    return `hev1.${psChar}${profileIdc}.${rev.toString(16).toUpperCase()}.${tierChar}${levelIdc}.${cifHex}`;
  }
  return null;
}

/** Build ISO/IEC 14496-15 §8.3.3.1 HEVCDecoderConfigurationRecord (hvcC) from Annex-B VPS/SPS/PPS. */
export function hevcDecoderConfigurationRecord(data: Uint8Array): Uint8Array | null {
  let vps: Uint8Array | null = null;
  let sps: Uint8Array | null = null;
  let pps: Uint8Array | null = null;
  for (const nal of annexBNals(data)) {
    if (nal.length < 2) continue;
    const nt = (nal[0]! >> 1) & 0x3f;
    if (nt === 32) vps = nal;
    else if (nt === 33) sps = nal;
    else if (nt === 34) pps = nal;
  }
  if (!vps || !sps || !pps) return null;
  const ptl = hevcRbsp(sps).slice(1, 13);
  if (ptl.length !== 12) return null;
  const out: number[] = [
    1,
    ptl[0]!,
    ptl[1]!, ptl[2]!, ptl[3]!, ptl[4]!,
    ptl[5]!, ptl[6]!, ptl[7]!, ptl[8]!, ptl[9]!, ptl[10]!,
    ptl[11]!,
    0xf0, 0x00,
    0xfc,
    0xfd,
    0xf8,
    0xf8,
    0x00, 0x00,
    (1 << 3) | 0x03,
    3,
  ];
  for (const [nalType, nal] of [
    [32, vps],
    [33, sps],
    [34, pps],
  ] as const) {
    out.push(nalType, 0x00, 0x01, (nal.length >> 8) & 0xff, nal.length & 0xff);
    for (let i = 0; i < nal.length; i += 1) out.push(nal[i]!);
  }
  return Uint8Array.from(out);
}

/** Convert Annex-B NAL units into 4-byte BE length-prefixed hvcC sample format. */
export function annexBToLengthPrefixed(data: Uint8Array): Uint8Array {
  const nals = annexBNals(data);
  let total = 0;
  for (const nal of nals) total += 4 + nal.length;
  const result = new Uint8Array(total);
  const view = new DataView(result.buffer);
  let offset = 0;
  for (const nal of nals) {
    view.setUint32(offset, nal.length, false);
    result.set(nal, offset + 4);
    offset += 4 + nal.length;
  }
  return result;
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
  quality: H264DisplayQuality = "native",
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
  let lastDisplaySignature = "";
  let previousDecoded = 0;
  let previousDisplayed = 0;
  let previousAt = performance.now();
  const context = canvas.getContext("2d", { alpha: false, desynchronized: true });
  if (context) {
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
  }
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
        const display = fitH264DisplaySize(frame.displayWidth, frame.displayHeight, quality);
        if (display.width <= 0 || display.height <= 0) return;
        if (canvas.width !== display.width || canvas.height !== display.height) {
          canvas.width = display.width;
          canvas.height = display.height;
          // 修改 canvas 尺寸会重置 2D context 状态，重新应用高质量缩放。
          context.imageSmoothingEnabled = true;
          context.imageSmoothingQuality = "high";
        }
        context.drawImage(frame, 0, 0, display.width, display.height);
        const signature = `${quality}:${frame.displayWidth}x${frame.displayHeight}:${display.width}x${display.height}`;
        if (signature !== lastDisplaySignature) {
          lastDisplaySignature = signature;
          canvas.dataset.sourceWidth = String(frame.displayWidth);
          canvas.dataset.sourceHeight = String(frame.displayHeight);
          canvas.dataset.displayWidth = String(display.width);
          canvas.dataset.displayHeight = String(display.height);
          canvas.dataset.displayScale = display.scale.toFixed(4);
          console.info(
            "mirror.display quality=" + quality
            + " decoded=" + frame.displayWidth + "x" + frame.displayHeight
            + " display=" + display.width + "x" + display.height
            + " displayScale=" + display.scale.toFixed(4),
          );
        }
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
          // 后台也要继续解码：投屏窗口失焦/被遮挡时用户要求画面继续推进，
          // 不能按 document.hidden 丢帧，否则窗口回到前台会停在最后一帧。
          if (disposed) { frame.close(); return; }
          decoded += 1;
          if (pending) { pending.close(); dropped += 1; }
          pending = frame;
          if (!raf) raf = requestAnimationFrame(paint);
        },
        error: () => {
          console.warn("mirror.decoder decode_error=1");
          if (!disposed) callbacks.error("视频解码失败，请重新连接或切换画质。");
        },
      });
      const response = await fetch(url, { signal: abort.signal, cache: "no-store" });
      if (!response.ok || !response.body) throw new Error("无法接收投屏画面，请重新连接。");
      const bytes = new StreamBytes(response.body.getReader());
      const initial = await bytes.read(12);
      const magic = new DataView(initial.buffer, initial.byteOffset, initial.byteLength).getUint32(0);
      if (magic !== STREAM_MAGIC_H264 && magic !== STREAM_MAGIC_HEVC) {
        throw new Error("投屏视频格式不正确。");
      }
      const isHevc = magic === STREAM_MAGIC_HEVC;
      console.info("mirror.decoder stream=" + (isHevc ? "hevc" : "h264"));
      let codec: string | null = null;
      let useLengthPrefixed = false;
      while (!disposed) {
        const header = packetHeader(await bytes.read(12));
        const data = await bytes.read(header.size);
        if (disposed) break;
        packets += 1;
        receivedBytes += header.size;
        // 后台继续解码（见上方 output 注释）：以前这里按 document.hidden 重置
        // 解码器并等待关键帧，窗口回到前台会有一段时间停在旧画面。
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
          if (!isHevc) {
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
              useLengthPrefixed = false;
              console.info("mirror.decoder configured codec=" + nextCodec + " mode=annexb hw=" + (config.hardwareAcceleration ?? "auto"));
            }
          } else {
            const nextCodec = hevcCodec(data);
            if (!nextCodec) throw new Error("投屏视频缺少 HEVC 解码配置。");
            if (nextCodec !== codec || decoder.state !== "configured") {
              const hvcc = hevcDecoderConfigurationRecord(data);
              const candidates: Array<{ config: VideoDecoderConfig; lengthPrefixed: boolean }> = [];
              if (hvcc) {
                candidates.push(
                  { config: { codec: nextCodec, description: hvcc, optimizeForLatency: true, hardwareAcceleration: "prefer-hardware" }, lengthPrefixed: true },
                  { config: { codec: nextCodec, description: hvcc, optimizeForLatency: true }, lengthPrefixed: true },
                );
              }
              candidates.push(
                { config: { codec: nextCodec, optimizeForLatency: true, hardwareAcceleration: "prefer-hardware" }, lengthPrefixed: false },
                { config: { codec: nextCodec, optimizeForLatency: true }, lengthPrefixed: false },
              );
              let chosen: { config: VideoDecoderConfig; lengthPrefixed: boolean } | null = null;
              for (const candidate of candidates) {
                try {
                  if ((await VideoDecoder.isConfigSupported(candidate.config)).supported) {
                    chosen = candidate;
                    break;
                  }
                } catch {
                  /* 尝试下一候选解码配置。 */
                }
              }
              if (!chosen) {
                console.warn("mirror.decoder unsupported codec=" + nextCodec);
                throw new Error("当前电脑显卡或系统不支持 HEVC 视频解码，请更新显卡驱动或安装系统 HEVC 视频扩展后重试。");
              }
              if (disposed) break;
              decoder.configure(chosen.config);
              codec = nextCodec;
              useLengthPrefixed = chosen.lengthPrefixed;
              console.info(
                "mirror.decoder configured codec=" + nextCodec +
                  " mode=" + (useLengthPrefixed ? "hvcc" : "annexb") +
                  " hw=" + (chosen.config.hardwareAcceleration ?? "auto"),
              );
            }
          }
          needsKey = false;
        }
        const chunkData = useLengthPrefixed ? annexBToLengthPrefixed(data) : data;
        decoder.decode(new EncodedVideoChunk({ type: header.key ? "key" : "delta", timestamp: header.timestamp, data: chunkData }));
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
