/** 两个窗口共用的截屏键。按固定顺序保存修饰键，显示时才换成平台名称。 */
export const DEFAULT_SCREENSHOT_SHORTCUT = "F3";

export type ShortcutKeys = Pick<KeyboardEvent, "key" | "code" | "ctrlKey" | "altKey" | "shiftKey" | "metaKey">;

export function shortcutFromEvent(event: ShortcutKeys): string {
  // Shift+数字和 macOS Option+字母可能产生符号，按物理键名还原。
  const code = /^(?:Key([A-Z])|Digit([0-9]))$/.exec(event.code);
  const key = code?.[1] ?? code?.[2] ?? (event.key.length === 1 ? event.key.toUpperCase() : event.key);
  return [
    event.ctrlKey && "Ctrl",
    event.altKey && "Alt",
    event.shiftKey && "Shift",
    event.metaKey && "Meta",
    key,
  ].filter(Boolean).join("+");
}

export function matchesScreenshotShortcut(event: ShortcutKeys, shortcut: string | null): boolean {
  return shortcut !== null && shortcutFromEvent(event) === shortcut;
}

/** 录入与读取本地存储使用相同的限制，避免损坏的偏好抢占输入或应用菜单。 */
export function shortcutError(value: string): string | null {
  if (!/^(?:Ctrl\+)?(?:Alt\+)?(?:Shift\+)?(?:Meta\+)?(?:F(?:[1-9]|1\d|2[0-4])|[A-Z0-9])$/.test(value)) {
    return "请用功能键，或用修饰键搭配字母、数字。";
  }
  if (/^(?:Shift\+)?[A-Z0-9]$/.test(value)) {
    return "字母或数字需搭配修饰键，例如 Ctrl+Shift+S。";
  }
  if (
    /^(?:Ctrl|Meta)\+[ACVQWXYZ]$/.test(value) ||
    /^(?:Ctrl\+Shift|Shift\+Meta)\+[VZ]$/.test(value) ||
    ["Alt+F4", "Meta+H", "Meta+M"].includes(value)
  ) {
    return "这个组合已有常用操作，请换一个。";
  }
  return null;
}

/** null 表示用户主动停用，旧版本缺字段和损坏的值仍保留 F3。 */
export function normalizeScreenshotShortcut(value: unknown): string | null {
  if (value === null) return null;
  return typeof value === "string" && !shortcutError(value) ? value : DEFAULT_SCREENSHOT_SHORTCUT;
}

export function formatScreenshotShortcut(value: string, isMac: boolean): string {
  if (!isMac) return value.replace("Meta+", "Win+");
  return value.replace("Ctrl+", "⌃").replace("Alt+", "⌥").replace("Shift+", "⇧").replace("Meta+", "⌘");
}
