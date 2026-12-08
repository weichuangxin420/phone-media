/**
 * 从进程命令行里找出系统“打开方式”传入的 APK 路径。
 *
 * Windows 双击关联文件时会把路径作为普通参数传给新实例；单实例模式下
 * Electron 通过 second-instance 的 argv 交给已运行实例。这里只认 .apk 后缀，
 * 跳过以 - 开头的开关，并把相对路径按调用方给的当前目录解析。
 */
import path from "node:path";

export function findApkPathInArgv(
  argv: readonly string[],
  workingDirectory: string,
): string | null {
  for (let index = 1; index < argv.length; index += 1) {
    const raw = argv[index].trim();
    if (raw.length === 0 || raw.startsWith("-")) continue;
    if (!raw.toLowerCase().endsWith(".apk")) continue;
    return path.isAbsolute(raw) ? path.normalize(raw) : path.resolve(workingDirectory, raw);
  }
  return null;
}
