/**
 * 设置偏好的单元测试（node --test，无额外依赖）。
 * 覆盖默认值、损坏输入、逐字段回退、旧存储迁移、JSON 往返与持久化 key。
 */
import test from "node:test";
import { driverResult } from "../src/shared/iphone-driver.ts";
import assert from "node:assert/strict";
import { DEFAULT_TEXT_API_ORIGIN } from "../src/shared/text-api.ts";
import {
  DEFAULT_PREFERENCES,
  MEDIA_POLL_OPTIONS,
  normalizePreferences,
  parsePreferences,
  preferencesStorageKey,
} from "../src/renderer/settings/preferences.ts";

test("默认偏好：自动刷新、3 秒后备、标准密度、不静音、关闭实验功能、WPD 通道、开启触控板适配、开启 iPhone 投屏控制、截图存相册默认关闭、投屏时隐藏首页", () => {
  assert.deepEqual({ ...DEFAULT_PREFERENCES }, {
    mediaPollIntervalMs: 3000,
    autoMediaRefresh: true,
    gridDensity: "standard",
    muteVideoPreview: false,
    experimentalFeatures: false,
    iphoneChannel: "wpd",
    mirrorQuality: "native",
    mirrorHideHome: true,
    mirrorAudio: false,
    trackpadScroll: true,
    iphoneMirrorControl: true,
    screenshotShortcut: "F3",
    screenshotToGallery: false,
    monitorRecentVisitsMinutes: 10,
    textApiOrigin: DEFAULT_TEXT_API_ORIGIN,
  });
  assert.deepEqual(MEDIA_POLL_OPTIONS, [3000, 5000, 10000]);
});

test("缺失或非对象输入回退默认值", () => {
  for (const value of [null, undefined, 42, "compact", [], [1, 2, 3]]) {
    assert.deepEqual(normalizePreferences(value), { ...DEFAULT_PREFERENCES });
  }
});

test("合法字段全部保留", () => {
  assert.deepEqual(
    normalizePreferences({
      mediaPollIntervalMs: 10000,
      autoMediaRefresh: false,
      gridDensity: "compact",
      muteVideoPreview: true,
      experimentalFeatures: true,
      iphoneChannel: "afc",
      mirrorQuality: "720p",
      mirrorHideHome: false,
      mirrorAudio: true,
      trackpadScroll: false,
      iphoneMirrorControl: true,
      screenshotShortcut: "Ctrl+Shift+S",
      screenshotToGallery: true,
      monitorRecentVisitsMinutes: 35,
      textApiOrigin: "https://api.example.com:8443",
    }),
    {
      mediaPollIntervalMs: 10000,
      autoMediaRefresh: false,
      gridDensity: "compact",
      muteVideoPreview: true,
      experimentalFeatures: true,
      iphoneChannel: "afc",
      mirrorQuality: "720p",
      mirrorHideHome: false,
      mirrorAudio: true,
      trackpadScroll: false,
      iphoneMirrorControl: true,
      screenshotShortcut: "Ctrl+Shift+S",
      screenshotToGallery: true,
      monitorRecentVisitsMinutes: 35,
      textApiOrigin: "https://api.example.com:8443",
    },
  );
});

test("逐字段校验：非法值只回退该字段", () => {
  assert.deepEqual(
    normalizePreferences({
      mediaPollIntervalMs: 4000,
      autoMediaRefresh: "yes",
      gridDensity: "wide",
      muteVideoPreview: "true",
      experimentalFeatures: 1,
    }),
    { ...DEFAULT_PREFERENCES },
  );
  assert.deepEqual(
    normalizePreferences({
      mediaPollIntervalMs: 5000,
      gridDensity: "wide",
      muteVideoPreview: true,
    }),
    {
      mediaPollIntervalMs: 5000,
      autoMediaRefresh: false,
      gridDensity: "standard",
      muteVideoPreview: true,
      experimentalFeatures: false,
      iphoneChannel: "wpd",
      mirrorQuality: "native",
      mirrorHideHome: true,
      mirrorAudio: false,
      trackpadScroll: true,
      iphoneMirrorControl: true,
      screenshotShortcut: "F3",
      screenshotToGallery: false,
      monitorRecentVisitsMinutes: 10,
      textApiOrigin: DEFAULT_TEXT_API_ORIGIN,
    },
  );
});

test("最近商详时间范围：缺省 10，只接受 1-60 整数，非法值独立回退且不影响其它字段", () => {
  assert.equal(normalizePreferences({}).monitorRecentVisitsMinutes, 10);
  for (const minutes of [1, 10, 30, 60]) {
    const parsed = parsePreferences(JSON.stringify({ monitorRecentVisitsMinutes: minutes, muteVideoPreview: true }));
    assert.equal(parsed.monitorRecentVisitsMinutes, minutes);
    assert.equal(parsed.muteVideoPreview, true);
  }
  for (const value of [0, 61, -1, 1.5, "30", null, Number.NaN, true, {}, []]) {
    const parsed = normalizePreferences({ monitorRecentVisitsMinutes: value, muteVideoPreview: true });
    assert.equal(parsed.monitorRecentVisitsMinutes, 10);
    assert.equal(parsed.muteVideoPreview, true);
  }
  assert.equal(parsePreferences(JSON.stringify({ trackpadScroll: false })).monitorRecentVisitsMinutes, 10);
});

test("投屏画质：只接受 native/1080p/720p，非法值回退原生", () => {
  for (const value of ["native", "1080p", "720p"]) {
    assert.equal(normalizePreferences({ mirrorQuality: value }).mirrorQuality, value);
  }
  for (const value of ["720", "1080P", "4k", "", null, 1, true, ["720p"]]) {
    assert.equal(normalizePreferences({ mirrorQuality: value }).mirrorQuality, "native");
  }
});

test("投屏隐藏首页：缺省为开，只接受布尔值", () => {
  assert.equal(normalizePreferences({}).mirrorHideHome, true);
  assert.equal(normalizePreferences({ mirrorHideHome: true }).mirrorHideHome, true);
  assert.equal(normalizePreferences({ mirrorHideHome: false }).mirrorHideHome, false);
  for (const value of ["false", 0, 1, null, [], {}]) {
    assert.equal(normalizePreferences({ mirrorHideHome: value }).mirrorHideHome, true);
  }
  // 存储里显式关闭后，重新解析仍保持关闭。
  assert.equal(parsePreferences(JSON.stringify({ mirrorHideHome: false })).mirrorHideHome, false);
});

test("投屏采集声音：缺省为关，只接受布尔值", () => {
  assert.equal(normalizePreferences({}).mirrorAudio, false);
  assert.equal(normalizePreferences({ mirrorAudio: true }).mirrorAudio, true);
  assert.equal(normalizePreferences({ mirrorAudio: false }).mirrorAudio, false);
  for (const value of ["true", 0, 1, null, [], {}]) {
    assert.equal(normalizePreferences({ mirrorAudio: value }).mirrorAudio, false);
  }
  assert.equal(parsePreferences(JSON.stringify({ mirrorAudio: true })).mirrorAudio, true);
});

test("iPhone 投屏控制：缺省为开，只接受布尔值", () => {
  assert.equal(normalizePreferences({}).iphoneMirrorControl, true);
  assert.equal(normalizePreferences({ iphoneMirrorControl: false }).iphoneMirrorControl, false);
  assert.equal(normalizePreferences({ iphoneMirrorControl: true }).iphoneMirrorControl, true);
  for (const value of ["true", 1, 0, null, [], {}]) {
    assert.equal(normalizePreferences({ iphoneMirrorControl: value }).iphoneMirrorControl, true);
  }
});

test("触控板适配：缺省为开，只接受布尔值", () => {
  assert.equal(normalizePreferences({}).trackpadScroll, true);
  assert.equal(normalizePreferences({ trackpadScroll: false }).trackpadScroll, false);
  assert.equal(normalizePreferences({ trackpadScroll: true }).trackpadScroll, true);
  for (const value of ["false", 0, 1, null, [], {}]) {
    assert.equal(normalizePreferences({ trackpadScroll: value }).trackpadScroll, true);
  }
});

test("截屏快捷键旧数据沿用 F3，显式停用和自定义值可持久化，损坏时独立回退", () => {
  assert.equal(parsePreferences('{"screenshotToGallery":true}').screenshotShortcut, "F3");
  for (const screenshotShortcut of [null, "F8", "Alt+F9", "Shift+Meta+S"]) {
    const parsed = parsePreferences(JSON.stringify({ screenshotShortcut, screenshotToGallery: true }));
    assert.equal(parsed.screenshotShortcut, screenshotShortcut);
    assert.equal(parsed.screenshotToGallery, true);
  }
  for (const value of ["", "F36", "Alt+Ctrl+Q", "Meta+C", "Ctrl+V", "a", "Shift+A", 3, true, {}, ["F3"]]) {
    const parsed = normalizePreferences({ screenshotShortcut: value, screenshotToGallery: true });
    assert.equal(parsed.screenshotShortcut, "F3");
    assert.equal(parsed.screenshotToGallery, true);
  }
});

test("截图存入手机相册：缺省关闭，只接受布尔值，旧数据缺失时回退关闭", () => {
  assert.equal(normalizePreferences({}).screenshotToGallery, false);
  assert.equal(normalizePreferences({ screenshotToGallery: true }).screenshotToGallery, true);
  assert.equal(normalizePreferences({ screenshotToGallery: false }).screenshotToGallery, false);
  for (const value of ["true", 0, 1, null, [], {}]) {
    assert.equal(normalizePreferences({ screenshotToGallery: value }).screenshotToGallery, false);
  }
  // 只有其它旧字段的存储：必须回退为关闭。
  assert.equal(parsePreferences(JSON.stringify({ trackpadScroll: false })).screenshotToGallery, false);
  assert.equal(parsePreferences(JSON.stringify({ screenshotToGallery: true })).screenshotToGallery, true);
});

test("iPhone 连接通道：只接受 wpd/afc，非法值回退 wpd", () => {
  assert.equal(normalizePreferences({ iphoneChannel: "afc" }).iphoneChannel, "afc");
  assert.equal(normalizePreferences({ iphoneChannel: "wpd" }).iphoneChannel, "wpd");
  for (const value of ["AFC", "auto", "", null, 1, true, ["wpd"]]) {
    assert.equal(normalizePreferences({ iphoneChannel: value }).iphoneChannel, "wpd");
  }
});

test("旧默认域名迁移到新域名，自定义域名保留", () => {
  assert.equal(
    normalizePreferences({
      textApiOrigin: "http://hanshousang-charles_goods_data.test.net",
    }).textApiOrigin,
    DEFAULT_TEXT_API_ORIGIN,
  );
  assert.equal(
    parsePreferences(
      JSON.stringify({ textApiOrigin: "http://hanshousang-charles_goods_data.test.net/" }),
    ).textApiOrigin,
    DEFAULT_TEXT_API_ORIGIN,
  );
  assert.equal(
    normalizePreferences({ textApiOrigin: "https://api.example.com:8443/" }).textApiOrigin,
    "https://api.example.com:8443",
  );
});

test("旧存储迁移：旧默认 3 秒变自动，显式 5/10 秒保持手动", () => {
  assert.equal(normalizePreferences({ mediaPollIntervalMs: 3000 }).autoMediaRefresh, true);
  assert.equal(normalizePreferences({ mediaPollIntervalMs: 5000 }).autoMediaRefresh, false);
  assert.equal(normalizePreferences({ mediaPollIntervalMs: 10000 }).autoMediaRefresh, false);
});

test("显式自动/手动标记优先于旧默认迁移", () => {
  assert.equal(
    normalizePreferences({ mediaPollIntervalMs: 3000, autoMediaRefresh: false })
      .autoMediaRefresh,
    false,
  );
  assert.equal(
    normalizePreferences({ mediaPollIntervalMs: 10000, autoMediaRefresh: true })
      .autoMediaRefresh,
    true,
  );
});

test("JSON 字符串解析：损坏内容回退默认值", () => {
  assert.deepEqual(parsePreferences(null), { ...DEFAULT_PREFERENCES });
  assert.deepEqual(parsePreferences("   "), { ...DEFAULT_PREFERENCES });
  assert.deepEqual(parsePreferences("{not json"), { ...DEFAULT_PREFERENCES });
  assert.deepEqual(parsePreferences('"compact"'), { ...DEFAULT_PREFERENCES });
  assert.deepEqual(parsePreferences("[]"), { ...DEFAULT_PREFERENCES });
});

test("JSON 往返：合法偏好不丢失", () => {
  const stored = JSON.stringify({
    mediaPollIntervalMs: 5000,
    autoMediaRefresh: false,
    gridDensity: "compact",
    muteVideoPreview: true,
    experimentalFeatures: true,
    iphoneChannel: "afc",
    mirrorQuality: "1080p",
    mirrorHideHome: false,
    mirrorAudio: true,
    trackpadScroll: false,
    iphoneMirrorControl: true,
    screenshotShortcut: "Ctrl+Shift+S",
    screenshotToGallery: true,
    monitorRecentVisitsMinutes: 45,
    textApiOrigin: "http://127.0.0.1:8080",
  });
  assert.deepEqual(parsePreferences(stored), {
    mediaPollIntervalMs: 5000,
    autoMediaRefresh: false,
    gridDensity: "compact",
    muteVideoPreview: true,
    experimentalFeatures: true,
    iphoneChannel: "afc",
    mirrorQuality: "1080p",
    mirrorHideHome: false,
    mirrorAudio: true,
    trackpadScroll: false,
    iphoneMirrorControl: true,
    screenshotShortcut: "Ctrl+Shift+S",
    screenshotToGallery: true,
    monitorRecentVisitsMinutes: 45,
    textApiOrigin: "http://127.0.0.1:8080",
  });
});

test("持久化 key 固定，便于后续版本迁移", () => {
  assert.equal(preferencesStorageKey(), "phone-media.preferences.v1");
});

test("normalize 返回新对象，不修改入参或默认常量", () => {
  const input = { gridDensity: "compact" };
  const normalized = normalizePreferences(input);
  assert.notEqual(normalized, input);
  assert.deepEqual(input, { gridDensity: "compact" });
  assert.equal(normalized.gridDensity, "compact");
  assert.equal(normalized.autoMediaRefresh, true);
  assert.equal(DEFAULT_PREFERENCES.gridDensity, "standard");
});
test("iPhone 驱动检查区分已识别、等待、异常，不回显原始输出", () => {
  assert.match(driverResult("netmuxd"), /libusb0.*netmuxd.*识别/);
  assert.match(driverResult("apple"), /Apple USB/);
  for (const code of ["waiting", "disconnected", "multiple", "binding", "conflict", "missing", "stopped"]) {
    assert.doesNotMatch(driverResult(code), /正常|未能完成/);
  }
  assert.equal(driverResult("unexpected device identifier"), driverResult("failed"));
});
