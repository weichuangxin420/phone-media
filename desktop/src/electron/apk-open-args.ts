/**
 * 从进程命令行里找出系统“打开方式”传入的安装包路径（.apk / .hap / 鸿蒙 .app）。
 *
 * Windows 双击关联文件时会把路径作为普通参数传给新实例；单实例模式下
 * Electron 通过 second-instance 的 argv 交给已运行实例。这里只认 .apk、.hap、.app
 * 后缀，跳过以 - 开头的开关，并把相对路径按调用方给的当前目录解析。
 */
import path from "node:path";

export type InstallPackageKind = "android" | "harmony";

export function getInstallPackageKind(filePath: string): InstallPackageKind | null {
  const ext = path.extname(filePath).toLowerCase();
  if (ext === ".apk") return "android";
  if (ext === ".hap" || ext === ".app") return "harmony";
  return null;
}

export function findApkPathInArgv(
  argv: readonly string[],
  workingDirectory: string,
): string | null {
  for (let index = 1; index < argv.length; index += 1) {
    const raw = argv[index].trim();
    if (raw.length === 0 || raw.startsWith("-")) continue;
    if (getInstallPackageKind(raw) === null) continue;
    return path.isAbsolute(raw) ? path.normalize(raw) : path.resolve(workingDirectory, raw);
  }
  return null;
}
