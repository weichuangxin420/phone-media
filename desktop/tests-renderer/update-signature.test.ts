/**
 * 更新清单签名单测：规范化 JSON 的字节稳定性、验签通过、篡改必被拒绝。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { generateKeyPairSync, sign as signPayload } from "node:crypto";
import {
  UPDATE_MANIFEST_SIGNATURE_FIELD,
  canonicalManifestJson,
  verifyUpdateManifestSignature,
} from "../src/electron/update-signature.ts";

const { publicKey, privateKey } = generateKeyPairSync("ed25519");
const PUBLIC_PEM = publicKey.export({ type: "spki", format: "pem" }).toString();

function manifest(): Record<string, unknown> {
  return {
    schema: 1,
    channel: "stable",
    latestVersion: "0.2.0",
    publishedAt: "2026-11-10T08:00:00Z",
    releaseNotes: "修复若干问题。",
    asset: {
      url: "http://updates.example.com/Phone-Media-0.2.0.dmg",
      kind: "dmg",
      platform: "macos",
      arch: "arm64",
      size: 1024,
      sha256: "a".repeat(64),
    },
  };
}

function signed(payload: Record<string, unknown>): Record<string, unknown> {
  const signature = signPayload(
    null,
    Buffer.from(canonicalManifestJson(payload), "utf8"),
    privateKey,
  ).toString("base64");
  return { ...payload, [UPDATE_MANIFEST_SIGNATURE_FIELD]: signature };
}

test("规范化 JSON 递归排序 key 且不含空白", () => {
  const text = canonicalManifestJson({ b: 1, a: { d: [3, 1], c: "x" } });
  assert.equal(text, '{"a":{"c":"x","d":[3,1]},"b":1}');
  assert.equal(text.includes(" "), false);
  // 同一对象换一个 key 插入顺序，字节必须完全一致。
  assert.equal(
    canonicalManifestJson({ a: { c: "x", d: [3, 1] }, b: 1 }),
    text,
  );
});

test("规范化 JSON 保留数组顺序并拒绝非 JSON 值", () => {
  assert.equal(canonicalManifestJson([2, 1]), "[2,1]");
  assert.throws(() => canonicalManifestJson({ a: undefined }), /未定义字段/u);
  assert.throws(() => canonicalManifestJson({ a: Number.NaN }), /无效数字/u);
  assert.throws(() => canonicalManifestJson({ a: () => 1 }), /不支持的数据类型/u);
});

test("签名清单可以通过校验，返回结果不含 signature 字段", () => {
  const payload = signed(manifest());
  const verified = verifyUpdateManifestSignature(payload, { publicKeyPem: PUBLIC_PEM });
  assert.equal(UPDATE_MANIFEST_SIGNATURE_FIELD in verified, false);
  assert.equal(verified.latestVersion, "0.2.0");
  assert.deepEqual(verified.asset, manifest().asset);
});

test("字段顺序与签名无关：服务端重排 key 后仍验签通过", () => {
  const payload = signed(manifest());
  const reordered: Record<string, unknown> = {
    asset: payload.asset,
    releaseNotes: payload.releaseNotes,
    publishedAt: payload.publishedAt,
    latestVersion: payload.latestVersion,
    channel: payload.channel,
    schema: payload.schema,
    [UPDATE_MANIFEST_SIGNATURE_FIELD]: payload[UPDATE_MANIFEST_SIGNATURE_FIELD],
  };
  assert.doesNotThrow(() => verifyUpdateManifestSignature(reordered, { publicKeyPem: PUBLIC_PEM }));
});

test("篡改版本号、下载地址、大小或哈希都会验签失败", () => {
  const mutations: Array<(payload: Record<string, unknown>) => void> = [
    (payload) => { payload.latestVersion = "9.9.9"; },
    (payload) => { (payload.asset as Record<string, unknown>).url = "http://evil.example.com/x.dmg"; },
    (payload) => { (payload.asset as Record<string, unknown>).size = 2048; },
    (payload) => { (payload.asset as Record<string, unknown>).sha256 = "b".repeat(64); },
  ];
  for (const mutate of mutations) {
    const payload = signed(manifest());
    mutate(payload);
    assert.throws(
      () => verifyUpdateManifestSignature(payload, { publicKeyPem: PUBLIC_PEM }),
      /签名无效/u,
    );
  }
});

test("缺少签名默认拒绝，只有 allowUnsigned 才放行", () => {
  assert.throws(() => verifyUpdateManifestSignature(manifest()), /缺少签名/u);
  const fallback = verifyUpdateManifestSignature(manifest(), { allowUnsigned: true });
  assert.equal(fallback.latestVersion, "0.2.0");
});

test("错误公钥、损坏签名与非对象输入都被拒绝", () => {
  const payload = signed(manifest());
  const { publicKey: otherKey } = generateKeyPairSync("ed25519");
  const otherPem = otherKey.export({ type: "spki", format: "pem" }).toString();
  assert.throws(
    () => verifyUpdateManifestSignature(payload, { publicKeyPem: otherPem }),
    /签名无效/u,
  );
  const broken = { ...payload, [UPDATE_MANIFEST_SIGNATURE_FIELD]: "not-base64!!" };
  assert.throws(() => verifyUpdateManifestSignature(broken, { publicKeyPem: PUBLIC_PEM }), /签名无效/u);
  assert.throws(() => verifyUpdateManifestSignature("{}"), /数据格式/u);
  assert.throws(() => verifyUpdateManifestSignature([manifest()]), /数据格式/u);
});

test("内置公钥是合法的 Ed25519 SPKI PEM", () => {
  assert.match(
    canonicalManifestJson({ ok: true }),
    /^\{"ok":true\}$/u,
  );
  const payload = signed(manifest());
  // 不传 publicKeyPem 时走内置公钥；测试密钥与内置密钥不同，因此必须失败而不是抛解析错误。
  assert.throws(() => verifyUpdateManifestSignature(payload), /签名无效/u);
});
