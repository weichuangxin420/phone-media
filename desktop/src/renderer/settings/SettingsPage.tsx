/**
 * 设置页：常用偏好、后端域名与实验功能开关。
 *
 * 普通偏好只读写渲染层 localStorage（见 preferences.ts）；「传输文字」域名会
 * 随请求交给主进程，上传诊断日志通过 window.desktop.uploadLogs 完成。
 * 关闭实验功能只隐藏入口，不会中断已经打开的投屏/自动化窗口。
 */
import { useEffect, useRef, useState } from "react";
import {
  MIRROR_QUALITY_LABELS,
  type EnvironmentInfo,
  type MirrorQuality,
} from "../../shared/contract";
import { DEFAULT_TEXT_API_ORIGIN, normalizeTextApiOrigin } from "../../shared/text-api";
import type { UpdateCheckResult } from "../../shared/update";
import {
  MEDIA_POLL_OPTIONS,
  type AppPreferences,
  type GridDensity,
  type MediaPollIntervalMs,
} from "./preferences";
import { resolveUpdateReadyStatus, type UpdateReadyStatus } from "./updateStatus";
import { McpSettings } from "./McpSettings";
import { ScreenshotShortcutSetting } from "./ScreenshotShortcutSetting";

interface SettingsPageProps {
  preferences: AppPreferences;
  environment: EnvironmentInfo | null;
  onChange: (patch: Partial<AppPreferences>) => void;
  onReset: () => void;
  onClose: () => void;
  onUpdateChecked?: (result: UpdateCheckResult) => void;
}

const DENSITY_OPTIONS: Array<{ value: GridDensity; label: string }> = [
  { value: "standard", label: "标准" },
  { value: "compact", label: "紧凑" },
];

const MIRROR_QUALITY_OPTIONS: readonly MirrorQuality[] = ["native", "1080p", "720p"];

/**
 * 触控板适配在 macOS 上同时接了 Android 与 iPhone 投屏（iPhone 走连续触摸拖动，
 * 需要先开启「iPhone 投屏控制」）。投屏窗口/主窗口都会在
 * environment() 返回前先把平台写到 body.dataset.platform，这里两处都读，
 * 避免设置页早于环境信息打开时暂时少一行。
 */
function resolveIsMacPlatform(environment: EnvironmentInfo | null): boolean {
  if (environment !== null) return environment.platform === "darwin";
  return typeof document !== "undefined" && document.body.dataset.platform === "darwin";
}

function resolveIsWindowsPlatform(environment: EnvironmentInfo | null): boolean {
  if (environment !== null) return environment.platform === "win32";
  return typeof document !== "undefined" && document.body.dataset.platform === "win32";
}

function pollLabel(value: MediaPollIntervalMs): string {
  return value / 1000 + " 秒";
}

function readableError(error: unknown, fallback = "上传失败，请稍后重试。"): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return cleaned.length > 0 ? cleaned : fallback;
}

function formatPublishedAt(value: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return value;
  return date.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
}

function formatUploadBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(2) + " MB";
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + " KB";
  return Math.round(bytes) + " B";
}

function focusableElements(root: HTMLElement): HTMLElement[] {
  const nodes = root.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  return Array.from(nodes).filter((node) => node.getClientRects().length > 0);
}

export function SettingsPage({
  preferences,
  environment,
  onChange,
  onReset,
  onClose,
  onUpdateChecked,
}: SettingsPageProps) {
  const isMacPlatform = resolveIsMacPlatform(environment);
  const isWindowsPlatform = resolveIsWindowsPlatform(environment);
  const dialogRef = useRef<HTMLElement | null>(null);
  const [originDraft, setOriginDraft] = useState(preferences.textApiOrigin);
  const [originError, setOriginError] = useState<string | null>(null);
  const [checkingDriver, setCheckingDriver] = useState(false);
  const [driverStatus, setDriverStatus] = useState("");
  async function checkDriver() {
    setCheckingDriver(true);
    setDriverStatus("");
    try {
      setDriverStatus(await window.desktop.checkIphoneDriver());
    } catch {
      setDriverStatus("未能完成驱动检查，请稍后重试。");
    } finally {
      setCheckingDriver(false);
    }
  }
  const [uploading, setUploading] = useState(false);
  const [uploadState, setUploadState] = useState<{
    tone: "info" | "success" | "error";
    text: string;
  } | null>(null);
  const [updatePhase, setUpdatePhase] = useState<
    "idle" | "checking" | "latest" | "available" | "downloading" | "ready" | "error"
  >("idle");
  const [updateResult, setUpdateResult] = useState<UpdateCheckResult | null>(null);
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [updateReady, setUpdateReady] = useState<UpdateReadyStatus | null>(null);
  /** 域名变更或重复点击时丢弃旧请求结果，避免把旧版本写进新状态。 */
  const updateRequestSeq = useRef(0);
  const updateBusy = updatePhase === "checking" || updatePhase === "downloading";
  /* 安装包已就绪时同样锁定域名：更新流程尚未结束，不能静默清空已下载状态。 */
  const updateLocked = updateBusy || updatePhase === "ready";

  useEffect(() => {
    setOriginDraft(preferences.textApiOrigin);
    setOriginError(null);
  }, [preferences.textApiOrigin]);

  useEffect(() => {
    updateRequestSeq.current += 1;
    setUpdatePhase("idle");
    setUpdateResult(null);
    setUpdateError(null);
    setUpdateReady(null);
  }, [preferences.textApiOrigin]);

  function commitOrigin(): string | null {
    /* 更新/下载/安装准备期间域名参与请求归属；此时改域名会让进行中的流程
       失去归属或被下面的 effect 静默清空，因此直接拒绝并提示。 */
    if (updateLocked && originDraft.trim() !== preferences.textApiOrigin) {
      setOriginError("更新进行中，暂不能修改后端域名；请等待完成后再试。");
      return null;
    }
    try {
      const normalized = normalizeTextApiOrigin(originDraft);
      setOriginError(null);
      setOriginDraft(normalized);
      if (normalized !== preferences.textApiOrigin) {
        onChange({ textApiOrigin: normalized });
      }
      return normalized;
    } catch (error) {
      setOriginError(error instanceof Error ? error.message : "后端域名格式不正确。");
      return null;
    }
  }

  function uploadLogs(): void {
    if (uploading) return;
    const origin = commitOrigin();
    if (origin === null) {
      setUploadState({ tone: "error", text: "请先修正后端域名。" });
      return;
    }
    setUploading(true);
    setUploadState({ tone: "info", text: "正在上传日志…" });
    void window.desktop
      .uploadLogs({ apiOrigin: origin })
      .then((result) => {
        setUploadState({
          tone: "success",
          text: "已上传 " + formatUploadBytes(result.bytes) + " 诊断日志",
        });
      })
      .catch((error: unknown) => {
        setUploadState({ tone: "error", text: readableError(error) });
      })
      .finally(() => {
        setUploading(false);
      });
  }


  function checkForUpdate(): void {
    if (updatePhase === "checking" || updatePhase === "downloading") return;
    const origin = commitOrigin();
    if (origin === null) {
      setUpdatePhase("error");
      setUpdateError("请先修正后端域名。");
      return;
    }
    const seq = updateRequestSeq.current + 1;
    updateRequestSeq.current = seq;
    setUpdatePhase("checking");
    setUpdateResult(null);
    setUpdateError(null);
    setUpdateReady(null);
    void window.desktop
      .checkUpdate({ apiOrigin: origin })
      .then((result) => {
        if (seq !== updateRequestSeq.current) return;
        setUpdateResult(result);
        setUpdatePhase(result.updateAvailable ? "available" : "latest");
        onUpdateChecked?.(result);
      })
      .catch((error: unknown) => {
        if (seq !== updateRequestSeq.current) return;
        setUpdatePhase("error");
        setUpdateError(readableError(error, "检查更新失败，请稍后重试。"));
      });
  }

  function downloadAvailableUpdate(): void {
    if (updatePhase !== "available") return;
    const origin = commitOrigin();
    if (origin === null) {
      setUpdatePhase("error");
      setUpdateError("请先修正后端域名。");
      return;
    }
    const seq = updateRequestSeq.current + 1;
    updateRequestSeq.current = seq;
    setUpdatePhase("downloading");
    setUpdateError(null);
    void window.desktop
      .downloadUpdate({ apiOrigin: origin })
      .then((result) => {
        if (seq !== updateRequestSeq.current) return;
        /* installMode=none 表示安装器没有打开、需要用户手动运行，不能用成功语气。 */
        setUpdateReady(resolveUpdateReadyStatus(result.installMode));
        setUpdatePhase("ready");
      })
      .catch((error: unknown) => {
        if (seq !== updateRequestSeq.current) return;
        setUpdatePhase("error");
        setUpdateError(readableError(error, "下载更新失败，请稍后重试。"));
      });
  }

  const currentVersion = environment === null ? "读取中…" : "v" + environment.appVersion;
  const updateStatus: { tone: "info" | "success" | "error"; text: string } =
    updatePhase === "checking"
      ? { tone: "info", text: "正在检查更新…" }
      : updatePhase === "available" && updateResult !== null
        ? {
            tone: "info",
            text:
              "发现新版本 v" +
              updateResult.latestVersion +
              "（当前 " +
              currentVersion +
              "），发布于 " +
              formatPublishedAt(updateResult.publishedAt) +
              "。",
          }
        : updatePhase === "latest"
          ? { tone: "success", text: "已是最新版本 " + currentVersion + "。" }
          : updatePhase === "downloading"
            ? { tone: "info", text: "正在下载并校验安装包，最多需要几分钟…" }
            : updatePhase === "ready"
              ? {
                  tone: updateReady?.tone ?? "success",
                  text:
                    updateReady?.text ??
                    "安装包已下载并通过校验，正在准备覆盖安装。",
                }
              : updatePhase === "error"
                ? { tone: "error", text: updateError ?? "更新失败，请稍后重试。" }
                : { tone: "info", text: "检查只发送平台、架构和当前版本，不包含设备信息。" };

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus({ preventScroll: true });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        // 长按 Esc 取消快捷键录入时，后续重复事件不应再关闭设置。
        if (!event.repeat) onClose();
        return;
      }
      if (event.key !== "Tab") {
        return;
      }
      const dialog = dialogRef.current;
      if (dialog === null) {
        return;
      }
      const focusables = focusableElements(dialog);
      if (focusables.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      const insideFocusable = focusables.some((node) => node === active);
      if (event.shiftKey) {
        // 打开时焦点先落在 tabIndex=-1 的面板上（便于读屏先读标题）；此时
        // 它不是 first，若只比较 first，第一次 Shift+Tab 会退回背景页面。
        if (active === first || !insideFocusable) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !insideFocusable) {
        event.preventDefault();
        first.focus();
      }
    };

    // 先让快捷键录入按钮处理 Esc；其它情况下仍由设置页关闭和循环焦点。
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      if (previous !== null && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [onClose]);

  const versionText =
    environment === null
      ? "版本信息读取中…"
      : "v" +
        environment.appVersion +
        " · Electron " +
        environment.electronVersion +
        " · 协议 " +
        environment.sidecarProtocol;

  return (
    <div
      className="settings-overlay"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <section
        className="settings-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        aria-describedby="settings-subtitle"
        ref={dialogRef}
        tabIndex={-1}
      >
        <header className="settings-header">
          <div className="settings-heading">
            <span className="settings-eyebrow">❯ Preferences</span>
            <h2 className="settings-title" id="settings-title">
              设置
            </h2>
            <p className="settings-subtitle" id="settings-subtitle">
              界面与刷新行为只保存在本机，不影响手机上的内容。
            </p>
          </div>
          <button type="button" className="settings-close" onClick={onClose} aria-label="关闭设置">
            ×
          </button>
        </header>

        <div className="settings-body">
          {isMacPlatform || isWindowsPlatform ? (
            <McpSettings
              note={isWindowsPlatform ? "Windows OCR 依赖系统 OCR 语言包，iPhone 还需 CoreDevice 控制可用。" : undefined}
            />
          ) : null}
          <section className="settings-group" aria-labelledby="settings-shortcuts-title">
            <h3 className="settings-group-title" id="settings-shortcuts-title">快捷键</h3>
            <ScreenshotShortcutSetting
              value={preferences.screenshotShortcut}
              isMac={isMacPlatform}
              onChange={(screenshotShortcut) => onChange({ screenshotShortcut })}
            />
          </section>
          <section className="settings-group" aria-labelledby="settings-general-title">
            <h3 className="settings-group-title" id="settings-general-title">
              常用
            </h3>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">媒体刷新间隔</span>
                <span className="settings-help">
                  {preferences.autoMediaRefresh
                    ? "设备状态每 2 秒检测；自动档会按空闲时长放慢，预览更松弛。"
                    : "设备状态每 2 秒检测；预览时媒体刷新不低于 7 秒。"}
                </span>
              </div>
              <div className="settings-segmented" role="group" aria-label="媒体刷新间隔">
                <button
                  type="button"
                  className={"settings-segment" + (preferences.autoMediaRefresh ? " is-active" : "")}
                  aria-pressed={preferences.autoMediaRefresh}
                  title="内容变化时 3 秒；静置 15 秒后 5 秒，静置 1 分钟后 10 秒"
                  onClick={() => onChange({ autoMediaRefresh: true })}
                >
                  自动
                </button>
                {MEDIA_POLL_OPTIONS.map((value) => {
                  const active =
                    !preferences.autoMediaRefresh && preferences.mediaPollIntervalMs === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      className={"settings-segment" + (active ? " is-active" : "")}
                      aria-pressed={active}
                      onClick={() =>
                        onChange({ autoMediaRefresh: false, mediaPollIntervalMs: value })
                      }
                    >
                      {pollLabel(value)}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">网格密度</span>
                <span className="settings-help">紧凑模式会缩小卡片间距，适合一次看更多媒体。</span>
              </div>
              <div className="settings-segmented" role="group" aria-label="网格密度">
                {DENSITY_OPTIONS.map((option) => {
                  const active = preferences.gridDensity === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      className={"settings-segment" + (active ? " is-active" : "")}
                      aria-pressed={active}
                      onClick={() => onChange({ gridDensity: option.value })}
                    >
                      {option.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {environment?.platform === "win32" ? (
              <div className="settings-row">
                <div className="settings-label">
                  <span className="settings-label-text">iPhone 连接通道</span>
                  <span className="settings-help">
                    默认优先使用 WPD。安装 netmuxd 后可使用 AFC，切换后约 2 秒生效。
                  </span>
                </div>
                <div className="settings-segmented" role="group" aria-label="iPhone 连接通道">
                  {(["wpd", "afc"] as const).map((channel) => {
                    const active = preferences.iphoneChannel === channel;
                    return (
                      <button
                        key={channel}
                        type="button"
                        className={"settings-segment" + (active ? " is-active" : "")}
                        aria-pressed={active}
                        onClick={() => onChange({ iphoneChannel: channel })}
                      >
                        {channel === "wpd" ? "WPD" : "AFC"}
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {environment?.platform === "win32" ? (
              <div className="settings-row settings-row-field">
                <div className="settings-label">
                  <span className="settings-label-text">iPhone USB 连接</span>
                  <span className="settings-help">检查驱动绑定、连接服务和设备识别情况。不会更改驱动或手机内容。</span>
                </div>
                <div className="settings-field settings-upload">
                  <button type="button" className="settings-upload-button" disabled={checkingDriver} onClick={checkDriver}>
                    {checkingDriver ? "正在检查…" : "检查 iPhone 驱动"}
                  </button>
                  <span className="settings-upload-state" role="status">{driverStatus}</span>
                </div>
              </div>
            ) : null}

            {environment?.platform === "win32" ? (
              <div className="settings-row settings-row-field">
                <div className="settings-label">
                  <span className="settings-label-text">Apple USB 驱动包</span>
                  <span className="settings-help">
                    手动安装用。在资源管理器打开下面目录，右键「安装USB驱动.cmd」以管理员身份运行；「检查USB驱动包.cmd」只做校验、不改系统。
                  </span>
                </div>
                <div className="settings-field settings-field-driver">
                  {environment.appleUsbDriverPath ? (
                    <>
                      <code className="settings-driver-path" title={environment.appleUsbDriverPath}>
                        {environment.appleUsbDriverPath}
                      </code>
                      <span className="settings-input-hint">
                        点击路径可全选，复制后粘贴到资源管理器地址栏。
                      </span>
                    </>
                  ) : (
                    <span className="settings-input-hint">未找到内置驱动包（仅安装版提供）。</span>
                  )}
                </div>
              </div>
            ) : null}

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">视频预览默认静音</span>
                <span className="settings-help">仍可在播放器控制条中手动取消静音。</span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.muteVideoPreview}
                aria-label="视频预览默认静音"
                onClick={() => onChange({ muteVideoPreview: !preferences.muteVideoPreview })}
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.muteVideoPreview ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>
            {isMacPlatform ? (
              <div className="settings-row">
                <div className="settings-label">
                  <span className="settings-label-text">适配触控板</span>
                  <span className="settings-help">
                    投屏时根据双指滑动的速度调整位移，慢滑细调，快扫移动更远，松手后丢弃待发位移。
                    对 macOS 上的 Android 与 iPhone 投屏生效；iPhone 还需开启投屏控制。
                  </span>
                </div>
                <button
                  type="button"
                  className="settings-switch"
                  role="switch"
                  aria-checked={preferences.trackpadScroll}
                  aria-label="适配触控板"
                  onClick={() => onChange({ trackpadScroll: !preferences.trackpadScroll })}
                >
                  <span className="settings-switch-track" aria-hidden="true">
                    <span className="settings-switch-thumb" />
                  </span>
                  <span className="settings-switch-state">
                    {preferences.trackpadScroll ? "已开启" : "已关闭"}
                  </span>
                </button>
              </div>
            ) : null}
            <div className="settings-row settings-row-field">
              <label className="settings-label" htmlFor="settings-api-origin">
                <span className="settings-label-text">文案后端域名</span>
                <span className="settings-help">
                  「传输文字」与诊断日志使用；只填 http 或 https 域名和端口。
                </span>
              </label>
              <div className="settings-field">
                <input
                  id="settings-api-origin"
                  className={"settings-input" + (originError === null ? "" : " is-invalid")}
                  type="text"
                  value={originDraft}
                  disabled={updateLocked}
                  placeholder={DEFAULT_TEXT_API_ORIGIN}
                  spellCheck={false}
                  autoComplete="off"
                  autoCapitalize="none"
                  autoCorrect="off"
                  aria-invalid={originError !== null}
                  aria-describedby={
                    originError === null ? "settings-api-origin-help" : "settings-api-origin-error"
                  }
                  onChange={(event) => {
                    setOriginDraft(event.target.value);
                    if (originError !== null) setOriginError(null);
                  }}
                  onBlur={commitOrigin}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      event.currentTarget.blur();
                    }
                  }}
                />
                {originError === null ? (
                  <span className="settings-input-hint" id="settings-api-origin-help">
                    {updateLocked ? "更新进行中，域名暂不可修改。" : `默认 ${DEFAULT_TEXT_API_ORIGIN}`}
                  </span>
                ) : (
                  <span className="settings-input-error" id="settings-api-origin-error" role="alert">
                    {originError}
                  </span>
                )}
              </div>
            </div>
          </section>

          <section className="settings-group" aria-labelledby="settings-mirror-title">
            <h3 className="settings-group-title" id="settings-mirror-title">
              屏幕投屏
            </h3>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">投屏画质</span>
                <span className="settings-help">
                  仅影响投屏窗口：原生画质按手机分辨率采集；Android 的 1080p / 720p 会降低编码分辨率与带宽。
                  {environment?.platform === "win32"
                    ? " Windows 下 iPhone 的 1080p / 720p 只在电脑端缩小显示尺寸，USB 采集仍为原生画质。"
                    : ""}
                  修改后重开投屏或重新连接生效。
                </span>
              </div>
              <div className="settings-segmented" role="group" aria-label="投屏画质">
                {MIRROR_QUALITY_OPTIONS.map((option) => {
                  const active = preferences.mirrorQuality === option;
                  return (
                    <button
                      key={option}
                      type="button"
                      className={"settings-segment" + (active ? " is-active" : "")}
                      aria-pressed={active}
                      onClick={() => onChange({ mirrorQuality: option })}
                    >
                      {MIRROR_QUALITY_LABELS[option]}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">投屏时采集手机声音</span>
                <span className="settings-help">
                  默认关闭；开启后采集手机声音并在本机播放。iPhone 首次开启会在投屏时请求麦克风权限，
                  关闭时不会请求、也不显示声音按钮。修改后下次打开投屏生效。
                  {isWindowsPlatform ? " Windows 端 iPhone 投屏声音仅在 CoreDevice 通道可用时生效，使用包内 FFmpeg 解码 AAC-ELD；回退 QuickTime 时仍无声音，且尚未在 Windows 真机验证。" : ""}
                </span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.mirrorAudio}
                aria-label="投屏时采集手机声音"
                onClick={() => onChange({ mirrorAudio: !preferences.mirrorAudio })}
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.mirrorAudio ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">投屏时隐藏首页</span>
                <span className="settings-help">
                  默认开启；关闭后打开投屏时首页保持可见，投屏窗口单独显示。修改后下次打开投屏生效。
                </span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.mirrorHideHome}
                aria-label="投屏时隐藏首页"
                onClick={() => onChange({ mirrorHideHome: !preferences.mirrorHideHome })}
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.mirrorHideHome ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>

            {isMacPlatform || environment?.platform === "win32" ? (
              <div className="settings-row">
                <div className="settings-label">
                  <span className="settings-label-text">iPhone 投屏控制</span>
                  <span className="settings-help">
                    {isWindowsPlatform ? (
                      "用 USB 连接 iOS 27 或更高版本的 iPhone，在“Apple 设备”中确认手机已受信任，手动开启开发者模式。投屏时按提示准备开发者镜像，即可用鼠标、滚轮和键盘控制。WPD 和 AFC 都可使用，需 HEVC 视频扩展。QuickTime 只能查看画面。"
                    ) : (
                      <>
                        默认开启，只影响 iPhone 投屏窗口：开启后才能用鼠标、滚轮、键盘与纯文本剪贴板
                        操作手机。USB 控制通道随投屏自动连接，断开后会自动重连；首次需要准备开发者镜像时，
                        可在投屏窗口按提示一键准备。
                      </>
                    )}
                  </span>
                </div>
                <button
                  type="button"
                  className="settings-switch"
                  role="switch"
                  aria-checked={preferences.iphoneMirrorControl}
                  aria-label="iPhone 投屏控制"
                  onClick={() =>
                    onChange({ iphoneMirrorControl: !preferences.iphoneMirrorControl })
                  }
                >
                  <span className="settings-switch-track" aria-hidden="true">
                    <span className="settings-switch-thumb" />
                  </span>
                  <span className="settings-switch-state">
                    {preferences.iphoneMirrorControl ? "已开启" : "已关闭"}
                  </span>
                </button>
              </div>
            ) : null}

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">截图同时存入手机相册</span>
                <span className="settings-help">
                  用快捷键或投屏窗口按钮截屏时，除了复制到电脑剪贴板，也保存到 Android 手机相册。
                  iPhone 暂不支持写入相册。
                </span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.screenshotToGallery}
                aria-label="截图同时存入手机相册"
                onClick={() =>
                  onChange({ screenshotToGallery: !preferences.screenshotToGallery })
                }
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.screenshotToGallery ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>
          </section>

          <section className="settings-group settings-group-experimental" aria-labelledby="settings-experimental-title">
            <div className="settings-group-heading">
              <h3 className="settings-group-title" id="settings-experimental-title">
                实验功能
              </h3>
              <span className="settings-experimental-badge">EXPERIMENTAL</span>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">显示实验入口</span>
                <span className="settings-help">
                  开启后显示主窗口与投屏模式中的「自动化脚本」入口与面板（默认关闭）；关闭后会隐藏入口并收起投屏内嵌面板，不会中断正在运行的脚本。
                </span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.experimentalFeatures}
                aria-label="显示实验入口"
                onClick={() =>
                  onChange({ experimentalFeatures: !preferences.experimentalFeatures })
                }
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.experimentalFeatures ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>

            <p className="settings-note">
              实验功能仍在验证中，可能随设备或系统不同而不稳定。关闭开关不会停止正在运行的脚本。
            </p>
          </section>

          <section className="settings-group" aria-labelledby="settings-update-title">
            <div className="settings-group-heading">
              <h3 className="settings-group-title" id="settings-update-title">
                软件更新
              </h3>
              <span className="settings-experimental-badge">UPDATE</span>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">桌面端更新</span>
                <span className="settings-help">
                  当前版本 {currentVersion}；安装包下载后会先校验 SHA-256，再自动退出并覆盖安装。
                </span>
              </div>
              <div className="settings-field settings-update">
                <button
                  type="button"
                  className={
                    "settings-update-button" +
                    (updatePhase === "available" ? " is-primary" : "")
                  }
                  onClick={
                    updatePhase === "available" ? downloadAvailableUpdate : checkForUpdate
                  }
                  disabled={updateBusy}
                >
                  {updatePhase === "checking"
                    ? "正在检查…"
                    : updatePhase === "downloading"
                      ? "正在下载…"
                      : updatePhase === "available"
                        ? "下载并安装"
                        : "检查更新"}
                </button>
                <span
                  className={"settings-upload-state is-" + updateStatus.tone}
                  role={updateStatus.tone === "error" ? "alert" : "status"}
                >
                  {updateStatus.text}
                </span>
              </div>
            </div>

            {updatePhase === "available" &&
            updateResult !== null &&
            updateResult.releaseNotes.trim().length > 0 ? (
              <div className="settings-release-notes">
                <span className="settings-release-notes-title">更新说明</span>
                {updateResult.releaseNotes}
              </div>
            ) : null}
          </section>

          <section className="settings-group" aria-labelledby="settings-diagnostics-title">
            <div className="settings-group-heading">
              <h3 className="settings-group-title" id="settings-diagnostics-title">
                诊断
              </h3>
              <span className="settings-experimental-badge">LOGS</span>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">上传诊断日志</span>
                <span className="settings-help">
                  上传 sidecar 与连接日志；设备 ID、设备名和媒体文件名会先脱敏。只会上传到上面的后端域名 /logs，不包含媒体文件。
                </span>
              </div>
              <div className="settings-field settings-upload">
                <button
                  type="button"
                  className="settings-upload-button"
                  onClick={uploadLogs}
                  disabled={uploading}
                >
                  {uploading ? "正在上传…" : "上传日志"}
                </button>
                {uploadState === null ? (
                  <span className="settings-upload-state">不会上传媒体文件。</span>
                ) : (
                  <span
                    className={"settings-upload-state is-" + uploadState.tone}
                    role={uploadState.tone === "error" ? "alert" : "status"}
                  >
                    {uploadState.text}
                  </span>
                )}
              </div>
            </div>
          </section>
        </div>

        <footer className="settings-footer">
          <button
            type="button"
            className="settings-reset"
            onClick={onReset}
            disabled={updateLocked}
          >
            恢复默认设置
          </button>
          <span className="settings-version">{versionText}</span>
          <button type="button" className="settings-done" onClick={onClose}>
            完成
          </button>
        </footer>
      </section>
    </div>
  );
}
