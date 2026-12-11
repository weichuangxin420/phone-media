import assert from "node:assert/strict";
import test from "node:test";
import {
  annexBToLengthPrefixed,
  avcCodec,
  fitH264DisplaySize,
  hevcCodec,
  hevcDecoderConfigurationRecord,
  MAX_VIDEO_PACKET,
  packetHeader,
  playH264,
  STREAM_MAGIC_HEVC,
} from "../src/renderer/mirror/h264.ts";

const TEST_HEVC_VPS = Uint8Array.from([0x40, 0x01, 0x0c, 0x01, 0xff, 0xff]);
const TEST_HEVC_SPS = Uint8Array.from([
  0x42, 0x01, 0x01,
  0x01, 0x60, 0x00, 0x00, 0x03, 0x00, 0xb0, 0x00, 0x00, 0x03, 0x00, 0x00, 0x03, 0x00, 0x96,
  0xa0, 0x02, 0x80, 0x80,
]);
const TEST_HEVC_PPS = Uint8Array.from([0x44, 0x01, 0xc1, 0x73, 0xd1, 0x89]);

test("Windows iPhone 画质只在渲染端按短边缩放并保持宽高比", () => {
  assert.deepEqual(fitH264DisplaySize(1206, 2622, "720p"), { width: 720, height: 1564, scale: 720 / 1206 });
  assert.deepEqual(fitH264DisplaySize(1206, 2622, "1080p"), { width: 1080, height: 2348, scale: 1080 / 1206 });
  assert.deepEqual(fitH264DisplaySize(2622, 1206, "720p"), { width: 1564, height: 720, scale: 1564 / 2622 });
  assert.deepEqual(fitH264DisplaySize(2622, 1206, "1080p"), { width: 2348, height: 1080, scale: 2348 / 2622 });
  assert.deepEqual(fitH264DisplaySize(1206, 2622, "native"), { width: 1206, height: 2622, scale: 1 });
  assert.deepEqual(fitH264DisplaySize(640, 1136, "1080p"), { width: 640, height: 1136, scale: 1 });
  assert.deepEqual(fitH264DisplaySize(0, 2622, "720p"), { width: 0, height: 0, scale: 1 });
});
const TEST_HEVC_IDR = Uint8Array.from([0x26, 0x01, 0xaf, 0x12, 0x34]);

function concatAnnexB(...nals: Uint8Array[]): Uint8Array {
  const parts: number[] = [];
  for (const nal of nals) {
    parts.push(0, 0, 0, 1, ...nal);
  }
  return Uint8Array.from(parts);
}

test("Annex-B SPS selects the real AVC profile instead of a fixed baseline profile", () => {
  assert.equal(avcCodec(Uint8Array.from([0, 0, 0, 1, 0x67, 0x64, 0, 0x33, 0xac])), "avc1.640033");
  assert.equal(avcCodec(Uint8Array.from([0, 0, 1, 0x67, 0x42, 0, 0x1f, 0xac])), "avc1.42001f");
  assert.equal(avcCodec(Uint8Array.from([0, 0, 0, 1, 0x65, 0, 0, 0])), null);
});

test("packet flags are separated from microsecond timestamps", () => {
  const bytes = new Uint8Array(12);
  const view = new DataView(bytes.buffer);
  view.setBigUint64(0, (1n << 62n) | 123456789012n);
  view.setUint32(8, 1234);
  assert.deepEqual(packetHeader(bytes), { key: true, timestamp: 123456789012, size: 1234 });
});

test("malformed video lengths and unsafe timestamps are rejected before allocation", () => {
  const bytes = new Uint8Array(12);
  const view = new DataView(bytes.buffer);
  assert.throws(() => packetHeader(bytes));
  view.setUint32(8, MAX_VIDEO_PACKET + 1);
  assert.throws(() => packetHeader(bytes));
  view.setUint32(8, 10);
  view.setBigUint64(0, (1n << 61n));
  assert.throws(() => packetHeader(bytes));
});

test("a burst of GOP packets waits for decoder capacity instead of resetting every six frames", async () => {
  const names = ["window", "document", "VideoDecoder", "EncodedVideoChunk", "fetch", "requestAnimationFrame", "cancelAnimationFrame"];
  const originals = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  let delivered = 0, closed = 0, resets = 0, painted = 0;
  let controller: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value; } });
  class Decoder extends EventTarget {
    static async isConfigSupported() { return { supported: true }; }
    state = "unconfigured";
    decodeQueueSize = 0;
    private output: (frame: unknown) => void;
    constructor(options: { output: (frame: unknown) => void }) { super(); this.output = options.output; }
    configure() { this.state = "configured"; }
    decode() {
      this.decodeQueueSize++;
      setTimeout(() => {
        if (this.state === "closed") return;
        this.decodeQueueSize--;
        delivered++;
        this.output({ displayWidth: 1200, displayHeight: 2664, close: () => { closed++; } });
        this.dispatchEvent(new Event("dequeue"));
      }, 4);
    }
    reset() { resets++; this.decodeQueueSize = 0; this.state = "unconfigured"; }
    close() { this.state = "closed"; }
  }
  const canvas = { width: 0, height: 0, dataset: {}, getContext: () => ({ drawImage: () => { painted++; } }) };
  let stop = () => {};
  const errors: string[] = [];
  try {
    Object.assign(globalThis, {
      window: { setInterval, clearInterval, setTimeout, clearTimeout },
      document: { hidden: false }, VideoDecoder: Decoder,
      EncodedVideoChunk: class { constructor(_options: unknown) {} },
      fetch: async () => new Response(stream),
      requestAnimationFrame: (callback: () => void) => setTimeout(callback, 5),
      cancelAnimationFrame: clearTimeout,
    });
    const initial = Buffer.alloc(12); initial.writeUInt32BE(0x68323634);
    const packets = [initial];
    for (let index = 0; index < 12; index++) {
      const data = index === 0 ? Buffer.from([0, 0, 0, 1, 0x67, 0x64, 0, 0x33, 0xac]) : Buffer.from([0, 0, 1, 0x41]);
      const header = Buffer.alloc(12);
      header.writeBigUInt64BE(BigInt(index * 16667) | (index === 0 ? 1n << 62n : 0n));
      header.writeUInt32BE(data.length, 8);
      packets.push(header, data);
    }
    controller!.enqueue(Buffer.concat(packets));
    stop = playH264(canvas as unknown as HTMLCanvasElement, "http://127.0.0.1/test", { ready() {}, error: (message) => errors.push(message), stats() {} });
    for (let tries = 0; tries < 100 && delivered < 12; tries++) await new Promise((resolve) => setTimeout(resolve, 5));
    await new Promise((resolve) => setTimeout(resolve, 10));
    stop();
    controller!.close();
    assert.equal(delivered, 12);
    assert.equal(resets, 0);
    assert.equal(closed, 12);
    assert.ok(painted > 0);
    assert.deepEqual(errors, []);
  } finally {
    stop();
    for (const name of names) {
      const descriptor = originals.get(name);
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  }
});

test("HEVC SPS with emulation-prevention bytes produces ISO 14496-15 codec string and hvcC record", () => {
  const sample = concatAnnexB(TEST_HEVC_VPS, TEST_HEVC_SPS, TEST_HEVC_PPS, TEST_HEVC_IDR);
  assert.equal(hevcCodec(sample), "hev1.1.6.L150.B0");
  const hvcc = hevcDecoderConfigurationRecord(sample);
  assert.ok(hvcc !== null);
  assert.equal(hvcc[0], 1);
  assert.equal(hvcc[1], 0x01);
  assert.equal(hvcc[12], 150);
  assert.equal(hvcc[21] & 0x03, 3); // 4-byte length prefix
  assert.equal(hvcc[22], 3); // VPS, SPS, PPS arrays

  const lp = annexBToLengthPrefixed(concatAnnexB(TEST_HEVC_VPS, TEST_HEVC_IDR));
  const view = new DataView(lp.buffer, lp.byteOffset, lp.byteLength);
  assert.equal(view.getUint32(0, false), TEST_HEVC_VPS.length);
  assert.equal(view.getUint32(4 + TEST_HEVC_VPS.length, false), TEST_HEVC_IDR.length);
});

test("playH264 decodes Windows CoreDevice HEVC stream using hvcC description and 4-byte length prefixes", async () => {
  const names = ["window", "document", "VideoDecoder", "EncodedVideoChunk", "fetch", "requestAnimationFrame", "cancelAnimationFrame"];
  const originals = new Map(names.map((name) => [name, Object.getOwnPropertyDescriptor(globalThis, name)]));
  let delivered = 0;
  let configuredWith: VideoDecoderConfig | null = null;
  const decodedChunks: Array<{ type: string; data: Uint8Array }> = [];
  let controller: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(value) { controller = value; } });
  class HevcDecoder extends EventTarget {
    static async isConfigSupported(config: VideoDecoderConfig) {
      return { supported: Boolean(config.codec.startsWith("hev1.") && config.description) };
    }
    state = "unconfigured";
    decodeQueueSize = 0;
    private output: (frame: unknown) => void;
    constructor(options: { output: (frame: unknown) => void }) { super(); this.output = options.output; }
    configure(config: VideoDecoderConfig) {
      configuredWith = config;
      this.state = "configured";
    }
    decode(chunk: { type: string; data: Uint8Array }) {
      decodedChunks.push(chunk);
      delivered++;
      this.output({ displayWidth: 1180, displayHeight: 2556, close() {} });
    }
    reset() { this.state = "unconfigured"; }
    close() { this.state = "closed"; }
  }
  const canvas = { width: 0, height: 0, dataset: {}, getContext: () => ({ drawImage() {} }) };
  let stop = () => {};
  const errors: string[] = [];
  try {
    Object.assign(globalThis, {
      window: { setInterval, clearInterval, setTimeout, clearTimeout },
      document: { hidden: false },
      VideoDecoder: HevcDecoder,
      EncodedVideoChunk: class {
        type: string;
        timestamp: number;
        data: Uint8Array;
        constructor(options: { type: string; timestamp: number; data: Uint8Array }) {
          this.type = options.type;
          this.timestamp = options.timestamp;
          this.data = options.data;
        }
      },
      fetch: async () => new Response(stream),
      requestAnimationFrame: (callback: () => void) => setTimeout(callback, 2),
      cancelAnimationFrame: clearTimeout,
    });
    const initial = Buffer.alloc(12);
    initial.writeUInt32BE(STREAM_MAGIC_HEVC, 0);
    initial.writeUInt32BE(1180, 4);
    initial.writeUInt32BE(2556, 8);
    const keyPayload = Buffer.from(concatAnnexB(TEST_HEVC_VPS, TEST_HEVC_SPS, TEST_HEVC_PPS, TEST_HEVC_IDR));
    const keyHeader = Buffer.alloc(12);
    keyHeader.writeBigUint64BE(1n << 62n, 0);
    keyHeader.writeUInt32BE(keyPayload.length, 8);
    const deltaPayload = Buffer.from([0, 0, 0, 1, 0x02, 0x01, 0x99]);
    const deltaHeader = Buffer.alloc(12);
    deltaHeader.writeBigUint64BE(16667n, 0);
    deltaHeader.writeUInt32BE(deltaPayload.length, 8);
    controller!.enqueue(Buffer.concat([initial, keyHeader, keyPayload, deltaHeader, deltaPayload]));
    stop = playH264(canvas as unknown as HTMLCanvasElement, "http://127.0.0.1/hevc", {
      ready() {},
      error: (msg) => errors.push(msg),
      stats() {},
    });
    for (let tries = 0; tries < 60 && delivered < 2; tries++) await new Promise((resolve) => setTimeout(resolve, 5));
    stop();
    controller!.close();
    assert.equal(delivered, 2);
    assert.deepEqual(errors, []);
    assert.equal(configuredWith?.codec, "hev1.1.6.L150.B0");
    assert.ok(configuredWith?.description instanceof Uint8Array);
    // Delta chunk should be converted from Annex-B (00 00 00 01 + 3 bytes) to 4-byte length prefix (00 00 00 03 + 3 bytes).
    assert.deepEqual(Array.from(decodedChunks[1]!.data), [0, 0, 0, 3, 0x02, 0x01, 0x99]);
  } finally {
    stop();
    for (const name of names) {
      const descriptor = originals.get(name);
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else Reflect.deleteProperty(globalThis, name);
    }
  }
});
