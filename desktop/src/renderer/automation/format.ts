/** 控制台文案与格式化：全部简体中文，时间/大小/状态按真实状态计算。 */
import type { AutomationState, DeviceKind } from "../../shared/contract";

export type StatusTone = "idle" | "running" | "warning" | "success" | "danger";

export interface StatusView {
  label: string;
  tone: StatusTone;
  detail: string | null;
}

export function kindLabel(kind: DeviceKind): string {
  switch (kind) {
    case "iphone":
      return "iPhone";
    case "android":
      return "Android";
    case "harmony":
      return "HarmonyOS";
    case "wpd":
      return "WPD";
    default:
      return "未知设备";
  }
}

export function formatSeconds(seconds: number): string {
  const safe = Math.max(0, seconds);
  if (safe < 60) {
    return safe.toFixed(safe < 10 ? 1 : 0) + " 秒";
  }
  const minutes = Math.floor(safe / 60);
  const rest = Math.round(safe % 60);
  return minutes + " 分 " + rest + " 秒";
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB"];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return value.toFixed(value >= 100 || index === 0 ? 0 : 1) + " " + units[index];
}

function durationDetail(state: AutomationState): string | null {
  if (state.startedAt === null || state.finishedAt === null) return null;
  const seconds = (state.finishedAt - state.startedAt) / 1000;
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  return "耗时 " + formatSeconds(seconds);
}

function joinDetail(parts: Array<string | null>): string | null {
  const filtered = parts.filter((part): part is string => part !== null && part.length > 0);
  return filtered.length > 0 ? filtered.join(" · ") : null;
}

export function describeStatus(state: AutomationState | null, now: number): StatusView {
  if (state === null) {
    return { label: "正在连接…", tone: "idle", detail: null };
  }
  switch (state.status) {
    case "idle":
      return { label: "未运行", tone: "idle", detail: "选择脚本后点击运行" };
    case "running": {
      const elapsed =
        state.startedAt === null ? null : "已运行 " + formatSeconds((now - state.startedAt) / 1000);
      if (state.awaitingNext) {
        return { label: "等待下一步", tone: "warning", detail: elapsed };
      }
      return { label: "运行中", tone: "running", detail: elapsed };
    }
    case "stopping":
      return { label: "正在停止…", tone: "warning", detail: "等待脚本进程退出" };
    case "stopped":
      return { label: "已停止", tone: "warning", detail: durationDetail(state) };
    case "succeeded":
      return { label: "完成", tone: "success", detail: joinDetail(["退出码 0", durationDetail(state)]) };
    case "failed": {
      const code = state.exitCode === null ? "未能读取退出码" : "退出码 " + state.exitCode;
      return { label: "失败", tone: "danger", detail: joinDetail([code, durationDetail(state)]) };
    }
  }
}

/** 以最后一个路径分隔符切出文件名与目录，兼容 macOS / Windows 风格路径。 */
export function splitScriptPath(path: string): { name: string; dir: string } {
  const normalized = path.replace(/[\\/]+$/, "");
  const index = Math.max(normalized.lastIndexOf("/"), normalized.lastIndexOf("\\"));
  if (index < 0) {
    return { name: normalized, dir: "" };
  }
  return {
    name: normalized.slice(index + 1),
    dir: normalized.slice(0, index),
  };
}

/** 商品 goodsId 输入框上限，与主进程/侧车校验保持一致。 */
export const GOODS_IDS_MAX_LENGTH = 8000;

/** OCR 目标输入框上限，与主进程/侧车校验保持一致。 */
export const EXPECTED_TEXT_MAX_LENGTH = 1000;

/** 多语言目标国家/语言输入框上限，与主进程/侧车校验保持一致。 */
export const MULTILANG_TARGETS_MAX_LENGTH = 2000;

const PDD_OCR_SCRIPT_NAME = "pdd_goods_ocr_search.py";
const PDD_MULTILANG_SCRIPT_NAME = "pdd_multilang_history_visit.py";

const SCRIPT_DISPLAY_NAMES: ReadonlyMap<string, string> = new Map([
  [PDD_OCR_SCRIPT_NAME.toLowerCase(), "拼多多商品搜索 OCR"],
  [PDD_MULTILANG_SCRIPT_NAME.toLowerCase(), "拼多多多语言历史浏览"],
]);

/** 将内置预设脚本的文件名或路径映射为中文显示名；其余脚本原样返回文件名。 */
export function scriptDisplayName(nameOrPath: string): string {
  const baseName = splitScriptPath(nameOrPath).name;
  return SCRIPT_DISPLAY_NAMES.get(baseName.toLowerCase()) ?? baseName;
}

function isPddOcrScript(path: string | null): boolean {
  if (path === null || path.length === 0) return false;
  return splitScriptPath(path).name.toLowerCase() === PDD_OCR_SCRIPT_NAME.toLowerCase();
}

/** 拼多多 OCR 示例脚本接受控制台 goodsId 输入（通过 PDD_GOODS_IDS 注入）。 */
export function scriptSupportsGoodsInput(path: string | null): boolean {
  return isPddOcrScript(path);
}

/** 拼多多 OCR 示例脚本接受控制台 OCR 目标输入（通过 PDD_EXPECTED_TEXT 注入）。 */
export function scriptSupportsExpectedTextInput(path: string | null): boolean {
  return isPddOcrScript(path);
}

/** 拼多多多语言历史浏览脚本接受控制台目标国家/语言输入（通过 PDD_MULTILANG_TARGETS 注入）。 */
export function scriptSupportsMultilangTargetsInput(path: string | null): boolean {
  if (path === null || path.length === 0) return false;
  return splitScriptPath(path).name.toLowerCase() === PDD_MULTILANG_SCRIPT_NAME.toLowerCase();
}
