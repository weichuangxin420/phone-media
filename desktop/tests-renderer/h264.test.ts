import assert from "node:assert/strict";
import test from "node:test";
import { avcCodec, packetHeader, MAX_VIDEO_PACKET, playH264 } from "../src/renderer/mirror/h264.ts";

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
