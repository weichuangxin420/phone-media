/**
 * 桌面端更新检查的共享规则（主进程与渲染层单元测试共用）。
 *
 * 这里只做纯数据校验与版本比较，不发起网络请求：
 * - 更新清单由主进程 net.fetch 拉取并校验后再交给渲染层；
 * - 安装包下载、SHA-256 校验与自动覆盖安装（失败时回退打开安装包）也只由主进程完成。
 */

export const UPDATE_SCHEMA = 1;
export const UPDATE_CHANNEL = "stable";
export const UPDATE_LATEST_PATH = "/update/desktop/latest";
/** 清单响应上限；超过时直接拒绝，避免无界读入内存。 */
export const UPDATE_MANIFEST_MAX_BYTES = 64 * 1024;
/** 安装包体积上限（1 GiB）；当前 macOS/Windows 包约 200–260 MB。 */
export const UPDATE_ASSET_MAX_BYTES = 1024 * 1024 * 1024;
export const UPDATE_RELEASE_NOTES_MAX_CHARS = 4000;
export const UPDATE_CHECK_TIMEOUT_MS = 10_000;
export const UPDATE_DOWNLOAD_TIMEOUT_MS = 15 * 60 * 1000;

export type UpdatePlatform = "macos" | "windows";
export type UpdateArch = "arm64" | "x64";
export type UpdateAssetKind = "dmg" | "pkg" | "exe" | "msi";

/** 一个可下载的安装包；URL 由后端清单提供，主进程会再次校验。 */
export interface UpdateAsset {
  url: string;
  kind: UpdateAssetKind;
  platform: UpdatePlatform;
  arch: UpdateArch;
  /** 字节数，必须与下载内容完全一致。 */
  size: number;
  /** 小写或大写十六进制均可，客户端统一转小写比较。 */
  sha256: string;
}

/** 后端清单的规范化结果。 */
export interface UpdateManifest {
  schema: number;
  channel: string;
  latestVersion: string;
  publishedAt: string;
  releaseNotes: string;
  asset: UpdateAsset | null;
}

export interface UpdateCheckRequest {
  /** 设置页选择的后端域名（origin）；主进程会再次校验。 */
  apiOrigin: string;
}

export interface UpdateCheckResult {
  currentVersion: string;
  latestVersion: string;
  updateAvailable: boolean;
  publishedAt: string;
  releaseNotes: string;
  /** 没有可用更新时为 null。 */
  asset: UpdateAsset | null;
}

export interface UpdateDownloadRequest {
  /** 设置页选择的后端域名（origin）；主进程会再次校验并重新读取清单。 */
  apiOrigin: string;
}

/** 下载完成后的安装方式：自动覆盖安装 / 打开安装包手动安装 / 系统拒绝打开。 */
export type UpdateInstallMode = "auto" | "manual" | "none";

export interface UpdateDownloadResult {
  version: string;
  bytes: number;
  /** 是否已成功进入安装流程（自动覆盖安装启动或系统打开安装包）；false 时文件已下载并校验但未能打开。 */
  opened: boolean;
  /**
   * auto：已暂存新版本并退出应用，当前进程会在退出后由短脚本覆盖安装并重启；
   * manual：无法自动覆盖，已交给系统打开安装包，由用户手动完成；
   * none：安装包下载完成，但系统未能打开。
   */
  installMode: UpdateInstallMode;
}

const VERSION_PATTERN = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/u;
const SHA256_PATTERN = /^[a-f0-9]{64}$/iu;
const ALLOWED_KINDS: Record<UpdatePlatform, readonly UpdateAssetKind[]> = {
  macos: ["dmg", "pkg"],
  windows: ["exe", "msi"],
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function parseVersion(value: string): [number, number, number] | null {
  const match = VERSION_PATTERN.exec(value);
  if (match === null) return null;
  const major = Number(match[1]);
  const minor = Number(match[2]);
  const patch = Number(match[3]);
  if (!Number.isSafeInteger(major) || !Number.isSafeInteger(minor) || !Number.isSafeInteger(patch)) {
    return null;
  }
  return [major, minor, patch];
}

/** 比较两个 X.Y.Z 版本号；格式不正确时抛错。 */
export function compareVersions(left: string, right: string): number {
  const a = parseVersion(left);
  const b = parseVersion(right);
  if (a === null || b === null) throw new Error("版本号格式不正确，应为 X.Y.Z。");
  for (let index = 0; index < 3; index += 1) {
    if (a[index] !== b[index]) return a[index] > b[index] ? 1 : -1;
  }
  return 0;
}

/** candidate 比 current 新时返回 true；任一格式非法时返回 false。 */
export function isNewerVersion(candidate: string, current: string): boolean {
  try {
    return compareVersions(candidate, current) > 0;
  } catch {
    return false;
  }
}

/** 把 Node 的 process.platform 映射为清单平台；不支持的平台返回 null。 */
export function updatePlatformForNode(platform: string): UpdatePlatform | null {
  if (platform === "darwin") return "macos";
  if (platform === "win32") return "windows";
  return null;
}

/** 把 Node 的 process.arch 映射为清单架构；不支持的架构返回 null。 */
export function updateArchForNode(arch: string): UpdateArch | null {
  if (arch === "arm64") return "arm64";
  if (arch === "x64") return "x64";
  return null;
}

/** 构造 GET 清单地址；origin 必须是不带路径的 http(s) origin。 */
export function buildUpdateLatestUrl(
  origin: string,
  platform: UpdatePlatform,
  arch: UpdateArch,
  currentVersion: string,
): string {
  const url = new URL(UPDATE_LATEST_PATH, origin);
  url.searchParams.set("platform", platform);
  url.searchParams.set("arch", arch);
  url.searchParams.set("currentVersion", currentVersion);
  url.searchParams.set("channel", UPDATE_CHANNEL);
  return url.toString();
}

function expectRecord(value: unknown, message: string): Record<string, unknown> {
  if (!isRecord(value)) throw new Error(message);
  return value;
}

function expectString(
  value: unknown,
  message: string,
  maxLength: number,
): string {
  if (typeof value !== "string" || value.length === 0 || value.length > maxLength) {
    throw new Error(message);
  }
  return value;
}

function parseAsset(
  value: unknown,
  expected: { platform: UpdatePlatform; arch: UpdateArch },
): UpdateAsset {
  const record = expectRecord(value, "更新清单中的安装包格式不正确。");
  const urlText = expectString(record.url, "更新清单中的安装包地址不正确。", 2048);
  let url: URL;
  try {
    url = new URL(urlText);
  } catch {
    throw new Error("更新清单中的安装包地址不正确。");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("更新清单中的安装包地址只支持 http 或 https。");
  }
  if (url.username !== "" || url.password !== "") {
    throw new Error("更新清单中的安装包地址不能包含账号或密码。");
  }
  if (url.hostname.length === 0) {
    throw new Error("更新清单中的安装包地址缺少主机名。");
  }
  const kind = record.kind;
  if (typeof kind !== "string" || !ALLOWED_KINDS[expected.platform].includes(kind as UpdateAssetKind)) {
    throw new Error("更新清单中的安装包类型与当前平台不匹配。");
  }
  if (record.platform !== expected.platform) {
    throw new Error("更新清单中的安装包平台与当前平台不匹配。");
  }
  if (record.arch !== expected.arch) {
    throw new Error("更新清单中的安装包架构与当前系统不匹配。");
  }
  const size = record.size;
  if (
    typeof size !== "number" ||
    !Number.isSafeInteger(size) ||
    size <= 0 ||
    size > UPDATE_ASSET_MAX_BYTES
  ) {
    throw new Error("更新清单中的安装包大小不正确。");
  }
  const sha256 = record.sha256;
  if (typeof sha256 !== "string" || !SHA256_PATTERN.test(sha256)) {
    throw new Error("更新清单中的安装包校验值不正确。");
  }
  return {
    url: url.toString(),
    kind: kind as UpdateAssetKind,
    platform: expected.platform,
    arch: expected.arch,
    size,
    sha256: sha256.toLowerCase(),
  };
}

/**
 * 校验并规范化后端清单。
 *
 * expected.currentVersion 必须来自 app.getVersion()；当 latestVersion 更新时
 * 必须同时提供安装包，否则视为清单不完整。未知字段忽略，不进入渲染层。
 */
export function parseUpdateManifest(
  value: unknown,
  expected: {
    platform: UpdatePlatform;
    arch: UpdateArch;
    currentVersion: string;
    channel?: string;
  },
): UpdateManifest {
  const record = expectRecord(value, "更新服务返回的数据格式不正确。");
  if (record.schema !== UPDATE_SCHEMA) {
    throw new Error("更新服务返回了不支持的清单版本。");
  }
  const channel = expectString(record.channel, "更新清单缺少发布通道。", 32);
  if (channel !== (expected.channel ?? UPDATE_CHANNEL)) {
    throw new Error("更新清单的发布通道与客户端不匹配。");
  }
  const latestVersion = expectString(record.latestVersion, "更新清单缺少最新版本号。", 32);
  if (parseVersion(latestVersion) === null) {
    throw new Error("更新清单中的最新版本号格式不正确。");
  }
  if (parseVersion(expected.currentVersion) === null) {
    throw new Error("当前客户端版本号格式不正确。");
  }
  const publishedAt = expectString(record.publishedAt, "更新清单缺少发布时间。", 40);
  if (!Number.isFinite(Date.parse(publishedAt))) {
    throw new Error("更新清单中的发布时间格式不正确。");
  }
  const releaseNotes = record.releaseNotes;
  if (typeof releaseNotes !== "string" || releaseNotes.length > UPDATE_RELEASE_NOTES_MAX_CHARS) {
    throw new Error("更新清单中的更新说明格式不正确。");
  }
  let asset: UpdateAsset | null = null;
  if (record.asset !== null && record.asset !== undefined) {
    asset = parseAsset(record.asset, expected);
  }
  if (isNewerVersion(latestVersion, expected.currentVersion) && asset === null) {
    throw new Error("更新清单缺少可下载的安装包。");
  }
  return {
    schema: UPDATE_SCHEMA,
    channel,
    latestVersion,
    publishedAt,
    releaseNotes,
    asset,
  };
}
