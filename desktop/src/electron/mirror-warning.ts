/** USB 恢复警告独立于投屏窗口。固定文案、有限去重；不展示设备侧错误文本。 */
export const USB_RESTORE_WARNING = {
  title: "iPhone 连接需要恢复",
  message: "请重新插拔 iPhone",
  detail: "未能确认 USB 配置已恢复。请重新插拔 iPhone 后再使用相册或 Apple Devices。",
} as const;

export class MirrorWarningNotifier {
  private readonly seen = new Set<string>();
  private pending: Promise<void> | null = null;
  private readonly show: (warning: typeof USB_RESTORE_WARNING) => Promise<unknown> | void;
  private readonly log: (message: string) => void;

  constructor(
    show: (warning: typeof USB_RESTORE_WARNING) => Promise<unknown> | void,
    log: (message: string) => void,
  ) {
    this.show = show;
    this.log = log;
  }

  handle(data: unknown): void {
    if (data === null || typeof data !== "object") return;
    const { code, warningId } = data as Record<string, unknown>;
    if (code !== "usb_restore_failed" || typeof warningId !== "string" || !/^[0-9a-f]{32}$/.test(warningId)) return;
    if (this.seen.has(warningId)) return;
    this.seen.add(warningId);
    if (this.seen.size > 64) this.seen.delete(this.seen.values().next().value!);
    // All warnings prescribe the same recovery: one visible dialog covers
    // concurrent cleanup failures. Later captures can display a new warning.
    if (this.pending !== null) return;
    const pending = Promise.resolve()
      .then(() => this.show(USB_RESTORE_WARNING))
      .then(() => undefined)
      .catch(() => this.log("iPhone USB 恢复提示显示失败，请重新插拔 iPhone。"))
      .finally(() => { if (this.pending === pending) this.pending = null; });
    this.pending = pending;
  }

  async waitForIdle(): Promise<void> {
    // Shutdown waits for the warning even after every BrowserWindow is closed.
    while (this.pending !== null) await this.pending;
  }
}
