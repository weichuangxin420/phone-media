/**
 * Phone Media TS 桌面前端主界面。
 *
 * 数据全部来自 window.desktop（Electron 主进程 -> Python sidecar -> 真实手机），
 * 不使用任何 mock 或演示数据。视觉与交互规范见 desktop/docs/design-direction.md。
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type {
  KeyboardEvent as ReactKeyboardEvent,
  MouseEvent as ReactMouseEvent,
  MutableRefObject,
  PointerEvent as ReactPointerEvent,
} from "react";
import type {
  AdbDiagnostics,
  DeviceInfo,
  DeviceKind,
  DevicesSnapshot,
  EnvironmentInfo,
  MediaItemInfo,
  MediaSnapshot,
  PreviewPayload,
  RendererState,
} from "../shared/contract";
import {
  automationBridge,
  canLaunchAutomationConsole,
  sanitizeAutomationError,
} from "./automation/bridge";
import { TerminalGlyph } from "./automation/components/AutomationGlyphs";
import { ApkDropLayer } from "./apk/ApkDropLayer";
import { useApkDelivery } from "./apk/useApkDelivery";
import { IosInstallDialog } from "./ios/IosInstallDialog";
import { QrToolDialog, ToolsGlyph } from "./tools/QrToolDialog";
import { normalizeRecentVisitsMinutes } from "../shared/tools-monitor";
import { canInstallIosApp, iosInstallNeedsAfc } from "./ios/install-event";
import { SettingsPage } from "./settings/SettingsPage";
import { UpdatePromptDialog } from "./settings/UpdatePromptDialog";
import {
  loadSkippedUpdateVersion,
  saveSkippedUpdateVersion,
  shouldAutoCheckUpdate,
  shouldShowUpdateBadge,
  shouldShowUpdatePrompt,
} from "./settings/updatePrompt";
import type { UpdateCheckResult } from "../shared/update";
import { resolveMediaPollInterval } from "./mediaPolling";
import { canFilterIosScreenshots, formatMediaRefresh } from "../shared/media-refresh";
import { shouldApplyDeviceSnapshot, shouldApplyMediaSnapshot } from "./snapshotGuards";
import { isOfflineDevice, visibleDevices } from "./deviceVisibility";
import { thumbnailCacheKey } from "./thumbnails";
import { DEVICE_PENDING_TIMEOUT_MS, shouldShowDevicePending } from "./devicePending";
import { deviceQuickShortcut, isEditableShortcutTarget, supportsDeviceQuickShortcuts } from "./deviceShortcuts";
import { matchesScreenshotShortcut } from "./settings/screenshotShortcut";
import { captureScreenFeedback } from "./captureFeedback";
import {
  DEFAULT_PREFERENCES,
  loadPreferences,
  preferencesStorageKey,
  savePreferences,
  type AppPreferences,
} from "./settings/preferences";
import { TextTransferPanel } from "./text/TextTransferPanel";
import { adbConflictText } from "./devices/adb-diagnostics";
import { useDeviceText } from "./text/useDeviceText";
import brandIcon from "./assets/brand-icon.png";
import {
  DEFAULT_ANNOTATION_COLOR,
  isAnnotationUndoShortcut,
  undoLastShape,
  type AnnotationShape,
  type AnnotationTool,
} from "./preview/annotate";
import { AnnotationCanvas, AnnotationToolbar, composeAnnotatedPng } from "./preview/PreviewAnnotation";

function MirrorGlyph() {
  return (
    <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false">
      <rect x="1.5" y="2.5" width="13" height="9" rx="0.5" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <path d="M5 14h6M8 11.5V14" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="square" />
      <path d="M4 8.2l2.3-2.4 1.8 1.8 2.6-2.6" fill="none" stroke="currentColor" strokeWidth="1.1" />
    </svg>
  );
}

function InstallGlyph() {
  return (
    <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false">
      <path d="M8 1.8v8.2M4.8 7.2 8 10.4l3.2-3.2M2.5 12.6v1.2h11v-1.2" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="square" strokeLinejoin="miter" />
    </svg>
  );
}

function SettingsGlyph() {
  return (
    <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" focusable="false">
      <path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="square" />
      <circle cx="5" cy="4.5" r="1.4" fill="var(--surface-1)" stroke="currentColor" strokeWidth="1.2" />
      <circle cx="11" cy="8" r="1.4" fill="var(--surface-1)" stroke="currentColor" strokeWidth="1.2" />
      <circle cx="7" cy="11.5" r="1.4" fill="var(--surface-1)" stroke="currentColor" strokeWidth="1.2" />
    </svg>
  );
}

const THUMB_WIDTH = 384;
const THUMB_HEIGHT = 288;
const THUMB_MAX_ATTEMPTS = 2;
const THUMB_CONCURRENCY = 3;
const THUMB_CACHE_LIMIT = 400;
const GRID_COLUMN_ESTIMATE = 4;

/**
 * 复制快捷键提示按宿主平台显示：macOS 用 ⌘C，Windows/Linux 用 Ctrl+C。
 * 只影响文案；按键处理仍同时接受 metaKey 与 ctrlKey（见 copySelected 的 keydown）。
 */
const IS_MAC_PLATFORM = /Mac/i.test(navigator.platform);
const COPY_SHORTCUT_LABEL = IS_MAC_PLATFORM ? "⌘C" : "Ctrl+C";
const UNDO_SHORTCUT_LABEL = IS_MAC_PLATFORM ? "⌘Z" : "Ctrl+Z";

const DEVICE_POLL_INTERVAL_MS = 2000;
/** 设备轮询失败后的重试间隔：2s → 4s → 8s → 16s 封顶，成功一次即重置。 */
const DEVICE_POLL_BACKOFF_MS = [2000, 4000, 8000, 16000] as const;
/** 媒体轮询失败后的重试间隔：3s → 6s → 12s → 24s → 30s 封顶，成功一次即重置。 */
const MEDIA_POLL_BACKOFF_MS = [3000, 6000, 12000, 24000, 30000] as const;
/** 回前台/获得焦点补刷新距上次发起的最小间隔，避免 focus 与 visibilitychange 双触发。 */
const REFRESH_WAKE_THROTTLE_MS = 1000;
const TOAST_DURATION_MS = 3200;
/** 放大态拖动超过该像素才捕获指针，短按/双击仍按普通点击处理。 */
const DRAG_THRESHOLD_PX = 4;

type ToastTone = "info" | "success" | "warning" | "error";

interface ToastState {
  id: number;
  text: string;
  tone: ToastTone;
}

interface ThumbStats {
  loaded: Set<string>;
  failed: Set<string>;
}

interface OpenPreviewState {
  itemId: string;
  index: number;
  payload: PreviewPayload;
}

const EMPTY_THUMB_STATS: ThumbStats = { loaded: new Set(), failed: new Set() };

/* ---------- 缩略图调度与缓存 ---------- */

const thumbnailCache = new Map<string, string>();
let activeThumbnailTasks = 0;
const thumbnailQueue: Array<() => void> = [];

function scheduleThumbnail<T>(task: () => Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const start = () => {
      activeThumbnailTasks += 1;
      task()
        .then(resolve, reject)
        .finally(() => {
          activeThumbnailTasks -= 1;
          const next = thumbnailQueue.shift();
          if (next) {
            next();
          }
        });
    };
    if (activeThumbnailTasks < THUMB_CONCURRENCY) {
      start();
    } else {
      thumbnailQueue.push(start);
    }
  });
}

function rememberThumbnail(cacheKey: string, mediaId: string, dataUrl: string): void {
  // 缓存键包含内容指纹：同一个媒体 id 的内容变化后，旧键必须删除，避免旧图长期占位。
  for (const key of thumbnailCache.keys()) {
    if (key !== cacheKey && key.startsWith(mediaId + "\u0000")) {
      thumbnailCache.delete(key);
    }
  }
  if (thumbnailCache.size >= THUMB_CACHE_LIMIT) {
    const oldest = thumbnailCache.keys().next().value;
    if (oldest !== undefined) {
      thumbnailCache.delete(oldest);
    }
  }
  thumbnailCache.set(cacheKey, dataUrl);
}

/* ---------- 格式化 ---------- */

function sanitizeError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, "")
    .trim();
  return cleaned || "操作失败，请重试。";
}

/* ---------- 可见性感知的顺序轮询 ---------- */

interface VisiblePollingOptions {
  /** 执行一次轮询；返回 false 表示失败，调度器按退避阶梯重试。 */
  request: () => Promise<boolean>;
  /** 成功后下一次轮询的间隔（预览态等松弛策略由调用方决定）。 */
  interval: () => number;
  /** 失败重试间隔阶梯，最后一级即封顶值。 */
  backoff: readonly number[];
}

/**
 * 顺序轮询调度器：
 * - 只有上一次请求完成（含失败）后才排下一次定时器，绝不并发；
 * - document.hidden 时不排新定时器；恢复可见前已排的 timer 由 visibilitychange 清掉；
 * - visibilitychange 变为可见或 window focus 时立即补一次；距上次发起不足
 *   REFRESH_WAKE_THROTTLE_MS 时只补一个紧随其后的请求，请求在飞时不做追加；
 * - 失败按 backoff 阶梯退避，成功一次即重置。
 * 主窗口发现相册变化时可提前执行下一轮，仍遵守可见性、单飞和失败退避。
 */
function startVisiblePolling({ request, interval, backoff }: VisiblePollingOptions) {
  let stopped = false;
  let inFlight = false;
  let timer: number | undefined;
  let lastStartedAt = Number.NEGATIVE_INFINITY;
  let failures = 0;

  const clearTimer = (): void => {
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timer = undefined;
    }
  };

  const schedule = (delay: number): void => {
    clearTimer();
    if (stopped || document.hidden) {
      return;
    }
    timer = window.setTimeout(() => {
      timer = undefined;
      void run();
    }, delay);
  };

  const run = async (): Promise<void> => {
    if (stopped || inFlight) {
      return;
    }
    clearTimer();
    inFlight = true;
    lastStartedAt = Date.now();
    let ok = false;
    try {
      ok = await request();
    } catch {
      /* request 自己负责把错误写进界面；这里只保证调度器不会卡死。 */
      ok = false;
    } finally {
      inFlight = false;
      if (stopped) {
        return;
      }
      failures = ok ? 0 : failures + 1;
      if (document.hidden) {
        return;
      }
      schedule(ok ? interval() : backoff[Math.min(failures, backoff.length) - 1]);
    }
  };

  const wake = (): void => {
    if (stopped || document.hidden || inFlight) {
      return;
    }
    const elapsed = Date.now() - lastStartedAt;
    if (elapsed < REFRESH_WAKE_THROTTLE_MS) {
      /* 刚发起过请求，补一个紧随其后的定时器即可，避免连续双触发。 */
      if (timer === undefined) {
        schedule(REFRESH_WAKE_THROTTLE_MS - elapsed);
      }
      return;
    }
    void run();
  };

  const handleVisibilityChange = (): void => {
    if (document.hidden) {
      clearTimer();
      return;
    }
    wake();
  };

  document.addEventListener("visibilitychange", handleVisibilityChange);
  window.addEventListener("focus", wake);
  /* 首帧始终发起一次请求：窗口在 ready-to-show 之前可能仍被判定为 hidden，
     若跳过会推迟首次加载；这次请求完成后若仍隐藏则不再排定时器。 */
  void run();

  const stop = () => {
    stopped = true;
    clearTimer();
    document.removeEventListener("visibilitychange", handleVisibilityChange);
    window.removeEventListener("focus", wake);
  };
  const refreshOnChange = () => {
    if (!document.hidden && failures === 0) void run();
  };
  return { stop, refreshOnChange };
}

/** 媒体列表逐项完全一致（含尺寸/时长）时才允许跳过状态更新，其它字段变化仍重渲染。 */
function sameMediaItems(current: readonly MediaItemInfo[], next: readonly MediaItemInfo[]): boolean {
  if (current.length !== next.length) {
    return false;
  }
  for (let index = 0; index < next.length; index += 1) {
    const previous = current[index];
    const candidate = next[index];
    if (
      previous.id !== candidate.id ||
      previous.filename !== candidate.filename ||
      previous.kind !== candidate.kind ||
      previous.createdAt !== candidate.createdAt ||
      previous.sourceModifiedAt !== candidate.sourceModifiedAt ||
      previous.size !== candidate.size ||
      previous.width !== candidate.width ||
      previous.height !== candidate.height ||
      previous.duration !== candidate.duration
    ) {
      return false;
    }
  }
  return true;
}

function parseCreatedAt(value: string): Date | null {
  if (!value) {
    return null;
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function formatRelative(value: string): string {
  const date = parseCreatedAt(value);
  if (!date) {
    return "时间未知";
  }
  const diffMs = Date.now() - date.getTime();
  if (diffMs < 60_000) {
    return "刚刚";
  }
  const minutes = Math.floor(diffMs / 60_000);
  if (minutes < 60) {
    return minutes + " 分钟前";
  }
  const hours = Math.floor(minutes / 60);
  if (hours < 24) {
    return hours + " 小时前";
  }
  const days = Math.floor(hours / 24);
  if (days < 7) {
    return days + " 天前";
  }
  const month = date.getMonth() + 1;
  const day = date.getDate();
  if (date.getFullYear() === new Date().getFullYear()) {
    return month + " 月 " + day + " 日";
  }
  return date.getFullYear() + " 年 " + month + " 月 " + day + " 日";
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "大小未知";
  }
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  const digits = value >= 100 || unitIndex === 0 ? 0 : 1;
  return value.toFixed(digits) + " " + units[unitIndex];
}

function formatDuration(seconds: number | null): string | null {
  if (seconds === null || !Number.isFinite(seconds) || seconds <= 0) {
    return null;
  }
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  return minutes + ":" + String(remainder).padStart(2, "0");
}

function formatResolution(width: number | null, height: number | null): string | null {
  if (!width || !height) {
    return null;
  }
  return width + " × " + height;
}

function kindLabel(kind: DeviceKind): string {
  switch (kind) {
    case "iphone":
      return "iPhone";
    case "android":
      return "Android";
    case "harmony":
      return "HarmonyOS";
    case "wpd":
      return "WPD";
    default:
      return "未知设备";
  }
}

/* ---------- 图标 ---------- */

function BrandGlyph() {
  return <img className="brand-mark-image" src={brandIcon} alt="" aria-hidden="true" />;
}

function DeviceGlyph({ kind }: { kind: DeviceKind }) {
  if (kind === "iphone") {
    return (
      <svg width="17" height="17" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <rect x="5.4" y="2.4" width="9.2" height="15.2" rx="2.4" stroke="currentColor" strokeWidth="1.3" />
        <path d="M8.7 4.6h2.6" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
        <circle cx="10" cy="14.9" r="0.9" fill="currentColor" />
      </svg>
    );
  }
  if (kind === "android") {
    return (
      <svg width="17" height="17" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <rect x="5.2" y="2.6" width="9.6" height="14.8" rx="2" stroke="currentColor" strokeWidth="1.3" />
        <path d="M8.4 5.4h3.2M8.4 8h3.2M8.4 10.6h3.2" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" opacity="0.75" />
        <circle cx="8.6" cy="14.4" r="0.75" fill="currentColor" />
        <circle cx="11.4" cy="14.4" r="0.75" fill="currentColor" />
      </svg>
    );
  }
  if (kind === "harmony") {
    return (
      <svg width="17" height="17" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <rect x="5.2" y="2.6" width="9.6" height="14.8" rx="3" stroke="currentColor" strokeWidth="1.3" />
        <path d="M7.6 6.2c1.5-1 3.3-1 4.8 0" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" opacity="0.8" />
        <path d="M7.6 9c1.5-1 3.3-1 4.8 0M7.6 11.8c1.5-1 3.3-1 4.8 0" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" opacity="0.55" />
      </svg>
    );
  }
  return (
    <svg width="17" height="17" viewBox="0 0 20 20" fill="none" aria-hidden="true">
      <rect x="3" y="4.4" width="14" height="10.5" rx="2.2" stroke="currentColor" strokeWidth="1.3" />
      <path d="M3.4 12.2h13.2" stroke="currentColor" strokeWidth="1.1" opacity="0.65" />
      <circle cx="6.3" cy="14.6" r="1" fill="currentColor" opacity="0.8" />
    </svg>
  );
}

function PlayGlyph() {
  return (
    <svg width="11" height="11" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true">
      <path d="M3.4 1.9l6.2 4.1-6.2 4.1V1.9z" />
    </svg>
  );
}

function CheckGlyph() {
  return (
    <svg width="11" height="11" viewBox="0 0 12 12" fill="none" aria-hidden="true">
      <path d="M2.4 6.3l2.3 2.3 4.9-5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function ChevronLeftGlyph() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M10 3.2L5.2 8l4.8 4.8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function ChevronRightGlyph() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M6 3.2L10.8 8 6 12.8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CloseGlyph() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M3.6 3.6l8.8 8.8M12.4 3.6l-8.8 8.8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

function CopyGlyph() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="5.4" y="5.4" width="7.6" height="7.6" rx="1.6" stroke="currentColor" strokeWidth="1.3" />
      <path d="M10.6 5.4V4.2c0-.9-.7-1.6-1.6-1.6H4.2c-.9 0-1.6.7-1.6 1.6v4.8c0 .9.7 1.6 1.6 1.6h1.2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
    </svg>
  );
}

function AnnotateGlyph() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M11.3 2.4l2.3 2.3-8.2 8.2-3.1.9.9-3.1 8.1-8.3z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" />
      <path d="M9.6 4.1l2.3 2.3" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
    </svg>
  );
}

function RetryGlyph() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M13 8a5 5 0 1 1-1.6-3.7" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
      <path d="M13.2 2.6v3.1H10" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/* ---------- 媒体卡片 ---------- */

interface MediaCardProps {
  item: MediaItemInfo;
  index: number;
  selected: boolean;
  epoch: number;
  onSelect: (item: MediaItemInfo) => void;
  onOpen: (item: MediaItemInfo) => void;
  onThumbResult: (id: string, ok: boolean) => void;
}

function MediaCard({ item, index, selected, epoch, onSelect, onOpen, onThumbResult }: MediaCardProps) {
  const cardRef = useRef<HTMLButtonElement | null>(null);
  const [visible, setVisible] = useState(false);
  // 缓存键加入大小/时间/尺寸等内容指纹，同 id 内容变化时旧缩略图自动失效。
  const cacheKey = thumbnailCacheKey(item);
  const cached = thumbnailCache.get(cacheKey) ?? null;
  const [src, setSrc] = useState<string | null>(cached);
  const [failed, setFailed] = useState(false);
  const attemptsRef = useRef(0);
  const epochRef = useRef(epoch);
  epochRef.current = epoch;
  const cacheKeyRef = useRef(cacheKey);

  useEffect(() => {
    if (cacheKeyRef.current === cacheKey) {
      return;
    }
    cacheKeyRef.current = cacheKey;
    // 内容指纹变化：丢弃旧图与失败计数，按新键重新加载。
    setSrc(thumbnailCache.get(cacheKey) ?? null);
    setFailed(false);
    attemptsRef.current = 0;
  }, [cacheKey]);

  useEffect(() => {
    if (src) {
      onThumbResult(item.id, true);
    }
  }, [src, item.id, onThumbResult]);

  useEffect(() => {
    if (src) {
      return;
    }
    const node = cardRef.current;
    if (!node) {
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setVisible(true);
        }
      },
      { rootMargin: "240px 0px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [src]);

  // cacheKey 变化代表同一 id 的内容已变，必须重新请求缩略图。
  useEffect(() => {
    if (!visible || src) {
      return;
    }
    let cancelled = false;
    const requestEpoch = epochRef.current;
    const load = async () => {
      while (attemptsRef.current < THUMB_MAX_ATTEMPTS) {
        attemptsRef.current += 1;
        try {
          const payload = await scheduleThumbnail(() =>
            window.desktop.loadThumbnail({ id: item.id, width: THUMB_WIDTH, height: THUMB_HEIGHT }),
          );
          if (cancelled || epochRef.current !== requestEpoch) {
            return;
          }
          const dataUrl = "data:" + payload.mime + ";base64," + payload.base64;
          rememberThumbnail(cacheKey, item.id, dataUrl);
          setSrc(dataUrl);
          return;
        } catch {
          if (cancelled || epochRef.current !== requestEpoch) {
            return;
          }
        }
      }
      if (!cancelled && epochRef.current === requestEpoch) {
        setFailed(true);
        onThumbResult(item.id, false);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [visible, src, cacheKey, item.id, onThumbResult, epoch]);

  const duration = formatDuration(item.duration);
  const isVideo = item.kind === "video";

  return (
    <button
      ref={cardRef}
      type="button"
      className={"media-card" + (selected ? " is-selected" : "")}
      style={{ animationDelay: Math.min(index, 12) * 28 + "ms" }}
      data-media-id={item.id}
      aria-pressed={selected}
      aria-label={item.filename + "，" + (isVideo ? "视频" : "图片") + "，" + formatRelative(item.createdAt)}
      onClick={() => onSelect(item)}
      onDoubleClick={() => onOpen(item)}
    >
      <span className={"thumb" + (src ? " is-loaded" : "") }>
        {src ? (
          <img
            src={src}
            alt=""
            width={THUMB_WIDTH}
            height={THUMB_HEIGHT}
            className="is-loaded"
            draggable={false}
          />
        ) : failed ? (
          <span className="thumb-fallback">
            <PlayGlyph />
            无法预览
          </span>
        ) : (
          <span className="thumb-skeleton" />
        )}
        {isVideo && duration ? <span className="thumb-badge">{duration}</span> : null}
        {isVideo ? (
          <span className="thumb-play">
            <PlayGlyph />
          </span>
        ) : null}
        {selected ? (
          <span className="thumb-check">
            <CheckGlyph />
          </span>
        ) : null}
      </span>
      <span className="card-body">
        <span className="card-name" title={item.filename}>
          {item.filename}
        </span>
        <span className="card-meta">
          <span>{formatRelative(item.createdAt)}</span>
          <span className="card-meta-dot" />
          <span>{formatBytes(item.size)}</span>
          {duration ? (
            <>
              <span className="card-meta-dot" />
              <span>{duration}</span>
            </>
          ) : null}
        </span>
      </span>
    </button>
  );
}

/* ---------- 预览层 ---------- */

/** 预览层对外暴露的操作句柄（主应用全局快捷键使用，避免把标注状态提升到 App）。 */
interface PreviewActions {
  /** 标注编辑态下退出编辑并返回 true；返回 false 时由主应用关闭预览。 */
  escape(): boolean;
  /** 撤销最近一条标注；没有可撤销的形状时返回 false。 */
  undo(): boolean;
  /** 复制当前视图：有标注时导出合成图，否则复制原图。 */
  copy(): void;
  /** 标注编辑态下暂停左右切换。 */
  annotationActive(): boolean;
}

interface PreviewOverlayProps {
  preview: PreviewPayload;
  item: MediaItemInfo;
  index: number;
  total: number;
  /** 视频预览是否默认静音（设置页偏好）。 */
  muted: boolean;
  onClose: () => void;
  onNavigate: (delta: number) => void;
  onCopy: () => void;
  /** 复制带标注的合成图（PNG data URL）。 */
  onCopyAnnotated: (dataUrl: string) => void;
  /** 主应用全局快捷键通过它询问/调用标注层。 */
  actionsRef?: MutableRefObject<PreviewActions | null>;
}

function PreviewOverlay({
  preview,
  item,
  index,
  total,
  muted,
  onClose,
  onNavigate,
  onCopy,
  onCopyAnnotated,
  actionsRef,
}: PreviewOverlayProps) {
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const [rate, setRate] = useState(1);
  /**
   * 切换图片时先关掉 transform 过渡一帧：否则持久挂载的 <img> 会从上一张的
   * 200% 平滑缩回 100%，看起来像闪动；这里直接以 100% 呈现新图。
   */
  const [switchingItem, setSwitchingItem] = useState(false);
  /** 上一次渲染的预览令牌；用于在切换媒体时复位缩放/平移，而不是重建整个预览层。 */
  const lastTokenRef = useRef(preview.token);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    originX: number;
    originY: number;
    captured: boolean;
  } | null>(null);
  /** 本次按下是否真的拖动过（超过阈值）；用于双击复位与拖拽后误触的区分。 */
  const dragMovedRef = useRef(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const isImage = preview.kind === "image";
  /* 标注编辑状态：形状用归一化坐标保存，随图片缩放/平移一起显示。 */
  const imageRef = useRef<HTMLImageElement | null>(null);
  const [annotating, setAnnotating] = useState(false);
  const [shapes, setShapes] = useState<AnnotationShape[]>([]);
  const [annotationTool, setAnnotationTool] = useState<AnnotationTool>("arrow");
  const [annotationColor, setAnnotationColor] = useState(DEFAULT_ANNOTATION_COLOR);

  /* 对话框焦点管理：打开时把焦点移进预览层，关闭时还给触发它的卡片。 */
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    overlayRef.current?.focus({ preventScroll: true });
    return () => {
      if (previous !== null && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, []);

  /*
   * 切换上一项/下一项时只换内容，不重建预览层（重建会重播 260ms 入场动画，
   * 整屏一黑一亮就是用户看到的“闪烁”）。缩放、平移和视频倍速按换图复位；
   * 复用在 useLayoutEffect 里、绘制前完成，避免先以 200% 画一帧再缩回。
   */
  useLayoutEffect(() => {
    if (lastTokenRef.current === preview.token) {
      return;
    }
    lastTokenRef.current = preview.token;
    setZoom(1);
    setOffset({ x: 0, y: 0 });
    setDragging(false);
    setRate(1);
    dragRef.current = null;
    dragMovedRef.current = false;
    setSwitchingItem(true);
    /* 形状属于当前这张图，换图时清空并退出编辑态。 */
    setShapes([]);
    setAnnotating(false);
  }, [preview.token]);

  /* switchingItem 只用于抑制一帧 transform 过渡，下一帧即恢复常规过渡。 */
  useEffect(() => {
    if (!switchingItem) {
      return;
    }
    const frame = requestAnimationFrame(() => setSwitchingItem(false));
    return () => cancelAnimationFrame(frame);
  }, [switchingItem]);

  /* Tab 焦点圈限制在预览层内，避免焦点落到背后的媒体网格。 */
  const handleOverlayKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Tab") {
      return;
    }
    const root = overlayRef.current;
    if (root === null) {
      return;
    }
    const focusables = Array.from(root.querySelectorAll<HTMLElement>("button:not([disabled])"));
    if (focusables.length === 0) {
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const current = document.activeElement;
    if (event.shiftKey) {
      if (current === first || current === root) {
        event.preventDefault();
        last.focus();
      }
      return;
    }
    if (current === last || current === root) {
      event.preventDefault();
      first.focus();
    }
  };

  const applyZoom = useCallback((nextZoom: number) => {
    const clamped = Math.min(4, Math.max(1, Math.round(nextZoom * 100) / 100));
    setZoom(clamped);
    if (clamped === 1) {
      setOffset({ x: 0, y: 0 });
    }
  }, []);

  useEffect(() => {
    /* 标注时滚轮不再缩放：落点要稳定，画布与图片保持同一比例。 */
    if (!isImage || annotating) {
      return;
    }
    const stage = stageRef.current;
    if (!stage) {
      return;
    }
    const handleWheel = (event: WheelEvent) => {
      event.preventDefault();
      setZoom((current) => {
        const delta = event.deltaY < 0 ? 0.25 : -0.25;
        const next = Math.min(4, Math.max(1, Math.round((current + delta) * 100) / 100));
        if (next === 1) {
          setOffset({ x: 0, y: 0 });
        }
        return next;
      });
    };
    stage.addEventListener("wheel", handleWheel, { passive: false });
    return () => stage.removeEventListener("wheel", handleWheel);
  }, [annotating, isImage]);

  useEffect(() => {
    const video = videoRef.current;
    if (video) {
      video.playbackRate = rate;
    }
  }, [rate]);

  /**
   * 放大态拖动：pointerdown 只记录起点，不立刻 setPointerCapture。
   * 立即捕获会让后续 click/dblclick 全部改派到 stage，导致图片双击复位与
   * 左右导航按钮失效（手动测试中复位截图与放大截图完全相同）。现在等指针
   * 真正移动超过阈值才捕获，按钮、图片的点击语义保持原样。
   */
  const handlePointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (annotating || zoom <= 1 || event.button !== 0) {
      return;
    }
    const target = event.target;
    if (
      typeof target === "object" &&
      target !== null &&
      "closest" in target &&
      typeof (target as Element).closest === "function" &&
      (target as Element).closest("button, a, input, select, textarea, [role='button']") !== null
    ) {
      return;
    }
    dragMovedRef.current = false;
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originX: offset.x,
      originY: offset.y,
      captured: false,
    };
  };

  const handlePointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) {
      return;
    }
    const deltaX = event.clientX - drag.startX;
    const deltaY = event.clientY - drag.startY;
    if (!drag.captured) {
      if (Math.hypot(deltaX, deltaY) < DRAG_THRESHOLD_PX) {
        return;
      }
      drag.captured = true;
      dragMovedRef.current = true;
      setDragging(true);
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {
        // 某些指针类型不支持捕获；退化为普通拖拽。
      }
    }
    setOffset({
      x: drag.originX + deltaX,
      y: drag.originY + deltaY,
    });
  };

  const finishDrag = (event: ReactPointerEvent<HTMLDivElement>, releaseCapture: boolean) => {
    const drag = dragRef.current;
    dragRef.current = null;
    setDragging(false);
    if (
      releaseCapture &&
      drag !== null &&
      drag.captured &&
      event.currentTarget.hasPointerCapture(event.pointerId)
    ) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };

  const handlePointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    finishDrag(event, true);
  };

  const handlePointerCancel = (event: ReactPointerEvent<HTMLDivElement>) => {
    finishDrag(event, true);
  };

  /** 未捕获就离开 stage 时丢弃拖拽起点，避免指针回到 stage 后无 pointerdown 也被拖动。 */
  const handlePointerLeave = () => {
    const drag = dragRef.current;
    if (drag !== null && !drag.captured) {
      dragRef.current = null;
      setDragging(false);
    }
  };

  const resetZoom = () => {
    setZoom(1);
    setOffset({ x: 0, y: 0 });
  };

  /**
   * 双击复位兜底：图片自身 onDoubleClick 负责常规路径；这里覆盖双击落在
   * 图片之外的 stage 空白区。拖动刚结束时 dragMovedRef 为 true，不触发复位，
   * 避免“拖完松手误触双击”把视图跳回 100%。
   */
  const handleStageDoubleClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (annotating || zoom <= 1) return;
    const target = event.target;
    if (
      typeof target === "object" &&
      target !== null &&
      "closest" in target &&
      typeof (target as Element).closest === "function" &&
      (target as Element).closest("button, a, input, select, textarea, [role='button']") !== null
    ) {
      return;
    }
    if (dragMovedRef.current) {
      dragMovedRef.current = false;
      return;
    }
    resetZoom();
  };

  /**
   * 复制当前视图：有标注时把标注烧进原图再复制，否则复制原图。
   * 合成失败（例如画布被污染）时回退到原图，避免点了复制没有任何反应。
   */
  const copyCurrent = useCallback(() => {
    const image = imageRef.current;
    if (shapes.length === 0 || image === null) {
      onCopy();
      return;
    }
    const dataUrl = composeAnnotatedPng(image, shapes);
    if (dataUrl === null) {
      onCopy();
      return;
    }
    onCopyAnnotated(dataUrl);
  }, [onCopy, onCopyAnnotated, shapes]);

  /**
   * 退出编辑时连同形状一起清空：预览必须回到原图，不能把标注画布当成交互结果
   * 继续覆盖在图片上；重新进入标注也从空白开始。
   */
  const exitAnnotating = useCallback(() => {
    setAnnotating(false);
    setShapes([]);
  }, []);

  /**
   * 「完成」= 复制当前结果后退出编辑：有标注时导出标注图，没有标注时复制的
   * 就是原图；用户不需要再点一次「复制」。Esc 只退出编辑、不碰剪贴板，
   * 输入框里的中间态因此可以随时放弃。
   */
  const finishAnnotating = useCallback(() => {
    copyCurrent();
    exitAnnotating();
  }, [copyCurrent, exitAnnotating]);

  /* 每次渲染刷新操作句柄：全局快捷键总是拿到最新的标注状态。 */
  if (actionsRef !== undefined) {
    actionsRef.current = {
      escape: () => {
        if (!annotating) return false;
        exitAnnotating();
        return true;
      },
      undo: () => {
        if (!annotating || shapes.length === 0) return false;
        setShapes((current) => undoLastShape(current));
        return true;
      },
      copy: () => {
        /* 编辑态按复制快捷键等于「完成」：导出当前标注图并退出编辑，
           不再停在标注画布上。普通预览仍只复制、不改变界面。 */
        if (annotating) {
          finishAnnotating();
          return;
        }
        copyCurrent();
      },
      annotationActive: () => annotating,
    };
  }

  const resolution = formatResolution(item.width, item.height);

  return (
    <div
      ref={overlayRef}
      className="preview-overlay"
      role="dialog"
      aria-modal="true"
      aria-label="媒体预览"
      tabIndex={-1}
      onKeyDown={handleOverlayKeyDown}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="preview-top">
        <div className="preview-heading">
          <span className="preview-title">{preview.filename}</span>
          <span className="preview-subtitle">
            <span>{item.kind === "video" ? "视频" : "图片"}</span>
            <span className="hero-divider" />
            <span>{formatRelative(item.createdAt)}</span>
            <span className="hero-divider" />
            <span>{formatBytes(item.size)}</span>
            {resolution ? (
              <>
                <span className="hero-divider" />
                <span>{resolution}</span>
              </>
            ) : null}
          </span>
        </div>
        <div className="preview-actions">
          {isImage && !annotating ? (
            <button
              type="button"
              className="button"
              onClick={() => setAnnotating(true)}
              title="在图片上添加箭头或画框"
            >
              <AnnotateGlyph />
              标注
            </button>
          ) : null}
          {annotating ? null : (
            <button
              type="button"
              className="button"
              onClick={copyCurrent}
              title={
                shapes.length > 0
                  ? "复制带标注的图片（" + COPY_SHORTCUT_LABEL + "）"
                  : "复制到剪贴板（" + COPY_SHORTCUT_LABEL + "）"
              }
            >
              <CopyGlyph />
              复制
            </button>
          )}
          <button type="button" className="icon-button" onClick={onClose} aria-label="关闭预览（Esc）">
            <CloseGlyph />
          </button>
        </div>
      </div>

      <div
        ref={stageRef}
        className={
          "preview-stage" +
          (zoom > 1 ? (dragging ? " is-grabbing" : " is-grab") : "") +
          (switchingItem ? " is-switching" : "")
        }
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerCancel}
        onPointerLeave={handlePointerLeave}
        onDoubleClick={handleStageDoubleClick}
      >
        <button
          type="button"
          className="preview-nav is-prev"
          onClick={() => onNavigate(-1)}
          disabled={annotating || index <= 0}
          aria-label="上一项"
        >
          <ChevronLeftGlyph />
        </button>

        {isImage ? (
          <div
            className="preview-image-frame"
            style={{ transform: "translate(" + offset.x + "px, " + offset.y + "px) scale(" + zoom + ")" }}
          >
            <img
              ref={imageRef}
              className="preview-image"
              src={preview.url}
              alt={preview.filename}
              width={preview.width ?? undefined}
              height={preview.height ?? undefined}
              draggable={false}
              /* 预览协议带 ACAO，标注导出才能把这张图画进 canvas 而不被污染。 */
              crossOrigin="anonymous"
              onDoubleClick={() => (zoom > 1 ? resetZoom() : applyZoom(2))}
            />
            <AnnotationCanvas
              shapes={shapes}
              tool={annotationTool}
              color={annotationColor}
              editing={annotating}
              onCommit={(shape) => setShapes((current) => [...current, shape])}
            />
          </div>
        ) : (
          <video
            key={preview.token}
            ref={videoRef}
            className="preview-video"
            src={preview.url}
            controls
            controlsList="nodownload noplaybackrate"
            disablePictureInPicture
            playsInline
            preload="metadata"
            muted={muted}
          />
        )}

        <button
          type="button"
          className="preview-nav is-next"
          onClick={() => onNavigate(1)}
          disabled={annotating || index >= total - 1}
          aria-label="下一项"
        >
          <ChevronRightGlyph />
        </button>
      </div>

      <div className="preview-bottom">
        <span className="preview-counter">
          {String(index + 1).padStart(2, "0")} / {String(total).padStart(2, "0")}
        </span>
        <span className="preview-hint">
          {annotating
            ? "拖动绘制 · " + UNDO_SHORTCUT_LABEL + " 撤销 · " + COPY_SHORTCUT_LABEL + " 复制并退出 · Esc 退出"
            : isImage
              ? shapes.length > 0
                ? "已有标注 · 复制会导出标注图 · 滚轮缩放 · ← → 切换"
                : "滚轮缩放 · 双击复位 · ← → 切换 · Esc 关闭"
              : "← → 切换 · Esc 关闭 · " + COPY_SHORTCUT_LABEL + " 复制"}
        </span>
        {annotating ? (
          <AnnotationToolbar
            tool={annotationTool}
            color={annotationColor}
            shapeCount={shapes.length}
            onToolChange={setAnnotationTool}
            onColorChange={setAnnotationColor}
            onUndo={() => setShapes((current) => undoLastShape(current))}
            onClear={() => setShapes([])}
            onDone={finishAnnotating}
          />
        ) : isImage ? (
          <div className="zoom-bar">
            <button type="button" className="rate-option" onClick={() => applyZoom(zoom - 0.5)} aria-label="缩小">
              −
            </button>
            <span className="zoom-value">{Math.round(zoom * 100)}%</span>
            <button type="button" className="rate-option" onClick={() => applyZoom(zoom + 0.5)} aria-label="放大">
              +
            </button>
          </div>
        ) : (
          <div className="rate-bar" role="group" aria-label="播放速度">
            {[0.5, 0.75, 1, 1.25, 1.5, 2].map((value) => (
              <button
                key={value}
                type="button"
                className={"rate-option" + (rate === value ? " is-active" : "")}
                aria-pressed={rate === value}
                onClick={() => setRate(value)}
              >
                {value}x
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------- 主应用 ---------- */

export function App() {
  const [environment, setEnvironment] = useState<EnvironmentInfo | null>(null);
  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  /* 侧栏与空态只展示可读取设备；离线设备仍留在 devices 里，由 Provider 决定是否自动切回。 */
  const onlineDevices = visibleDevices(devices);
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const [devicesLoading, setDevicesLoading] = useState(true);
  const [devicesError, setDevicesError] = useState<string | null>(null);
  /* ADB 版本冲突/探测失败：只用于本机排障，不写入任何日志内容。 */
  const [adbDiagnostics, setAdbDiagnostics] = useState<AdbDiagnostics | null>(null);
  const [media, setMedia] = useState<MediaSnapshot | null>(null);
  const [screenshotsOnly, setScreenshotsOnly] = useState(false);
  const [screenshotScan, setScreenshotScan] = useState<MediaSnapshot["screenshotScan"]>();
  const [mediaLoading, setMediaLoading] = useState(false);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [lastCheckedAt, setLastCheckedAt] = useState<number | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [preview, setPreview] = useState<OpenPreviewState | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [thumbStats, setThumbStats] = useState<ThumbStats>(EMPTY_THUMB_STATS);
  const [epoch, setEpoch] = useState(0);
  const [clock, setClock] = useState(() => Date.now());
  const [preferences, setPreferences] = useState<AppPreferences>(() => loadPreferences());
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [qrToolOpen, setQrToolOpen] = useState(false);
  const qrToolTriggerRef = useRef<HTMLButtonElement | null>(null);
  const [iosInstallTarget, setIosInstallTarget] = useState<DeviceInfo | null>(null);
  const [availableUpdate, setAvailableUpdate] = useState<UpdateCheckResult | null>(null);
  const [updatePromptDismissed, setUpdatePromptDismissed] = useState(false);
  const [updatePromptForcedOpen, setUpdatePromptForcedOpen] = useState(false);
  const [skippedUpdateVersion, setSkippedUpdateVersion] = useState<string | null>(() =>
    loadSkippedUpdateVersion(),
  );
  const updateCheckSeqRef = useRef(0);
  /* 设备已枚举但 activeKey 为空超过阈值时，骨架屏切换为可重试提示。 */
  const [devicePendingTimedOut, setDevicePendingTimedOut] = useState(false);

  const activeKeyRef = useRef<string | null>(null);
  /* 设备/媒体请求代际：并发响应只允许最新一次落地，旧快照直接丢弃。 */
  const deviceRequestSeqRef = useRef(0);
  const mediaRequestSeqRef = useRef(0);
  /* 手动选择设备时等待的目标 key；确认前轮询不能把 activeKey 回退到旧设备。 */
  const pendingDeviceKeyRef = useRef<string | null>(null);
  const pendingDeviceTimerRef = useRef<number | undefined>(undefined);
  /* 复制/截图/APK 等非 React 回调里需要读取当前设备（kind / 名称 / key）。 */
  const activeDeviceRef = useRef<DeviceInfo | null>(null);
  /* 主窗口截屏 / Cmd(Ctrl)+V 粘贴在飞时忽略连按。 */
  const screenShortcutBusyRef = useRef(false);
  const pasteShortcutBusyRef = useRef(false);
  const itemsRef = useRef<MediaItemInfo[]>([]);
  /* 已应用的媒体快照：用于判断轮询结果是否与当前列表完全一致。 */
  const mediaRef = useRef<MediaSnapshot | null>(null);
  /* 自动刷新档的「最近一次内容变化/回到前台」时刻；固定档不读取它。 */
  const mediaChangedAtRef = useRef(Date.now());
  const refreshChangedMediaRef = useRef<((deviceKey: string) => void) | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const previewRef = useRef<OpenPreviewState | null>(null);
  /* 预览层暴露的标注操作句柄；只在预览打开期间有值。 */
  const previewActionsRef = useRef<PreviewActions | null>(null);
  const previewOpenSeqRef = useRef(0);
  const toastTimerRef = useRef<number | undefined>(undefined);
  /* ADB 冲突只提示一次；冲突解除后再出现才重新提示。 */
  const adbConflictNotifiedRef = useRef(false);
  const readyReportedRef = useRef(false);
  /* 「传输文字」输入框：↑ 从首张媒体回来时把焦点和光标放到文本末尾。 */
  const messageInputRef = useRef<HTMLInputElement | null>(null);

  const items = media?.items ?? [];
  itemsRef.current = items;
  mediaRef.current = media;
  selectedIdRef.current = selectedId;
  previewRef.current = preview;

  const pushToast = useCallback((text: string, tone: ToastTone = "info") => {
    if (toastTimerRef.current !== undefined) {
      window.clearTimeout(toastTimerRef.current);
    }
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToast({ id, text, tone });
    toastTimerRef.current = window.setTimeout(() => {
      setToast((current) => (current && current.id === id ? null : current));
    }, TOAST_DURATION_MS);
  }, []);

  /* 自动化脚本控制台入口：仅在主进程接入该能力时显示（旧主进程下不出现）。 */
  const [automationEntryVisible] = useState(() => canLaunchAutomationConsole());
  /* 投屏入口：仅在主进程接入 mirror IPC 时显示。 */
  const [mirrorEntryVisible] = useState(() => typeof window.desktop.openMirrorWindow === "function");

  const openAutomationConsole = useCallback(() => {
    if (!preferences.experimentalFeatures) {
      return;
    }
    void automationBridge.openConsole().catch((error: unknown) => {
      pushToast(sanitizeAutomationError(error), "error");
    });
  }, [preferences.experimentalFeatures, pushToast]);

  /* 投屏开关：开启后按设置决定是否把首页藏起来（默认隐藏）；关掉开关则回到首页。 */
  const [mirrorOn, setMirrorOn] = useState(false);
  const [mirrorBusy, setMirrorBusy] = useState(false);
  const mirrorOnRef = useRef(false);
  /* 本次投屏是否真的隐藏了首页：只有隐藏过才把「首页重新可见」当作投屏结束。
     关闭「投屏时隐藏首页」后，窗口被短暂遮挡再恢复 Visibility 也会变化，不能误复位顶栏开关。 */
  const mirrorHidHomeRef = useRef(false);

  const toggleMirror = useCallback(() => {
    if (mirrorOnRef.current) {
      mirrorOnRef.current = false;
      mirrorHidHomeRef.current = false;
      setMirrorOn(false);
      void window.desktop.closeMirrorWindow().catch(() => undefined);
      return;
    }
    if (mirrorBusy) {
      return;
    }
    setMirrorBusy(true);
    void window.desktop.openMirrorWindow({ hideHome: preferences.mirrorHideHome })
      .then(() => {
        mirrorOnRef.current = true;
        mirrorHidHomeRef.current = preferences.mirrorHideHome;
        setMirrorOn(true);
      })
      .catch((error: unknown) => {
        pushToast(sanitizeError(error), "error");
      })
      .finally(() => {
        setMirrorBusy(false);
      });
  }, [mirrorBusy, preferences.mirrorHideHome, pushToast]);

  /* 投屏时首页被隐藏；首页重新可见说明投屏已经结束，把开关复位。
     只对「本次确实隐藏过首页」的投屏生效；关闭「投屏时隐藏首页」后窗口被遮挡/恢复的
     Visibility 变化不能当成投屏结束，否则顶栏开关会与实际窗口状态不一致。无论是否隐藏，
     投屏窗口真正关闭都由主进程推送的事件兜底复位。 */
  useEffect(() => {
    const sync = () => {
      if (document.visibilityState !== "visible" || !mirrorHidHomeRef.current) return;
      mirrorHidHomeRef.current = false;
      mirrorOnRef.current = false;
      setMirrorOn(false);
    };
    document.addEventListener("visibilitychange", sync);
    const unsubscribeClosed = window.desktop.onMirrorWindowClosed(() => {
      mirrorHidHomeRef.current = false;
      mirrorOnRef.current = false;
      setMirrorOn(false);
    });
    return () => {
      document.removeEventListener("visibilitychange", sync);
      unsubscribeClosed();
    };
  }, []);

  const releaseToken = useCallback((token: string) => {
    void window.desktop.releasePreview(token).catch(() => undefined);
  }, []);

  const closePreview = useCallback(() => {
    previewOpenSeqRef.current += 1;
    const current = previewRef.current;
    if (!current) {
      return;
    }
    releaseToken(current.payload.token);
    setPreview(null);
  }, [releaseToken]);

  const toggleScreenshots = () => {
    // 过滤前后的设备相同，仍必须作废旧轮询、重试与在途预览。
    mediaRequestSeqRef.current += 1;
    closePreview();
    setSelectedId(null);
    setMedia(null);
    setMediaError(null);
    setMediaLoading(true);
    setScreenshotScan(undefined);
    setScreenshotsOnly((active) => !active);
  };

  /* 挂载时落盘一次归一化后的偏好（含历史字段迁移）；跨窗口同步走 storage/可见性监听，
     避免隐藏态主窗口用旧内存覆盖投屏窗口刚写入的设置。 */
  useEffect(() => {
    savePreferences(loadPreferences());
    const syncFromStorage = () => {
      const next = loadPreferences();
      setPreferences((current) =>
        JSON.stringify(current) === JSON.stringify(next) ? current : next,
      );
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === preferencesStorageKey()) {
        syncFromStorage();
      }
    };
    const onVisibility = () => {
      if (!document.hidden) syncFromStorage();
    };
    window.addEventListener("storage", onStorage);
    window.addEventListener("focus", syncFromStorage);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("focus", syncFromStorage);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  /* Windows：把设置页选择的 iPhone 连接通道同步给 sidecar。
     隐藏态由投屏窗口自己同步，避免两个窗口并发重复触发通道重置。 */
  useEffect(() => {
    if (environment?.platform !== "win32" || document.hidden) {
      return;
    }
    void window.desktop.setIphoneChannel(preferences.iphoneChannel).catch((error: unknown) => {
      pushToast(sanitizeError(error), "error");
    });
  }, [environment?.platform, preferences.iphoneChannel, pushToast]);

  const closeSettings = useCallback(() => setSettingsOpen(false), []);

  const openUpdatePrompt = useCallback(() => {
    if (availableUpdate === null) return;
    if (previewRef.current !== null) closePreview();
    setUpdatePromptDismissed(false);
    setUpdatePromptForcedOpen(true);
  }, [availableUpdate, closePreview]);

  const handleUpdateRemindLater = useCallback(() => {
    setUpdatePromptDismissed(true);
    setUpdatePromptForcedOpen(false);
  }, []);

  const handleSkipUpdateVersion = useCallback((version: string) => {
    saveSkippedUpdateVersion(version);
    setSkippedUpdateVersion(version);
    setUpdatePromptDismissed(true);
    setUpdatePromptForcedOpen(false);
  }, []);

  const handleSettingsUpdateChecked = useCallback((result: UpdateCheckResult) => {
    if (result.updateAvailable && result.asset !== null) {
      setAvailableUpdate((current) => {
        if (current?.latestVersion !== result.latestVersion) {
          setUpdatePromptDismissed(false);
          setUpdatePromptForcedOpen(false);
        }
        return result;
      });
      return;
    }
    setAvailableUpdate(null);
    setUpdatePromptForcedOpen(false);
  }, []);

  /* 启动后静默检查一次更新（自检模式跳过）；网络失败不打扰用户。 */
  useEffect(() => {
    const seq = updateCheckSeqRef.current + 1;
    updateCheckSeqRef.current = seq;
    setAvailableUpdate(null);
    setUpdatePromptDismissed(false);
    setUpdatePromptForcedOpen(false);
    if (!shouldAutoCheckUpdate(environment, typeof window.desktop.checkUpdate === "function")) {
      return;
    }
    const apiOrigin = preferences.textApiOrigin;
    const timer = window.setTimeout(() => {
      void window.desktop
        .checkUpdate({ apiOrigin })
        .then((result) => {
          if (seq !== updateCheckSeqRef.current) return;
          if (result.updateAvailable && result.asset !== null) {
            setAvailableUpdate(result);
          } else {
            setAvailableUpdate(null);
          }
        })
        .catch(() => {
          /* 启动检查静默失败，不影响主流程；用户仍可在设置页手动检查。 */
        });
    }, 1200);
    return () => {
      window.clearTimeout(timer);
    };
  }, [environment, preferences.textApiOrigin]);

  const otherOverlayOpen =
    settingsOpen || qrToolOpen || iosInstallTarget !== null || preview !== null;
  const updatePromptAutoVisible = shouldShowUpdatePrompt(
    availableUpdate,
    skippedUpdateVersion,
    updatePromptDismissed,
  );
  const updatePromptOpen =
    availableUpdate !== null &&
    !otherOverlayOpen &&
    (updatePromptForcedOpen || updatePromptAutoVisible);
  const showUpdateBadge =
    shouldShowUpdateBadge(availableUpdate, skippedUpdateVersion) && !updatePromptOpen;

  const closeQrTool = useCallback(() => {
    setQrToolOpen(false);
    /* 点击按钮在部分平台不会聚焦按钮；关闭后显式把焦点还给顶栏触发按钮。 */
    window.requestAnimationFrame(() => {
      qrToolTriggerRef.current?.focus({ preventScroll: true });
    });
  }, []);

  const openQrTool = useCallback(() => {
    /* 与设置页一样：打开小工具前关掉落着的预览，避免两个模态共用方向键，并刷新本地偏好。 */
    if (previewRef.current !== null) closePreview();
    setPreferences(loadPreferences());
    setQrToolOpen(true);
  }, [closePreview]);

  const updatePreferences = useCallback((patch: Partial<AppPreferences>) => {
    setPreferences((current) => {
      const next = { ...current, ...patch };
      savePreferences(next);
      return next;
    });
  }, []);

  const updateMonitorRecentVisitsMinutes = useCallback((minutes: number) => {
    const normalized = normalizeRecentVisitsMinutes(minutes);
    setPreferences((current) => {
      if (current.monitorRecentVisitsMinutes === normalized) {
        return current;
      }
      const next = { ...current, monitorRecentVisitsMinutes: normalized };
      savePreferences(next);
      return next;
    });
  }, []);

  const resetPreferences = useCallback(() => {
    const next = { ...DEFAULT_PREFERENCES };
    savePreferences(next);
    setPreferences(next);
  }, []);

  const openSettings = useCallback(() => {
    /* 设置层与预览层互斥：避免方向键/复制同时落在两个模态上。 */
    if (previewRef.current !== null) {
      closePreview();
    }
    setPreferences(loadPreferences());
    setSettingsOpen(true);
  }, [closePreview]);

  const applyMediaSnapshot = useCallback(
    (snapshot: MediaSnapshot, requestSeq: number, requestedDeviceKey: string) => {
      /* 旧代际或已切设备的响应直接丢弃：retryMedia 固定发起时的 deviceKey，
         不能让旧设备的列表写进新设备，也不能让旧响应覆盖当前列表。 */
      if (
        !shouldApplyMediaSnapshot({
          requestSeq,
          latestSeq: mediaRequestSeqRef.current,
          requestedDeviceKey,
          currentDeviceKey: activeKeyRef.current,
          snapshotDeviceKey: snapshot.deviceKey,
        })
      ) {
        return;
      }
      /* 列表逐项一致时跳过 setMedia/setSelectedId：保持首次加载（mediaRef 为空）、
       设备切换（applyDevicesSnapshot 已清空 media）与增删项（长度/内容不同）都会
       走完整更新，不会漏掉默认选中第一项的语义；这里仅刷新时间戳与错误状态。 */
      const applied = mediaRef.current;
      if (!applied || !sameMediaItems(applied.items, snapshot.items)) {
        /* 自动档根据这里的时间决定 3/5/10 秒节奏；手动刷新也走同一条路径。 */
        mediaChangedAtRef.current = Date.now();
        setMedia(snapshot);
        const list = snapshot.items;
        setSelectedId((current) => {
          if (current && list.some((item) => item.id === current)) {
            return current;
          }
          return list.length > 0 ? list[0].id : null;
        });
      }
      setLastCheckedAt(snapshot.refreshedAt);
      setScreenshotScan(snapshot.screenshotScan);
      setMediaError(null);
      setMediaLoading(false);
    },
    [],
  );

  const applyDevicesSnapshot = useCallback(
    (snapshot: DevicesSnapshot, requestSeq: number) => {
      /* 旧代际或未完成的手动选择：轮询响应不能把 activeKey 回退到切换前的设备。 */
      if (
        !shouldApplyDeviceSnapshot({
          requestSeq,
          latestSeq: deviceRequestSeqRef.current,
          pendingDeviceKey: pendingDeviceKeyRef.current,
          snapshotActiveKey: snapshot.activeKey,
          snapshotDeviceKeys: snapshot.devices.map((device) => device.key),
        })
      ) {
        return;
      }
      const pending = pendingDeviceKeyRef.current;
      if (
        pending !== null &&
        (snapshot.activeKey === pending || !snapshot.devices.some((device) => device.key === pending))
      ) {
        /* 选择已确认或目标设备已消失：解除门控，后续轮询按真实状态落地。 */
        pendingDeviceKeyRef.current = null;
      }
      const changed = activeKeyRef.current !== snapshot.activeKey;
      if (changed) {
        activeKeyRef.current = snapshot.activeKey;
        mediaRequestSeqRef.current += 1;
        setScreenshotsOnly(false);
        setScreenshotScan(undefined);
        setActiveKey(snapshot.activeKey);
        setEpoch((value) => value + 1);
        setThumbStats(EMPTY_THUMB_STATS);
        setSelectedId(null);
        closePreview();
        setMedia(null);
        setLastCheckedAt(null);
        setMediaError(null);
      } else if (snapshot.mediaChanged && snapshot.activeKey && pending === null) {
        refreshChangedMediaRef.current?.(snapshot.activeKey);
      }
      setDevices(snapshot.devices);
      setDevicesLoading(false);
      setDevicesError(null);
      setAdbDiagnostics(snapshot.diagnostics ?? null);
      const conflictText = adbConflictText(snapshot.diagnostics);
      if (conflictText) {
        if (!adbConflictNotifiedRef.current) {
          adbConflictNotifiedRef.current = true;
          pushToast(conflictText, "warning");
        }
      } else {
        adbConflictNotifiedRef.current = false;
      }
    },
    [closePreview, pushToast],
  );

  const selectDevice = useCallback(
    async (key: string) => {
      if (key === activeKeyRef.current) {
        return;
      }
      const requestSeq = ++deviceRequestSeqRef.current;
      /* 记下选择目标：在 activeKey 真正切到它之前，轮询里的旧快照一律丢弃。 */
      pendingDeviceKeyRef.current = key;
      setDevicePendingTimedOut(false);
      if (pendingDeviceTimerRef.current !== undefined) {
        window.clearTimeout(pendingDeviceTimerRef.current);
      }
      /* 选择请求长时间不返回时解除门控，避免所有设备快照被永久丢弃。 */
      pendingDeviceTimerRef.current = window.setTimeout(() => {
        if (pendingDeviceKeyRef.current === key) {
          pendingDeviceKeyRef.current = null;
        }
      }, DEVICE_PENDING_TIMEOUT_MS);
      try {
        const snapshot = await window.desktop.selectDevice(key);
        applyDevicesSnapshot(snapshot, requestSeq);
      } catch (error) {
        pushToast(sanitizeError(error), "error");
      } finally {
        if (deviceRequestSeqRef.current === requestSeq) {
          /* 本次选择已是最新请求：结束等待，让后续快照按真实状态落地。 */
          pendingDeviceKeyRef.current = null;
          if (pendingDeviceTimerRef.current !== undefined) {
            window.clearTimeout(pendingDeviceTimerRef.current);
            pendingDeviceTimerRef.current = undefined;
          }
        }
      }
    },
    [applyDevicesSnapshot, pushToast],
  );

  const retryDevices = useCallback(async () => {
    const requestSeq = ++deviceRequestSeqRef.current;
    setDevicesLoading(true);
    try {
      const snapshot = await window.desktop.listDevices();
      applyDevicesSnapshot(snapshot, requestSeq);
      /* 快照可能被更新的一次手动选择挡下；本次仍是最新请求时要收尾，避免 loading 永久为 true。 */
      if (deviceRequestSeqRef.current === requestSeq) {
        setDevicesLoading(false);
      }
    } catch (error) {
      if (deviceRequestSeqRef.current === requestSeq) {
        setDevicesError(sanitizeError(error));
        setDevicesLoading(false);
      }
    }
  }, [applyDevicesSnapshot]);

  const retryMedia = useCallback(async () => {
    const deviceKey = activeKeyRef.current;
    if (!deviceKey) {
      return;
    }
    const requestSeq = ++mediaRequestSeqRef.current;
    setMediaLoading(true);
    setMediaError(null);
    try {
      const snapshot = await window.desktop.listMedia(screenshotsOnly ? { iosScreenshotsFor: deviceKey } : undefined);
      /* 落地前比对发起时固定的 deviceKey：切设备后旧响应不能写进新设备。 */
      applyMediaSnapshot(snapshot, requestSeq, deviceKey);
    } catch (error) {
      /* 旧请求的错误同样丢弃，避免把上一个设备的失败显示到新设备。 */
      if (mediaRequestSeqRef.current === requestSeq && activeKeyRef.current === deviceKey) {
        setMediaError(sanitizeError(error));
        setMediaLoading(false);
      }
    }
  }, [applyMediaSnapshot, screenshotsOnly]);

  /* P3-1：设备已连接但迟迟没有 activeKey 时给出兜底提示与重试入口，不再永久骨架屏。 */
  const retryPendingDevice = useCallback(() => {
    setDevicePendingTimedOut(false);
    void retryDevices();
  }, [retryDevices]);

  useEffect(() => {
    const waiting =
      onlineDevices.length > 0 && activeKey === null && !devicesLoading && devicesError === null;
    if (!waiting) {
      setDevicePendingTimedOut(false);
      return;
    }
    const timer = window.setTimeout(() => {
      setDevicePendingTimedOut(true);
    }, DEVICE_PENDING_TIMEOUT_MS);
    return () => window.clearTimeout(timer);
  }, [onlineDevices.length, activeKey, devicesLoading, devicesError]);

  const registerThumbResult = useCallback((id: string, ok: boolean) => {
    setThumbStats((current) => {
      if (ok && current.loaded.has(id)) {
        return current;
      }
      if (!ok && current.failed.has(id)) {
        return current;
      }
      const loaded = new Set(current.loaded);
      const failed = new Set(current.failed);
      if (ok) {
        loaded.add(id);
        failed.delete(id);
      } else {
        failed.add(id);
        loaded.delete(id);
      }
      return { loaded, failed };
    });
  }, []);

  const openPreviewAt = useCallback(
    async (index: number) => {
      const list = itemsRef.current;
      if (index < 0 || index >= list.length) {
        return;
      }
      const item = list[index];
      const seq = previewOpenSeqRef.current + 1;
      previewOpenSeqRef.current = seq;
      try {
        const payload = await window.desktop.openPreview(item.id);
        if (seq !== previewOpenSeqRef.current) {
          releaseToken(payload.token);
          return;
        }
        const previous = previewRef.current;
        if (previous) {
          releaseToken(previous.payload.token);
        }
        setPreview({ itemId: item.id, index, payload });
      } catch (error) {
        pushToast(sanitizeError(error), "error");
      }
    },
    [pushToast, releaseToken],
  );

  const openPreviewItem = useCallback(
    (item: MediaItemInfo) => {
      const index = itemsRef.current.findIndex((candidate) => candidate.id === item.id);
      void openPreviewAt(index >= 0 ? index : 0);
    },
    [openPreviewAt],
  );

  const navigatePreview = useCallback(
    (delta: number) => {
      const current = previewRef.current;
      if (!current) {
        return;
      }
      const list = itemsRef.current;
      const currentIndex = list.findIndex((item) => item.id === current.itemId);
      const base = currentIndex >= 0 ? currentIndex : current.index;
      const nextIndex = base + delta;
      if (nextIndex < 0 || nextIndex >= list.length) {
        pushToast(delta < 0 ? "已经是第一项。" : "已经是最后一项。", "info");
        return;
      }
      void openPreviewAt(nextIndex);
    },
    [openPreviewAt, pushToast],
  );

  const copyItem = useCallback(
    async (item: MediaItemInfo) => {
      const deviceKey = activeKeyRef.current;
      if (!deviceKey) {
        pushToast("请先连接并选择手机。", "info");
        return;
      }
      try {
        if (item.kind === "video") {
          /* 视频复制由主进程取完整原文件（>150MB 在 main/sidecar 双重拒绝）。 */
          const result = await window.desktop.copyVideo({ deviceKey, itemId: item.id });
          pushToast(
            result.ok ? "复制成功" : "复制视频失败。",
            result.ok ? "success" : "error",
          );
          return;
        }
        const payload = await window.desktop.openPreview(item.id);
        try {
          const result = await window.desktop.copyImage(payload.token);
          pushToast(result.ok ? "复制成功" : "复制图片失败。", result.ok ? "success" : "error");
        } finally {
          releaseToken(payload.token);
        }
      } catch (error) {
        pushToast(sanitizeError(error), "error");
      }
    },
    [pushToast, releaseToken],
  );

  /* 没有单选媒体时的 Command+C：当前设备是 Android 就复制一张真实截图。 */
  const copyAndroidScreen = useCallback(async () => {
    const device = activeDeviceRef.current;
    if (!device || device.kind !== "android") {
      pushToast("先选择一张媒体再复制。", "info");
      return;
    }
    try {
      const result = await window.desktop.captureScreen({ deviceKey: device.key });
      pushToast(
        result.ok ? "复制成功" : "获取屏幕截图失败。",
        result.ok ? "success" : "error",
      );
    } catch (error) {
      pushToast(sanitizeError(error), "error");
    }
  }, [pushToast]);

  /* 未投屏时直接复制当前手机画面，独立于媒体列表中选中的项目。 */
  const captureScreenShortcut = useCallback(async () => {
    if (screenShortcutBusyRef.current) {
      return;
    }
    const device = activeDeviceRef.current;
    if (!device) {
      pushToast("请先连接手机。", "info");
      return;
    }
    if (!supportsDeviceQuickShortcuts(device.kind)) {
      pushToast("截屏到剪贴板目前仅支持 Android、iPhone 与 HarmonyOS 设备。", "info");
      return;
    }
    const deviceKey = device.key;
    screenShortcutBusyRef.current = true;
    try {
      const result = await window.desktop.captureScreen({
        deviceKey,
        saveToGallery: preferences.screenshotToGallery,
      });
      if (activeKeyRef.current !== deviceKey) {
        return;
      }
      const feedback = captureScreenFeedback(result);
      pushToast(feedback.message, feedback.tone);
    } catch (error) {
      if (activeKeyRef.current !== deviceKey) {
        return;
      }
      pushToast(sanitizeError(error), "error");
    } finally {
      screenShortcutBusyRef.current = false;
    }
  }, [preferences.screenshotToGallery, pushToast]);

  /* 未投屏时的 Cmd(Ctrl)+V：文字由主进程读系统剪贴板并写入当前 Android / iPhone / HarmonyOS 手机。 */
  const pasteClipboardShortcut = useCallback(async () => {
    if (pasteShortcutBusyRef.current) {
      return;
    }
    const device = activeDeviceRef.current;
    if (!device) {
      pushToast("请先连接手机。", "info");
      return;
    }
    if (!supportsDeviceQuickShortcuts(device.kind)) {
      pushToast("粘贴文字到手机目前仅支持 Android、iPhone 与 HarmonyOS 设备。", "info");
      return;
    }
    const deviceKey = device.key;
    pasteShortcutBusyRef.current = true;
    try {
      await window.desktop.pasteClipboardToDevice({ deviceKey });
      if (activeKeyRef.current === deviceKey) {
        pushToast("电脑文字已粘贴到手机。", "success");
      }
    } catch (error) {
      if (activeKeyRef.current === deviceKey) {
        pushToast(sanitizeError(error), "error");
      }
    } finally {
      pasteShortcutBusyRef.current = false;
    }
  }, [pushToast]);

  const copySelected = useCallback(() => {
    const list = itemsRef.current;
    const item = selectedIdRef.current
      ? list.find((candidate) => candidate.id === selectedIdRef.current)
      : undefined;
    if (!item) {
      if (activeDeviceRef.current?.kind === "android") {
        void copyAndroidScreen();
        return;
      }
      pushToast("先选择一张媒体再复制。", "info");
      return;
    }
    void copyItem(item);
  }, [copyAndroidScreen, copyItem, pushToast]);

  const copyPreview = useCallback(() => {
    const current = previewRef.current;
    if (!current) {
      return;
    }
    const deviceKey = activeKeyRef.current;
    if (current.payload.kind === "video") {
      if (!deviceKey) {
        pushToast("请先连接并选择手机。", "info");
        return;
      }
      void (async () => {
        try {
          const result = await window.desktop.copyVideo({ deviceKey, itemId: current.itemId });
          pushToast(
            result.ok ? "复制成功" : "复制视频失败。",
            result.ok ? "success" : "error",
          );
        } catch (error) {
          pushToast(sanitizeError(error), "error");
        }
      })();
      return;
    }
    void (async () => {
      try {
        const result = await window.desktop.copyImage(current.payload.token);
        pushToast(result.ok ? "复制成功" : "复制图片失败。", result.ok ? "success" : "error");
      } catch (error) {
        pushToast(sanitizeError(error), "error");
      }
    })();
  }, [pushToast]);

  /** 复制预览里合成好的标注图（PNG data URL）：主进程只负责校验与写剪贴板。 */
  const copyPreviewAnnotated = useCallback(
    (dataUrl: string) => {
      void (async () => {
        try {
          const result = await window.desktop.copyAnnotatedImage({ dataUrl });
          pushToast(result.ok ? "复制成功" : "复制标注图片失败。", result.ok ? "success" : "error");
        } catch (error) {
          pushToast(sanitizeError(error), "error");
        }
      })();
    },
    [pushToast],
  );

  const moveSelection = useCallback((delta: number) => {
    const list = itemsRef.current;
    if (list.length === 0) {
      return;
    }
    const currentIndex = selectedIdRef.current
      ? list.findIndex((item) => item.id === selectedIdRef.current)
      : -1;
    const nextIndex =
      currentIndex < 0 ? 0 : Math.min(list.length - 1, Math.max(0, currentIndex + delta));
    const nextId = list[nextIndex].id;
    setSelectedId(nextId);
    /* 键盘移动选中项时把焦点一并带到新卡片：否则旧卡片仍是 activeElement，
       按方向键后它进入 :focus-visible（clay 焦点环），与新选中项同时出现，
       看起来像两个选中态。选中项的焦点环由 CSS 隐藏，只保留选中边框。 */
    const nextNode = document.querySelector<HTMLElement>(
      '[data-media-id="' + CSS.escape(nextId) + '"]',
    );
    nextNode?.focus({ preventScroll: true });
  }, []);

  const openSelected = useCallback(() => {
    const list = itemsRef.current;
    if (list.length === 0) {
      return;
    }
    const index = selectedIdRef.current
      ? list.findIndex((item) => item.id === selectedIdRef.current)
      : -1;
    void openPreviewAt(index >= 0 ? index : 0);
  }, [openPreviewAt]);

  /* ---------- 「传输文字」焦点链（与媒体单选共用一条链，AGENTS 产品基线） ---------- */

  /** 首张媒体上按 ↑：把焦点移回输入框并放到文本末尾；输入框禁用时返回 false。 */
  const focusMessageInputAtEnd = useCallback(() => {
    const input = messageInputRef.current;
    if (!input || input.disabled) {
      return false;
    }
    input.focus({ preventScroll: true });
    const end = input.value.length;
    input.setSelectionRange(end, end);
    input.scrollLeft = input.scrollWidth;
    return true;
  }, []);

  /** 输入框内连续第二次 ↓：选中第一张媒体，输入框失焦后键盘导航回到列表。 */
  const selectFirstMediaFromMessage = useCallback(() => {
    const list = itemsRef.current;
    if (list.length === 0) {
      return false;
    }
    setSelectedId(list[0].id);
    return true;
  }, []);

  /** 输入框获得焦点时清除媒体单选。 */
  const handleMessageInputFocus = useCallback(() => {
    setSelectedId(null);
  }, []);

  /* 环境与平台信息 */
  useEffect(() => {
    let cancelled = false;
    void window.desktop
      .environment()
      .then((info) => {
        if (cancelled) {
          return;
        }
        setEnvironment(info);
        document.body.dataset.platform = info.platform;
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  /* 设备轮询：可见时 2s 一次，窗口隐藏时完全停止；失败按 2/4/8/16s 退避。 */
  useEffect(() => {
    let cancelled = false;
    const { stop } = startVisiblePolling({
      request: async () => {
        /* 每轮分配代际号；设备快照落地前由 applyDevicesSnapshot 统一校验。 */
        const requestSeq = ++deviceRequestSeqRef.current;
        try {
          const probeMedia = preferences.autoMediaRefresh && activeDeviceRef.current?.kind === "harmony";
          const snapshot = await window.desktop.listDevices(probeMedia);
          if (!cancelled) {
            applyDevicesSnapshot(snapshot, requestSeq);
          }
          return true;
        } catch (error) {
          /* 只让仍是最新代际的失败落地，避免旧错误覆盖刚完成的手动选择。 */
          if (!cancelled && deviceRequestSeqRef.current === requestSeq) {
            setDevicesLoading(false);
            setDevicesError(sanitizeError(error));
          }
          return false;
        }
      },
      interval: () => DEVICE_POLL_INTERVAL_MS,
      backoff: DEVICE_POLL_BACKOFF_MS,
    });
    return () => {
      cancelled = true;
      stop();
    };
  }, [applyDevicesSnapshot, preferences.autoMediaRefresh]);

  /* 当前设备的媒体轮询：自动档按空闲时长在 3/5/10 秒间调整，固定档使用用户
     选择的间隔；预览打开不改变刷新节奏；窗口隐藏时完全停止。失败按
     3/6/12/24/30 秒退避，成功一次即恢复对应节奏。 */
  useEffect(() => {
    if (!activeKey) {
      setMedia(null);
      setMediaError(null);
      setMediaLoading(false);
      return;
    }
    let cancelled = false;
    /* 本轮轮询固定的设备 key：响应落地前必须与它和当前 activeKey 同时一致。 */
    const requestedDeviceKey = activeKey;
    mediaChangedAtRef.current = Date.now();
    setMediaLoading(true);
    const { stop, refreshOnChange } = startVisiblePolling({
      request: async () => {
        const requestSeq = ++mediaRequestSeqRef.current;
        try {
          const snapshot = await window.desktop.listMedia(
            screenshotsOnly ? { iosScreenshotsFor: requestedDeviceKey } : undefined,
          );
          if (cancelled) {
            return true;
          }
          applyMediaSnapshot(snapshot, requestSeq, requestedDeviceKey);
          return true;
        } catch (error) {
          if (!cancelled && mediaRequestSeqRef.current === requestSeq) {
            setMediaError(sanitizeError(error));
            setMediaLoading(false);
          }
          return false;
        }
      },
      /* 自动档看距上次内容变化的时长；预览打开不改变刷新节奏。 */
      interval: () =>
        resolveMediaPollInterval(preferences, {
          idleMs: Date.now() - mediaChangedAtRef.current,
        }),
      backoff: MEDIA_POLL_BACKOFF_MS,
    });
    if (preferences.autoMediaRefresh) {
      refreshChangedMediaRef.current = (key) => {
        if (key === requestedDeviceKey) refreshOnChange();
      };
    }
    return () => {
      cancelled = true;
      refreshChangedMediaRef.current = null;
      stop();
    };
  }, [
    activeKey,
    applyMediaSnapshot,
    screenshotsOnly,
    preferences.autoMediaRefresh,
    preferences.mediaPollIntervalMs,
  ]);

  /* 回到前台/重新聚焦时把自动档恢复到 3 秒节奏；窗口隐藏时轮询本身会停止。 */
  useEffect(() => {
    const markActive = () => {
      mediaChangedAtRef.current = Date.now();
    };
    const handleVisibilityChange = () => {
      if (!document.hidden) {
        markActive();
      }
    };
    window.addEventListener("focus", markActive);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      window.removeEventListener("focus", markActive);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, []);

  /* 预览对象被刷新移除时自动关闭 */
  useEffect(() => {
    const current = previewRef.current;
    if (!current) {
      return;
    }
    if (!items.some((item) => item.id === current.itemId)) {
      closePreview();
      pushToast("当前预览的媒体已不在列表中。", "info");
    }
  }, [items, closePreview, pushToast]);

  /* 选中项滚动到可见区域 */
  useEffect(() => {
    if (!selectedId) {
      return;
    }
    const node = document.querySelector('[data-media-id="' + CSS.escape(selectedId) + '"]');
    node?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [selectedId]);

  /* 键盘交互 */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }
      /* 设置页与小工具弹窗自己处理 Escape 与 Tab 焦点循环，其余按键不再操作背后的界面。 */
      if (settingsOpen || qrToolOpen) {
        return;
      }
      if (updatePromptOpen) {
        return;
      }
      const modifier = event.metaKey || event.ctrlKey;
      const copyShortcut = modifier && event.key.toLowerCase() === "c";
      const undoShortcut = isAnnotationUndoShortcut(event);
      /* 预览是模态层：Esc/方向键/复制必须先于可编辑元素判断，
         否则焦点意外留在输入框时 Esc 无法关闭预览。 */
      if (previewRef.current) {
        const actions = previewActionsRef.current;
        if (copyShortcut) {
          event.preventDefault();
          if (actions !== null) {
            actions.copy();
          } else {
            copyPreview();
          }
        } else if (undoShortcut) {
          /* 只在标注编辑态拦截 ⌘Z / Ctrl+Z；普通预览继续走系统默认行为。 */
          if (actions?.undo() ?? false) {
            event.preventDefault();
          }
        } else if (event.key === "Escape") {
          event.preventDefault();
          /* 标注编辑态下 Esc 只退出编辑，不关闭预览。 */
          if (!(actions?.escape() ?? false)) {
            closePreview();
          }
        } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
          event.preventDefault();
          if (actions?.annotationActive() ?? false) {
            return;
          }
          navigatePreview(event.key === "ArrowLeft" ? -1 : 1);
        }
        return;
      }
      const editableTarget = isEditableShortcutTarget(event.target);
      /* 输入框内保留原生编辑/复制行为；焦点链的按键由 TextTransferPanel 处理。 */
      if (editableTarget) {
        return;
      }
      const quickShortcut = deviceQuickShortcut({
        screenshotShortcut: preferences.screenshotShortcut,
        key: event.key,
        code: event.code,
        altKey: event.altKey,
        shiftKey: event.shiftKey,
        repeat: event.repeat,
        metaKey: event.metaKey,
        ctrlKey: event.ctrlKey,
        composing: event.isComposing || event.keyCode === 229,
        overlayOpen: settingsOpen || qrToolOpen || iosInstallTarget !== null || previewRef.current !== null || updatePromptOpen,
        editableTarget,
        mirrorActive: mirrorOnRef.current,
      });
      if (quickShortcut === "screenshot") {
        event.preventDefault();
        void captureScreenShortcut();
        return;
      }
      if (quickShortcut === "paste") {
        event.preventDefault();
        void pasteClipboardShortcut();
        return;
      }
      // 自定义组合（如 Ctrl+Shift+C）被连按或投屏守卫拦下时，也不能退回复制媒体。
      if (copyShortcut && !matchesScreenshotShortcut(event, preferences.screenshotShortcut)) {
        event.preventDefault();
        copySelected();
        return;
      }
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        moveSelection(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        moveSelection(1);
      } else if (event.key === "ArrowUp") {
        /* 第一张媒体上按 ↑：回到「传输文字」输入框末尾；否则在网格内向上移动。 */
        const firstItem = itemsRef.current[0];
        const activeElement = document.activeElement;
        const gridFocused =
          activeElement === null ||
          activeElement === document.body ||
          (activeElement instanceof HTMLElement &&
            activeElement.closest(".grid-scroll") !== null);
        if (
          firstItem &&
          gridFocused &&
          selectedIdRef.current === firstItem.id &&          focusMessageInputAtEnd()
        ) {
          event.preventDefault();
          return;
        }
        event.preventDefault();
        moveSelection(-GRID_COLUMN_ESTIMATE);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        moveSelection(GRID_COLUMN_ESTIMATE);
      } else if (event.key === "Enter") {
        event.preventDefault();
        openSelected();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    captureScreenShortcut,
    closePreview,
    copyPreview,
    copySelected,
    focusMessageInputAtEnd,
    iosInstallTarget,
    moveSelection,
    navigatePreview,
    openSelected,
    pasteClipboardShortcut,
    preferences.screenshotShortcut,
    settingsOpen,
    qrToolOpen,
    updatePromptOpen,
  ]);

  /* 供 --self-check 与外部只读观测：不包含文件名或设备 ID。 */
  useEffect(() => {
    const state: RendererState = {
      ready: true,
      devices: devices.length,
      activeKey,
      items: items.length,
      thumbnailsLoaded: thumbStats.loaded.size,
      thumbnailsFailed: thumbStats.failed.size,
      previewOpen: preview !== null,
      lastError: mediaError ?? devicesError,
    };
    window.__PMD_STATE__ = state;
  }, [devices, activeKey, items, thumbStats, preview, mediaError, devicesError]);

  useEffect(() => {
    if (readyReportedRef.current) {
      return;
    }
    readyReportedRef.current = true;
    void window.desktop.reportReady().catch(() => undefined);
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 5000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(
    () => () => {
      if (toastTimerRef.current !== undefined) {
        window.clearTimeout(toastTimerRef.current);
      }
      const current = previewRef.current;
      if (current) {
        void window.desktop.releasePreview(current.payload.token).catch(() => undefined);
      }
    },
    [],
  );

  const activeDevice = devices.find((device) => device.key === activeKey) ?? null;
  const adbConflict = adbConflictText(adbDiagnostics);
  activeDeviceRef.current = activeDevice;
  const text = useDeviceText(activeDevice, pushToast, preferences.textApiOrigin);
  const apk = useApkDelivery(activeDevice, pushToast, !devicesLoading);
  const previewIndex = preview ? items.findIndex((item) => item.id === preview.itemId) : -1;
  const previewItem = previewIndex >= 0 ? items[previewIndex] : null;
  const photoCount = items.filter((item) => item.kind === "image").length;
  const videoCount = items.filter((item) => item.kind === "video").length;
  const canFilterScreenshots = canFilterIosScreenshots(environment?.platform, activeDevice?.kind);
  const checkingScreenshots = screenshotsOnly && (screenshotScan?.pending ?? 0) > 0;
  const activeDeviceOffline = activeDevice !== null && isOfflineDevice(activeDevice);
  const iosInstallNeedsAfcChannel = iosInstallNeedsAfc(environment?.platform, activeDevice?.kind);
  const statusTone = devicesError
    ? "error"
    : activeDevice !== null && !activeDeviceOffline
      ? activeDevice.kind === "unsupported"
        ? "busy"
        : "ok"
      : activeDevice !== null
        ? onlineDevices.length > 0
          ? "busy"
          : "idle"
        : devicesLoading
          ? "busy"
          : "idle";
  const statusText = devicesError
    ? "设备读取失败"
    : activeDevice !== null && !activeDeviceOffline
      ? `${activeDevice.name} · ${kindLabel(activeDevice.kind)}`
      : activeDevice !== null
        ? onlineDevices.length > 0
          ? "正在切换设备…"
          : "设备离线，等待重新连接"
        : devicesLoading
          ? "正在查找设备…"
          : "等待连接手机";
  const showSkeleton = media === null || (mediaLoading && items.length === 0);
  const showReadError = mediaError !== null && items.length === 0;
  const showEmpty =
    media !== null && items.length === 0 && !mediaLoading && mediaError === null;
  const showNoDevice = onlineDevices.length === 0 && !devicesLoading;
  /* 全部设备都离线时不要伪装成「还没有连接手机」。 */
  const showOfflineOnly = showNoDevice && devices.length > 0 && devicesError === null;
  /* 设备已连接但 9 秒内仍未选中：给可重试提示，避免一直停在骨架屏。 */
  const showDevicePending = shouldShowDevicePending({
    deviceCount: onlineDevices.length,
    activeKey,
    devicesError,
    timedOut: devicePendingTimedOut,
  });

  return (
    <div className="app-shell" data-density={preferences.gridDensity} {...apk.dropHandlers}>
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">
            <BrandGlyph />
          </span>
          <span className="brand-title">Phone Media</span>
        </div>
        <div className="topbar-spacer" />
        <button
          type="button"
          ref={qrToolTriggerRef}
          className="topbar-action qr-tool-trigger"
          onClick={openQrTool}
          title="打开小工具"
          aria-label="打开小工具"
          aria-haspopup="dialog"
          aria-expanded={qrToolOpen}
        >
          <ToolsGlyph />
        </button>
        {mirrorEntryVisible ? (
          <button
            type="button"
            className="topbar-action topbar-switch"
            role="switch"
            aria-checked={mirrorOn}
            aria-busy={mirrorBusy}
            disabled={mirrorBusy}
            onClick={toggleMirror}
            title={
              mirrorOn
                ? "关闭投屏"
                : preferences.mirrorHideHome
                  ? "开启投屏（会隐藏首页）"
                  : "开启投屏（首页保持可见）"
            }
          >
            <MirrorGlyph />
            投屏
            <span className="topbar-switch-track" aria-hidden="true">
              <span className="topbar-switch-thumb" />
            </span>
          </button>
        ) : null}
        {automationEntryVisible && preferences.experimentalFeatures ? (
          <button
            type="button"
            className="topbar-action"
            onClick={openAutomationConsole}
            title="打开自动化脚本控制台"
          >
            <TerminalGlyph />
            自动化脚本
          </button>
        ) : null}
        {canInstallIosApp(
          environment?.platform,
          activeDevice?.kind,
          activeDevice?.name,
          activeDevice?.detail,
        ) ? (
          <button
            type="button"
            className="topbar-action"
            onClick={() => {
              if (iosInstallNeedsAfcChannel) {
                pushToast("Windows 安装 iOS 应用需要先切换到 AFC 通道：设置 → iPhone 连接通道 → AFC。", "error");
                return;
              }
              setIosInstallTarget(activeDevice ?? null);
            }}
            title={iosInstallNeedsAfcChannel
              ? "Windows 安装 iOS 应用需要先切换到 AFC 通道（设置 → iPhone 连接通道）"
              : "从 Volantis 链接安装应用到当前 iPhone（" + (environment?.platform === "win32" ? "Windows" : "macOS") + "）"}
          >
            <InstallGlyph />
            安装 iOS 应用
          </button>
        ) : null}
        {showUpdateBadge && availableUpdate ? (
          <button
            type="button"
            className="topbar-action topbar-update-pill"
            onClick={openUpdatePrompt}
            title={"发现新版本 v" + availableUpdate.latestVersion + "，点击查看更新"}
          >
            <span className="topbar-update-dot" aria-hidden="true" />
            发现 v{availableUpdate.latestVersion}
          </button>
        ) : null}
        <button type="button" className="topbar-action" onClick={openSettings} title="打开设置">
          <SettingsGlyph />
          设置
        </button>
        <div className="status" title={statusText}>
          <span className="status-dot" data-tone={statusTone} />
          <span>{statusText}</span>
        </div>
        <span className="status-meta">{formatMediaRefresh(lastCheckedAt, clock)}</span>
      </header>

      <div className="workspace">
        <aside className="sidebar">
          <div className="eyebrow">Devices / 设备</div>
          {onlineDevices.length > 0 ? (
            <div className="device-list">
              {onlineDevices.map((device) => {
                const active = device.key === activeKey;
                const unauthorized = device.detail.includes("未授权");
                return (
                  <button
                    type="button"
                    className={`device-card${active ? " is-active" : ""}`}
                    onClick={() => void selectDevice(device.key)}
                    aria-pressed={active}
                    key={device.key}
                  >
                    <span className="device-icon">
                      <DeviceGlyph kind={device.kind} />
                    </span>
                    <span className="device-info">
                      <span className="device-name-row">
                        <span className="device-name">{device.name}</span>
                        <span className="device-kind">{kindLabel(device.kind)}</span>
                      </span>
                      <span
                        className={`device-detail${unauthorized ? " device-unauthorized" : ""}`}
                      >
                        {device.detail}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
          ) : devicesLoading ? (
            <div className="device-list" aria-hidden="true">
              <div className="device-skeleton" />
              <div className="device-skeleton" />
            </div>
          ) : devicesError ? (
            <div className="sidebar-empty">
              {devicesError}
              <div className="state-actions">
                <button type="button" className="button" onClick={() => void retryDevices()}>
                  <RetryGlyph />
                  重试
                </button>
              </div>
            </div>
          ) : (
            <div className="sidebar-empty">
              {devices.length > 0
                ? "已连接的设备当前离线，等待手机重新上线。"
                : "还没有连接手机。请在手机开发者选项中打开 USB 调试并重新插线。"}
            </div>
          )}
          <div className="sidebar-footer">
            <div className="sidebar-footer-row">
              <span>APP</span>
              <span>{environment ? `v${environment.appVersion}` : "—"}</span>
            </div>
            <div className="sidebar-footer-row">
              <span>RUNTIME</span>
              <span>{environment ? `Electron ${environment.electronVersion}` : "—"}</span>
            </div>
            <div className="sidebar-footer-row">
              <span>DATA</span>
              <span>真实设备 · 本地读取</span>
            </div>
          </div>
        </aside>

        <main className="main">
          {adbConflict ? (
            <div className="banner" data-tone="warning" role="status">
              <span className="banner-text">{adbConflict}</span>
            </div>
          ) : null}
          <TextTransferPanel
            value={text.value}
            onChange={text.changeValue}
            onFocusInput={handleMessageInputFocus}
            onSelectFirstMedia={selectFirstMediaFromMessage}
            onSend={text.sendText}
            onFetch={text.fetchText}
            disabled={!text.canUse}
            busy={text.busy}
            deviceName={text.deviceName}
            inputRef={messageInputRef}
          />

          <section className="hero">
            <div className="hero-copy">
              <div className="eyebrow">Recent media</div>
              {canFilterScreenshots ? (
                <button
                  type="button"
                  className="screenshot-filter"
                  aria-pressed={screenshotsOnly}
                  onClick={toggleScreenshots}
                  onKeyDown={(event) => { if (event.key === "Enter") event.stopPropagation(); }}
                  title="在最近媒体中查找带系统截图标记的图片"
                >
                  <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.3">
                    <path d="M1.5 5V1.5H5M11 1.5h3.5V5M14.5 11v3.5H11M5 14.5H1.5V11" />
                    <rect x="4" y="5" width="8" height="6" rx=".5" />
                  </svg>
                  仅看截图
                </button>
              ) : null}
            </div>
            {screenshotsOnly ? (
              <div className="screenshot-count" role="status">
                {screenshotScan && checkingScreenshots
                  ? `正在识别 ${screenshotScan.total - screenshotScan.pending}/${screenshotScan.total} · `
                  : null}
                {screenshotScan ? `已找到 ${photoCount} 张截图` : mediaLoading ? "正在读取截图…" : null}
              </div>
            ) : (
              <div className="hero-stats">
                <div className="hero-stat">
                  <div className="hero-stat-value">{photoCount}</div>
                  <div className="hero-stat-label">Photos</div>
                </div>
                <div className="hero-stat">
                  <div className="hero-stat-value">{videoCount}</div>
                  <div className="hero-stat-label">Videos</div>
                </div>
              </div>
            )}
          </section>
          <div className="hero-rule" />

          <div className="grid-scroll">
            {screenshotsOnly && !!screenshotScan?.skipped ? (
              <div className="banner" role="status">
                已跳过 {screenshotScan.skipped} 张暂时无法读取、大小未知或超过 20 MB 的图片。
              </div>
            ) : null}
            {showNoDevice ? (
              <div className="state">
                <div className="state-display">{showOfflineOnly ? "Offline" : "No device"}</div>
                <div className="state-title">
                  {showOfflineOnly ? "设备当前离线" : "还没有连接手机"}
                </div>
                <div className="state-text">
                  {showOfflineOnly
                    ? "检测到已连接的手机，但当前处于离线状态。请重新插线或解锁手机，恢复连接后这里会自动显示最近媒体。"
                    : "用 USB 连接 iPhone 或 Android 手机；Android 需要先在开发者选项中打开 USB 调试，并在手机上允许本机调试。连接后这里会自动出现最近媒体。"}
                </div>
              </div>
            ) : showDevicePending ? (
              <div className="state">
                <div className="state-display">Preparing</div>
                <div className="state-title">设备已连接，正在准备媒体…</div>
                <div className="state-text">
                  已经识别到设备，但还没有选中可读取的媒体通道。请稍等片刻，或重试一次。
                </div>
                <div className="state-actions">
                  <button type="button" className="button button-primary" onClick={retryPendingDevice}>
                    <RetryGlyph />
                    重试
                  </button>
                </div>
              </div>
            ) : showReadError ? (
              <div className="state">
                <div className="state-display">Read failed</div>
                <div className="state-title">读取最近媒体失败</div>
                <div className="state-text">{mediaError}</div>
                <div className="state-actions">
                  <button
                    type="button"
                    className="button button-primary"
                    onClick={() => void retryMedia()}
                  >
                    <RetryGlyph />
                    重试
                  </button>
                </div>
              </div>
            ) : showSkeleton || (showEmpty && checkingScreenshots) ? (
              <div className="skeleton-grid" aria-hidden="true">
                {Array.from({ length: 18 }, (_, index) => (
                  <div className="skeleton-card" key={index}>
                    <div className="skeleton-thumb" />
                    <div className="skeleton-body">
                      <div className="skeleton-line" />
                      <div className="skeleton-line is-short" />
                    </div>
                  </div>
                ))}
              </div>
            ) : showEmpty && screenshotsOnly ? (
              <div className="state">
                <div className="state-title">最近媒体中未识别到截图</div>
                <div className="state-text">只显示保留系统截图标记的图片。编辑或转存后的截图可能没有这个标记。</div>
                <button type="button" className="button" onClick={toggleScreenshots}>查看全部最近媒体</button>
              </div>
            ) : showEmpty ? (
              <div className="state">
                <div className="state-display">Empty roll</div>
                <div className="state-title">这台手机还没有可读取的最近媒体</div>
                <div className="state-text">拍一张照片或录一段视频，列表会在几秒内自动刷新。</div>
              </div>
            ) : (
              <>
                {mediaError ? (
                  <div className="banner" role="status">
                    <span className="banner-text">刷新失败：{mediaError}</span>
                    <button type="button" className="button" onClick={() => void retryMedia()}>
                      重试
                    </button>
                  </div>
                ) : null}
                <div className="media-grid">
                  {items.map((item, index) => (
                    <MediaCard
                      item={item}
                      index={index}
                      selected={item.id === selectedId}
                      epoch={epoch}
                      onSelect={(target) =>
                        setSelectedId((current) =>
                          current === target.id ? null : target.id,
                        )
                      }
                      onOpen={openPreviewItem}
                      onThumbResult={registerThumbResult}
                      key={`${epoch}:${item.id}`}
                    />
                  ))}
                </div>
              </>
            )}
          </div>
        </main>
      </div>

      {preview && previewItem ? (
        <PreviewOverlay
          preview={preview.payload}
          item={previewItem}
          index={previewIndex}
          total={items.length}
          onClose={closePreview}
          onNavigate={navigatePreview}
          onCopy={copyPreview}
          onCopyAnnotated={copyPreviewAnnotated}
          actionsRef={previewActionsRef}
          muted={preferences.muteVideoPreview}
        />
      ) : null}

      <ApkDropLayer
        dragHintVisible={apk.dragHintVisible}
        dragDeviceName={apk.dragDeviceName}
        dragDeviceKind={apk.dragDeviceKind}
        install={apk.install}
      />

      <div className="toast-stack" aria-live="polite">
        {toast ? (
          <div className="toast" data-tone={toast.tone} key={toast.id}>
            {toast.text}
          </div>
        ) : null}
      </div>

      {qrToolOpen ? (
        <QrToolDialog
          onClose={closeQrTool}
          monitorRecentVisitsMinutes={preferences.monitorRecentVisitsMinutes}
          onMonitorRecentVisitsMinutesChange={updateMonitorRecentVisitsMinutes}
        />
      ) : null}

      {settingsOpen ? (
        <SettingsPage
          preferences={preferences}
          environment={environment}
          onChange={updatePreferences}
          onReset={resetPreferences}
          onClose={closeSettings}
          onUpdateChecked={handleSettingsUpdateChecked}
        />
      ) : null}

      {updatePromptOpen && availableUpdate !== null ? (
        <UpdatePromptDialog
          update={availableUpdate}
          apiOrigin={preferences.textApiOrigin}
          onRemindLater={handleUpdateRemindLater}
          onSkipVersion={handleSkipUpdateVersion}
        />
      ) : null}

      {iosInstallTarget ? (
        <IosInstallDialog
          device={iosInstallTarget}
          platform={environment?.platform ?? null}
          onClose={() => setIosInstallTarget(null)}
          pushToast={pushToast}
        />
      ) : null}
    </div>
  );
}
