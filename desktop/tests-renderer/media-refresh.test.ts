import assert from "node:assert/strict";
import test from "node:test";
import {
  canFilterIosScreenshots, formatMediaRefresh, normalizeScannedAt, normalizeScreenshotScan,
} from "../src/shared/media-refresh.ts";

test("仅 Windows 上的 WPD 和 AFC iPhone 可筛选截图", () => {
  assert.equal(canFilterIosScreenshots("win32", "wpd"), true);
  assert.equal(canFilterIosScreenshots("win32", "iphone"), true);
  assert.equal(canFilterIosScreenshots("darwin", "iphone"), false);
  assert.equal(canFilterIosScreenshots("win32", "android"), false);
  assert.equal(canFilterIosScreenshots("win32", "harmony"), false);
  assert.equal(canFilterIosScreenshots("win32"), false);
});

test("截图进度只保留计数，不接受超过列表上限或与结果矛盾的数字", () => {
  const valid = { total: 10, skipped: 2, pending: 4 };
  assert.deepEqual(normalizeScreenshotScan({ ...valid, extra: true }, 3), valid);
  for (const raw of [undefined, null, {}, { ...valid, total: 301 }, { ...valid, skipped: -1 },
    { ...valid, pending: 1.1 }, { ...valid, total: "10" }, { ...valid, pending: 6 }]) {
    assert.throws(() => normalizeScreenshotScan(raw, 3), /截图进度/);
  }
});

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
