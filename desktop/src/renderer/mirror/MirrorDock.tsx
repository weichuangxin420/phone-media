/**
 * 投屏窗口右侧 44px 竖向 Dock。
 *
 * 纯展示组件：窗口置顶/全屏、关闭始终可用；输入按设备实际能力启用。
 * iPhone 蓝牙连接后只启用支持的按键。
 */
import type { ReactNode } from "react";
import type { DeviceKind, MirrorKey, MirrorClipboardRequest } from "../../shared/contract";
import { isClipboardManualCopyHint } from "../../shared/clipboard-messages";
import {
  BackIcon,
  BellIcon,
  CameraIcon,
  ClipboardCopyIcon,
  ClipboardPasteIcon,
  ExchangeIcon,
  HomeIcon,
  KeyboardIcon,
  PinIcon,
  PowerIcon,
  PrepareIcon,
  RecentIcon,
  RecordIcon,
  RefreshIcon,
  RotateIcon,
  ScriptIcon,
  SettingsIcon,
  SlidersIcon,
  SpeakerIcon,
  SpeakerMutedIcon,
  StopRecordIcon,
  VolumeDownIcon,
  VolumeUpIcon,
} from "./MirrorIcons";

interface DockButtonProps {
  label: string;
  pressed?: boolean;
  tone?: "danger";
  /** 阻断状态下的轻提示（例如电脑剪贴板不是文本）：只改边框与颜色，不改变按钮语义。 */
  attention?: boolean;
  disabled?: boolean;
  disabledHint?: string;
  onClick: () => void;
  children: ReactNode;
}

function DockButton({
  label,
  pressed,
  tone,
  attention = false,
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
        data-tone={tone}
        data-attention={attention ? "true" : undefined}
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
  keyboardOpen: boolean;
  textInputSupported: boolean;
  capturing: boolean;
  screenshotShortcutLabel: string | null;
  /** 没有活动投屏会话（设备已断开/切换）时禁用截屏，避免按钮看似可用。 */
  captureDeviceMissing: boolean;
  recordingActive: boolean;
  recordingBusy: boolean;
  recordingStreamReady: boolean;
  onToggleRecord: () => void;
  /** iPhone 控制通道报告需要准备开发者镜像时才显示按钮，避免常驻横幅。 */
  iosPrepareNeeded: boolean;
  iosPrepareBusy: boolean;
  onIosPrepare: () => void;
  reconnectDisabled: boolean;
  clipboardSupported: boolean;
  clipboardEnabled: boolean;
  clipboardBusy: boolean;
  /** 主进程剪贴板状态说明：仅用于阻断时的按钮提示，不把内部状态直接铺在界面上。 */
  clipboardMessage?: string;
  /** 主进程支持打开自动化脚本控制台且实验功能开启时显示；与主窗口顶栏入口一致。 */
  scriptEntryVisible: boolean;
  /** 同窗脚本面板当前是否展开；收起面板不会停止脚本。 */
  scriptPanelOpen: boolean;
  /** 同窗脚本正在运行：面板收起时在 Dock 入口上显示轻提示。 */
  scriptRunning: boolean;
  onOpenScripts: () => void;
  settingsOpen: boolean;
  onOpenSettings: () => void;
  onClipboard: (action: MirrorClipboardRequest["action"]) => void;
  onTogglePin: () => void;
  onKey: (key: MirrorKey) => void;
  onRotate: () => void;
  onCapture: () => void;
  onToggleKeyboard: () => void;
  /** 当前会话带手机声音（Android / iPhone H.264）；没有时不显示喇叭按钮。 */
  audioSupported: boolean;
  audioMuted: boolean;
  onToggleAudio: () => void;
  onReconnect: () => void;
}

export function MirrorDock({
  deviceKind,
  controlsEnabled,
  controlsHint,
  supportedKeys,
  alwaysOnTop,
  keyboardOpen,
  textInputSupported,
  capturing,
  screenshotShortcutLabel,
  captureDeviceMissing,
  recordingActive,
  recordingBusy,
  recordingStreamReady,
  onToggleRecord,
  iosPrepareNeeded,
  iosPrepareBusy,
  onIosPrepare,
  reconnectDisabled,
  clipboardSupported,
  clipboardEnabled,
  clipboardBusy,
  clipboardMessage,
  scriptEntryVisible,
  scriptPanelOpen,
  scriptRunning,
  onOpenScripts,
  settingsOpen,
  onOpenSettings,
  onClipboard,
  onTogglePin,
  onKey,
  onRotate,
  onCapture,
  onToggleKeyboard,
  audioSupported,
  audioMuted,
  onToggleAudio,
  onReconnect,
}: MirrorDockProps) {
  const showScreenshot = deviceKind === "android" || deviceKind === "iphone";
  const disabled = !controlsEnabled;
  const androidDisabled = disabled || deviceKind !== "android";
  const androidHint = deviceKind === "iphone" ? "iPhone 暂不支持这个操作。" : controlsHint;
  const keyDisabled = (key: MirrorKey) => disabled || (supportedKeys !== undefined && !supportedKeys.includes(key));
  const keyHint = (key: MirrorKey) => !disabled && keyDisabled(key) ? "iPhone 暂不支持这个按键。" : controlsHint;
  // 截屏只依赖画面，不依赖控制开关：iPhone 关闭控制时也能复制当前画面。
  const captureDisabled = capturing || captureDeviceMissing;
  const captureHint = captureDeviceMissing
    ? "没有活动的投屏设备，请先连接手机。"
    : capturing
      ? "正在截取屏幕…"
      : controlsHint;
  const recordDisabled =
    recordingBusy || (!recordingActive && (captureDeviceMissing || !recordingStreamReady));
  const recordLabel = recordingBusy
    ? recordingActive
      ? "正在结束录屏…"
      : "正在开始录屏…"
    : recordingActive
      ? "停止录屏"
      : "开始录屏";
  const clipboardManualCopyHint = clipboardMessage !== undefined && isClipboardManualCopyHint(clipboardMessage);
  const recordHint = captureDeviceMissing
    ? "没有活动的投屏设备，请先连接手机。"
    : !recordingStreamReady
      ? "请等待投屏画面就绪后再开始录屏。"
      : "正在处理录屏…";

  return (
    <aside className="mirror-dock" role="toolbar" aria-orientation="vertical" aria-label="投屏控制">
      <div className="mirror-dock-scroll">
      <DockButton
        label={alwaysOnTop ? "取消置顶" : "置顶"}
        pressed={alwaysOnTop}
        onClick={onTogglePin}
      >
        <PinIcon />
      </DockButton>
      <DockButton
        label="重新连接"
        disabled={reconnectDisabled}
        disabledHint="正在连接，请稍候…"
        onClick={onReconnect}
      >
        <RefreshIcon />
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

      {iosPrepareNeeded ? (
        <DockButton
          label={iosPrepareBusy ? "正在准备 USB 控制" : "准备 USB 控制（开发者镜像）"}
          disabled={iosPrepareBusy}
          disabledHint="正在准备，请保持手机解锁。"
          onClick={onIosPrepare}
        >
          <PrepareIcon />
        </DockButton>
      ) : null}
      {showScreenshot ? (
        <>
          <DockButton
            label={capturing ? "正在截屏" : screenshotShortcutLabel
              ? `截屏到剪贴板（${screenshotShortcutLabel}）`
              : "截屏到剪贴板"}
            disabled={captureDisabled}
            disabledHint={captureHint}
            onClick={onCapture}
          >
            <CameraIcon />
          </DockButton>
          <DockButton
            label={recordLabel}
            pressed={recordingActive}
            tone={recordingActive ? "danger" : undefined}
            disabled={recordDisabled}
            disabledHint={recordHint}
            onClick={onToggleRecord}
          >
            {recordingActive ? <StopRecordIcon /> : <RecordIcon />}
          </DockButton>
        </>
      ) : null}
      <DockButton
        label={keyboardOpen ? "关闭键盘输入" : "键盘输入"}
        pressed={keyboardOpen}
        disabled={disabled || !textInputSupported}
        disabledHint={textInputSupported ? controlsHint : androidHint}
        onClick={onToggleKeyboard}
      >
        <KeyboardIcon />
      </DockButton>

      {audioSupported ? (
        <DockButton
          label={audioMuted ? "打开手机声音" : "静音手机声音"}
          pressed={!audioMuted}
          onClick={onToggleAudio}
        >
          {audioMuted ? <SpeakerMutedIcon /> : <SpeakerIcon />}
        </DockButton>
      ) : null}

      {clipboardSupported ? <>
        <span className="mirror-dock-separator" aria-hidden="true" />
        <DockButton
          label={clipboardManualCopyHint
            ? "立即复制手机文字到电脑（电脑剪贴板不是文本，点击取用手机文字）"
            : "立即复制手机文字到电脑（投屏期间会自动同步）"}
          attention={clipboardManualCopyHint}
          disabled={disabled || clipboardBusy}
          disabledHint="请先连接手机持续控制。"
          onClick={() => onClipboard("copy")}
        >
          <ClipboardCopyIcon />
        </DockButton>
        <DockButton label="粘贴电脑文字到手机" disabled={disabled || clipboardBusy}
          disabledHint="请先连接手机持续控制。" onClick={() => onClipboard("paste")}>
          <ClipboardPasteIcon />
        </DockButton>
        <DockButton label={clipboardEnabled ? "关闭电脑文字自动到手机" : "开启电脑文字自动到手机（纯文本，仅前台，会覆盖手机剪贴板）"}
          pressed={clipboardEnabled} disabled={disabled || clipboardBusy} disabledHint="请先连接手机持续控制。"
          onClick={() => onClipboard(clipboardEnabled ? "disable" : "enable")}>
          <ExchangeIcon />
        </DockButton>
      </> : null}

      </div>

      {/* 脚本与设置入口固定在 Dock 底部：按钮再多也不会被滚动到可视区外。 */}
      <div className="mirror-dock-footer">
        {scriptEntryVisible ? (
          <DockButton
            label="自动化脚本"
            pressed={scriptPanelOpen}
            attention={scriptRunning && !scriptPanelOpen}
            onClick={onOpenScripts}
          >
            <ScriptIcon />
          </DockButton>
        ) : null}
        <DockButton
          label="投屏设置"
          pressed={settingsOpen}
          onClick={onOpenSettings}
        >
          <SettingsIcon />
        </DockButton>
      </div>
    </aside>
  );
}
