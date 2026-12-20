/** 小工具共用：错误文案清理与剪贴板文本写入。 */

/** 去掉 Electron IPC 包装前缀；非中文底层错误统一回退为中文提示。 */
export function readableError(error: unknown, fallback: string): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return /[\u4e00-\u9fff]/u.test(cleaned) ? cleaned.slice(0, 240) : fallback;
}

/**
 * 复制文本：优先用 execCommand（主进程未授予 clipboard 权限时 navigator.clipboard 不可靠），
 * 失败再尝试 navigator.clipboard.writeText。创建临时 textarea 时保留原焦点。
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.setAttribute("aria-hidden", "true");
  area.tabIndex = -1;
  area.style.position = "fixed";
  area.style.top = "0";
  area.style.left = "-9999px";
  area.style.opacity = "0";
  document.body.appendChild(area);
  try {
    area.focus();
    area.select();
    if (document.execCommand("copy")) return true;
  } catch {
    /* 继续尝试 navigator.clipboard。 */
  } finally {
    area.remove();
    if (previous !== null && previous.isConnected) previous.focus({ preventScroll: true });
  }
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}
