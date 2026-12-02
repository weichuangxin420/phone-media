/**
 * 投屏窗口图标：统一 16×16 视口、1.25px 线宽、跟随 currentColor。
 * 只在本目录内使用，避免把投屏窗口的图标风格混进主窗口。
 */
import type { ReactNode } from "react";

function Icon({ children }: { children: ReactNode }) {
  return (
    <svg
      className="mirror-icon"
      width="16"
      height="16"
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export function CastIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.4 5.6V3.1h11.2v9.8H9.4" />
        <path d="M2.4 8.1a5.5 5.5 0 0 1 5.5 5.5" />
        <path d="M2.4 11a2.6 2.6 0 0 1 2.6 2.6" />
        <path d="M2.6 13.7h.01" strokeWidth="1.6" />
      </g>
    </Icon>
  );
}

export function PinIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M6 2.2h4M8 2.2v3.5L10.2 8v1.4H5.8V8L8 5.7V2.2M8 9.4V14" />
      </g>
    </Icon>
  );
}

export function FullscreenIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M6.2 2.6H2.6v3.6M9.8 2.6h3.6v3.6M13.4 9.8v3.6H9.8M6.2 13.4H2.6V9.8" />
      </g>
    </Icon>
  );
}

/** 退出全屏：四角箭头向内收，和 FullscreenIcon 成对使用。 */
export function ExitFullscreenIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M6.4 2.8v3.6H2.8M9.6 2.8v3.6h3.6M6.4 13.2v-3.6H2.8M9.6 13.2v-3.6h3.6" />
      </g>
    </Icon>
  );
}

export function HomeIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.6 7.3 8 2.7l5.4 4.6M4.3 6.6v6.7h7.4V6.6M6.5 13.3v-3.6h3v3.6" />
      </g>
    </Icon>
  );
}

export function BackIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M9.8 3.3 5.1 8l4.7 4.7M5.4 8H13" />
      </g>
    </Icon>
  );
}

export function RecentIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2.5" y="5.2" width="8" height="8.3" />
        <path d="M5.2 5.2V2.5h8.3v8.3h-3" />
      </g>
    </Icon>
  );
}

export function VolumeUpIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.5 6.1h2.2L7.1 3.7v8.6L4.7 9.9H2.5z" />
        <path d="M10.2 5.8v4.4M8 8h4.4" />
      </g>
    </Icon>
  );
}

export function VolumeDownIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.5 6.1h2.2L7.1 3.7v8.6L4.7 9.9H2.5z" />
        <path d="M8 8h4.4" />
      </g>
    </Icon>
  );
}

export function PowerIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2.2v5.4M4.2 4.1a5.2 5.2 0 1 0 7.6 0" />
      </g>
    </Icon>
  );
}

export function RotateIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M13.2 8a5.2 5.2 0 1 1-1.5-3.7M13.3 2.6v3.3H10" />
      </g>
    </Icon>
  );
}

export function BellIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2.2a3.9 3.9 0 0 0-3.9 3.9v3L2.8 11.1h10.4L12 9.1v-3A3.9 3.9 0 0 0 8 2.2M6.4 11.1a1.6 1.6 0 0 0 3.2 0" />
      </g>
    </Icon>
  );
}

export function SlidersIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4.2 2.5v3M4.2 8.5v5M8 2.5v6M8 11v2.5M11.8 2.5v1.5M11.8 7v6.5" />
        <path d="M2.9 6h2.6M6.7 9.6h2.6M10.5 5.5h2.6" />
      </g>
    </Icon>
  );
}

export function CameraIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.4 5.3h2.3l1-1.6h4.6l1 1.6h2.3v7.5H2.4z" />
        <circle cx="8" cy="8.8" r="2.3" />
      </g>
    </Icon>
  );
}

/** 开始录屏：外圈 + 实心录制圆点。 */
export function RecordIcon() {
  return (
    <Icon>
      <circle cx="8" cy="8" r="5.6" stroke="currentColor" strokeWidth="1.25" />
      <circle cx="8" cy="8" r="2.3" fill="currentColor" />
    </Icon>
  );
}

/** 停止录屏：外圈 + 实心停止方块。 */
export function StopRecordIcon() {
  return (
    <Icon>
      <circle cx="8" cy="8" r="5.6" stroke="currentColor" strokeWidth="1.25" />
      <rect x="5.8" y="5.8" width="4.4" height="4.4" rx="0.7" fill="currentColor" />
    </Icon>
  );
}

export function KeyboardIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2.2" y="4.3" width="11.6" height="7.4" rx="1" />
        <path d="M4.7 6.7h.01M6.9 6.7h.01M9.1 6.7h.01M11.3 6.7h.01" strokeWidth="1.7" />
        <path d="M5.3 9.4h5.4" />
      </g>
    </Icon>
  );
}

export function ClipboardCopyIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2.2" y="3.6" width="7.4" height="10.4" rx="1" />
        <path d="M4.4 3.6V2.4h3v1.2" />
        <path d="M11.6 8h3M12.8 6.2 14.6 8l-1.8 1.8" />
      </g>
    </Icon>
  );
}

export function ClipboardPasteIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <rect x="2.2" y="3.6" width="7.4" height="10.4" rx="1" />
        <path d="M4.4 3.6V2.4h3v1.2" />
        <path d="M14.2 8h-3M13 6.2 11.2 8l1.8 1.8" />
      </g>
    </Icon>
  );
}

export function ExchangeIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.4 6.2h9.8M9.8 4 12 6.2l-2.2 2.2" />
        <path d="M13.6 9.8H3.8M6.2 7.6 4 9.8l2.2 2.2" />
      </g>
    </Icon>
  );
}

export function CloseIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3.4 3.4l9.2 9.2M12.6 3.4l-9.2 9.2" />
      </g>
    </Icon>
  );
}

/** 收起操作栏：贴右边缘的滑轨 + 向右箭头（Dock 在右侧，收起即向右让出画面）。 */
export function CollapseDockIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12.2 3.4v9.2" />
        <path d="M3.4 5.4 6.6 8l-3.2 2.6M7.6 5.4 10.8 8l-3.2 2.6" />
      </g>
    </Icon>
  );
}

/** 展开操作栏：滑轨 + 向左箭头，与收起图标镜像。 */
export function ExpandDockIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3.8 3.4v9.2" />
        <path d="M12.6 5.4 9.4 8l3.2 2.6M8.4 5.4 5.2 8l3.2 2.6" />
      </g>
    </Icon>
  );
}

/** 设置：三条横向滑轨 + 错位滑块（与主窗口「设置」入口同一图形）。 */
export function SettingsIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.2 4h2.2M7 4h6.8" />
        <circle cx="5.7" cy="4" r="1.4" />
        <path d="M2.2 8h6.6M11.2 8h2.6" />
        <circle cx="9.9" cy="8" r="1.4" />
        <path d="M2.2 12h2.4M7.2 12h6.6" />
        <circle cx="5.9" cy="12" r="1.4" />
      </g>
    </Icon>
  );
}

export function RefreshIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M13.1 6.4A5.3 5.3 0 0 0 3.6 4.4L2.6 5.4M2.6 2.6v2.8h2.8" />
        <path d="M2.9 9.6a5.3 5.3 0 0 0 9.5 2l1-1M13.4 13.4v-2.8h-2.8" />
      </g>
    </Icon>
  );
}

/** 准备 iPhone USB 控制：向下箭头 + 底座，表示把开发者镜像装到手机。 */
export function PrepareIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M8 2.2v6.4" />
        <path d="M5.4 6.2 8 8.8l2.6-2.6" />
        <path d="M2.8 11.4v1.8h10.4v-1.8" />
      </g>
    </Icon>
  );
}

/** 展开/收起：向下的折线箭头，展开时由 CSS 旋转 180°。 */
export function ChevronDownIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M4 6.4 8 10.4l4-4" />
      </g>
    </Icon>
  );
}

/** 手机声音（扬声器 + 声波）。 */
export function SpeakerIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.5 6.2h2.1L7 3.8v8.4L4.6 9.8H2.5z" />
        <path d="M9.6 6.2a2.6 2.6 0 0 1 0 3.6" />
        <path d="M11.4 4.6a5 5 0 0 1 0 6.8" />
      </g>
    </Icon>
  );
}

/** 手机声音已静音（扬声器 + 叉）。 */
export function SpeakerMutedIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">
        <path d="M2.5 6.2h2.1L7 3.8v8.4L4.6 9.8H2.5z" />
        <path d="M9.6 6.4l3.2 3.2M12.8 6.4l-3.2 3.2" />
      </g>
    </Icon>
  );
}

/** 画质菜单的选中标记。 */
export function CheckIcon() {
  return (
    <Icon>
      <g stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3.2 8.4 6.4 11.6 12.8 4.8" />
      </g>
    </Icon>
  );
}
