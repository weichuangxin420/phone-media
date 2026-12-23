/**
 * 自动化脚本控制台的预设脚本目录工具（主进程与离线测试共用，不依赖 Electron）。
 *
 * 唯一脚本来源为 examples/automation：开发态仓库根目录，安装版为 app.getAppPath()/examples/automation。
 * 列表只读顶层普通文件；启动校验要求 realpath 位于预设目录内、后缀受当前平台允许、非符号链接，
 * 防止通过路径穿越、符号链接或硬编码任意路径运行预设目录外的脚本。
 */
import { lstatSync, readdirSync, realpathSync, statSync } from "node:fs";
import path from "node:path";
import type { AutomationScriptOption } from "./contract";

export const AUTOMATION_MAX_SCRIPT_PATH_LENGTH = 4096;
export const AUTOMATION_MAX_SCRIPT_OPTIONS = 200;

export const AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE = "脚本路径不合法，请从脚本列表中选择。";
export const AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE = "预设脚本目录不可用，请检查应用安装包是否完整。";
export const AUTOMATION_SCRIPT_OUTSIDE_MESSAGE = "只能运行预设脚本目录中的脚本。";
export const AUTOMATION_SCRIPT_SYMLINK_MESSAGE = "只能运行预设脚本目录中的普通脚本文件，不能是符号链接。";
export const AUTOMATION_SCRIPT_NOT_FILE_MESSAGE = "只能运行预设脚本目录中的普通脚本文件。";
export const AUTOMATION_SCRIPT_NOT_FOUND_MESSAGE = "预设脚本目录中没有该脚本，请重新选择。";

/** 允许的后缀统一为小写并带前导点；调用方传入 ["py"] 或 [".py"] 均兼容。 */
function normalizeSuffixes(suffixes: readonly string[]): string[] {
  const normalized: string[] = [];
  for (const raw of suffixes) {
    if (typeof raw !== "string") continue;
    const suffix = raw.trim().toLowerCase();
    if (suffix.length === 0) continue;
    const value = suffix.startsWith(".") ? suffix : "." + suffix;
    if (!normalized.includes(value)) normalized.push(value);
  }
  return normalized;
}

function unsupportedSuffixMessage(suffix: string, suffixes: readonly string[]): string {
  return (
    "当前系统不支持 " +
    (suffix.length > 0 ? suffix : "无扩展名") +
    " 脚本，可用类型：" +
    suffixes.join("、")
  );
}

/** 校验预设目录本身并返回 realpath 规范化的目录；不存在、不是目录或不可读都抛中文错误。 */
function resolveScriptDirectory(scriptDir: string): string {
  if (typeof scriptDir !== "string" || scriptDir.trim().length === 0 || scriptDir.includes("\u0000")) {
    throw new Error(AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE);
  }
  let root: string;
  try {
    root = realpathSync(scriptDir);
  } catch {
    throw new Error(AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE);
  }
  try {
    if (!statSync(root).isDirectory()) throw new Error(AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE);
  } catch {
    throw new Error(AUTOMATION_SCRIPT_DIR_UNAVAILABLE_MESSAGE);
  }
  return root;
}

function isInsideDirectory(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate);
  return (
    relative.length > 0 &&
    relative !== ".." &&
    !relative.startsWith(".." + path.sep) &&
    !path.isAbsolute(relative)
  );
}

/**
 * 只读列出预设目录顶层的普通脚本：忽略隐藏文件与目录/符号链接，按名称码位稳定排序，最多 200 项。
 * 返回 path 为 realpath 规范化后的预设目录内绝对路径，便于和启动校验结果直接比对。
 */
export function listAutomationScripts(
  scriptDir: string,
  suffixes: readonly string[],
): AutomationScriptOption[] {
  const root = resolveScriptDirectory(scriptDir);
  const allowed = normalizeSuffixes(suffixes);
  if (allowed.length === 0) return [];
  let names: string[];
  try {
    names = readdirSync(root, { withFileTypes: true })
      .filter((entry) => entry.isFile() && !entry.name.startsWith("."))
      .map((entry) => entry.name)
      .filter((name) => allowed.includes(path.extname(name).toLowerCase()));
  } catch {
    throw new Error("无法读取预设脚本目录，请检查应用安装包是否完整。");
  }
  names.sort((left, right) => (left < right ? -1 : left > right ? 1 : 0));
  return names
    .slice(0, AUTOMATION_MAX_SCRIPT_OPTIONS)
    .map((name) => ({ path: path.join(root, name), name }));
}

/**
 * 校验并解析待启动的脚本路径，返回 realpath 规范化后的绝对路径。
 * 要求：字符串、trim 非空、总长度 ≤4096、绝对路径、后缀允许、非符号链接、位于预设目录内且为普通文件。
 */
export function resolveAutomationScriptPath(
  scriptPathValue: unknown,
  scriptDir: string,
  suffixes: readonly string[],
): string {
  if (typeof scriptPathValue !== "string" || scriptPathValue.length > AUTOMATION_MAX_SCRIPT_PATH_LENGTH) {
    throw new Error(AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE);
  }
  const candidate = scriptPathValue.trim();
  if (candidate.length === 0 || candidate.includes("\u0000") || !path.isAbsolute(candidate)) {
    throw new Error(AUTOMATION_SCRIPT_PATH_INVALID_MESSAGE);
  }
  const allowed = normalizeSuffixes(suffixes);
  const suffix = path.extname(candidate).toLowerCase();
  if (!allowed.includes(suffix)) {
    throw new Error(unsupportedSuffixMessage(suffix, allowed));
  }
  const root = resolveScriptDirectory(scriptDir);
  let resolved: string;
  try {
    const entry = lstatSync(candidate);
    if (entry.isSymbolicLink()) throw new Error(AUTOMATION_SCRIPT_SYMLINK_MESSAGE);
    if (!entry.isFile()) throw new Error(AUTOMATION_SCRIPT_NOT_FILE_MESSAGE);
    resolved = realpathSync(candidate);
  } catch (error) {
    if (
      error instanceof Error &&
      (error.message === AUTOMATION_SCRIPT_SYMLINK_MESSAGE ||
        error.message === AUTOMATION_SCRIPT_NOT_FILE_MESSAGE)
    ) {
      throw error;
    }
    throw new Error(AUTOMATION_SCRIPT_NOT_FOUND_MESSAGE);
  }
  if (!isInsideDirectory(root, resolved)) throw new Error(AUTOMATION_SCRIPT_OUTSIDE_MESSAGE);
  try {
    if (!statSync(resolved).isFile()) throw new Error(AUTOMATION_SCRIPT_NOT_FILE_MESSAGE);
  } catch (error) {
    if (error instanceof Error && error.message === AUTOMATION_SCRIPT_NOT_FILE_MESSAGE) throw error;
    throw new Error(AUTOMATION_SCRIPT_NOT_FOUND_MESSAGE);
  }
  return resolved;
}
