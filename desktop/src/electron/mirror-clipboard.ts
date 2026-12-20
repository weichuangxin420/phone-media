/** USB 投屏纯文本互通：手机→电脑在投屏期间自动同步；电脑→手机默认关闭，需手动或显式开启。 */
import {
  CLIPBOARD_AUTO_MESSAGE,
  CLIPBOARD_IDLE_MESSAGE,
  CLIPBOARD_INTEROP_MESSAGE,
  CLIPBOARD_INTEROP_ONLY_MESSAGE,
  CLIPBOARD_LOCAL_NON_TEXT_MESSAGE,
  CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE,
  CLIPBOARD_LOCAL_UNREADABLE_MESSAGE,
  CLIPBOARD_PAUSED_MESSAGE,
  CLIPBOARD_PHONE_TOO_LARGE_MESSAGE,
} from "../shared/clipboard-messages.ts";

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

type LocalBlockReason = "nontext" | "too_large" | "unreadable";
type LocalReading = { kind: "text"; text: string } | { kind: "blocked"; reason: LocalBlockReason };

/** readLocal 在电脑剪贴板为 >64 KB 文本时抛错（main.ts readSystemClipboardText）；只按文案区分体积超限。 */
function isClipboardTooLargeError(error: unknown): boolean {
  return error instanceof Error && /64\s*KB/i.test(error.message);
}

function localBlockedMessage(reason: LocalBlockReason): string {
  if (reason === "nontext") return CLIPBOARD_LOCAL_NON_TEXT_MESSAGE;
  if (reason === "too_large") return CLIPBOARD_LOCAL_TOO_LARGE_MESSAGE;
  return CLIPBOARD_LOCAL_UNREADABLE_MESSAGE;
}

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
  private message = CLIPBOARD_IDLE_MESSAGE;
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
    this.message = CLIPBOARD_IDLE_MESSAGE;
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

  private autoMessage(): string {
    return this.enabled ? CLIPBOARD_INTEROP_MESSAGE : CLIPBOARD_AUTO_MESSAGE;
  }

  /** 自动方向读手机：>64 KB 的纯文本以异常交给调用方当作「基线不可表示」处理。 */
  private async readRemoteForAuto(context: ClipboardContext): Promise<string | null> {
    const remote = await this.deps.readRemote(context);
    return remote === null ? null : checkedClipboardText(remote);
  }

  /** 自动方向读电脑：图片/文件（null）、>64 KB 或读取失败都归为 blocked，绝不抛出。 */
  private async readLocalForAuto(): Promise<LocalReading> {
    try {
      const local = await this.deps.readLocal();
      return local === null ? { kind: "blocked", reason: "nontext" } : { kind: "text", text: local };
    } catch (error) {
      return { kind: "blocked", reason: isClipboardTooLargeError(error) ? "too_large" : "unreadable" };
    }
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
      let remote: string | null;
      let remoteTooLarge = false;
      try {
        remote = await this.readRemoteForAuto(context);
        if (!this.validSession(context, epoch)) return false;
        if (remote === null) {
          // 空剪贴板与读取超时都返回 null：再读一次确认，避免把一次超时当成空基线，
          // 下一轮把会话开始前就存在的旧文本当成「新增」覆盖电脑。
          remote = await this.readRemoteForAuto(context);
          if (!this.validSession(context, epoch)) return false;
        }
      } catch (error) {
        if (!this.validSession(context, epoch)) return false;
        if (!isClipboardTooLargeError(error)) return false;
        // 手机当前是 >64 KB 的文本，基线不可表示；之后手机复制较短文本时才按新增同步。
        remote = null;
        remoteTooLarge = true;
      }
      const local = await this.readLocalForAuto();
      if (!this.validSession(context, epoch)) return false;
      this.remote = remote;
      this.local = local.kind === "text" ? local.text : null;
      this.context = { ...context };
      this.auto = true;
      this.enabled = false;
      this.resumed = false;
      // 电脑剪贴板一开始就是图片/文件或 >64 KB：立即可见地说明不会自动覆盖，并给出手动入口。
      this.message = remoteTooLarge
        ? CLIPBOARD_PHONE_TOO_LARGE_MESSAGE
        : local.kind === "blocked"
          ? localBlockedMessage(local.reason)
          : CLIPBOARD_AUTO_MESSAGE;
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
        this.message = CLIPBOARD_AUTO_MESSAGE;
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
        this.message = CLIPBOARD_INTEROP_MESSAGE;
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
      this.message = CLIPBOARD_INTEROP_ONLY_MESSAGE;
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
      if (this.validFocus(context, epoch) && this.auto) this.message = this.autoMessage();
    } else {
      const text = await this.deps.readRemote(context, true);
      if (!this.validFocus(context, epoch)) throw new Error("投屏会话已变化，请重新操作。");
      if (text === null || !text) throw new Error("手机没有可复制的纯文本，或系统不允许读取。");
      checkedClipboardText(text);
      await this.deps.writeLocal(text);
      if (this.enabled || this.auto) this.local = this.remote = text;
      // 手动取用后电脑剪贴板已是文字，阻断提示随之解除；手动操作优先，不再重复写回。
      if (this.auto) this.message = this.autoMessage();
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
          if (this.auto) this.message = CLIPBOARD_PAUSED_MESSAGE;
          else { this.stop(); this.message = CLIPBOARD_PAUSED_MESSAGE; }
        }
      }
    } finally {
      this.inFlight = false;
    }
  }

  /** 手机 → 电脑：投屏期间自动运行，不要求投屏窗口在前台（用户常切到别的应用里粘贴）。 */
  private async pullFromPhone(context: ClipboardContext, epoch: number): Promise<void> {
    let remote: string | null;
    try {
      remote = await this.readRemoteForAuto(context);
    } catch (error) {
      if (!this.validSession(context, epoch)) return;
      if (!isClipboardTooLargeError(error)) throw error;
      // 手机剪贴板当前是 >64 KB 文本：不读取正文、不写电脑；记空基线，等手机复制较短文本后按新增同步。
      this.remote = null;
      this.message = CLIPBOARD_PHONE_TOO_LARGE_MESSAGE;
      return;
    }
    if (!this.validSession(context, epoch)) return;
    const local = await this.readLocalForAuto();
    if (!this.validSession(context, epoch)) return;
    // 电脑端同一时刻有新内容时电脑优先，绝不覆盖；基线必须跟着对齐，
    // 否则 this.local 会一直停在旧值（含图片/文件时的 null），手机后续复制永远同步不过来。
    if (local.kind === "text" && local.text !== this.local) {
      this.remote = remote;
      // 互通开启时留给 pushToPhone 把电脑侧新内容写回手机（由它更新 local 基线）。
      if (!this.enabled) this.local = local.text;
      this.message = this.autoMessage();
      return;
    }
    if (remote === null) {
      // 手机剪贴板为空或本轮读取超时：不重置基线，避免把旧文本下一轮当成新增覆盖电脑；
      // 若此前是「手机 >64 KB」提示，空剪贴板说明已不超限，提示随之解除。
      if (this.message === CLIPBOARD_PHONE_TOO_LARGE_MESSAGE) {
        this.message = local.kind === "blocked" ? localBlockedMessage(local.reason) : this.autoMessage();
      }
      return;
    }
    if (remote === this.remote) return;
    // 电脑剪贴板当前是图片/文件、>64 KB 或读不到：只推进手机基线，绝不自动覆盖成文字；
    // 提示改用 Dock 的「立即复制手机文字到电脑」手动取用。
    if (local.kind === "blocked") {
      this.remote = remote;
      this.message = localBlockedMessage(local.reason);
      return;
    }
    await this.deps.writeLocal(remote);
    if (!this.validSession(context, epoch)) return;
    this.local = this.remote = remote;
    this.message = this.autoMessage();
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
