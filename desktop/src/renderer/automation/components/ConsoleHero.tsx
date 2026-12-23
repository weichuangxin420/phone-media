/** 控制台 hero：模块说明 + 当前运行目标设备（运行开始后固定）。 */
import type { AutomationState, EnvironmentInfo } from "../../../shared/contract";
import { kindLabel } from "../format";
import { DeviceGlyph } from "./AutomationGlyphs";

interface ConsoleHeroProps {
  state: AutomationState | null;
  environment: EnvironmentInfo | null;
  loading: boolean;
}

export function ConsoleHero({ state, environment, loading }: ConsoleHeroProps) {
  const device = state?.device ?? null;
  const running = state?.status === "running" || state?.status === "stopping";
  const supported = device?.supported === true;

  const detail = (() => {
    if (loading && state === null) return "正在读取当前设备…";
    if (device === null) return "请先连接并选中 Android 或 iPhone。";
    if (running) return "本次运行目标已固定，运行期间切换设备不影响脚本。";
    if (supported) return "当前选中设备，可以运行预设脚本。";
    return "当前设备不支持脚本执行（仅 Android / iPhone）。";
  })();

  const targetTone = running ? "running" : device === null ? "none" : supported ? "ready" : "unsupported";

  return (
    <section className="console-hero">
      <div className="console-hero-copy">
        <div className="eyebrow">AUTOMATION / SCRIPT RUNNER</div>
        <h1 className="console-hero-title">
          自动化脚本<span className="console-hero-serif">Console</span>
        </h1>
        <p className="console-hero-text">
          从预设目录选择脚本，在当前选中的 Android / iPhone 上运行；脚本以当前用户权限在本机执行，媒体与文件名不会上传。
        </p>
      </div>
      <aside className="console-target" data-tone={targetTone} aria-label="脚本运行目标设备">
        <div className="console-target-head">
          <span className="eyebrow">TARGET DEVICE</span>
          {running ? <span className="console-target-lock">已固定</span> : null}
        </div>
        <div className="console-target-device">
          <span className="console-target-glyph" aria-hidden="true">
            <DeviceGlyph kind={device?.kind ?? "unsupported"} />
          </span>
          <span className="console-target-names">
            <span className="console-target-name">{device?.name ?? "未检测到设备"}</span>
            <span className="console-target-kind">{device === null ? "等待 USB 连接" : kindLabel(device.kind)}</span>
          </span>
        </div>
        <p className="console-target-detail">{detail}</p>
        {environment !== null ? (
          <p className="console-target-env">
            本机执行 · {environment.platform === "darwin" ? "macOS" : environment.platform === "win32" ? "Windows" : "Linux"}
          </p>
        ) : null}
      </aside>
    </section>
  );
}
