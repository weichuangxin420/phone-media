/**
 * 「小工具」弹窗：第一版只包含「二维码解析」模块。
 *
 * 图片只通过主进程 clipboard（W3C ClipboardItem 的 image/* Blob）读取；渲染层用 canvas + jsQR 离线解析。
 * 不读取本地文件路径、不发网络请求、不写日志。二维码文本只在用户明确点击
 * 「用默认浏览器打开」/ Enter 时，经主进程再次校验后交给系统默认浏览器。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  classifyQrContent,
  parseQrClipboardReadResult,
  type QrClipboardImage,
  type QrContentClassification,
} from "../../shared/qr-tool";
import { decodeQrFromDataUrl } from "./qr-decode";

interface QrToolDialogProps {
  onClose: () => void;
}

type QrStage = "idle" | "reading" | "decoding" | "success" | "error";
type QrStatusTone = "info" | "success" | "error";

interface QrStatus {
  tone: QrStatusTone;
  text: string;
}

interface QrResult {
  text: string;
  classification: QrContentClassification;
}

const IS_MAC_PLATFORM = /Mac/i.test(navigator.platform);
const PASTE_SHORTCUT_LABEL = IS_MAC_PLATFORM ? "⌘V" : "Ctrl+V";

function readableError(error: unknown, fallback: string): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return /[\u4e00-\u9fff]/u.test(cleaned) ? cleaned.slice(0, 240) : fallback;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes >= 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + " MB";
  if (bytes >= 1024) return Math.round(bytes / 1024) + " KB";
  return Math.round(bytes) + " B";
}

function focusableElements(root: HTMLElement): HTMLElement[] {
  const nodes = root.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  return Array.from(nodes).filter((node) => node.getClientRects().length > 0);
}

/**
 * 复制文本：优先用 execCommand（主进程拒绝了 clipboard 权限，navigator.clipboard 不可靠），
 * 失败再尝试 navigator.clipboard.writeText。创建临时 textarea 时保留原焦点。
 */
async function copyTextToClipboard(text: string): Promise<boolean> {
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

/** 顶栏入口和弹窗标题共用的二维码图标（13px 线框，跟随 currentColor）。 */
export function QrToolGlyph() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
      <rect x="2.2" y="2.2" width="4.6" height="4.6" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <rect x="4" y="4" width="1" height="1" fill="currentColor" />
      <rect x="9.2" y="2.2" width="4.6" height="4.6" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <rect x="11" y="4" width="1" height="1" fill="currentColor" />
      <rect x="2.2" y="9.2" width="4.6" height="4.6" fill="none" stroke="currentColor" strokeWidth="1.2" />
      <rect x="4" y="11" width="1" height="1" fill="currentColor" />
      <path d="M9.4 9.4h1.4v1.4H9.4zM12 9.4h1.4v1.4H12zM9.4 12h1.4v1.4H9.4zM12 12h1.4v1.4H12z" fill="currentColor" />
    </svg>
  );
}

export function QrToolDialog({ onClose }: QrToolDialogProps) {
  const dialogRef = useRef<HTMLElement | null>(null);
  const requestSeqRef = useRef(0);
  const busyRef = useRef(false);
  const pasteRef = useRef<() => void>(() => undefined);
  const [stage, setStage] = useState<QrStage>("idle");
  const [status, setStatus] = useState<QrStatus | null>(null);
  const [image, setImage] = useState<QrClipboardImage | null>(null);
  const [result, setResult] = useState<QrResult | null>(null);
  const [opening, setOpening] = useState(false);
  const [copied, setCopied] = useState(false);

  const busy = stage === "reading" || stage === "decoding" || opening;
  busyRef.current = busy;
  const resultIsUrl = result !== null && result.classification.kind === "url" && result.classification.url !== null;

  /** 读图片 → 校验 IPC 响应 → canvas 限尺寸 → jsQR；请求序号丢弃过期的异步结果。 */
  const pasteImage = useCallback(async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    setStage("reading");
    setStatus({ tone: "info", text: "正在读取剪贴板图片…" });
    setImage(null);
    setResult(null);
    setCopied(false);
    setOpening(false);

    let raw: unknown;
    try {
      raw = await window.desktop.readQrClipboardImage();
    } catch (error) {
      if (requestSeqRef.current !== seq) return;
      setStage("error");
      setStatus({ tone: "error", text: readableError(error, "读取剪贴板图片失败，请重试。") });
      return;
    }
    if (requestSeqRef.current !== seq) return;

    const parsed = parseQrClipboardReadResult(raw);
    if (parsed === null) {
      setStage("error");
      setStatus({ tone: "error", text: "剪贴板图片响应异常，请重新复制后重试。" });
      return;
    }
    if (parsed.kind === "empty") {
      setStage("error");
      setStatus({ tone: "error", text: "剪贴板中没有图片。请先复制图片或截图，再点「粘贴图片」。" });
      return;
    }
    if (parsed.kind === "too_large") {
      setStage("error");
      const sizeText =
        parsed.width !== null && parsed.height !== null ? "（" + parsed.width + "×" + parsed.height + "）" : "";
      setStatus({ tone: "error", text: "剪贴板图片过大" + sizeText + "，请先缩小后再试。" });
      return;
    }

    setImage(parsed.image);
    setStage("decoding");
    setStatus({ tone: "info", text: "正在解析二维码…" });
    try {
      /* 先让「正在解析」状态绘制出来，再做同步的 jsQR 计算。 */
      await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
      if (requestSeqRef.current !== seq) return;
      const text = await decodeQrFromDataUrl(parsed.image.dataUrl);
      if (requestSeqRef.current !== seq) return;
      if (text === null) {
        setStage("error");
        setStatus({ tone: "error", text: "未识别到二维码。请确认图片清晰、二维码完整后再试。" });
        return;
      }
      setResult({ text, classification: classifyQrContent(text) });
      setStage("success");
      setStatus({ tone: "success", text: "识别成功。" });
    } catch (error) {
      if (requestSeqRef.current !== seq) return;
      setStage("error");
      setStatus({ tone: "error", text: readableError(error, "图片解析失败，请重新复制图片后再试。") });
    }
  }, []);
  pasteRef.current = () => { void pasteImage(); };

  const openInBrowser = useCallback(async () => {
    if (opening || result === null || result.classification.url === null) return;
    const seq = requestSeqRef.current;
    setOpening(true);
    setStatus({ tone: "info", text: "正在用默认浏览器打开链接…" });
    try {
      await window.desktop.openQrExternalUrl(result.classification.url);
      if (requestSeqRef.current !== seq) return;
      setStatus({ tone: "success", text: "已在默认浏览器中打开链接。" });
    } catch (error) {
      if (requestSeqRef.current !== seq) return;
      setStatus({
        tone: "error",
        text: readableError(error, "无法用默认浏览器打开链接，请检查系统默认浏览器设置。"),
      });
    } finally {
      if (requestSeqRef.current === seq) setOpening(false);
    }
  }, [opening, result]);

  const copyResultText = useCallback(async () => {
    if (result === null) return;
    const seq = requestSeqRef.current;
    setCopied(false);
    const ok = await copyTextToClipboard(result.text);
    if (requestSeqRef.current !== seq) return;
    if (ok) {
      setCopied(true);
      setStatus({ tone: "success", text: "二维码文本已复制到剪贴板。" });
    } else {
      setStatus({ tone: "error", text: "复制失败，请手动选择二维码文本后复制。" });
    }
  }, [result]);

  /* Esc 关闭、Cmd/Ctrl+V 粘贴、Tab 焦点圈。捕获阶段停止传播，避免触发预览/投屏的全局快捷键。 */
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus({ preventScroll: true });
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        onClose();
        return;
      }
      if (
        (event.metaKey || event.ctrlKey) &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === "v"
      ) {
        event.preventDefault();
        event.stopPropagation();
        pasteRef.current();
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
      const insideFocusable = focusables.some((node) => node === active);
      if (event.shiftKey) {
        if (active === first || !insideFocusable) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !insideFocusable) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("keydown", handleKeyDown, true);
      if (previous !== null && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [onClose]);

  /* 关闭时使所有在飞的读取/解码结果失效。 */
  useEffect(
    () => () => {
      requestSeqRef.current += 1;
    },
    [],
  );

  return (
    <div
      className="qr-tool-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="qr-tool-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="qr-tool-title"
        aria-describedby="qr-tool-subtitle"
        ref={dialogRef}
        tabIndex={-1}
      >
        <header className="qr-tool-header">
          <div className="qr-tool-heading">
            <span className="qr-tool-eyebrow">❯ Tools / 本机小工具</span>
            <h2 className="qr-tool-title" id="qr-tool-title">
              小工具
            </h2>
            <p className="qr-tool-subtitle" id="qr-tool-subtitle">
              本机离线处理，不读取本地文件路径，不上传图片或内容，也不写入日志。
            </p>
          </div>
          <button type="button" className="qr-tool-close" onClick={onClose} aria-label="关闭小工具">
            ×
          </button>
        </header>

        <div className="qr-tool-body">
          <div className="qr-tool-modules">
            {/* 以后新增模块时，沿用同样的 qr-module section 结构依次放在这里。 */}
            <section
              className="qr-module"
              aria-labelledby="qr-module-decode-title"
              aria-busy={busy}
            >
              <header className="qr-module-header">
                <div>
                  <span className="qr-module-kicker">01 · 模块</span>
                  <h3 className="qr-module-title" id="qr-module-decode-title">二维码解析</h3>
                </div>
                <span className="qr-module-badge" aria-hidden="true">QR · 离线</span>
              </header>
              <p className="qr-module-lead">
                从系统剪贴板读取图片，用 canvas 限制像素后在本机离线识别二维码，并显示其中的文本。
              </p>
              <div className="qr-module-body">
                <div className="qr-paste-row">
                  <button
                    type="button"
                    className="qr-btn qr-btn-primary"
                    onClick={() => { void pasteImage(); }}
                    disabled={busy}
                    aria-busy={stage === "reading" || stage === "decoding"}
                  >
                    粘贴图片
                  </button>
                  <span className="qr-paste-hint">
                    也可在弹窗内按 <kbd>{PASTE_SHORTCUT_LABEL}</kbd> 从剪贴板读取
                  </span>
                </div>

                <p
                  className="qr-status"
                  role="status"
                  aria-live="polite"
                  aria-atomic="true"
                  data-tone={status?.tone ?? "info"}
                >
                  {status?.text ?? "可先用截图工具或浏览器复制一张图片，再点「粘贴图片」。"}
                </p>

                {image !== null ? (
                  <figure className="qr-image">
                    <div className="qr-image-frame">
                      <img src={image.dataUrl} alt="剪贴板图片预览" />
                    </div>
                    <figcaption className="qr-image-meta">
                      {image.width} × {image.height} · {formatBytes(image.bytes)} · 仅在本机处理
                    </figcaption>
                  </figure>
                ) : null}

                {result !== null ? (
                  <section className="qr-result" aria-label="二维码解析结果">
                    <div className="qr-result-head">
                      <span className="qr-result-eyebrow">Result / 解析结果</span>
                      <span className={"qr-result-kind" + (resultIsUrl ? " is-url" : "")}>
                        {resultIsUrl ? "http/https 链接" : "文本"}
                      </span>
                    </div>
                    <pre className="qr-result-text" tabIndex={0} aria-label="二维码内容">{result.text}</pre>
                    <div className="qr-result-actions">
                      {resultIsUrl ? (
                        <button
                          type="button"
                          className="qr-btn qr-btn-primary"
                          onClick={() => { void openInBrowser(); }}
                          disabled={opening}
                          aria-busy={opening}
                        >
                          {opening ? "正在打开…" : "用默认浏览器打开"}
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="qr-btn"
                        onClick={() => { void copyResultText(); }}
                        disabled={opening}
                      >
                        {copied ? "已复制" : "复制文本"}
                      </button>
                    </div>
                    <p className="qr-result-note">
                      {resultIsUrl
                        ? "只有 http / https 链接可交给默认浏览器。不会自动打开，点击按钮或在该按钮上按 Enter 才会打开。"
                        : "这不是可安全打开的 http / https 链接，仅显示为文本；可复制后自行处理。"}
                    </p>
                  </section>
                ) : null}
              </div>
            </section>
          </div>
        </div>

        <footer className="qr-tool-footer">
          <span>本机离线处理 · 内容不写入日志</span>
          <span>Esc 关闭 · 点击遮罩关闭</span>
        </footer>
      </section>
    </div>
  );
}
