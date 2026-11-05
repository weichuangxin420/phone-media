/**
 * 投屏窗口右侧 44px 竖向 Dock。
 *
 * 纯展示组件：窗口置顶/全屏、关闭始终可用；输入按设备实际能力启用。
 * iPhone 蓝牙连接后只启用支持的按键。
 */
import type { ReactNode } from "react";
import type { DeviceKind, MirrorKey } from "../../shared/contract";
import {
  BackIcon,
  BellIcon,
  CameraIcon,
  CloseIcon,
  FullscreenIcon,
  HomeIcon,
  KeyboardIcon,
  PinIcon,
  PowerIcon,
  RecentIcon,
  RotateIcon,
  SlidersIcon,
  VolumeDownIcon,
  VolumeUpIcon,
} from "./MirrorIcons";

interface DockButtonProps {
  label: string;
  pressed?: boolean;
  disabled?: boolean;
  disabledHint?: string;
  onClick: () => void;
  children: ReactNode;
}

function DockButton({
  label,
  pressed,
  disabled = false,
  disabledHint,
  onClick,
  children,
}: DockButtonProps) {
  const title = disabled ? (disabledHint ?? label) : label;
  return (
    <span className="mirror-dock-item" title={title}>
      <button
        type="button"
        className="mirror-dock-button"
        aria-label={label}
        title={title}
        aria-pressed={pressed}
        disabled={disabled}
        onClick={onClick}
      >
        {children}
      </button>
    </span>
  );
}

interface KeyControl {
  key: MirrorKey;
  label: string;
  icon: ReactNode;
}

const KEY_CONTROLS: readonly KeyControl[] = [
  { key: "home", label: "返回主屏", icon: <HomeIcon /> },
  { key: "back", label: "返回上一级", icon: <BackIcon /> },
  { key: "recent", label: "最近任务", icon: <RecentIcon /> },
  { key: "volume_up", label: "音量 +", icon: <VolumeUpIcon /> },
  { key: "volume_down", label: "音量 -", icon: <VolumeDownIcon /> },
  { key: "power", label: "电源键", icon: <PowerIcon /> },
];

export interface MirrorDockProps {
  deviceKind: DeviceKind | null;
  controlsEnabled: boolean;
  controlsHint: string;
  supportedKeys?: readonly MirrorKey[];
  alwaysOnTop: boolean;
  fullscreen: boolean;
  keyboardOpen: boolean;
  capturing: boolean;
  onTogglePin: () => void;
  onToggleFullscreen: () => void;
  onKey: (key: MirrorKey) => void;
  onRotate: () => void;
  onCapture: () => void;
  onToggleKeyboard: () => void;
  onClose: () => void;
}

export function MirrorDock({
  deviceKind,
  controlsEnabled,
  controlsHint,
  supportedKeys,
  alwaysOnTop,
  fullscreen,
  keyboardOpen,
  capturing,
  onTogglePin,
  onToggleFullscreen,
  onKey,
  onRotate,
  onCapture,
  onToggleKeyboard,
  onClose,
}: MirrorDockProps) {
  const showScreenshot = deviceKind === "android";
  const disabled = !controlsEnabled;
  const androidDisabled = disabled || deviceKind !== "android";
  const androidHint = deviceKind === "iphone" ? "iPhone 暂不支持这个操作。" : controlsHint;
  const keyDisabled = (key: MirrorKey) => disabled || (supportedKeys !== undefined && !supportedKeys.includes(key));
  const keyHint = (key: MirrorKey) => !disabled && keyDisabled(key) ? "iPhone 暂不支持这个按键。" : controlsHint;

  return (
    <aside className="mirror-dock" role="toolbar" aria-orientation="vertical" aria-label="投屏控制">
      <DockButton
        label={alwaysOnTop ? "取消置顶" : "置顶"}
        pressed={alwaysOnTop}
        onClick={onTogglePin}
      >
        <PinIcon />
      </DockButton>
      <DockButton
        label={fullscreen ? "退出全屏" : "全屏"}
        pressed={fullscreen}
        onClick={onToggleFullscreen}
      >
        <FullscreenIcon />
      </DockButton>

      <span className="mirror-dock-separator" aria-hidden="true" />

      {KEY_CONTROLS.slice(0, 3).map((item) => (
        <DockButton
          key={item.key}
          label={item.label}
          disabled={keyDisabled(item.key)}
          disabledHint={keyHint(item.key)}
          onClick={() => onKey(item.key)}
        >
          {item.icon}
        </DockButton>
      ))}

      <span className="mirror-dock-separator" aria-hidden="true" />

      {KEY_CONTROLS.slice(3).map((item) => (
        <DockButton
          key={item.key}
          label={item.label}
          disabled={keyDisabled(item.key)}
          disabledHint={keyHint(item.key)}
          onClick={() => onKey(item.key)}
        >
          {item.icon}
        </DockButton>
      ))}

      <DockButton
        label="旋转屏幕"
        disabled={androidDisabled}
        disabledHint={androidHint}
        onClick={onRotate}
      >
        <RotateIcon />
      </DockButton>

      <span className="mirror-dock-separator" aria-hidden="true" />

      <DockButton
        label="通知栏"
        disabled={androidDisabled}
        disabledHint={androidHint}
        onClick={() => onKey("notification")}
      >
        <BellIcon />
      </DockButton>
      <DockButton
        label="快捷设置"
        disabled={androidDisabled}
        disabledHint={androidHint}
        onClick={() => onKey("quick_settings")}
      >
        <SlidersIcon />
      </DockButton>

      <span className="mirror-dock-separator" aria-hidden="true" />

      {showScreenshot ? (
        <DockButton
          label={capturing ? "正在截屏" : "截屏到剪贴板"}
          disabled={disabled || capturing}
          disabledHint={capturing ? "正在截取屏幕…" : controlsHint}
          onClick={onCapture}
        >
          <CameraIcon />
        </DockButton>
      ) : null}
      <DockButton
        label={keyboardOpen ? "关闭键盘输入" : "键盘输入"}
        pressed={keyboardOpen}
        disabled={androidDisabled}
        disabledHint={androidHint}
        onClick={onToggleKeyboard}
      >
        <KeyboardIcon />
      </DockButton>

      <span className="mirror-dock-spacer" aria-hidden="true" />
      <span className="mirror-dock-separator" aria-hidden="true" />

      <DockButton label="关闭投屏" onClick={onClose}>
        <span className="mirror-dock-close-icon">
          <CloseIcon />
        </span>
      </DockButton>
    </aside>
  );
}
