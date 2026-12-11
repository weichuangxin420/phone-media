/** 平台支持判断与 OCR helper 解析的纯函数；不依赖 Electron，供主进程与回归测试共用。 */
import path from "node:path";

import type { McpOcrMode } from "../shared/mcp";

/** MCP 目前支持的桌面平台：macOS 与 Windows。 */
export function isMcpPlatformSupported(platform: string): boolean {
  return platform === "darwin" || platform === "win32";
}

/**
 * 私有文件权限门禁：POSIX 要求 group/other 无任何权限（mode & 0o077 === 0）。
 * Windows 的 Node/libuv 对普通文件固定返回 0o100666，权限由 ACL 管理，故直接放行。
 */
export function isPrivateFileMode(mode: number, platform: string): boolean {
  if (platform === "win32") return true;
  return (mode & 0o077) === 0;
}

/** 安装包内 helper 位于 Resources/app/native；开发态 Windows 源文件位于 native/windows。 */
export function ocrHelperCandidates(platform: string, root: string): string[] {
  if (platform === "win32") {
    return [
      path.join(root, "native", "pmd_ocr.ps1"),
      path.join(root, "native", "windows", "pmd_ocr.ps1"),
      path.join(root, "build", "native", "pmd_ocr.ps1"),
    ];
  }
  return [path.join(root, "native", "pmd-ocr"), path.join(root, "build", "native", "pmd-ocr")];
}

/** Windows 用 PowerShell 5.1 执行 helper 的固定参数；PNG 路径由主进程临时文件传入。 */
export function windowsOcrHelperArgs(helperPath: string, imagePath: string, mode: McpOcrMode): string[] {
  return ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", helperPath,
    "-ImagePath", imagePath, "-Mode", mode];
}
