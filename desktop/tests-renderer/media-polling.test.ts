/**
 * 媒体轮询间隔策略的单元测试（node --test，无额外依赖）。
 * 自动档阈值、固定档和非法输入防护；预览打开不改变刷新节奏。
 */
import test from "node:test";
import assert from "node:assert/strict";
import {
  AUTO_MEDIA_POLL_ACTIVE_MS,
  AUTO_MEDIA_POLL_DEEP_IDLE_MS,
  AUTO_MEDIA_POLL_IDLE_MS,
  AUTO_MEDIA_POLL_RECENT_MS,
  AUTO_MEDIA_POLL_SETTLE_MS,
  resolveMediaPollInterval,
} from "../src/renderer/mediaPolling.ts";
import { DEFAULT_PREFERENCES } from "../src/renderer/settings/preferences.ts";

const auto = DEFAULT_PREFERENCES;
const fixed = { ...DEFAULT_PREFERENCES, autoMediaRefresh: false } as const;

function interval(idleMs: number, preferences = auto): number {
  return resolveMediaPollInterval(preferences, { idleMs });
}

test("自动档：刚变化时 3 秒，静置 15 秒后 5 秒，静置 1 分钟后 10 秒", () => {
  assert.equal(interval(0), AUTO_MEDIA_POLL_ACTIVE_MS);
  assert.equal(interval(AUTO_MEDIA_POLL_SETTLE_MS - 1), AUTO_MEDIA_POLL_ACTIVE_MS);
  assert.equal(interval(AUTO_MEDIA_POLL_SETTLE_MS), AUTO_MEDIA_POLL_RECENT_MS);
  assert.equal(interval(AUTO_MEDIA_POLL_DEEP_IDLE_MS - 1), AUTO_MEDIA_POLL_RECENT_MS);
  assert.equal(interval(AUTO_MEDIA_POLL_DEEP_IDLE_MS), AUTO_MEDIA_POLL_IDLE_MS);
});

test("固定档：严格使用用户选择的间隔，空闲时长不参与", () => {
  assert.equal(interval(0, fixed), 3000);
  assert.equal(interval(600000, fixed), 3000);
  assert.equal(interval(0, { ...fixed, mediaPollIntervalMs: 5000 }), 5000);
  assert.equal(interval(600000, { ...fixed, mediaPollIntervalMs: 10000 }), 10000);
});

test("非法空闲时长按 0 处理，不产生负间隔", () => {
  assert.equal(interval(-5000), AUTO_MEDIA_POLL_ACTIVE_MS);
  assert.equal(interval(Number.NaN), AUTO_MEDIA_POLL_ACTIVE_MS);
  assert.equal(interval(Number.POSITIVE_INFINITY), AUTO_MEDIA_POLL_ACTIVE_MS);
});
