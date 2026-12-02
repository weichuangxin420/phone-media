/**
 * 投屏音频的纯函数单测（node --test，无额外依赖）。
 * 覆盖 16 字节流头校验与 s16le 交织数据拆分；Web Audio 播放本身在真实设备上验证。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  AUDIO_HEADER_BYTES,
  deinterleavePcm,
  parsePcmHeader,
} from "../src/renderer/mirror/audio.ts";

function header(options: {
  magic?: string;
  version?: number;
  format?: number;
  sampleRate?: number;
  channels?: number;
} = {}): Uint8Array {
  const bytes = new Uint8Array(AUDIO_HEADER_BYTES);
  const view = new DataView(bytes.buffer);
  const magic = options.magic ?? "PMDA";
  for (let i = 0; i < 4; i += 1) view.setUint8(i, magic.charCodeAt(i));
  view.setUint16(4, options.version ?? 1, false);
  view.setUint16(6, options.format ?? 1, false);
  view.setUint32(8, options.sampleRate ?? 48000, false);
  view.setUint32(12, options.channels ?? 2, false);
  return bytes;
}

test("流头解析：合法 48kHz 双声道", () => {
  assert.deepEqual(parsePcmHeader(header()), { sampleRate: 48000, channels: 2 });
});

test("流头解析：拒绝坏 magic / 版本 / 格式 / 采样率 / 声道 / 长度不足", () => {
  assert.equal(parsePcmHeader(header({ magic: "PMAx" })), null);
  assert.equal(parsePcmHeader(header({ version: 2 })), null);
  assert.equal(parsePcmHeader(header({ format: 2 })), null);
  assert.equal(parsePcmHeader(header({ sampleRate: 4000 })), null);
  assert.equal(parsePcmHeader(header({ sampleRate: 200000 })), null);
  assert.equal(parsePcmHeader(header({ channels: 0 })), null);
  assert.equal(parsePcmHeader(header({ channels: 3 })), null);
  assert.equal(parsePcmHeader(new Uint8Array(AUDIO_HEADER_BYTES - 1)), null);
});

function pcm(samples: number[]): Uint8Array {
  const bytes = new Uint8Array(samples.length * 2);
  const view = new DataView(bytes.buffer);
  samples.forEach((sample, index) => view.setInt16(index * 2, sample, true));
  return bytes;
}

test("交织拆分：双声道左右分开并归一化到 -1..1", () => {
  const channels = deinterleavePcm(pcm([16384, -16384, 0, 8192]), 2);
  assert.equal(channels.length, 2);
  assert.equal(channels[0]!.length, 2);
  assert.equal(channels[0]![0], 0.5);
  assert.equal(channels[0]![1], 0);
  assert.equal(channels[1]![0], -0.5);
  assert.equal(channels[1]![1], 0.25);
});

test("交织拆分：单声道直接映射", () => {
  const channels = deinterleavePcm(pcm([32767, -32768]), 1);
  assert.equal(channels.length, 1);
  assert.ok(Math.abs(channels[0]![0]! - 1) < 0.001);
  assert.equal(channels[0]![1], -1);
});

test("交织拆分：尾部不足一帧的字节被忽略", () => {
  const bytes = new Uint8Array(5);
  const view = new DataView(bytes.buffer);
  view.setInt16(0, 100, true);
  view.setInt16(2, 200, true);
  const channels = deinterleavePcm(bytes, 2);
  assert.equal(channels[0]!.length, 1);
  assert.equal(channels[0]![0], 100 / 32768);
  assert.equal(channels[1]![0], 200 / 32768);
});
