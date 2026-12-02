/** USB 投屏纯文本互通：手机→电脑在投屏期间自动同步；电脑→手机默认关闭，需手动或显式开启。 */
export interface ClipboardContext { deviceKey: string; sessionId: string }
export interface ClipboardState { enabled: boolean; message: string }
export interface ClipboardDependencies {
  readLocal(): string | null | Promise<string | null>;
  writeLocal(text: string): void | Promise<void>;
  readRemote(context: ClipboardContext, copy?: boolean): Promise<string | null>;
  writeRemote(context: ClipboardContext, text: string, paste: boolean): Promise<void>;
  isCurrent(context: ClipboardContext): boolean;
  isFocused(): boolean;
  /** 投屏窗口是否可见（最小化或已关闭时暂停自动同步，避免后台空读）。 */
  isVisible(): boolean;
}
export const CLIPBOARD_TEXT_MAX_BYTES = 64 * 1024;

const IDLE_MESSAGE = "手机文字会在投屏时自动同步到电脑（纯文本）。";
const AUTO_MESSAGE = "手机剪贴板会自动同步到电脑（纯文本）。";
const INTEROP_ONLY_MESSAGE = "纯文本互通已开启（仅投屏窗口前台）。";
const INTEROP_MESSAGE = "电脑文字会自动同步到手机（仅投屏窗口前台）；手机文字仍自动同步到电脑。";
const PAUSED_MESSAGE = "剪贴板互通已暂停，请检查连接与 64 KB 限制后重新开启。";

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
  /** 电脑 → 手机；由 Dock 的「剪贴板互通」开关控制，默认关闭。 */
  private enabled = false;
  /** 手机 → 电脑；投屏会话期间自动运行，与互通开关相互独立。 */
  private auto = false;
  private timer: ReturnType<typeof setInterval> | null = null;
  private inFlight = false;
  private autoStarting = false;
  private resumed = false;
  private local: string | null = null;
  private remote: string | null = null;
  private message = IDLE_MESSAGE;
  private manual = false;
  private readonly deps: ClipboardDependencies;

  constructor(deps: ClipboardDependencies) { this.deps = deps; }

  state(): ClipboardState { return { enabled: this.enabled, message: this.message }; }

  stop(): void {
    this.epoch++;
    this.auto = false;
    this.enabled = false;
    this.context = null;
    this.local = this.remote = null;
    this.resumed = false;
    this.message = IDLE_MESSAGE;
    this.clearTimer();
  }

  private clearTimer(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
  }

  private ensureTimer(): void {
    if (this.timer === null) this.timer = setInterval(() => { void this.tick(); }, 500);
  }

  private validSession(context: ClipboardContext, epoch: number): boolean {
    return this.epoch === epoch && this.deps.isCurrent(context);
  }

  private validFocus(context: ClipboardContext, epoch: number): boolean {
    return this.validSession(context, epoch) && this.deps.isFocused();
  }

  /**
   * 投屏会话建立后开始观察手机剪贴板：只把手机新复制的内容映射到电脑，
   * 开始时仅建立基线，绝不覆盖任何一端已有内容。失败返回 false，调用方可稍后重试。
   */
  async startAuto(context: ClipboardContext): Promise<boolean> {
    if (this.auto && this.context?.sessionId === context.sessionId) return true;
    if (this.manual || this.autoStarting) return false;
    if (this.auto) this.stop();
    if (!this.deps.isCurrent(context) || !this.deps.isVisible()) return false;
    this.autoStarting = true;
    const epoch = ++this.epoch;
    try {
      const remote = await this.deps.readRemote(context);
      if (!this.validSession(context, epoch)) return false;
      const local = await this.deps.readLocal();
      if (!this.validSession(context, epoch)) return false;
      this.remote = remote === null ? null : checkedClipboardText(remote);
      this.local = local;
      this.context = { ...context };
      this.auto = true;
      this.enabled = false;
      this.resumed = false;
      this.message = AUTO_MESSAGE;
      this.ensureTimer();
      return true;
    } catch {
      return false;
    } finally {
      this.autoStarting = false;
    }
  }

  async act(context: ClipboardContext, action: "enable" | "disable" | "copy" | "paste" | "status"): Promise<ClipboardState> {
    if (action === "status") return this.state();
    if (action === "disable") {
      if (!this.enabled) return this.state();
      if (this.auto) {
        // 只关闭电脑 → 手机；手机 → 电脑的自动同步继续运行。
        this.enabled = false;
        this.resumed = false;
        this.message = AUTO_MESSAGE;
        return this.state();
      }
      this.stop();
      return this.state();
    }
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
      if (this.auto && this.context?.sessionId === context.sessionId) {
        // 手机 → 电脑已在自动同步，这里只打开反方向，沿用既有基线。
        this.enabled = true;
        this.resumed = true;
        this.message = INTEROP_MESSAGE;
        return this.state();
      }
      this.stop();
      const epoch = this.epoch;
      const remote = await this.deps.readRemote(context);
      if (!this.validFocus(context, epoch)) return this.state();
      // 启用时只建立两端基线，绝不把既有内容覆盖到另一端。
      const local = await this.deps.readLocal();
      if (!this.validFocus(context, epoch)) return this.state();
      this.remote = remote === null ? null : checkedClipboardText(remote);
      this.local = local;
      this.context = { ...context };
      this.enabled = this.resumed = true;
      this.message = INTEROP_ONLY_MESSAGE;
      this.ensureTimer();
      return this.state();
    }
    const epoch = this.epoch;
    if (action === "paste") {
      const text = await this.deps.readLocal();
      if (!this.validFocus(context, epoch)) throw new Error("投屏会话已变化，请重新操作。");
      if (text === null || !text) throw new Error("电脑剪贴板没有可粘贴的纯文本。");
      checkedClipboardText(text);
      await this.deps.writeRemote(context, text, true);
      if (this.validFocus(context, epoch) && (this.enabled || this.auto)) this.local = this.remote = text;
    } else {
      const text = await this.deps.readRemote(context, true);
      if (!this.validFocus(context, epoch)) throw new Error("投屏会话已变化，请重新操作。");
      if (text === null || !text) throw new Error("手机没有可复制的纯文本，或系统不允许读取。");
      checkedClipboardText(text);
      await this.deps.writeLocal(text);
      if (this.enabled || this.auto) this.local = this.remote = text;
    }
    return this.state();
  }

  async tick(): Promise<void> {
    const context = this.context;
    if (context === null || this.inFlight || this.manual) return;
    if (!this.auto && !this.enabled) return;
    if (!this.deps.isCurrent(context)) { this.stop(); return; }
    if (this.auto && !this.deps.isVisible()) return;
    if (!this.auto && !this.deps.isFocused()) { this.resumed = false; return; }
    const epoch = this.epoch;
    this.inFlight = true;
    try {
      if (this.auto) await this.pullFromPhone(context, epoch);
      if (!this.enabled) return;
      if (!this.deps.isFocused()) { this.resumed = false; return; }
      await this.pushToPhone(context, epoch);
    } catch {
      if (this.epoch === epoch) {
        // 自动方向失败只影响本轮、下一轮重试；电脑 → 手机失败则暂停互通，避免反复写错。
        if (this.enabled) {
          this.enabled = false;
          this.resumed = false;
          if (this.auto) this.message = PAUSED_MESSAGE;
          else { this.stop(); this.message = PAUSED_MESSAGE; }
        }
      }
    } finally {
      this.inFlight = false;
    }
  }

  /** 手机 → 电脑：投屏期间自动运行，不要求投屏窗口在前台（用户常切到别的应用里粘贴）。 */
  private async pullFromPhone(context: ClipboardContext, epoch: number): Promise<void> {
    const remote = await this.deps.readRemote(context);
    if (!this.validSession(context, epoch)) return;
    const local = await this.deps.readLocal();
    if (!this.validSession(context, epoch)) return;
    // 电脑端同一时刻有新内容时电脑优先，绝不覆盖；基线必须跟着对齐，
    // 否则 this.local 会一直停在旧值（含图片/文件时的 null），手机后续复制永远同步不过来。
    if (local !== null && local !== this.local) {
      this.remote = remote === null ? null : checkedClipboardText(remote);
      // 互通开启时留给 pushToPhone 把电脑侧新内容写回手机（由它更新 local 基线）。
      if (!this.enabled) this.local = local;
      return;
    }
    if (remote === null || remote === this.remote) return;
    checkedClipboardText(remote);
    // 电脑剪贴板当前是图片或文件：只推进手机基线，不把它覆盖成文字。
    if (local === null) { this.remote = remote; return; }
    await this.deps.writeLocal(remote);
    if (!this.validSession(context, epoch)) return;
    this.local = this.remote = remote;
  }

  /** 电脑 → 手机：只在互通开启且投屏窗口前台时运行。 */
  private async pushToPhone(context: ClipboardContext, epoch: number): Promise<void> {
    if (!this.resumed) {
      // 切回前台重新建基线，不补发在其他应用里复制过的内容。
      const remote = await this.deps.readRemote(context);
      if (!this.validFocus(context, epoch)) return;
      const local = await this.deps.readLocal();
      if (!this.validFocus(context, epoch)) return;
      this.remote = remote === null ? null : checkedClipboardText(remote);
      this.local = local;
      this.resumed = true;
      return;
    }
    const local = await this.deps.readLocal();
    if (!this.validFocus(context, epoch)) return;
    if (local !== null && local !== this.local) {
      checkedClipboardText(local);
      await this.deps.writeRemote(context, local, false);
      if (!this.validFocus(context, epoch)) return;
      this.local = this.remote = local;
      return;
    }
    const remote = await this.deps.readRemote(context);
    if (!this.validFocus(context, epoch)) return;
    if (remote !== null) checkedClipboardText(remote);
    if (remote !== null && remote !== this.remote) {
      const now = await this.deps.readLocal();
      if (!this.validFocus(context, epoch)) return;
      // 两端同时变化时电脑端的新复制优先；不覆盖图片或文件剪贴板。
      if (now !== null && now === local) {
        await this.deps.writeLocal(remote);
        this.local = this.remote = remote;
      } else {
        this.remote = remote;
      }
    } else {
      this.remote = remote;
    }
  }
}
