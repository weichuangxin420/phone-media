/**
 * 桌面端更新提示弹窗：启动检查发现新版本后自动弹出，也可从顶栏徽标重新打开。
 *
 * 复用主进程既有 checkUpdate / downloadUpdate 通道：下载校验 SHA-256 与
 * 覆盖安装均在主进程完成；弹窗不接触任何本地文件路径。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { UpdateCheckResult } from "../../shared/update";
import { resolveUpdateReadyStatus, type UpdateReadyStatus } from "./updateStatus";
import { formatUpdatePublishedAt, formatUpdateSize } from "./updatePrompt";

interface UpdatePromptDialogProps {
  update: UpdateCheckResult;
  apiOrigin: string;
  onRemindLater: () => void;
  onSkipVersion: (version: string) => void;
}

type PromptPhase = "idle" | "downloading" | "ready" | "error";

function readableError(error: unknown, fallback = "下载更新失败，请稍后重试。"): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return cleaned.length > 0 ? cleaned : fallback;
}

function focusableElements(root: HTMLElement): HTMLElement[] {
  const nodes = root.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  return Array.from(nodes).filter((node) => node.getClientRects().length > 0);
}

export function UpdatePromptDialog({
  update,
  apiOrigin,
  onRemindLater,
  onSkipVersion,
}: UpdatePromptDialogProps) {
  const [phase, setPhase] = useState<PromptPhase>("idle");
  const [error, setError] = useState<string | null>(null);
  const [readyStatus, setReadyStatus] = useState<UpdateReadyStatus | null>(null);
  const [readyInstallMode, setReadyInstallMode] = useState<"auto" | "manual" | "none" | null>(null);
  const requestSeqRef = useRef(0);
  const downloadingRef = useRef(false);
  const dialogRef = useRef<HTMLElement | null>(null);
  const primaryButtonRef = useRef<HTMLButtonElement | null>(null);
  const onRemindLaterRef = useRef(onRemindLater);
  onRemindLaterRef.current = onRemindLater;
  downloadingRef.current = phase === "downloading";

  /* 切换目标版本或后端域名时重置弹窗内部下载态。 */
  useEffect(() => {
    requestSeqRef.current += 1;
    setPhase("idle");
    setError(null);
    setReadyStatus(null);
    setReadyInstallMode(null);
  }, [apiOrigin, update.latestVersion]);

  const requestClose = useCallback(() => {
    if (downloadingRef.current) return;
    onRemindLaterRef.current();
  }, []);

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    primaryButtonRef.current?.focus({ preventScroll: true });

    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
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

    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown, true);
      if (previous !== null && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [requestClose]);

  const startDownload = useCallback(() => {
    if (downloadingRef.current) return;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    setPhase("downloading");
    setError(null);
    setReadyStatus(null);
    setReadyInstallMode(null);
    void window.desktop
      .downloadUpdate({ apiOrigin })
      .then((result) => {
        if (seq !== requestSeqRef.current) return;
        setReadyInstallMode(result.installMode);
        setReadyStatus(resolveUpdateReadyStatus(result.installMode));
        setPhase("ready");
      })
      .catch((downloadError: unknown) => {
        if (seq !== requestSeqRef.current) return;
        setPhase("error");
        setError(readableError(downloadError));
      });
  }, [apiOrigin]);

  const sizeText = update.asset !== null ? formatUpdateSize(update.asset.size) : "";
  const sizeLabel = sizeText.length > 0 ? " · 约 " + sizeText : "";
  const releaseNotes = update.releaseNotes.trim();
  const isDownloading = phase === "downloading";
  const isReady = phase === "ready";
  const statusInfo: { tone: "info" | "success" | "error"; text: string } | null =
    phase === "downloading"
      ? { tone: "info", text: "正在下载并校验安装包，最多需要几分钟…" }
      : phase === "ready" && readyStatus !== null
        ? readyStatus
        : phase === "error"
          ? { tone: "error", text: error ?? "下载更新失败，请稍后重试。" }
          : null;

  return (
    <div
      className="update-prompt-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <section
        ref={dialogRef}
        className="update-prompt-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="update-prompt-title"
        aria-describedby="update-prompt-summary"
        tabIndex={-1}
      >
        <header className="update-prompt-header">
          <div className="update-prompt-heading">
            <div className="update-prompt-eyebrow">SOFTWARE UPDATE</div>
            <h2 className="update-prompt-title" id="update-prompt-title">
              发现新版本 v{update.latestVersion}
            </h2>
            <p className="update-prompt-subtitle" id="update-prompt-summary">
              当前版本 v{update.currentVersion} · 发布于{" "}
              {formatUpdatePublishedAt(update.publishedAt)}
              {sizeLabel}
            </p>
          </div>
          <button
            type="button"
            className="update-prompt-close"
            aria-label="稍后提醒并关闭"
            onClick={requestClose}
            disabled={isDownloading}
          >
            ×
          </button>
        </header>

        <div className="update-prompt-body">
          {releaseNotes.length > 0 ? (
            <div className="update-prompt-notes">
              <span className="update-prompt-notes-title">更新说明</span>
              {releaseNotes}
            </div>
          ) : null}

          <p className="update-prompt-hint">
            安装包下载后会先校验 SHA-256，校验通过后将自动退出并覆盖安装。
          </p>

          {statusInfo !== null ? (
            <div
              className={"update-prompt-status is-" + statusInfo.tone}
              role={statusInfo.tone === "error" ? "alert" : "status"}
              aria-live="polite"
            >
              {statusInfo.text}
            </div>
          ) : null}
        </div>

        <footer className="update-prompt-footer">
          {!isReady ? (
            <button
              type="button"
              className="update-prompt-skip"
              onClick={() => onSkipVersion(update.latestVersion)}
              disabled={isDownloading}
            >
              跳过此版本
            </button>
          ) : (
            <span />
          )}
          <div className="update-prompt-actions">
            <button
              type="button"
              className="update-prompt-secondary"
              onClick={requestClose}
              disabled={isDownloading}
            >
              {isReady ? "关闭" : "稍后提醒"}
            </button>
            {isReady && readyInstallMode === "none" ? null : (
              <button
                ref={primaryButtonRef}
                type="button"
                className="update-prompt-primary"
                onClick={startDownload}
                disabled={isDownloading || isReady}
              >
                {isDownloading
                  ? "正在下载…"
                  : isReady
                    ? "正在准备安装…"
                    : phase === "error"
                      ? "重试更新"
                      : "立即更新"}
              </button>
            )}
          </div>
        </footer>
      </section>
    </div>
  );
}
