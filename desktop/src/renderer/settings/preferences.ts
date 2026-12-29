/**
 * 桌面端本地偏好设置。
 *
 * 媒体/网格/视频/实验入口只影响渲染层表现；后端域名会随「传输文字」请求
 * 交给主进程。偏好保存在 Electron userData 下的 localStorage 中，主进程与
 * Python sidecar 不直接读写；涉及网络的请求仍由主进程发起。
 */

import type { IphoneChannel, MirrorQuality } from "../../shared/contract.ts";
import { DEFAULT_TEXT_API_ORIGIN, resolveTextApiOrigin } from "../../shared/text-api.ts";
import {
  MONITOR_RECENT_VISITS_DEFAULT_MINUTES,
  normalizeRecentVisitsMinutes,
} from "../../shared/tools-monitor.ts";
import { DEFAULT_SCREENSHOT_SHORTCUT, normalizeScreenshotShortcut } from "./screenshotShortcut.ts";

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
  /** 是否显示实验功能入口（自动化脚本）。 */
  experimentalFeatures: boolean;
  /**
   * Windows 上 iPhone 的优先连接通道：默认 WPD，也可切回 AFC。
   * 只影响 Windows；macOS/Linux 忽略该值。
   */
  iphoneChannel: IphoneChannel;
  /**
   * 投屏画质：默认按手机原生分辨率采集；1080p / 720p 降分辨率省带宽。
   * 修改后对下一次启动或重新连接的投屏会话生效。
   */
  mirrorQuality: MirrorQuality;
  /**
   * 打开投屏时是否隐藏首页：默认开启，首页让位给投屏窗口；
   * 关闭后打开投屏时首页保持可见，投屏窗口单独显示。
   */
  mirrorHideHome: boolean;
  /**
   * 投屏时是否采集手机声音：默认关闭。关闭时 iPhone 不会请求麦克风权限，
   * 也不会显示声音按钮；开启后对下一次启动或重新连接的投屏生效。
   */
  mirrorAudio: boolean;
  /**
   * 投屏滚动是否按触控板适配：把 wheel 增量累计成按比例、有上限的滚动步。
   * 目前只对 macOS 上的 Android 投屏生效；关闭后沿用逐次滚动的旧行为。
   */
  trackpadScroll: boolean;
  /**
   * iPhone 投屏控制：默认开启，只决定是否接受鼠标/键盘/剪贴板输入。
   * USB 控制通道本身会在 iPhone 投屏时自动连接；关闭时仅查看画面。
   */
  iphoneMirrorControl: boolean;
  /** 主窗口与投屏窗口共用的截屏快捷键，null 表示停用。 */
  screenshotShortcut: string | null;
  /**
   * 截图同时存入手机相册：默认关闭。开启后复制到电脑剪贴板的同时，
   * 把同一张截图写入 Android 手机相册；iPhone 不支持写入时保留剪贴板并提示。
   */
  screenshotToGallery: boolean;
  /** 「小工具 → 最近商详」记住的上次时间范围（1-60 分钟整数）。 */
  monitorRecentVisitsMinutes: number;
  /** 「传输文字」和诊断日志使用的后端域名（只含 origin）。 */
  textApiOrigin: string;
}

export const DEFAULT_PREFERENCES: Readonly<AppPreferences> = Object.freeze({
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
  screenshotShortcut: DEFAULT_SCREENSHOT_SHORTCUT,
  screenshotToGallery: false,
  monitorRecentVisitsMinutes: MONITOR_RECENT_VISITS_DEFAULT_MINUTES,
  textApiOrigin: DEFAULT_TEXT_API_ORIGIN,
});

const STORAGE_KEY = "phone-media.preferences.v1";

/**
 * 旧默认域名。历史版本可能把它写进 localStorage，升级时按默认值迁移，
 * 避免继续向旧后端发送文案和诊断日志；用户自定义的域名仍原样保留。
 */
const LEGACY_DEFAULT_TEXT_API_ORIGIN = "http://hanshousang-charles_goods_data.test.net";

function resolveStoredTextApiOrigin(value: unknown): string {
  const origin = resolveTextApiOrigin(value);
  return origin === LEGACY_DEFAULT_TEXT_API_ORIGIN ? DEFAULT_TEXT_API_ORIGIN : origin;
}

function isMediaPollInterval(value: unknown): value is MediaPollIntervalMs {
  return value === 3000 || value === 5000 || value === 10000;
}

function isGridDensity(value: unknown): value is GridDensity {
  return value === "standard" || value === "compact";
}

function isIphoneChannel(value: unknown): value is IphoneChannel {
  return value === "wpd" || value === "afc";
}

function isMirrorQuality(value: unknown): value is MirrorQuality {
  return value === "native" || value === "1080p" || value === "720p";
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
    iphoneChannel: isIphoneChannel(source.iphoneChannel)
      ? source.iphoneChannel
      : DEFAULT_PREFERENCES.iphoneChannel,
    mirrorQuality: isMirrorQuality(source.mirrorQuality)
      ? source.mirrorQuality
      : DEFAULT_PREFERENCES.mirrorQuality,
    mirrorHideHome:
      typeof source.mirrorHideHome === "boolean"
        ? source.mirrorHideHome
        : DEFAULT_PREFERENCES.mirrorHideHome,
    mirrorAudio:
      typeof source.mirrorAudio === "boolean"
        ? source.mirrorAudio
        : DEFAULT_PREFERENCES.mirrorAudio,
    trackpadScroll:
      typeof source.trackpadScroll === "boolean"
        ? source.trackpadScroll
        : DEFAULT_PREFERENCES.trackpadScroll,
    iphoneMirrorControl:
      typeof source.iphoneMirrorControl === "boolean"
        ? source.iphoneMirrorControl
        : DEFAULT_PREFERENCES.iphoneMirrorControl,
    screenshotShortcut: normalizeScreenshotShortcut(source.screenshotShortcut),
    screenshotToGallery:
      typeof source.screenshotToGallery === "boolean"
        ? source.screenshotToGallery
        : DEFAULT_PREFERENCES.screenshotToGallery,
    monitorRecentVisitsMinutes: normalizeRecentVisitsMinutes(source.monitorRecentVisitsMinutes),
    textApiOrigin: resolveStoredTextApiOrigin(source.textApiOrigin),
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
