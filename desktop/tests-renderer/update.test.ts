/**
 * 桌面端更新共享规则单测：URL 形状、版本比较、清单校验与安装包约束。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  UPDATE_ASSET_MAX_BYTES,
  UPDATE_LATEST_PATH,
  UPDATE_RELEASE_NOTES_MAX_CHARS,
  buildUpdateLatestUrl,
  compareVersions,
  isNewerVersion,
  parseUpdateManifest,
  updateArchForNode,
  updatePlatformForNode,
} from "../src/shared/update.ts";

const ORIGIN = "https://updates.example.com";
const SHA = "a".repeat(64);

function validManifest(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema: 1,
    channel: "stable",
    latestVersion: "0.2.0",
    publishedAt: "2026-11-10T08:00:00Z",
    releaseNotes: "修复若干问题。",
    asset: {
      url: "https://updates.example.com/Phone-Media-0.2.0.dmg",
      kind: "dmg",
      platform: "macos",
      arch: "arm64",
      size: 1024,
      sha256: SHA,
    },
    ...overrides,
  };
}

const EXPECTED = {
  platform: "macos" as const,
  arch: "arm64" as const,
  currentVersion: "0.1.0",
};

test("更新地址只带平台、架构、当前版本与稳定通道", () => {
  const url = new URL(buildUpdateLatestUrl(ORIGIN, "macos", "arm64", "0.1.0"));
  assert.equal(url.href.split("?")[0], ORIGIN + UPDATE_LATEST_PATH);
  assert.equal(url.searchParams.get("platform"), "macos");
  assert.equal(url.searchParams.get("arch"), "arm64");
  assert.equal(url.searchParams.get("currentVersion"), "0.1.0");
  assert.equal(url.searchParams.get("channel"), "stable");
});

test("平台与架构映射只接受 macOS/Windows 和 arm64/x64", () => {
  assert.equal(updatePlatformForNode("darwin"), "macos");
  assert.equal(updatePlatformForNode("win32"), "windows");
  assert.equal(updatePlatformForNode("linux"), null);
  assert.equal(updateArchForNode("arm64"), "arm64");
  assert.equal(updateArchForNode("x64"), "x64");
  assert.equal(updateArchForNode("ia32"), null);
});

test("版本比较按数值而非字符串排序", () => {
  assert.equal(compareVersions("0.10.0", "0.9.9"), 1);
  assert.equal(compareVersions("1.0.0", "1.0.0"), 0);
  assert.equal(compareVersions("0.1.0", "0.2.0"), -1);
  assert.equal(isNewerVersion("0.2.0", "0.1.0"), true);
  assert.equal(isNewerVersion("0.1.0", "0.1.0"), false);
  assert.equal(isNewerVersion("bad", "0.1.0"), false);
  assert.throws(() => compareVersions("01.0.0", "0.1.0"), /X.Y.Z/);
});

test("合法清单被规范化，SHA-256 转为小写", () => {
  const parsed = parseUpdateManifest(
    validManifest({ asset: { ...validManifest().asset as object, sha256: SHA.toUpperCase() } }),
    EXPECTED,
  );
  assert.equal(parsed.latestVersion, "0.2.0");
  assert.equal(parsed.asset?.sha256, SHA);
  assert.equal(parsed.asset?.kind, "dmg");
  assert.equal(parsed.asset?.url, "https://updates.example.com/Phone-Media-0.2.0.dmg");
});

test("没有更新时允许 asset 为 null，保留最新版本号", () => {
  const parsed = parseUpdateManifest(validManifest({ latestVersion: "0.1.0", asset: null }), EXPECTED);
  assert.equal(parsed.latestVersion, "0.1.0");
  assert.equal(parsed.asset, null);
});

test("发现更新但缺少安装包时拒绝", () => {
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: null }), EXPECTED),
    /缺少可下载的安装包/,
  );
});

test("清单版本、通道和版本号格式必须匹配", () => {
  assert.throws(() => parseUpdateManifest(validManifest({ schema: 2 }), EXPECTED), /不支持的清单版本/);
  assert.throws(() => parseUpdateManifest(validManifest({ channel: "beta" }), EXPECTED), /发布通道/);
  assert.throws(() => parseUpdateManifest(validManifest({ latestVersion: "0.2" }), EXPECTED), /版本号格式/);
  assert.throws(() => parseUpdateManifest(validManifest({ latestVersion: "00.2.0" }), EXPECTED), /版本号格式/);
  assert.throws(() => parseUpdateManifest(validManifest(), { ...EXPECTED, currentVersion: "dev" }), /当前客户端版本号/);
});

test("发布时间与更新说明有界且必须是字符串", () => {
  assert.throws(() => parseUpdateManifest(validManifest({ publishedAt: "not-a-date" }), EXPECTED), /发布时间/);
  assert.throws(() => parseUpdateManifest(validManifest({ releaseNotes: 42 }), EXPECTED), /更新说明/);
  assert.throws(
    () => parseUpdateManifest(validManifest({ releaseNotes: "x".repeat(UPDATE_RELEASE_NOTES_MAX_CHARS + 1) }), EXPECTED),
    /更新说明/,
  );
});

test("安装包地址只允许 http/https，且不能带账号密码", () => {
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...validManifest().asset as object, url: "ftp://example.com/a.dmg" } }), EXPECTED),
    /只支持 http 或 https/,
  );
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...validManifest().asset as object, url: "https://user:pass@example.com/a.dmg" } }), EXPECTED),
    /账号或密码/,
  );
});

test("安装包大小必须是 1 到 1 GiB 的安全整数", () => {
  const base = validManifest().asset as Record<string, unknown>;
  for (const size of [0, -1, 1.5, UPDATE_ASSET_MAX_BYTES + 1]) {
    assert.throws(
      () => parseUpdateManifest(validManifest({ asset: { ...base, size } }), EXPECTED),
      /安装包大小/,
    );
  }
});

test("SHA-256 必须是 64 位十六进制", () => {
  const base = validManifest().asset as Record<string, unknown>;
  for (const sha256 of ["", "abc", "g".repeat(64), "a".repeat(63)]) {
    assert.throws(
      () => parseUpdateManifest(validManifest({ asset: { ...base, sha256 } }), EXPECTED),
      /校验值/,
    );
  }
});

test("安装包 kind、平台、架构必须与当前客户端一致", () => {
  const base = validManifest().asset as Record<string, unknown>;
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...base, kind: "exe" } }), EXPECTED),
    /类型与当前平台不匹配/,
  );
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...base, platform: "windows" } }), EXPECTED),
    /平台与当前平台不匹配/,
  );
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...base, arch: "x64" } }), EXPECTED),
    /架构与当前系统不匹配/,
  );
});

test("Windows 清单接受 exe/msi，拒绝 dmg", () => {
  const windowsExpected = { platform: "windows" as const, arch: "x64" as const, currentVersion: "0.1.0" };
  const base = {
    ...validManifest().asset as Record<string, unknown>,
    kind: "exe",
    platform: "windows",
    arch: "x64",
    url: "https://updates.example.com/Phone-Media-Setup.exe",
  };
  const parsed = parseUpdateManifest(validManifest({ asset: base }), windowsExpected);
  assert.equal(parsed.asset?.kind, "exe");
  assert.throws(
    () => parseUpdateManifest(validManifest({ asset: { ...base, kind: "dmg" } }), windowsExpected),
    /类型与当前平台不匹配/,
  );
});

test("清单不是对象或安装包不是对象时拒绝", () => {
  assert.throws(() => parseUpdateManifest(null, EXPECTED), /数据格式/);
  assert.throws(() => parseUpdateManifest([], EXPECTED), /数据格式/);
  assert.throws(() => parseUpdateManifest(validManifest({ asset: "x" }), EXPECTED), /安装包格式/);
});
