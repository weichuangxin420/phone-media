/**
 * 缩略图缓存键单测：同 id 内容变化必须产生新键，尺寸未知时保持稳定。
 */
import test from "node:test";
import assert from "node:assert/strict";
import { thumbnailCacheKey } from "../src/renderer/thumbnails.ts";

const base = {
  id: "media-1",
  filename: "IMG_0001.JPG",
  kind: "image",
  createdAt: "2026-11-01T00:00:00.000Z",
  size: 1024,
  width: 4032,
  height: 3024,
  duration: null,
} as const;

test("同一份媒体信息得到同一个缓存键", () => {
  assert.equal(thumbnailCacheKey(base), thumbnailCacheKey({ ...base }));
  assert.equal(thumbnailCacheKey(base).startsWith("media-1\u0000"), true);
});

test("同 id 但大小或创建时间变化时缓存键失效", () => {
  assert.notEqual(thumbnailCacheKey(base), thumbnailCacheKey({ ...base, size: 2048 }));
  assert.notEqual(
    thumbnailCacheKey(base),
    thumbnailCacheKey({ ...base, createdAt: "2026-11-02T00:00:00.000Z" }),
  );
});

test("同名同尺寸的鸿蒙截图被覆盖后，修改时间的小数秒使缓存失效", () => {
  const original = { ...base, sourceModifiedAt: 1792997000.1 };
  const changed = { ...original, sourceModifiedAt: 1792997000.1005 };
  assert.notEqual(thumbnailCacheKey(original), thumbnailCacheKey(changed));
});

test("同 id 但文件名、宽高或时长变化时缓存键失效", () => {
  assert.notEqual(thumbnailCacheKey(base), thumbnailCacheKey({ ...base, filename: "IMG_0002.JPG" }));
  assert.notEqual(thumbnailCacheKey(base), thumbnailCacheKey({ ...base, width: 1920 }));
  assert.notEqual(thumbnailCacheKey(base), thumbnailCacheKey({ ...base, height: 1080 }));
  assert.notEqual(
    thumbnailCacheKey(base),
    thumbnailCacheKey({ ...base, kind: "video", duration: 12 }),
  );
});

test("宽高未知时用占位符，不因 null 抖动", () => {
  const unknownA = { ...base, width: null, height: null };
  const unknownB = { ...base, width: null, height: null };
  assert.equal(thumbnailCacheKey(unknownA), thumbnailCacheKey(unknownB));
  assert.notEqual(thumbnailCacheKey(unknownA), thumbnailCacheKey(base));
});
