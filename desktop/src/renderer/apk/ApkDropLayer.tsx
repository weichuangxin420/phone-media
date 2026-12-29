/**
 * Android APK / 鸿蒙 .hap、.app 拖放覆盖层与安装中状态条；纯展示组件，状态由 useApkDelivery 维护。
 */
import type { InstallPackageKind } from "./apkOpen";
import type { ApkInstallView } from "./useApkDelivery";

interface ApkDropLayerProps {
  dragHintVisible: boolean;
  dragDeviceName: string | null;
  dragDeviceKind: InstallPackageKind | null;
  install: ApkInstallView | null;
}

function DropBoxGlyph() {
  return (
    <svg
      className="apk-drop-icon-glyph"
      width="22"
      height="22"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 3 20 7.5v9L12 21 4 16.5v-9L12 3Z" />
      <path d="M4 7.5 12 12l8-4.5" />
      <path d="M12 12v9" />
    </svg>
  );
}

export function ApkDropLayer({
  dragHintVisible,
  dragDeviceName,
  dragDeviceKind,
  install,
}: ApkDropLayerProps) {
  const isHarmony = dragDeviceKind === "harmony";
  return (
    <>
      {dragHintVisible ? (
        <div className="apk-drop-overlay" aria-hidden="true">
          <div className="apk-drop-card">
            <span className="apk-drop-icon">
              <DropBoxGlyph />
            </span>
            <span className="apk-drop-title">
              {isHarmony
                ? "松开安装鸿蒙应用到 " + (dragDeviceName ?? "当前 HarmonyOS 设备")
                : "松开安装 APK 到 " + (dragDeviceName ?? "当前 Android 设备")}
            </span>
            <span className="apk-drop-hint">
              {isHarmony ? "支持单个 .hap 或鸿蒙 .app 安装包" : "仅支持一个 .apk 安装包"}
            </span>
          </div>
        </div>
      ) : null}
      {install !== null ? (
        <div className="apk-install-banner" role="status" aria-live="polite">
          <span className="apk-install-spinner" aria-hidden="true" />
          <span className="apk-install-text">
            正在安装 {install.packageLabel} 到 {install.deviceName}…
          </span>
        </div>
      ) : null}
    </>
  );
}
