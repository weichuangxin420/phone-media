/**
 * 自动化控制台与 preload 之间的单点适配层。
 *
 * 契约已由 desktop-shell 在 src/shared/contract.ts 定型：这里只做运行时能力探测、
 * 中文错误清洗与平台后缀回退，不再声明任何重复类型。
 */
import type {
  AutomationEvent,
  AutomationRunRequest,
  AutomationScriptOption,
  AutomationState,
  EnvironmentInfo,
} from "../../shared/contract";

export const AUTOMATION_UNAVAILABLE_MESSAGE =
  "当前桌面端尚未接入自动化脚本控制台，请使用包含该功能的主进程版本。";

/** 控制台窗口内是否具备完整的自动化 IPC（兼容尚未更新的主进程）。 */
export function hasAutomationApi(): boolean {
  const api = window.desktop;
  return (
    typeof api.getAutomationState === "function" &&
    typeof api.listAutomationScripts === "function" &&
    typeof api.startAutomation === "function" &&
    typeof api.stopAutomation === "function" &&
    typeof api.signalAutomationNext === "function" &&
    typeof api.onAutomationEvent === "function"
  );
}

/** 主窗口顶栏入口是否可用。 */
export function canLaunchAutomationConsole(): boolean {
  return typeof window.desktop.openAutomationConsole === "function";
}

/** Electron IPC 错误前缀剥离；保留后端返回的中文文案。 */
export function sanitizeAutomationError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']+':\s*(?:Error:\s*)?/, "")
    .trim();
  return cleaned || "操作失败，请重试。";
}

export const automationBridge = {
  async openConsole(): Promise<void> {
    if (!canLaunchAutomationConsole()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    await window.desktop.openAutomationConsole();
  },

  async getState(): Promise<AutomationState> {
    if (!hasAutomationApi()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    return await window.desktop.getAutomationState();
  },

  async listScripts(): Promise<AutomationScriptOption[]> {
    if (!hasAutomationApi()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    return await window.desktop.listAutomationScripts();
  },

  async start(request: AutomationRunRequest): Promise<AutomationState> {
    if (!hasAutomationApi()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    return await window.desktop.startAutomation(request);
  },

  async stop(): Promise<AutomationState> {
    if (!hasAutomationApi()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    return await window.desktop.stopAutomation();
  },

  async signalNext(): Promise<AutomationState> {
    if (!hasAutomationApi()) {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    return await window.desktop.signalAutomationNext();
  },

  async close(force: boolean): Promise<void> {
    if (typeof window.desktop.closeAutomationConsole !== "function") {
      throw new Error(AUTOMATION_UNAVAILABLE_MESSAGE);
    }
    await window.desktop.closeAutomationConsole(force);
  },

  subscribe(listener: (event: AutomationEvent) => void): () => void {
    if (typeof window.desktop.onAutomationEvent !== "function") {
      return () => undefined;
    }
    return window.desktop.onAutomationEvent(listener);
  },
};

/** 当前平台允许的脚本后缀；优先使用主进程下发的 automationSuffixes。 */
export function automationSuffixes(environment: EnvironmentInfo | null): string[] {
  if (environment !== null && environment.automationSuffixes.length > 0) {
    return environment.automationSuffixes;
  }
  return platformSuffixes(environment?.platform);
}

function platformSuffixes(platform: string | undefined): string[] {
  if (platform === "win32") return [".py", ".bat", ".cmd", ".ps1"];
  if (platform === "linux") return [".py", ".sh"];
  return [".py", ".sh", ".command"];
}
