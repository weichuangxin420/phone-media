/**
 * 设置偏好的单元测试（node --test，无额外依赖）。
 * 覆盖默认值、损坏输入、逐字段回退、旧存储迁移、JSON 往返与持久化 key。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  DEFAULT_PREFERENCES,
  MEDIA_POLL_OPTIONS,
  normalizePreferences,
  parsePreferences,
  preferencesStorageKey,
} from "../src/renderer/settings/preferences.ts";

test("默认偏好：自动刷新、3 秒后备、标准密度、不静音、关闭实验功能", () => {
  assert.deepEqual({ ...DEFAULT_PREFERENCES }, {
    mediaPollIntervalMs: 3000,
    autoMediaRefresh: true,
    gridDensity: "standard",
    muteVideoPreview: false,
    experimentalFeatures: false,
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
    }),
    {
      mediaPollIntervalMs: 10000,
      autoMediaRefresh: false,
      gridDensity: "compact",
      muteVideoPreview: true,
      experimentalFeatures: true,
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
    },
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
  });
  assert.deepEqual(parsePreferences(stored), {
    mediaPollIntervalMs: 5000,
    autoMediaRefresh: false,
    gridDensity: "compact",
    muteVideoPreview: true,
    experimentalFeatures: true,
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
