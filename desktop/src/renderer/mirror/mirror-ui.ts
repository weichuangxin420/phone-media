/**
 * 投屏窗口的纯逻辑：底部连接信息、画质菜单、APK 拖放判定与 F3 截屏快捷键。
 *
 * 这里只放不依赖 DOM 的函数，node --test 可直接覆盖；输入框聚焦、按键事件
 * 形状等 DOM 判断由 MirrorWindow 组装后作为布尔值传进来。
 */
import {
  MIRROR_QUALITY_LABELS,
  type DeviceKind,
  type DevicesSnapshot,
  type MirrorQuality,
} from "../../shared/contract.ts";

/** 画质菜单顺序：默认的原生画质排在最前面。 */
export const MIRROR_QUALITY_CHOICES: readonly MirrorQuality[] = ["native", "1080p", "720p"];

/**
 * 画质展开按钮与浮层的 DOM id。浮层放在 Dock 外层（Dock 纵向滚动会裁剪
 * 绝对定位的子元素），两边靠 id 关联 aria-controls 并做「点击外部关闭」。
 */
export const MIRROR_QUALITY_TRIGGER_ID = "mirror-quality-trigger";
export const MIRROR_QUALITY_MENU_ID = "mirror-quality-menu";

/** 画质中文名与设置页共用同一份契约文案。 */
export function mirrorQualityLabel(quality: MirrorQuality): string {
  return MIRROR_QUALITY_LABELS[quality];
}

export type MirrorPhase = "idle" | "starting" | "connecting" | "streaming" | "error";

export type MirrorConnectionTone = "ok" | "busy" | "error" | "idle";

export interface MirrorConnectionInput {
  phase: MirrorPhase;
  deviceName: string | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  quality: MirrorQuality;
}

export interface MirrorConnectionSummary {
  tone: MirrorConnectionTone;
  /** 连接状态文案，如「已连接」。 */
  state: string;
  /** 设备名；未知时回落到「当前设备」。 */
  device: string;
  /** 宽×高；缺少有效尺寸时为 null。 */
  resolution: string | null;
  /** 「30 fps」；缺少有效帧率时为 null。 */
  fps: string | null;
  quality: string;
  /** 用「 · 」拼好的一行，供 title 兜底与窄窗口使用。 */
  text: string;
}

const PHASE_STATE: Record<MirrorPhase, string> = {
  idle: "未连接",
  starting: "正在启动",
  connecting: "正在连接",
  streaming: "已连接",
  error: "连接失败",
};

const PHASE_TONE: Record<MirrorPhase, MirrorConnectionTone> = {
  idle: "idle",
  starting: "busy",
  connecting: "busy",
  streaming: "ok",
  error: "error",
};

function positiveInt(value: number | null): number | null {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    return null;
  }
  return Math.round(value);
}

/**
 * 底部信息栏文案：连接状态 + 设备名 + 分辨率 + 帧率 + 画质。
 * 只做取整与过滤，不做任何设备判断，避免和主进程状态互相猜测。
 */
export function mirrorConnectionSummary(input: MirrorConnectionInput): MirrorConnectionSummary {
  const state = PHASE_STATE[input.phase];
  const device = input.deviceName?.trim() || "当前设备";
  const width = positiveInt(input.width);
  const height = positiveInt(input.height);
  const resolution = width !== null && height !== null ? `${width}×${height}` : null;
  const fpsValue = positiveInt(input.fps);
  const fps = fpsValue !== null ? `${fpsValue} fps` : null;
  const quality = mirrorQualityLabel(input.quality);
  const text = [state, device, resolution, fps, quality]
    .filter((part): part is string => typeof part === "string" && part.length > 0)
    .join(" · ");
  return { tone: PHASE_TONE[input.phase], state, device, resolution, fps, quality, text };
}

/** 只看扩展名：单个 .apk 才接受，大小写不敏感。 */
export function isApkFileName(name: string | null | undefined): boolean {
  if (!name) return false;
  const lower = name.toLowerCase();
  return lower.length > 4 && lower.endsWith(".apk");
}

export interface ApkDropInput {
  /** 当前投屏会话的设备类型；没有会话时为 null。 */
  deviceKind: DeviceKind | null;
  /** 画面已经进入 streaming。 */
  streaming: boolean;
  fileCount: number;
  fileName: string | null;
}

export type ApkDropDecision = { accept: true } | { accept: false; message: string };

/**
 * 拖放结果的完整判定：设备、连接状态、文件数量、扩展名。
 * 传入顺序即提示优先级，保证用户先看到最该解决的问题。
 */
export function apkDropDecision(input: ApkDropInput): ApkDropDecision {
  if (input.deviceKind === null) {
    return { accept: false, message: "请先连接手机后再拖入 APK。" };
  }
  if (input.deviceKind !== "android") {
    return { accept: false, message: "只有 Android 设备支持安装 APK。" };
  }
  if (!input.streaming) {
    return { accept: false, message: "请等待投屏连接完成后再拖入 APK。" };
  }
  if (input.fileCount === 0) {
    return { accept: false, message: "没有读取到文件。" };
  }
  if (input.fileCount > 1) {
    return { accept: false, message: "一次只能安装一个 APK 安装包。" };
  }
  if (!isApkFileName(input.fileName)) {
    return { accept: false, message: "请拖入 .apk 安装包。" };
  }
  return { accept: true };
}

export interface ApkDragBannerInput {
  deviceKind: DeviceKind | null;
  streaming: boolean;
  /** 用于「松开安装 APK 到 …」的设备名。 */
  deviceLabel: string;
}

export interface ApkDragBanner {
  /** true 表示可以松手安装，覆盖层用强调色。 */
  acceptable: boolean;
  title: string;
  hint: string;
}

/** 拖动悬停时也要给出原因：不可安装时提示为什么，而不是什么都不显示。 */
export function apkDragBanner(input: ApkDragBannerInput): ApkDragBanner {
  if (input.deviceKind === "android" && input.streaming) {
    return {
      acceptable: true,
      title: `松开安装 APK 到 ${input.deviceLabel}`,
      hint: "仅支持一个 .apk 安装包",
    };
  }
  if (input.deviceKind === "android") {
    return {
      acceptable: false,
      title: "投屏连接完成后才能安装 APK",
      hint: "请等待画面出现后重试",
    };
  }
  if (input.deviceKind === null) {
    return {
      acceptable: false,
      title: "还没有连接手机",
      hint: "请先连接 Android 手机并开始投屏",
    };
  }
  return {
    acceptable: false,
    title: "当前设备不支持安装 APK",
    hint: "只有 Android 设备可以拖入 APK 安装",
  };
}

export interface CaptureShortcutInput {
  /** KeyboardEvent.key，这里只认 "F3"。 */
  key: string;
  /** 长按产生的重复事件不重复截屏。 */
  repeat: boolean;
  /** 设置页或画质菜单打开时不抢快捷键。 */
  dialogOpen: boolean;
  /** 焦点在输入框、文本域或 contenteditable 里时不抢快捷键。 */
  editableTarget: boolean;
  deviceKind: DeviceKind | null;
  /** 已有截屏请求在飞行中时忽略重复触发。 */
  capturing: boolean;
}

/** F3 截屏的判定条件集中在这里，避免散落在事件处理里难以复核。 */
export function isCaptureShortcut(input: CaptureShortcutInput): boolean {
  if (input.key !== "F3" || input.repeat) return false;
  if (input.dialogOpen || input.editableTarget) return false;
  if (input.deviceKind !== "android") return false;
  return !input.capturing;
}

/**
 * 投屏会话对应的设备是否已经不在了：当前选中设备换了，或它从设备列表里消失。
 *
 * 设备断开或被切换后会话不可能恢复，投屏窗口据此直接关闭，不再停在
 * 「请重新连接」的错误页。探测失败（快照为 null）不算断连，避免一次轮询
 * 抖动就把窗口关掉。
 */
export function deviceSessionLost(
  snapshot: DevicesSnapshot | null,
  deviceKey: string,
): boolean {
  if (snapshot === null) return false;
  if (snapshot.activeKey !== deviceKey) return true;
  return !snapshot.devices.some((device) => device.key === deviceKey);
}

/** 设备轮询要连续确认几轮断连才关窗，避免 adb/usbmux 抖动把会话关掉。 */
export const DEVICE_LOSS_CLOSE_ROUNDS = 2;

/**
 * 累计连续判定为断连的轮数；快照里设备还在（或探测失败）就清零。
 * 调用方在同一次轮询里用它配合 {@link DEVICE_LOSS_CLOSE_ROUNDS} 决定是否关窗。
 */
export function nextDeviceLossRounds(
  previous: number,
  snapshot: DevicesSnapshot | null,
  deviceKey: string,
): number {
  return deviceSessionLost(snapshot, deviceKey) ? Math.max(0, previous) + 1 : 0;
}
