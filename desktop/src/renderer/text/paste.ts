/**
 * 单行输入框的粘贴合并规则（纯函数，不依赖 DOM，便于单测）。
 *
 * Chromium 对单行 <input type="text"> 的原生粘贴语义：CRLF / CR / LF 各压成一个
 * 空格，末尾换行直接丢弃，其他字符（空格、NBSP、制表符、U+2028）原样保留。
 * 这里先复刻换行压平，再按产品要求去掉合并后输入框值的首尾空白，
 * 让「复制带换行 / 首尾空格的文字」粘贴后不再多出空格，中间的空格不受影响。
 * 边界：插入点位于已有内容中段时，换行压平出的空格属于值的中间内容，不会被
 * 整段 trim 去掉；U+2028 / U+2029 与制表符只在中间位置保留，位于合并值两端时
 * 同样会被 trim 去掉。纯空白剪贴板不插入字符，也不改变已有选区。
 */

/** 按单行输入框语义把 CRLF / CR / LF 压成一个空格（U+2028、U+2029 保持原样）。 */
export function flattenPastedText(raw: string): string {
  return raw.replace(/\r\n|\r|\n/g, " ");
}

export interface PastedValue {
  /** 合并后的输入框值（已去首尾空白）。 */
  value: string;
  /** 粘贴后光标应处的偏移（按插入位置映射，越界时收敛到文本末尾）。 */
  caret: number;
}

/**
 * 把剪贴板纯文本合并进单行输入框：替换选区、压平换行、整段去首尾空白。
 * 剪贴板内容为纯空白时返回 null（调用方应阻止默认插入、不改动输入框）。
 */
export function mergePastedText(
  current: string,
  selectionStart: number,
  selectionEnd: number,
  clipboardText: string,
): PastedValue | null {
  const pasted = flattenPastedText(clipboardText);
  if (pasted.trim() === "") {
    return null;
  }
  const start = Math.min(Math.max(selectionStart, 0), current.length);
  const end = Math.min(Math.max(selectionEnd, start), current.length);
  const merged = current.slice(0, start) + pasted + current.slice(end);
  const value = merged.trim();
  const leading = merged.length - merged.trimStart().length;
  const caret = Math.min(Math.max(start + pasted.length - leading, 0), value.length);
  return { value, caret };
}
