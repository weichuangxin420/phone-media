/**
 * iPhone 应用安装对话框：粘贴 Volantis 下载页或 .ipa 链接，安装到当前 iPhone。
 *
 * 安装是 sidecar 的非阻塞任务；界面只消费 ios.app-event，不在渲染层下载或
 * 执行任何本地命令。事件不含设备 ID、源链接或 IPA 路径。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { DeviceInfo, IosAppInstallEvent, IosAppInstallStatus } from "../../shared/contract";
import { gateIosInstallEvent } from "./install-event";

export type IosInstallToast = (text: string, tone?: "info" | "success" | "error") => void;

interface IosInstallDialogProps {
  device: DeviceInfo;
  /** 当前桌面平台；Windows 需要提示 AFC 通道与 Apple Mobile Device 依赖。 */
  platform?: string | null;
  onClose: () => void;
  pushToast: IosInstallToast;
}

interface ViewState {
  status: IosAppInstallStatus | null;
  progress: number | null;
  appName: string | null;
  version: string | null;
  error: string | null;
}

const EMPTY_VIEW: ViewState = {
  status: null,
  progress: null,
  appName: null,
  version: null,
  error: null,
};

function sanitizeError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return cleaned.length > 0 ? cleaned : "安装 iOS 应用失败，请重试。";
}

function focusableElements(root: HTMLElement): HTMLElement[] {
  const nodes = root.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  return Array.from(nodes).filter((node) => node.getClientRects().length > 0);
}

function statusLabel(status: IosAppInstallStatus | null, view: ViewState): string {
  switch (status) {
    case "resolving":
      return "正在解析下载页…";
    case "downloading":
      return view.progress === null ? "正在下载安装包…" : "正在下载安装包 " + String(view.progress) + "%";
    case "installing":
      return "正在安装到 iPhone…";
    case "succeeded":
      return "安装完成";
    case "failed":
      return "安装失败";
    default:
      return "";
  }
}

export function IosInstallDialog({ device, platform, onClose, pushToast }: IosInstallDialogProps) {
  const [sourceUrl, setSourceUrl] = useState("");
  const [view, setView] = useState<ViewState>(EMPTY_VIEW);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [completed, setCompleted] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLElement | null>(null);
  const installIdRef = useRef<string | null>(null);
  const busyRef = useRef(false);
  busyRef.current = busy;
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const isSucceeded = view.status === "succeeded" || completed;
  const canClose = !busy;

  useEffect(() => {
    const unsubscribe = window.desktop.onIosAppEvent((event: IosAppInstallEvent) => {
      const gate = gateIosInstallEvent(installIdRef.current, event.installId, busyRef.current);
      if (!gate.accept) return;
      installIdRef.current = gate.installId;
      setView({
        status: event.status,
        progress: event.progress,
        appName: event.appName,
        version: event.version,
        error: event.error,
      });
      if (event.status === "succeeded") {
        setBusy(false);
        setCompleted(true);
        setCancelling(false);
        pushToast("已安装 " + (event.appName ?? "iOS 应用") + " 到 " + device.name + "。", "success");
      } else if (event.status === "failed") {
        setBusy(false);
        setCompleted(false);
        setCancelling(false);
      }
    });
    return unsubscribe;
  }, [device.name, pushToast]);

  const requestClose = useCallback(() => {
    if (busyRef.current) return;
    onCloseRef.current();
  }, []);

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    inputRef.current?.focus({ preventScroll: true });
    const handler = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
        return;
      }
      if (event.key !== "Tab") return;
      const dialog = dialogRef.current;
      if (dialog === null) return;
      const focusables = focusableElements(dialog);
      if (focusables.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      const inside = focusables.some((node) => node === active);
      if (event.shiftKey) {
        if (active === first || !inside) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !inside) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handler, true);
    return () => {
      document.removeEventListener("keydown", handler, true);
      if (previous !== null && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [requestClose]);

  const start = useCallback(async () => {
    if (busyRef.current) return;
    const value = sourceUrl.trim();
    if (value.length === 0) {
      setView({ ...EMPTY_VIEW, error: "请粘贴 Volantis 下载页或 .ipa 链接。" });
      return;
    }
    busyRef.current = true;
    installIdRef.current = null;
    setView({ ...EMPTY_VIEW, status: "resolving" });
    setBusy(true);
    setCompleted(false);
    try {
      const result = await window.desktop.installIosApp({ deviceKey: device.key, sourceUrl: value });
      if (!result.started) {
        setBusy(false);
        setView({ ...EMPTY_VIEW, status: "failed", error: "启动 iOS 应用安装失败。" });
      } else if (installIdRef.current === null) {
        installIdRef.current = result.installId;
      }
    } catch (error: unknown) {
      setBusy(false);
      setView({ ...EMPTY_VIEW, status: "failed", error: sanitizeError(error) });
    }
  }, [device.key, sourceUrl]);

  const cancel = useCallback(async () => {
    if (!busy || cancelling) return;
    setCancelling(true);
    try {
      const result = await window.desktop.cancelIosAppInstall();
      if (!result.cancelled) {
        setBusy(false);
        setCancelling(false);
      }
    } catch (error: unknown) {
      setCancelling(false);
      setView((current) => ({ ...current, error: sanitizeError(error) }));
    }
  }, [busy, cancelling]);

  const progress = view.progress;
  return (
    <div
      className="ios-install-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <section
        ref={dialogRef}
        className="ios-install-panel"
        role="dialog"
        aria-modal="true"
        tabIndex={-1}
        aria-labelledby="ios-install-title"
        aria-describedby="ios-install-desc"
      >
        <header className="ios-install-header">
          <div>
            <div className="ios-install-eyebrow">iOS / Install</div>
            <h2 className="ios-install-title" id="ios-install-title">安装 iOS 应用</h2>
            <p className="ios-install-subtitle" id="ios-install-desc">
              安装到当前 iPhone：{device.name}。粘贴 Volantis 下载页或 .ipa 链接。
            </p>
          </div>
          <button
            type="button"
            className="ios-install-close"
            onClick={requestClose}
            disabled={!canClose}
            aria-label="关闭安装窗口"
          >
            ×
          </button>
        </header>

        <div className="ios-install-body">
          <label className="ios-install-label" htmlFor="ios-install-source">下载链接</label>
          <input
            ref={inputRef}
            id="ios-install-source"
            className="ios-install-input"
            type="url"
            inputMode="url"
            spellCheck={false}
            autoComplete="off"
            placeholder="https://volantis.pdd.net/downloadApp.html?id=3643144"
            value={sourceUrl}
            disabled={busy}
            onChange={(event) => setSourceUrl(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !busy) void start();
            }}
          />
          <p className="ios-install-help">
            支持 Volantis 下载页、itms-services 清单或直接 .ipa 链接。只会安装到当前选中的 iPhone，不会安装到本机。
            {platform === "win32"
              ? " Windows 端需要 Apple Mobile Device（usbmuxd）服务可用，并通过 AFC 通道连接 iPhone（设置 → iPhone 连接通道）。"
              : null}
          </p>

          {view.status !== null || view.error !== null ? (
            <div
              className="ios-install-progress"
              data-status={view.status ?? "failed"}
              role="status"
              aria-live="polite"
            >
              <div className="ios-install-progress-line">
                <span>{statusLabel(view.status, view)}</span>
                {view.appName ? <span className="ios-install-app">{view.appName}{view.version ? " · " + view.version : ""}</span> : null}
              </div>
              {busy ? (
                <div
                  className="ios-install-bar"
                  data-indeterminate={progress === null ? "true" : "false"}
                  aria-hidden="true"
                >
                  <span style={progress === null ? undefined : { width: String(progress) + "%" }} />
                </div>
              ) : null}
              {view.error ? <p className="ios-install-error">{view.error}</p> : null}
              {isSucceeded ? <p className="ios-install-done">已安装到 {device.name}。</p> : null}
            </div>
          ) : null}
        </div>

        <footer className="ios-install-footer">
          <span className="ios-install-note">iPhone 需保持解锁并信任此电脑；企业签名应用可能还需要在手机上确认。</span>
          <div className="ios-install-actions">
            {busy ? (
              <button type="button" className="button" onClick={() => void cancel()} disabled={cancelling}>
                {cancelling ? "正在取消…" : "取消安装"}
              </button>
            ) : (
              <button type="button" className="button" onClick={onClose}>
                关闭
              </button>
            )}
            {isSucceeded ? null : (
              <button
                type="button"
                className="button button-primary"
                onClick={() => void start()}
                disabled={busy || sourceUrl.trim().length === 0}
              >
                {busy ? "安装中…" : "开始安装"}
              </button>
            )}
          </div>
        </footer>
      </section>
    </div>
  );
}