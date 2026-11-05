/** 控制台顶栏：品牌、当前设备、运行状态（含运行秒数）。 */
import { useEffect, useState } from "react";
import type { AutomationState } from "../../../shared/contract";
import { describeStatus, kindLabel } from "../format";
import { DeviceGlyph, TerminalGlyph } from "./AutomationGlyphs";

interface ConsoleHeaderProps {
  state: AutomationState | null;
  available: boolean;
}

export function ConsoleHeader({ state, available }: ConsoleHeaderProps) {
  const [now, setNow] = useState(() => Date.now());
  const status = describeStatus(state, now);
  const device = state?.device ?? null;

  useEffect(() => {
    if (state?.status !== "running") return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [state?.status]);

  return (
    <header className="console-topbar">
      <div className="brand">
        <span className="brand-mark console-brand-mark" aria-hidden="true">
          <TerminalGlyph />
        </span>
        <span className="brand-title">自动化脚本</span>
        <span className="brand-badge">CONSOLE</span>
      </div>
      <span className="topbar-spacer" />
      {!available ? <span className="console-offline">桌面端未接入</span> : null}
      <div
        className="console-device-chip"
        data-supported={device === null ? "none" : device.supported ? "yes" : "no"}
        title={device === null ? "尚未检测到选中的手机" : device.name}
      >
        <span className="console-device-glyph" aria-hidden="true">
          <DeviceGlyph kind={device?.kind ?? "unsupported"} />
        </span>
        <span className="console-device-name">{device?.name ?? "未检测到设备"}</span>
        <span className="console-device-kind">{device === null ? "USB" : kindLabel(device.kind)}</span>
      </div>
      <div className="console-status" data-tone={status.tone} role="status" aria-live="polite">
        <span className="console-status-dot" data-tone={status.tone} />
        <span className="console-status-label">{status.label}</span>
        {status.detail !== null ? (
          // 视觉上用间距分隔；文本层面保留“·”分隔，便于读屏与自动化断言整句状态。
          <span className="console-status-detail">· {status.detail}</span>
        ) : null}
      </div>
    </header>
  );
}
