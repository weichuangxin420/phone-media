import assert from "node:assert/strict";
import test from "node:test";
import { formatMediaRefresh, normalizeScannedAt } from "../src/shared/media-refresh.ts";

test("检查时间边界拒绝非法值、未来时间和小数", () => {
  for (const value of [null, undefined, "1000", -1, 0, NaN, Infinity, 1.5, 10001, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(normalizeScannedAt(value, 10000), null);
  }
  assert.equal(normalizeScannedAt(5000, 10000), 5000);
});

test("顶栏只显示上次检查，不再拼接扫描时间", () => {
  assert.equal(formatMediaRefresh(10000, 10000), "上次检查 刚刚");
  assert.equal(formatMediaRefresh(1000, 10000), "上次检查 9 秒前");
  assert.equal(formatMediaRefresh(125000, 125000), "上次检查 刚刚");
  assert.equal(formatMediaRefresh(125000, 185000), "上次检查 1 分钟前");
  assert.equal(formatMediaRefresh(3601000, 7201000), "上次检查 1 小时前");
});

test("首次加载和非法检查时间显示等待", () => {
  assert.equal(formatMediaRefresh(null, 10000), "等待首次检查");
  assert.equal(formatMediaRefresh("1000", 10000), "等待首次检查");
});

test("React 的五秒显示时钟落后时仍然显示刚收到的检查", () => {
  assert.equal(formatMediaRefresh(15000, 10000), "上次检查 刚刚");
  assert.equal(formatMediaRefresh(15000, NaN), "上次检查 刚刚");
});
