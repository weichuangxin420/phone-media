import assert from "node:assert/strict";
import test from "node:test";
import { formatMediaRefresh, normalizeScannedAt } from "../src/shared/media-refresh.ts";

test("扫描时间边界拒绝非法值、未来时间和无扫描磁盘首屏", () => {
  for (const value of [null, undefined, "1000", -1, 0, NaN, Infinity, 1.5, 10001, Number.MAX_SAFE_INTEGER + 1]) {
    assert.equal(normalizeScannedAt(value, 10000), null);
  }
  assert.equal(normalizeScannedAt(5000, 10000), 5000);
});

test("缓存检查更新检查时间，但不能重置实际扫描时间", () => {
  assert.equal(formatMediaRefresh(10000, 1000, 10000), "检查 刚刚 · 扫描 9 秒前");
  assert.equal(formatMediaRefresh(20000, 1000, 20000), "检查 刚刚 · 扫描 19 秒前");
});

test("首次加载、磁盘首屏和成功全量扫描区分显示", () => {
  assert.equal(formatMediaRefresh(null, null, 10000), "等待首次检查");
  assert.equal(formatMediaRefresh(10000, null, 10000), "检查 刚刚 · 扫描 待核对");
  assert.equal(formatMediaRefresh(10000, 10000, 10000), "检查 刚刚 · 扫描 刚刚");
});

test("React 的五秒显示时钟落后时仍然显示刚收到的检查", () => {
  assert.equal(formatMediaRefresh(15000, 14000, 10000), "检查 刚刚 · 扫描 刚刚");
  assert.equal(formatMediaRefresh(15000, 14000, NaN), "检查 刚刚 · 扫描 刚刚");
});

test("长时间未扫描和重新断开不会伪造新扫描", () => {
  assert.equal(formatMediaRefresh(125000, 1000, 125000), "检查 刚刚 · 扫描 2 分钟前");
  assert.equal(formatMediaRefresh(3601000, 1000, 3601000), "检查 刚刚 · 扫描 1 小时前");
  assert.equal(formatMediaRefresh(null, null, 3601000), "等待首次检查");
});
