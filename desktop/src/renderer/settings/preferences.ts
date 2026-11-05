/**
 * 桌面端本地偏好设置。
 *
 * 这些选项只影响渲染层表现，不需要 IPC：保存在 Electron userData 下的
 * localStorage 中，主进程、preload、契约和 Python sidecar 都不参与。
 */

/** 固定媒体刷新间隔（毫秒）；设备状态仍固定 2 秒检测。 */
export const MEDIA_POLL_OPTIONS = [3000, 5000, 10000] as const;
export type MediaPollIntervalMs = (typeof MEDIA_POLL_OPTIONS)[number];

/** 网格密度：标准为 124px 最小列宽，紧凑为 104px。 */
export type GridDensity = "standard" | "compact";

export interface AppPreferences {
  /** 手动档使用的固定间隔；自动档开启时作为后备值保留。 */
  mediaPollIntervalMs: MediaPollIntervalMs;
  /**
   * 自动媒体刷新：内容刚变化时 3 秒，静置后逐步放慢到 5/10 秒；
   * 关闭时严格使用 mediaPollIntervalMs。
   */
  autoMediaRefresh: boolean;
  gridDensity: GridDensity;
  /** 打开视频预览时是否默认静音。 */
  muteVideoPreview: boolean;
  /** 是否显示实验功能入口（投屏、自动化脚本）。 */
  experimentalFeatures: boolean;
}

export const DEFAULT_PREFERENCES: Readonly<AppPreferences> = Object.freeze({
  mediaPollIntervalMs: 3000,
  autoMediaRefresh: true,
  gridDensity: "standard",
  muteVideoPreview: false,
  experimentalFeatures: false,
});

const STORAGE_KEY = "phone-media.preferences.v1";

function isMediaPollInterval(value: unknown): value is MediaPollIntervalMs {
  return value === 3000 || value === 5000 || value === 10000;
}

function isGridDensity(value: unknown): value is GridDensity {
  return value === "standard" || value === "compact";
}

/**
 * 把任意来源的值收敛成合法偏好：逐字段校验，非法或缺失时回退默认值。
 * 不修改入参，也不依赖 window（便于单测）。
 *
 * 兼容旧存储：旧版本只有 mediaPollIntervalMs，没有 autoMediaRefresh。
 * 旧默认 3000 迁移为自动档；用户显式选过的 5000/10000 继续保留为手动固定。
 */
export function normalizePreferences(value: unknown): AppPreferences {
  const source =
    typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : {};
  const mediaPollIntervalMs = isMediaPollInterval(source.mediaPollIntervalMs)
    ? source.mediaPollIntervalMs
    : DEFAULT_PREFERENCES.mediaPollIntervalMs;
  const autoMediaRefresh =
    typeof source.autoMediaRefresh === "boolean"
      ? source.autoMediaRefresh
      : mediaPollIntervalMs === 3000;
  return {
    mediaPollIntervalMs,
    autoMediaRefresh,
    gridDensity: isGridDensity(source.gridDensity)
      ? source.gridDensity
      : DEFAULT_PREFERENCES.gridDensity,
    muteVideoPreview:
      typeof source.muteVideoPreview === "boolean"
        ? source.muteVideoPreview
        : DEFAULT_PREFERENCES.muteVideoPreview,
    experimentalFeatures:
      typeof source.experimentalFeatures === "boolean"
        ? source.experimentalFeatures
        : DEFAULT_PREFERENCES.experimentalFeatures,
  };
}

/** 解析 localStorage 里的原始 JSON；缺失或损坏时回退默认值。 */
export function parsePreferences(raw: string | null): AppPreferences {
  if (raw === null || raw.trim() === "") {
    return { ...DEFAULT_PREFERENCES };
  }
  try {
    return normalizePreferences(JSON.parse(raw));
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

function storage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function loadPreferences(): AppPreferences {
  const store = storage();
  if (store === null) {
    return { ...DEFAULT_PREFERENCES };
  }
  try {
    return parsePreferences(store.getItem(STORAGE_KEY));
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

export function savePreferences(value: AppPreferences): void {
  const store = storage();
  if (store === null) {
    return;
  }
  try {
    store.setItem(STORAGE_KEY, JSON.stringify(normalizePreferences(value)));
  } catch {
    /* 隐私模式或存储配额异常时静默降级：本次会话内仍使用内存中的偏好。 */
  }
}

export function preferencesStorageKey(): string {
  return STORAGE_KEY;
}
