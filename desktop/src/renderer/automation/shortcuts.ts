/**
 * 自动化控制台「下一步」快捷键（纯函数，便于单测）。
 *
 * 右方向键（→）只在脚本等待下一步、没有输入焦点、弹窗遮挡或按键连发时触发；
 * 投屏内嵌面板与独立控制台共用，不处于等待状态时保留系统默认行为。
 */
import { isEditableShortcutTarget } from "../deviceShortcuts.ts";

export const AUTOMATION_NEXT_KEY = "ArrowRight";
export const AUTOMATION_NEXT_SHORTCUT_LABEL = "→";

export interface AutomationNextShortcutInput {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  repeat: boolean;
  composing: boolean;
  /** 设置页、确认框等模态层打开，或面板当前不可操作。 */
  blocked: boolean;
  /** 脚本正在等待下一步，且没有正在发送的下一步请求。 */
  canNext: boolean;
  editableTarget: boolean;
}

export interface AutomationShortcutEvent {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  repeat: boolean;
  isComposing: boolean;
  target: unknown;
}

/** 脚本运行时输入框会被禁用但可能保留焦点，此时 → 仍应推进下一步。 */
export function isAutomationEditableTarget(target: unknown): boolean {
  if (!isEditableShortcutTarget(target)) return false;
  return (target as { disabled?: unknown }).disabled !== true;
}

export function automationNextShortcut(input: AutomationNextShortcutInput): boolean {
  if (!input.canNext || input.blocked || input.editableTarget) return false;
  if (input.repeat || input.composing) return false;
  if (input.ctrlKey || input.metaKey || input.altKey || input.shiftKey) return false;
  return input.key === AUTOMATION_NEXT_KEY;
}

export function automationNextShortcutForEvent(
  event: AutomationShortcutEvent,
  context: { blocked: boolean; canNext: boolean },
): boolean {
  return automationNextShortcut({
    key: event.key,
    ctrlKey: event.ctrlKey,
    metaKey: event.metaKey,
    altKey: event.altKey,
    shiftKey: event.shiftKey,
    repeat: event.repeat,
    composing: event.isComposing,
    blocked: context.blocked,
    canNext: context.canNext,
    editableTarget: isAutomationEditableTarget(event.target),
  });
}
