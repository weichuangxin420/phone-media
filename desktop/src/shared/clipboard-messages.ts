/**
 * 投屏剪贴板同步的状态文案：主进程状态机与投屏窗口共用。
 * 渲染层按这里导出的判定决定 toast / Dock 高亮，避免两端靠各自硬编码字符串猜测状态。
 */
export const CLIPBOARD_IDLE_MESSAGE = "手机文字会在投屏时自动同步到电脑（纯文本）。";
export const CLIPBOARD_AUTO_MESSAGE = "手机剪贴板会自动同步到电脑（纯文本）。";
export const CLIPBOARD_INTEROP_ONLY_MESSAGE = "纯文本互通已开启（仅投屏窗口前台）。";
export const CLIPBOARD_INTEROP_MESSAGE = "电脑文字会自动同步到手机（仅投屏窗口前台）；手机文字仍自动同步到电脑。";
export const CLIPBOARD_PAUSED_MESSAGE = "剪贴板互通已暂停，请检查连接与 64 KB 限制后重新开启。";
/** 电脑剪贴板当前是图片/文件：手机文字不能自动覆盖，但可以手动取用。 */
export const CLIPBOARD_LOCAL_NON_TEXT_MESSAGE = "电脑剪贴板是图片或文件，手机文字不会自动覆盖它；点「立即复制手机文字到电脑」可手动取用。";
/** 电脑剪贴板是超过 64 KB 的文本：同样不自动覆盖，恢复为较短文本后自动续上。 */
export const CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE = "电脑剪贴板文字超过 64 KB，手机文字无法自动写入；在电脑复制一段较短文字后恢复，或点「立即复制手机文字到电脑」手动取用。";
/** 读取电脑剪贴板失败（不是体积原因）：不当作空剪贴板处理，提示手动入口。 */
export const CLIPBOARD_LOCAL_UNREADABLE_MESSAGE = "暂时读不到电脑剪贴板，手机文字未自动写入；点「立即复制手机文字到电脑」可手动取用。";
/** 手机剪贴板本身超过 64 KB：不读取、不写入，等手机复制较短文本后自动恢复。 */
export const CLIPBOARD_PHONE_TOO_LARGE_MESSAGE = "手机剪贴板文字超过 64 KB，暂未同步；在手机复制一段较短文字后自动恢复。";

const ATTENTION_MESSAGES: ReadonlySet<string> = new Set([
  CLIPBOARD_LOCAL_NON_TEXT_MESSAGE,
  CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE,
  CLIPBOARD_LOCAL_UNREADABLE_MESSAGE,
  CLIPBOARD_PHONE_TOO_LARGE_MESSAGE,
]);
const MANUAL_COPY_HINT_MESSAGES: ReadonlySet<string> = new Set([
  CLIPBOARD_LOCAL_NON_TEXT_MESSAGE,
  CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE,
  CLIPBOARD_LOCAL_UNREADABLE_MESSAGE,
]);

/** 需要提醒用户的阻断/注意状态：投屏窗口只在消息发生变化时 toast 一次。 */
export function isClipboardAttentionMessage(message: string): boolean {
  return ATTENTION_MESSAGES.has(message);
}

/** 可以用 Dock 的「立即复制手机文字到电脑」手动取用的状态：用于按钮高亮与 label 提示。 */
export function isClipboardManualCopyHint(message: string): boolean {
  return MANUAL_COPY_HINT_MESSAGES.has(message);
}
