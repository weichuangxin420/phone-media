/**
 * 缩略图缓存键（纯函数，便于单测）。
 *
 * 只按媒体 id 缓存会让同一 id 的内容变化后继续显示旧缩略图。MediaItemInfo
 * 没有 mtime 字段，这里用文件大小/创建时间/尺寸/时长/文件名组成内容指纹，
 * 任一字段变化就产生新键，等价于 mtime+size 的失效粒度。
 */
import type { MediaItemInfo } from "../shared/contract";

export function thumbnailCacheKey(
  item: Pick<
    MediaItemInfo,
    "id" | "filename" | "kind" | "createdAt" | "size" | "width" | "height" | "duration"
  >,
): string {
  return [
    item.id,
    item.kind,
    item.filename,
    item.size,
    item.createdAt,
    item.width ?? "-",
    item.height ?? "-",
    item.duration ?? "-",
  ].join("\u0000");
}
