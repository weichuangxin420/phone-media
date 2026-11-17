import { createHash } from 'node:crypto';
import { createReadStream, existsSync } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { extname, join, resolve, sep } from 'node:path';
import { pipeline } from 'node:stream/promises';

export const UPDATE_PATH = '/update/desktop/latest';
export const ASSET_PATH_PREFIX = '/phone-media/';
export const PLATFORMS = Object.freeze(['macos', 'windows']);
export const ARCHES = Object.freeze(['arm64', 'x64']);
export const CHANNELS = Object.freeze(['stable']);
export const ASSET_KINDS = Object.freeze({
  macos: Object.freeze(['dmg', 'pkg']),
  windows: Object.freeze(['exe', 'msi']),
});
export const MAX_MANIFEST_BYTES = 64 * 1024;
export const MAX_ASSET_BYTES = 1024 * 1024 * 1024;

const VERSION_RE = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const PUBLISHED_AT_RE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\dZ$/;
const SHA256_RE = /^[0-9a-f]{64}$/;
const ASSET_REL_RE = /^(macos|windows)\/(arm64|x64)\/(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const ASSET_PATH_RE = /^assets\/(macos|windows)\/(arm64|x64)\/(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const SAFE_FILENAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const CONTENT_TYPES = Object.freeze({
  '.exe': 'application/vnd.microsoft.portable-executable',
  '.msi': 'application/x-msi',
  '.dmg': 'application/x-apple-diskimage',
  '.pkg': 'application/octet-stream',
});
const ASSET_CACHE_CONTROL = 'public, max-age=31536000, immutable';

export function parseVersion(value) {
  if (typeof value !== 'string') return null;
  const match = VERSION_RE.exec(value);
  if (!match) return null;
  return { major: Number(match[1]), minor: Number(match[2]), patch: Number(match[3]) };
}

export function compareVersions(left, right) {
  const a = typeof left === 'string' ? parseVersion(left) : left;
  const b = typeof right === 'string' ? parseVersion(right) : right;
  if (!a || !b) return null;
  return (a.major - b.major) || (a.minor - b.minor) || (a.patch - b.patch);
}

export function formatPublishedAt(date = new Date()) {
  return date.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function normalizeOrigin(value) {
  const parsed = new URL(value);
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error('public origin 必须是 http(s)');
  }
  if (parsed.username || parsed.password || parsed.pathname !== '/' || parsed.search || parsed.hash) {
    throw new Error('public origin 不能带路径、账号、密码、查询或锚点');
  }
  return parsed.origin;
}

export function validateReleaseRecord(record, { platform, arch, channel, publicOrigin }) {
  if (!record || typeof record !== 'object' || Array.isArray(record)) throw new Error('清单不是对象');
  if (record.schema !== 1) throw new Error('清单 schema 必须为 1');
  if (record.channel !== channel) throw new Error('清单 channel 不匹配');
  if (!parseVersion(record.latestVersion)) throw new Error('清单 latestVersion 非法');
  if (typeof record.publishedAt !== 'string' || !PUBLISHED_AT_RE.test(record.publishedAt)) {
    throw new Error('清单 publishedAt 必须是 YYYY-MM-DDTHH:MM:SSZ');
  }
  if (Number.isNaN(Date.parse(record.publishedAt))) throw new Error('清单 publishedAt 不是有效时间');
  if (typeof record.releaseNotes !== 'string' || record.releaseNotes.length > 4000) {
    throw new Error('清单 releaseNotes 非法或超过 4000 字符');
  }
  const asset = record.asset;
  if (!asset || typeof asset !== 'object' || Array.isArray(asset)) throw new Error('清单 asset 必须存在');
  if (typeof asset.url !== 'string' || asset.url.length > 2048) throw new Error('清单 asset.url 非法');
  let parsedUrl;
  try { parsedUrl = new URL(asset.url); } catch { throw new Error('清单 asset.url 不是绝对 URL'); }
  if (parsedUrl.protocol !== 'http:' && parsedUrl.protocol !== 'https:') throw new Error('清单 asset.url 必须是 http(s)');
  if (parsedUrl.username || parsedUrl.password) throw new Error('清单 asset.url 不能包含账号密码');
  if (parsedUrl.origin !== publicOrigin) throw new Error('清单 asset.url 必须使用配置的 public origin');
  if (!ASSET_KINDS[platform].includes(asset.kind)) throw new Error('清单 asset.kind 与平台不匹配');
  if (asset.platform !== platform) throw new Error('清单 asset.platform 不匹配');
  if (asset.arch !== arch) throw new Error('清单 asset.arch 不匹配');
  if (!Number.isSafeInteger(asset.size) || asset.size < 1 || asset.size > MAX_ASSET_BYTES) {
    throw new Error('清单 asset.size 非法');
  }
  if (typeof asset.sha256 !== 'string' || !SHA256_RE.test(asset.sha256.toLowerCase())) {
    throw new Error('清单 asset.sha256 非法');
  }
  if (!parsedUrl.pathname.startsWith(ASSET_PATH_PREFIX)) throw new Error('清单 asset.url 路径前缀非法');
  const relativePath = parsedUrl.pathname.slice(ASSET_PATH_PREFIX.length);
  const assetPath = 'assets/' + relativePath;
  if (!ASSET_PATH_RE.test(assetPath)) throw new Error('清单 asset.url 文件名或版本路径非法');
  const pathParts = assetPath.split('/');
  if (pathParts[1] !== platform || pathParts[2] !== arch) throw new Error('清单 asset.url 平台/架构不匹配');
  const publicRecord = toPublicManifest(record);
  if (Buffer.byteLength(JSON.stringify(publicRecord), 'utf8') > MAX_MANIFEST_BYTES) {
    throw new Error('清单超过 64KB');
  }
  return publicRecord;
}

export function manifestAssetPath(record) {
  const parsed = new URL(record.asset.url);
  const relativePath = parsed.pathname.slice(ASSET_PATH_PREFIX.length);
  return { relativePath, assetPath: 'assets/' + relativePath };
}

export function toPublicManifest(record) {
  return {
    schema: 1,
    channel: record.channel,
    latestVersion: record.latestVersion,
    publishedAt: record.publishedAt,
    releaseNotes: record.releaseNotes,
    asset: record.asset ? {
      url: record.asset.url,
      kind: record.asset.kind,
      platform: record.asset.platform,
      arch: record.asset.arch,
      size: record.asset.size,
      sha256: record.asset.sha256,
    } : null,
  };
}

export function validateFilename(value, kind) {
  if (typeof value !== 'string' || !SAFE_FILENAME_RE.test(value)) {
    throw new Error('安装包文件名只允许字母、数字、点、下划线和短横线，且不超过 128 字符');
  }
  if (extname(value).toLowerCase() !== '.' + kind) {
    throw new Error('安装包扩展名必须与 kind 一致');
  }
  return value;
}

export async function sha256File(filePath) {
  const hash = createHash('sha256');
  const stream = createReadStream(filePath);
  for await (const chunk of stream) hash.update(chunk);
  return hash.digest('hex');
}

function jsonResponse(response, statusCode, body, extraHeaders = {}) {
  const payload = JSON.stringify(body);
  response.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(payload, 'utf8'),
    'X-Content-Type-Options': 'nosniff',
    ...extraHeaders,
  });
  response.end(payload);
}

function textResponse(response, statusCode, text, extraHeaders = {}) {
  response.writeHead(statusCode, {
    'Content-Type': 'text/plain; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Length': Buffer.byteLength(text, 'utf8'),
    'X-Content-Type-Options': 'nosniff',
    ...extraHeaders,
  });
  response.end(text);
}

function singleQueryParam(params, name) {
  const values = params.getAll(name);
  if (values.length !== 1) return { ok: false, value: null };
  return { ok: true, value: values[0] };
}

function validateRequestQuery(params) {
  const platform = singleQueryParam(params, 'platform');
  const arch = singleQueryParam(params, 'arch');
  const currentVersion = singleQueryParam(params, 'currentVersion');
  const channel = singleQueryParam(params, 'channel');
  if (!platform.ok || !arch.ok || !currentVersion.ok || !channel.ok) return null;
  if (!PLATFORMS.includes(platform.value)) return null;
  if (!ARCHES.includes(arch.value)) return null;
  if (!CHANNELS.includes(channel.value)) return null;
  if (!parseVersion(currentVersion.value)) return null;
  return { platform: platform.value, arch: arch.value, currentVersion: currentVersion.value, channel: channel.value };
}

function manifestName(platform, arch, channel) {
  return platform + '-' + arch + '-' + channel + '.json';
}

export function createUpdateService(options = {}) {
  const rootDir = resolve(options.rootDir || process.env.UPDATE_SERVICE_DATA_DIR || join(process.cwd(), 'update-service-data'));
  const publicOrigin = normalizeOrigin(options.publicOrigin || process.env.UPDATE_PUBLIC_ORIGIN || 'http://hanshousang-hss.test.net');
  const maintenanceFile = options.maintenanceFile || join(rootDir, 'maintenance.flag');
  const logger = options.logger || console;
  const manifestDir = join(rootDir, 'manifests');

  async function readStoredManifest(platform, arch, channel) {
    const file = join(manifestDir, manifestName(platform, arch, channel));
    let raw;
    try {
      raw = await readFile(file, 'utf8');
    } catch (error) {
      if (error && error.code === 'ENOENT') return null;
      throw error;
    }
    if (Buffer.byteLength(raw, 'utf8') > MAX_MANIFEST_BYTES) throw new Error('清单文件超过 64KB');
    let record;
    try { record = JSON.parse(raw); } catch { throw new Error('清单文件不是合法 JSON'); }
    validateReleaseRecord(record, { platform, arch, channel, publicOrigin });
    const { assetPath } = manifestAssetPath(record);
    const assetsRoot = resolve(rootDir, 'assets');
    const assetFile = resolve(rootDir, assetPath);
    if (!assetFile.startsWith(assetsRoot + sep)) throw new Error('清单资产路径越界');
    const assetInfo = await stat(assetFile);
    if (!assetInfo.isFile()) throw new Error('清单指向的安装包不是文件');
    if (assetInfo.size !== record.asset.size) throw new Error('清单 size 与安装包实际大小不一致');
    return record;
  }

  async function handleUpdate(request, response, url) {
    if (request.method !== 'GET') {
      textResponse(response, 405, 'Method Not Allowed', { Allow: 'GET' });
      return;
    }
    if (existsSync(maintenanceFile)) {
      textResponse(response, 503, 'Service Unavailable', {
        'Retry-After': '120',
      });
      return;
    }
    const query = validateRequestQuery(url.searchParams);
    if (!query) {
      jsonResponse(response, 400, { error: 'invalid_query', message: '请求参数非法' });
      return;
    }
    let record;
    try {
      record = await readStoredManifest(query.platform, query.arch, query.channel);
    } catch (error) {
      logger.error('[update-service] 清单读取失败', error && error.message ? error.message : error);
      jsonResponse(response, 500, { error: 'manifest_error', message: '更新服务异常' });
      return;
    }
    if (!record) {
      jsonResponse(response, 404, { error: 'not_published', message: '该平台/架构/通道尚未发布' });
      return;
    }
    const latestIsNewer = compareVersions(record.latestVersion, query.currentVersion) > 0;
    const body = toPublicManifest(record);
    if (!latestIsNewer) body.asset = null;
    jsonResponse(response, 200, body);
  }

  async function handleAsset(request, response, url) {
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      textResponse(response, 405, 'Method Not Allowed', { Allow: 'GET, HEAD' });
      return;
    }
    let relativePath;
    try {
      relativePath = decodeURIComponent(url.pathname.slice(ASSET_PATH_PREFIX.length));
    } catch {
      textResponse(response, 404, 'Not Found');
      return;
    }
    if (!ASSET_REL_RE.test(relativePath)) {
      textResponse(response, 404, 'Not Found');
      return;
    }
    const assetsRoot = resolve(rootDir, 'assets');
    const filePath = resolve(assetsRoot, relativePath);
    if (!filePath.startsWith(assetsRoot + sep)) {
      textResponse(response, 404, 'Not Found');
      return;
    }
    let info;
    try {
      info = await stat(filePath);
    } catch (error) {
      if (error && error.code === 'ENOENT') {
        textResponse(response, 404, 'Not Found');
        return;
      }
      throw error;
    }
    if (!info.isFile()) {
      textResponse(response, 404, 'Not Found');
      return;
    }
    const filename = filePath.slice(filePath.lastIndexOf(sep) + 1);
    response.writeHead(200, {
      'Content-Type': CONTENT_TYPES[extname(filename).toLowerCase()] || 'application/octet-stream',
      'Content-Length': info.size,
      'Content-Disposition': 'attachment; filename="' + filename.replace(/["\\]/g, '_') + '"',
      'Cache-Control': ASSET_CACHE_CONTROL,
      'X-Content-Type-Options': 'nosniff',
    });
    if (request.method === 'HEAD') {
      response.end();
      return;
    }
    await pipeline(createReadStream(filePath), response);
  }

  async function handle(request, response) {
    let url;
    try {
      url = new URL(request.url || '/', 'http://update.local');
    } catch {
      textResponse(response, 400, 'Bad Request');
      return;
    }
    try {
      if (url.pathname === UPDATE_PATH) {
        await handleUpdate(request, response, url);
        return;
      }
      if (url.pathname.startsWith(ASSET_PATH_PREFIX)) {
        await handleAsset(request, response, url);
        return;
      }
    } catch (error) {
      logger.error('[update-service] 请求处理失败', error && error.message ? error.message : error);
      if (response.headersSent) {
        response.destroy();
        return;
      }
      textResponse(response, 500, 'Internal Server Error');
    }
  }

  return {
    rootDir,
    publicOrigin,
    manifestDir,
    maintenanceFile,
    handle,
    readStoredManifest,
  };
}
