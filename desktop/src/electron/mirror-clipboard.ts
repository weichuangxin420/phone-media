/** USB 投屏纯文本互通。默认关闭；无初始覆盖、回声循环或后台读取。 */
export interface ClipboardContext { deviceKey: string; sessionId: string }
export interface ClipboardState { enabled: boolean; message: string }
export interface ClipboardDependencies {
  readLocal(): string | null | Promise<string | null>;
  writeLocal(text: string): void | Promise<void>;
  readRemote(context: ClipboardContext, copy?: boolean): Promise<string | null>;
  writeRemote(context: ClipboardContext, text: string, paste: boolean): Promise<void>;
  isCurrent(context: ClipboardContext): boolean;
  isFocused(): boolean;
}
export const CLIPBOARD_TEXT_MAX_BYTES = 64 * 1024;

export function checkedClipboardText(text: unknown): string {
  if (typeof text !== "string" || text.includes("\0") || /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(text)) {
    throw new Error("剪贴板文字格式不正确。");
  }
  if (new TextEncoder().encode(text).length > CLIPBOARD_TEXT_MAX_BYTES) {
    throw new Error("剪贴板文字不能超过 64 KB。");
  }
  return text;
}

export class MirrorClipboard {
  private context: ClipboardContext | null = null;
  private epoch = 0;
  private enabled = false;
  private timer: ReturnType<typeof setInterval> | null = null;
  private inFlight = false;
  private resumed = false;
  private local: string | null = null;
  private remote: string | null = null;
  private message = "仅同步纯文本；默认关闭。";
  private manual = false;
  private readonly deps: ClipboardDependencies;

  constructor(deps: ClipboardDependencies) { this.deps = deps; }

  state(): ClipboardState { return { enabled: this.enabled, message: this.message }; }

  stop(): void {
    this.epoch++;
    this.enabled = false;
    this.context = null;
    this.local = this.remote = null;
    this.resumed = false;
    this.message = "仅同步纯文本；默认关闭。";
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
  }

  private valid(context: ClipboardContext, epoch: number): boolean {
    return this.epoch === epoch && this.deps.isCurrent(context) && this.deps.isFocused();
  }

  async act(context: ClipboardContext, action: "enable" | "disable" | "copy" | "paste" | "status"): Promise<ClipboardState> {
    if (action === "status") return this.state();
    if (action === "disable") { this.stop(); return this.state(); }
    if (this.manual) throw new Error("剪贴板操作进行中，请稍候。");
    this.manual = true;
    this.epoch++; // 让正在等待的自动读取失效，手动操作优先。
    try { return await this.perform(context, action); }
    finally { this.manual = false; }
  }

  private async perform(context: ClipboardContext, action: "enable" | "copy" | "paste"): Promise<ClipboardState> {
    if (!this.deps.isCurrent(context)) throw new Error("投屏会话已变化，请重新操作。");
    if (!this.deps.isFocused()) throw new Error("请在投屏窗口前台操作剪贴板。");
    if (action === "enable") {
      this.stop();
      const epoch = this.epoch;
      const remote = await this.deps.readRemote(context);
      if (!this.valid(context, epoch)) return this.state();
      // 启用时只建立两端基线，绝不把既有内容覆盖到另一端。
      const local = await this.deps.readLocal();
      if (!this.valid(context, epoch)) return this.state();
      this.remote = remote === null ? null : checkedClipboardText(remote);
      this.local = local;
      this.context = { ...context };
      this.enabled = this.resumed = true;
      this.message = "纯文本互通已开启（仅投屏窗口前台）。";
      this.timer = setInterval(() => { void this.tick(); }, 500);
      return this.state();
    }
    const epoch = this.epoch;
    if (action === "paste") {
      const text = await this.deps.readLocal();
      if (!this.valid(context, epoch)) throw new Error("投屏会话已变化，请重新操作。");
      if (text === null || !text) throw new Error("电脑剪贴板没有可粘贴的纯文本。");
      checkedClipboardText(text);
      await this.deps.writeRemote(context, text, true);
      if (this.valid(context, epoch) && this.enabled) this.local = this.remote = text;
    } else {
      const text = await this.deps.readRemote(context, true);
      if (!this.valid(context, epoch)) throw new Error("投屏会话已变化，请重新操作。");
      if (text === null || !text) throw new Error("手机没有可复制的纯文本，或系统不允许读取。");
      checkedClipboardText(text);
      await this.deps.writeLocal(text);
      if (this.enabled) this.local = this.remote = text;
    }
    return this.state();
  }

  async tick(): Promise<void> {
    const context = this.context;
    if (!this.enabled || !context || this.inFlight || this.manual) return;
    if (!this.deps.isCurrent(context)) { this.stop(); return; }
    if (!this.deps.isFocused()) { this.resumed = false; return; }
    const epoch = this.epoch;
    this.inFlight = true;
    try {
      if (!this.resumed) {
        // 切回前台重新建基线，不补发在其他应用里复制过的内容。
        const remote = await this.deps.readRemote(context);
        if (!this.valid(context, epoch)) return;
        const local = await this.deps.readLocal();
        if (!this.valid(context, epoch)) return;
        this.remote = remote;
        this.local = local;
        this.resumed = true;
        return;
      }
      const local = await this.deps.readLocal();
      if (!this.valid(context, epoch)) return;
      if (local !== null && local !== this.local) {
        checkedClipboardText(local);
        await this.deps.writeRemote(context, local, false);
        if (!this.valid(context, epoch)) return;
        this.local = this.remote = local;
        return;
      }
      const remote = await this.deps.readRemote(context);
      if (!this.valid(context, epoch)) return;
      if (remote !== null) checkedClipboardText(remote);
      if (remote !== null && remote !== this.remote) {
        const now = await this.deps.readLocal();
        if (!this.valid(context, epoch)) return;
        // 两端同时变化时电脑端的新复制优先；不覆盖图片或文件剪贴板。
        if (now !== null && now === local) {
          await this.deps.writeLocal(remote);
          this.local = remote;
        }
      }
      this.remote = remote;
    } catch {
      if (this.epoch === epoch) {
        this.stop();
        this.message = "剪贴板互通已暂停，请检查连接与 64 KB 限制后重新开启。";
      }
    } finally { this.inFlight = false; }
  }
}
