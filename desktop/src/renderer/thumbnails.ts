/**
 * 缩略图缓存键（纯函数，便于单测）。
 *
 * 鸿蒙同名覆盖后大小和拍摄时间可能不变，源文件修改时间也要参与缓存键。
 */
import type { MediaItemInfo } from "../shared/contract";

export function thumbnailCacheKey(
  item: Pick<
    MediaItemInfo,
    "id" | "filename" | "kind" | "createdAt" | "sourceModifiedAt" | "size" | "width" | "height" | "duration"
  >,
): string {
  return [
    item.id,
    item.kind,
    item.filename,
    item.size,
    item.createdAt,
    item.sourceModifiedAt ?? "-",
    item.width ?? "-",
    item.height ?? "-",
    item.duration ?? "-",
  ].join("\u0000");
}
