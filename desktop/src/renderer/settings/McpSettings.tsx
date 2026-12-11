import { useEffect, useRef, useState } from "react";
import type { McpState } from "../../shared/mcp";

function useMcpState() {
  const [state, setState] = useState<McpState | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    let revision = 0;
    const unsubscribe = window.desktop.onMcpState((next) => {
      revision += 1;
      setState(next);
    });
    void window.desktop.getMcpState().then((next) => {
      if (live.current && revision === 0) setState(next);
    }).catch(() => { if (live.current) setError("无法读取 MCP 状态，请重新打开设置。"); });
    return () => { live.current = false; unsubscribe(); };
  }, []);

  const setEnabled = async (enabled: boolean): Promise<void> => {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      const next = await window.desktop.setMcpEnabled(enabled);
      if (live.current) setState(next);
    } catch {
      if (live.current) setError("MCP 开关未完成，请稍后重试。");
    } finally { if (live.current) setPending(false); }
  };
  return { state, pending, error, setEnabled };
}

interface McpSettingsProps {
  /** Windows 专属说明：OCR 依赖系统语言包，iPhone 还需要 CoreDevice 控制。 */
  note?: string;
}

/** 只在设置页挂载；权限状态来自主进程，不与普通偏好混存。 */
export function McpSettings({ note }: McpSettingsProps) {
  const { state, pending, error, setEnabled } = useMcpState();
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const busy = pending || state?.phase === "starting" || state?.phase === "stopping";
  useEffect(() => { setCopied(false); setCopyError(false); }, [state?.url]);

  return (
    <section className="settings-group" aria-labelledby="settings-mcp-title">
      <h3 className="settings-group-title" id="settings-mcp-title">AI / MCP</h3>
      <div className="settings-row">
        <div className="settings-label">
          <span className="settings-label-text">启用 MCP</span>
          <span className="settings-help">
            允许 AI 截图、点击、长按和滑动当前 Android 或 iPhone 投屏。仅本机可访问，需要访问令牌；默认关闭。
          </span>
        </div>
        <button type="button" className="settings-switch" role="switch" aria-label="启用 MCP"
          aria-checked={state?.enabled === true} aria-busy={busy}
          disabled={state === null || busy || !state.supported}
          onClick={() => { void setEnabled(!state?.enabled); }}>
          <span className="settings-switch-track" aria-hidden="true"><span className="settings-switch-thumb" /></span>
          <span className="settings-switch-state">{busy ? "处理中…" : state?.enabled ? "已开启" : "已关闭"}</span>
        </button>
      </div>
      <div className="settings-mcp-details">
        <p className="settings-input-hint">
          先选中手机并打开高清 USB 投屏；iPhone 还需开启并连上 USB 控制，保持正向竖屏。
          不会输入文字、操作剪贴板、执行命令或替你连接 USB 控制。
          截图会交给所接 AI；若使用云端模型，图片可能发送到该模型服务。
        </p>
        {note ? <p className="settings-input-hint">{note}</p> : null}
        {state?.enabled && state.url ? (
          <>
            <div className="settings-mcp-connection">
              <code className="settings-driver-path" aria-label="MCP 连接地址">{state.url}</code>
              <button type="button" className="settings-action" onClick={() => {
                setCopyError(false);
                void window.desktop.copyMcpConfig().then(() => setCopied(true)).catch(() => setCopyError(true));
              }}>{copied ? "已复制配置" : "复制 MCP 配置"}</button>
            </div>
            <p className="settings-input-hint">Streamable HTTP · 配置包含访问令牌，请勿共享。切设备后必须重新截图。</p>
            <p className="settings-input-hint" role="status">{state.busy ? "AI 正在操作；关闭开关可停止后续操作。" : "MCP 已就绪，等待 AI 请求。"}</p>
          </>
        ) : null}
        {error || state?.error || copyError ? <p className="settings-input-error" role="alert">{error ?? state?.error ?? "配置复制失败，请重试。"}</p> : null}
      </div>
    </section>
  );
}
