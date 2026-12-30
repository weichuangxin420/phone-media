/**
 * 未开启投屏时的主窗口快捷操作判定（纯函数，便于单测）。
 *
 * 截屏到电脑、Cmd/Ctrl+V 把电脑纯文本粘贴到手机与投屏窗口保持一致；
 * 焦点在输入框/可编辑区域时保留原生编辑行为，弹层、投屏中与按键重复不触发。
 */
import type { DeviceKind } from "../shared/contract.ts";
import { matchesScreenshotShortcut, type ShortcutKeys } from "./settings/screenshotShortcut.ts";

export type DeviceQuickShortcut = "screenshot" | "paste";

/** 主窗口手动截屏和粘贴支持相同的设备类型，在线和授权状态由主进程复核。 */
export function supportsDeviceQuickShortcuts(kind: DeviceKind): boolean {
  return kind === "android" || kind === "iphone" || kind === "wpd" || kind === "harmony";
}

export interface DeviceQuickShortcutInput extends ShortcutKeys {
  screenshotShortcut: string | null;
  repeat: boolean;
  composing: boolean;
  /** 设置、小工具、预览或 iOS 安装弹窗等模态层打开。 */
  overlayOpen: boolean;
  /** 事件目标是输入框、文本域、下拉框或 contenteditable。 */
  editableTarget: boolean;
  /** 已有打开的投屏窗口/会话：快捷键由投屏窗口处理，主窗口不重复触发。 */
  mirrorActive: boolean;
}

export function deviceQuickShortcut(input: DeviceQuickShortcutInput): DeviceQuickShortcut | null {
  if (input.mirrorActive || input.overlayOpen || input.editableTarget) return null;
  if (input.repeat || input.composing) return null;
  if (matchesScreenshotShortcut(input, input.screenshotShortcut)) return "screenshot";
  if ((input.metaKey || input.ctrlKey) && input.key.toLowerCase() === "v") return "paste";
  return null;
}

export interface EditableShortcutTargetLike {
  tagName?: unknown;
  isContentEditable?: unknown;
}

/** 与主窗口既有键盘守卫一致：可编辑控件内不拦截快捷键。 */
export function isEditableShortcutTarget(target: unknown): boolean {
  if (target === null || typeof target !== "object") return false;
  const node = target as EditableShortcutTargetLike;
  return (
    node.tagName === "INPUT"
    || node.tagName === "TEXTAREA"
    || node.tagName === "SELECT"
    || node.isContentEditable === true
  );
}
