/** 控制台内联 SVG 图标：不引入图标库，全部使用 currentColor。 */
import type { ReactNode } from "react";
import type { DeviceKind } from "../../../shared/contract";

function Glyph({ children, viewBox = "0 0 16 16" }: { children: ReactNode; viewBox?: string }) {
  return (
    <svg
      className="console-glyph"
      viewBox={viewBox}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

/** 品牌/入口使用的终端提示符。 */
export function TerminalGlyph() {
  return (
    <Glyph>
      <path d="m3.2 4.6 3.1 3-3.1 3" />
      <path d="M8.6 11.1h4.2" />
    </Glyph>
  );
}

export function PlayGlyph() {
  return (
    <svg className="console-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <path d="M4.6 2.9 12.4 8l-7.8 5.1z" fill="currentColor" />
    </svg>
  );
}

export function StopGlyph() {
  return (
    <svg className="console-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <rect x="4.1" y="4.1" width="7.8" height="7.8" rx="1.5" fill="currentColor" />
    </svg>
  );
}

/** 「下一步」：右箭头 + 竖线，表示继续到下一步/下一节点。 */
export function NextGlyph() {
  return (
    <svg className="console-glyph" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <path
        d="M3.2 8h6.2M6.8 4.6 10.2 8l-3.4 3.4M12.2 4.4v7.2"
        fill="none"
        stroke="currentColor"
        strokeWidth={1.6}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function ScriptGlyph() {
  return (
    <Glyph>
      <path d="M3.8 1.9h5l3.4 3.4v8.8H3.8z" />
      <path d="M8.6 1.9v3.6h3.6" />
      <path d="m6 9.1 1.3 1.3L6 11.7" />
      <path d="M9.2 11.9h2.2" />
    </Glyph>
  );
}

export function ArrowDownGlyph() {
  return (
    <Glyph>
      <path d="M8 3.2v9.1" />
      <path d="M4.6 9.1 8 12.6l3.4-3.5" />
    </Glyph>
  );
}

export function WarningGlyph() {
  return (
    <Glyph>
      <path d="M8 2.6 14 12.8H2z" />
      <path d="M8 6.4v3.1" />
      <path d="M8 11.4h.01" />
    </Glyph>
  );
}

/** 设备类型 glyph：iPhone / Android / HarmonyOS / WPD 与未知设备区分。 */
export function DeviceGlyph({ kind }: { kind: DeviceKind }) {
  if (kind === "wpd" || kind === "unsupported") {
    return (
      <Glyph>
        <rect x="2.3" y="3.4" width="11.4" height="7.6" rx="1.4" />
        <path d="M6.2 13.3h3.6" />
        <path d="M8 11v2.3" />
      </Glyph>
    );
  }
  if (kind === "android") {
    return (
      <Glyph>
        <rect x="4.5" y="1.8" width="7" height="12.4" rx="1.8" />
        <path d="M6.8 12.3h.01M8 12.3h.01M9.2 12.3h.01" />
        <path d="M7.2 4.3h3.6" />
      </Glyph>
    );
  }
  if (kind === "harmony") {
    return (
      <Glyph>
        <rect x="4.5" y="1.8" width="7" height="12.4" rx="1.8" />
        <circle cx="8" cy="8" r="2" />
      </Glyph>
    );
  }
  return (
    <Glyph>
      <rect x="4.5" y="1.8" width="7" height="12.4" rx="1.8" />
      <path d="M6.9 12.3h2.2" />
    </Glyph>
  );
}
