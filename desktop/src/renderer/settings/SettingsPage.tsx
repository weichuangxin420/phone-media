/**
 * 设置页：常用偏好与实验功能开关。
 *
 * 只读写渲染层 localStorage（见 preferences.ts），不调用 IPC。
 * 关闭实验功能只隐藏入口，不会中断已经打开的投屏/自动化窗口。
 */
import { useEffect, useRef } from "react";
import type { EnvironmentInfo } from "../../shared/contract";
import {
  MEDIA_POLL_OPTIONS,
  type AppPreferences,
  type GridDensity,
  type MediaPollIntervalMs,
} from "./preferences";

interface SettingsPageProps {
  preferences: AppPreferences;
  environment: EnvironmentInfo | null;
  onChange: (patch: Partial<AppPreferences>) => void;
  onReset: () => void;
  onClose: () => void;
}

const DENSITY_OPTIONS: Array<{ value: GridDensity; label: string }> = [
  { value: "standard", label: "标准" },
  { value: "compact", label: "紧凑" },
];

function pollLabel(value: MediaPollIntervalMs): string {
  return value / 1000 + " 秒";
}

function focusableElements(root: HTMLElement): HTMLElement[] {
  const nodes = root.querySelectorAll<HTMLElement>(
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  );
  return Array.from(nodes).filter((node) => node.getClientRects().length > 0);
}

export function SettingsPage({
  preferences,
  environment,
  onChange,
  onReset,
  onClose,
}: SettingsPageProps) {
  const dialogRef = useRef<HTMLElement | null>(null);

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
      const insideFocusable = focusables.some((node) => node === active);
      if (event.shiftKey) {
        // 打开时焦点先落在 tabIndex=-1 的面板上（便于读屏先读标题）；此时
        // 它不是 first，若只比较 first，第一次 Shift+Tab 会退回背景页面。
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
      if (previous !== null && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [onClose]);

  const versionText =
    environment === null
      ? "版本信息读取中…"
      : "v" +
        environment.appVersion +
        " · Electron " +
        environment.electronVersion +
        " · 协议 " +
        environment.sidecarProtocol;

  return (
    <div
      className="settings-overlay"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <section
        className="settings-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        aria-describedby="settings-subtitle"
        ref={dialogRef}
        tabIndex={-1}
      >
        <header className="settings-header">
          <div className="settings-heading">
            <span className="settings-eyebrow">❯ Preferences</span>
            <h2 className="settings-title" id="settings-title">
              设置
            </h2>
            <p className="settings-subtitle" id="settings-subtitle">
              界面与刷新行为只保存在本机，不影响手机上的内容。
            </p>
          </div>
          <button type="button" className="settings-close" onClick={onClose} aria-label="关闭设置">
            ×
          </button>
        </header>

        <div className="settings-body">
          <section className="settings-group" aria-labelledby="settings-general-title">
            <h3 className="settings-group-title" id="settings-general-title">
              常用
            </h3>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">媒体刷新间隔</span>
                <span className="settings-help">
                  {preferences.autoMediaRefresh
                    ? "设备状态每 2 秒检测；自动档会按空闲时长放慢，预览更松弛。"
                    : "设备状态每 2 秒检测；预览时媒体刷新不低于 7 秒。"}
                </span>
              </div>
              <div className="settings-segmented" role="group" aria-label="媒体刷新间隔">
                <button
                  type="button"
                  className={"settings-segment" + (preferences.autoMediaRefresh ? " is-active" : "")}
                  aria-pressed={preferences.autoMediaRefresh}
                  title="内容变化时 3 秒；静置 15 秒后 5 秒，静置 1 分钟后 10 秒"
                  onClick={() => onChange({ autoMediaRefresh: true })}
                >
                  自动
                </button>
                {MEDIA_POLL_OPTIONS.map((value) => {
                  const active =
                    !preferences.autoMediaRefresh && preferences.mediaPollIntervalMs === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      className={"settings-segment" + (active ? " is-active" : "")}
                      aria-pressed={active}
                      onClick={() =>
                        onChange({ autoMediaRefresh: false, mediaPollIntervalMs: value })
                      }
                    >
                      {pollLabel(value)}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">网格密度</span>
                <span className="settings-help">紧凑模式会缩小卡片间距，适合一次看更多媒体。</span>
              </div>
              <div className="settings-segmented" role="group" aria-label="网格密度">
                {DENSITY_OPTIONS.map((option) => {
                  const active = preferences.gridDensity === option.value;
                  return (
                    <button
                      key={option.value}
                      type="button"
                      className={"settings-segment" + (active ? " is-active" : "")}
                      aria-pressed={active}
                      onClick={() => onChange({ gridDensity: option.value })}
                    >
                      {option.label}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">视频预览默认静音</span>
                <span className="settings-help">仍可在播放器控制条中手动取消静音。</span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.muteVideoPreview}
                aria-label="视频预览默认静音"
                onClick={() => onChange({ muteVideoPreview: !preferences.muteVideoPreview })}
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.muteVideoPreview ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>
          </section>

          <section className="settings-group settings-group-experimental" aria-labelledby="settings-experimental-title">
            <div className="settings-group-heading">
              <h3 className="settings-group-title" id="settings-experimental-title">
                实验功能
              </h3>
              <span className="settings-experimental-badge">EXPERIMENTAL</span>
            </div>

            <div className="settings-row">
              <div className="settings-label">
                <span className="settings-label-text">显示实验入口</span>
                <span className="settings-help">
                  显示「投屏」与「自动化脚本」。关闭后只隐藏入口，已打开的窗口不受影响。
                </span>
              </div>
              <button
                type="button"
                className="settings-switch"
                role="switch"
                aria-checked={preferences.experimentalFeatures}
                aria-label="显示实验入口"
                onClick={() =>
                  onChange({ experimentalFeatures: !preferences.experimentalFeatures })
                }
              >
                <span className="settings-switch-track" aria-hidden="true">
                  <span className="settings-switch-thumb" />
                </span>
                <span className="settings-switch-state">
                  {preferences.experimentalFeatures ? "已开启" : "已关闭"}
                </span>
              </button>
            </div>

            <p className="settings-note">
              实验功能仍在验证中，可能随设备或系统不同而不稳定。关闭开关不会停止正在运行的脚本或投屏。
            </p>
          </section>
        </div>

        <footer className="settings-footer">
          <button type="button" className="settings-reset" onClick={onReset}>
            恢复默认设置
          </button>
          <span className="settings-version">{versionText}</span>
          <button type="button" className="settings-done" onClick={onClose}>
            完成
          </button>
        </footer>
      </section>
    </div>
  );
}
