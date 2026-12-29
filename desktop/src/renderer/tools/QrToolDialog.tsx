/**
 * 「小工具」弹窗：包含「二维码解析」「Monitor 日志鉴权」「最近商详访问记录」三个模块。
 *
 * 二维码模块只通过主进程 clipboard（W3C ClipboardItem 的 image/* Blob）读取图片，
 * 渲染层用 canvas + jsQR 离线解析，不读取本地文件路径、不写日志；识别到安全的 http/https 链接后
 * 经主进程再次校验并自动交给系统默认浏览器，非链接文本只展示、不自动打开。
 * Monitor 模块通过主进程 IPC 请求线上 Web 服务（与线上页面同域，见 MonitorTools.tsx），
 * 请求只含固定查询条件或分钟数，不发送手机、媒体或设备信息，鉴权凭据留在服务端。
 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import {
  classifyQrContent,
  parseQrClipboardReadResult,
  shouldAutoOpenQrUrl,
  type QrClipboardImage,
  type QrContentClassification,
} from "../../shared/qr-tool";
import { MonitorAuthModule, RecentVisitsModule } from "./MonitorTools";
import { decodeQrFromDataUrl } from "./qr-decode";
import { copyTextToClipboard, readableError } from "./tool-utils";

interface QrToolDialogProps {
  onClose: () => void;
  monitorRecentVisitsMinutes?: number;
  onMonitorRecentVisitsMinutesChange?: (minutes: number) => void;
}

type QrStage = "idle" | "reading" | "decoding" | "success" | "error";
type ToolTab = "monitor" | "qr";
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


/** 顶栏小工具入口的工具（扳手）图标：14px 线框，跟随 currentColor。 */
export function ToolsGlyph() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false">
      <path
        d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function QrToolDialog({
  onClose,
  monitorRecentVisitsMinutes,
  onMonitorRecentVisitsMinutesChange,
}: QrToolDialogProps) {
  const dialogRef = useRef<HTMLElement | null>(null);
  const requestSeqRef = useRef(0);
  const busyRef = useRef(false);
  const pasteRef = useRef<() => void>(() => undefined);
  const monitorTabRef = useRef<HTMLButtonElement | null>(null);
  const qrTabRef = useRef<HTMLButtonElement | null>(null);
  /* 与 Web 的常用工具页一致用页内 Tab 切换：默认展示最近商详，二维码解析保留在独立页签。 */
  const [activeTab, setActiveTab] = useState<ToolTab>("monitor");
  const activeTabRef = useRef<ToolTab>("monitor");
  activeTabRef.current = activeTab;
  const [stage, setStage] = useState<QrStage>("idle");
  const [status, setStatus] = useState<QrStatus | null>(null);
  const [image, setImage] = useState<QrClipboardImage | null>(null);
  const [result, setResult] = useState<QrResult | null>(null);
  const [opening, setOpening] = useState(false);
  const [autoOpened, setAutoOpened] = useState(false);
  const [copied, setCopied] = useState(false);

  const busy = stage === "reading" || stage === "decoding" || opening;
  busyRef.current = busy;
  const resultIsUrl = result !== null && result.classification.kind === "url" && result.classification.url !== null;
  const pasteButtonLabel =
    stage === "reading"
      ? "正在读取…"
      : stage === "decoding"
        ? "正在解析…"
        : opening
          ? "正在打开…"
          : "粘贴图片";

  /** 读图片 → 校验 IPC 响应 → canvas 限尺寸 → jsQR → 安全链接自动打开；请求序号丢弃过期的异步结果。 */
  const pasteImage = useCallback(async () => {
    if (busyRef.current) return;
    busyRef.current = true;
    const seq = requestSeqRef.current + 1;
    requestSeqRef.current = seq;
    setStage("reading");
    setStatus({ tone: "info", text: "正在读取剪贴板图片…" });
    setImage(null);
    setResult(null);
    setAutoOpened(false);
    setCopied(false);
    setOpening(false);

    try {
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
        const classification = classifyQrContent(text);
        setResult({ text, classification });
        setStage("success");
        if (shouldAutoOpenQrUrl(classification)) {
          setOpening(true);
          setStatus({ tone: "info", text: "已识别链接，正在用默认浏览器打开…" });
          try {
            await window.desktop.openQrExternalUrl(classification.url);
            if (requestSeqRef.current !== seq) return;
            setAutoOpened(true);
            setStatus({ tone: "success", text: "已识别链接并自动在默认浏览器中打开。" });
          } catch (error) {
            if (requestSeqRef.current !== seq) return;
            setStatus({
              tone: "error",
              text: readableError(error, "已识别链接，但无法用默认浏览器打开，请检查系统默认浏览器设置。"),
            });
          } finally {
            if (requestSeqRef.current === seq) setOpening(false);
          }
        } else {
          setStatus({ tone: "success", text: "识别成功，内容不是网页链接，仅显示为文本。" });
        }
      } catch (error) {
        if (requestSeqRef.current !== seq) return;
        setStage("error");
        setStatus({ tone: "error", text: readableError(error, "图片解析失败，请重新复制图片后再试。") });
      }
    } finally {
      if (requestSeqRef.current === seq) busyRef.current = false;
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
      setAutoOpened(true);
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

  const handleTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>): void => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const nextTab: ToolTab = activeTab === "monitor" ? "qr" : "monitor";
    setActiveTab(nextTab);
    (nextTab === "monitor" ? monitorTabRef : qrTabRef).current?.focus();
  };

  /* Esc 关闭、Cmd/Ctrl+V 仅在二维码解析页粘贴（输入框内不拦截）、Tab 焦点圈。捕获阶段停止传播，避免触发预览/投屏的全局快捷键。 */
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
        /* 仅在二维码解析页响应；Monitor 页及输入框内都保留系统粘贴。 */
        if (activeTabRef.current !== "qr") return;
        const target = event.target;
        if (
          target instanceof HTMLElement
          && (target.tagName === "INPUT"
            || target.tagName === "TEXTAREA"
            || target.tagName === "SELECT"
            || target.isContentEditable)
        ) {
          return;
        }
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
              二维码解析在本机离线处理；Monitor 鉴权与查询只请求线上 Web 服务，不读取或上传手机媒体、文件名。
            </p>
          </div>
          <button type="button" className="qr-tool-close" onClick={onClose} aria-label="关闭小工具">
            ×
          </button>
        </header>

        <nav className="qr-tool-tabs" role="tablist" aria-label="小工具分类">
          <button
            type="button"
            role="tab"
            id="qr-tool-tab-monitor"
            className="qr-tool-tab"
            aria-selected={activeTab === "monitor"}
            aria-controls="qr-tool-panel-monitor"
            tabIndex={activeTab === "monitor" ? 0 : -1}
            ref={monitorTabRef}
            onClick={() => setActiveTab("monitor")}
            onKeyDown={handleTabKeyDown}
          >
            最近商详
          </button>
          <button
            type="button"
            role="tab"
            id="qr-tool-tab-qr"
            className="qr-tool-tab"
            aria-selected={activeTab === "qr"}
            aria-controls="qr-tool-panel-qr"
            tabIndex={activeTab === "qr" ? 0 : -1}
            ref={qrTabRef}
            onClick={() => setActiveTab("qr")}
            onKeyDown={handleTabKeyDown}
          >
            二维码解析
          </button>
        </nav>

        <div className="qr-tool-body">
          <div
            className="qr-tool-panel-group"
            role="tabpanel"
            id="qr-tool-panel-monitor"
            aria-labelledby="qr-tool-tab-monitor"
            hidden={activeTab !== "monitor"}
          >
            <MonitorAuthModule />
            <RecentVisitsModule
              initialMinutes={monitorRecentVisitsMinutes}
              onMinutesChange={onMonitorRecentVisitsMinutesChange}
            />
          </div>
          <div
            className="qr-tool-panel-group"
            role="tabpanel"
            id="qr-tool-panel-qr"
            aria-labelledby="qr-tool-tab-qr"
            hidden={activeTab !== "qr"}
          >
            {/* 新增模块沿用同样的 qr-module section 结构；页签只负责切换，模块保持挂载以保留状态。 */}
            <section
              className="qr-module"
              aria-labelledby="qr-module-decode-title"
              aria-busy={busy}
            >
              <header className="qr-module-header">
                <div>
                  <span className="qr-module-kicker">二维码 · 离线</span>
                  <h3 className="qr-module-title" id="qr-module-decode-title">二维码解析</h3>
                </div>
                <span className="qr-module-badge" aria-hidden="true">QR · 离线</span>
              </header>
              <p className="qr-module-lead">
                从系统剪贴板读取图片，用 canvas 限制像素后在本机离线识别二维码；识别到 http / https 链接后直接用默认浏览器打开，普通文本仅展示。
              </p>
              <div className="qr-module-body">
                <div className="qr-paste-zone">
                  <button
                    type="button"
                    className="qr-btn qr-btn-primary"
                    onClick={() => { void pasteImage(); }}
                    disabled={busy}
                    aria-busy={busy}
                  >
                    {pasteButtonLabel}
                  </button>
                  <span className="qr-paste-hint">
                    按 <kbd>{PASTE_SHORTCUT_LABEL}</kbd> 直接粘贴二维码截图，识别到网页链接后自动用默认浏览器打开
                  </span>
                </div>

                <p
                  className="qr-status"
                  role="status"
                  aria-live="polite"
                  aria-atomic="true"
                  data-tone={status?.tone ?? "info"}
                >
                  {status?.text ?? "可先用截图工具或浏览器复制一张图片，再点「粘贴图片」或直接粘贴。"}
                </p>

                {result !== null || image !== null ? (
                  <div className={result !== null && image !== null ? "qr-output-grid" : "qr-output-single"}>
                    {result !== null ? (
                      <section className="qr-result" aria-label="二维码解析结果">
                        <div className="qr-result-head">
                          <span className="qr-result-eyebrow">Result / 解析结果</span>
                          <span className={"qr-result-kind" + (resultIsUrl ? " is-url" : "")}>
                            {resultIsUrl ? (autoOpened ? "http/https 链接 · 已自动打开" : "http/https 链接") : "文本"}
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
                            ? autoOpened
                              ? "已自动用默认浏览器打开该 http / https 链接；如需再次打开，可点击上方按钮。"
                              : "只有 http / https 链接可交给默认浏览器。若自动打开失败，可点击上方按钮或按 Enter 重试。"
                            : "这不是可安全打开的 http / https 链接，仅显示为文本；可复制后自行处理。"}
                        </p>
                      </section>
                    ) : null}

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
                  </div>
                ) : null}
              </div>
            </section>
          </div>
        </div>

        <footer className="qr-tool-footer">
          <span>二维码离线处理 · Monitor 只请求线上服务，不附带手机信息</span>
          <span>Esc 关闭 · 点击遮罩关闭</span>
        </footer>
      </section>
    </div>
  );
}
