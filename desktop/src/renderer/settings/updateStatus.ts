/**
 * 更新下载完成后的状态文案与语气（纯函数，便于单测）。
 *
 * installMode=none 表示安装包已下载并通过校验，但系统没能打开安装器，
 * 用户必须手动运行；这不是成功态，不能再用 success 语气误导用户。
 */
import type { UpdateInstallMode } from "../../shared/update";

export interface UpdateReadyStatus {
  tone: "success" | "info" | "error";
  text: string;
}

export function resolveUpdateReadyStatus(installMode: UpdateInstallMode): UpdateReadyStatus {
  if (installMode === "auto") {
    return {
      tone: "success",
      text: "安装包已下载并通过校验，应用将退出并自动覆盖安装，完成后会重新打开。",
    };
  }
  if (installMode === "manual") {
    return {
      tone: "success",
      text: "安装包已下载并通过校验，已打开系统安装包；请按提示完成覆盖安装。",
    };
  }
  return {
    tone: "error",
    text: "安装包已下载并通过校验，但系统未能自动打开安装器；请到临时目录 phone-media-updates 手动运行安装包。",
  };
}
