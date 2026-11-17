#!/usr/bin/env node
import { randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import { copyFile, mkdir, open, readFile, rename, rm, stat, unlink, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import {
  ARCHES,
  ASSET_KINDS,
  ASSET_PATH_PREFIX,
  CHANNELS,
  MAX_ASSET_BYTES,
  PLATFORMS,
  compareVersions,
  formatPublishedAt,
  manifestAssetPath,
  normalizeOrigin,
  parseVersion,
  sha256File,
  toPublicManifest,
  validateReleaseRecord,
} from './update-service.mjs';

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const DEFAULT_ROOT = process.env.UPDATE_SERVICE_DATA_DIR || join(SCRIPT_DIR, 'store');
const DEFAULT_PUBLIC_ORIGIN = process.env.UPDATE_PUBLIC_ORIGIN || 'http://hanshousang-hss.test.net';

function usage() {
  return [
    '用法：',
    '  node publish.mjs publish --platform windows --arch x64 --version 0.1.1 --file <安装包> [--notes <说明> | --notes-file <文件>] [--root <数据目录>] [--public-origin <origin>] [--operator <名字>]',
    '  node publish.mjs withdraw --platform windows --arch x64 [--root <数据目录>] [--operator <名字>]',
    '  node publish.mjs list [--root <数据目录>] [--json]',
    '  node publish.mjs verify [--root <数据目录>]',
    '  node publish.mjs maintenance on|off [--root <数据目录>]',
    '',
    'platform: macos | windows；arch: arm64 | x64；channel 固定 stable。',
  ].join('\n');
}

function expandHome(value) {
  if (value === '~') return process.env.HOME || value;
  if (value.startsWith('~/')) return join(process.env.HOME || '', value.slice(2));
  return value;
}

function parseCli(argv) {
  return parseArgs({
    args: argv,
    allowPositionals: true,
    options: {
      platform: { type: 'string' },
      arch: { type: 'string' },
      version: { type: 'string' },
      file: { type: 'string' },
      notes: { type: 'string' },
      'notes-file': { type: 'string' },
      kind: { type: 'string' },
      channel: { type: 'string', default: 'stable' },
      root: { type: 'string' },
      'public-origin': { type: 'string' },
      operator: { type: 'string' },
      json: { type: 'boolean', default: false },
      help: { type: 'boolean', short: 'h', default: false },
    },
  });
}

function requireOneOf(value, allowed, label) {
  if (!allowed.includes(value)) throw new Error(label + ' 必须是 ' + allowed.join(' | '));
  return value;
}

function validateNotes(value) {
  if (typeof value !== 'string') throw new Error('更新说明必须是字符串');
  const normalized = value.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (normalized.length > 4000) throw new Error('更新说明不能超过 4000 字符');
  if (normalized.includes('\u0000')) throw new Error('更新说明不能包含 NUL');
  return normalized;
}

async function readNotes(values) {
  if (values.notes !== undefined && values['notes-file'] !== undefined) {
    throw new Error('--notes 与 --notes-file 只能给一个');
  }
  if (values['notes-file'] !== undefined) {
    return validateNotes(await readFile(expandHome(values['notes-file']), 'utf8'));
  }
  return validateNotes(values.notes || '');
}

function resolveRoot(values) {
  return resolve(expandHome(values.root || DEFAULT_ROOT));
}

function lockPath(root, platform, arch, channel) {
  return join(root, 'locks', platform + '-' + arch + '-' + channel + '.lock');
}

async function acquireLock(root, platform, arch, channel) {
  await mkdir(join(root, 'locks'), { recursive: true });
  const file = lockPath(root, platform, arch, channel);
  let handle;
  try {
    handle = await open(file, 'wx');
  } catch (error) {
    if (error && error.code === 'EEXIST') {
      let holder = '';
      try { holder = await readFile(file, 'utf8'); } catch { /* best effort */ }
      throw new Error('已有发布任务持有锁：' + file + (holder ? '（' + holder.trim() + '）' : ''));
    }
    throw error;
  }
  await handle.writeFile(JSON.stringify({ pid: process.pid, at: formatPublishedAt(), operator: null }) + '\n');
  await handle.sync();
  return {
    file,
    async release() {
      try { await handle.close(); } catch { /* ignore */ }
      try { await unlink(file); } catch { /* ignore */ }
    },
  };
}

async function appendAudit(root, entry) {
  const auditDir = join(root, 'audit');
  await mkdir(auditDir, { recursive: true });
  const file = join(auditDir, 'publish-log.jsonl');
  const handle = await open(file, 'a');
  try {
    await handle.writeFile(JSON.stringify(entry) + '\n');
    await handle.sync();
  } finally {
    await handle.close();
  }
}

function safePublicFileUrl(publicOrigin, platform, arch, version, filename) {
  return publicOrigin + ASSET_PATH_PREFIX + [platform, arch, version, filename].join('/');
}

async function readExistingManifest(root, platform, arch, channel) {
  const file = join(root, 'manifests', platform + '-' + arch + '-' + channel + '.json');
  let raw;
  try {
    raw = await readFile(file, 'utf8');
  } catch (error) {
    if (error && error.code === 'ENOENT') return null;
    throw error;
  }
  let record;
  try { record = JSON.parse(raw); } catch { throw new Error('现有清单不是合法 JSON：' + file); }
  return { file, record };
}

async function publishRelease(values) {
  const platform = requireOneOf(values.platform, PLATFORMS, 'platform');
  const arch = requireOneOf(values.arch, ARCHES, 'arch');
  const channel = requireOneOf(values.channel || 'stable', CHANNELS, 'channel');
  if (!parseVersion(values.version)) throw new Error('version 必须是严格 X.Y.Z');
  const version = values.version;
  if (!values.file) throw new Error('缺少 --file');
  const sourceFile = resolve(expandHome(values.file));
  const sourceInfo = await stat(sourceFile);
  if (!sourceInfo.isFile()) throw new Error('安装包不是普通文件：' + sourceFile);
  if (sourceInfo.size < 1 || sourceInfo.size > MAX_ASSET_BYTES) {
    throw new Error('安装包大小必须在 1 字节到 1 GiB 之间');
  }
  const sourceExt = sourceFile.slice(sourceFile.lastIndexOf('.')).toLowerCase();
  let kind = values.kind;
  if (kind === undefined) {
    const matches = ASSET_KINDS[platform].filter((candidate) => '.' + candidate === sourceExt);
    if (matches.length !== 1) {
      throw new Error('无法从扩展名确定 kind，请显式给 --kind；' + platform + ' 允许 ' + ASSET_KINDS[platform].join('/'));
    }
    kind = matches[0];
  }
  if (!ASSET_KINDS[platform].includes(kind)) throw new Error('kind 与平台不匹配');
  if (sourceExt !== '.' + kind) throw new Error('安装包扩展名必须与 kind 一致');
  const releaseNotes = await readNotes(values);
  const root = resolveRoot(values);
  const publicOrigin = normalizeOrigin(values['public-origin'] || DEFAULT_PUBLIC_ORIGIN);
  const operator = values.operator || process.env.USER || 'unknown';
  const filename = 'Phone-Media-' + version + '-' + arch + '.' + kind;
  const assetPath = join('assets', platform, arch, version, filename);
  const relativeUrlPath = [platform, arch, version, filename].join('/');
  const assetUrl = safePublicFileUrl(publicOrigin, platform, arch, version, filename);
  const publishedAt = formatPublishedAt();

  await mkdir(join(root, 'manifests'), { recursive: true });
  const lock = await acquireLock(root, platform, arch, channel);
  let tempAsset = null;
  let tempManifest = null;
  try {
    const existing = await readExistingManifest(root, platform, arch, channel);
    if (existing) {
      const cmp = compareVersions(version, existing.record.latestVersion);
      if (cmp < 0) throw new Error('不能发布低于当前清单的版本：' + existing.record.latestVersion);
      if (cmp === 0) {
        const old = existing.record.asset;
        if (!old || old.size !== sourceInfo.size || old.kind !== kind) {
          throw new Error('同一版本已存在但安装包信息不同；请提升版本号或先撤下');
        }
        const oldHash = await sha256File(resolve(root, manifestAssetPath(existing.record).assetPath));
        if (oldHash !== (await sha256File(sourceFile))) {
          throw new Error('同一版本已存在但安装包 SHA-256 不同；请提升版本号或先撤下');
        }
      }
    }

    console.log('[publish] 计算源文件 SHA-256 …');
    const sourceSha = await sha256File(sourceFile);
    const finalAsset = resolve(root, assetPath);
    await mkdir(dirname(finalAsset), { recursive: true });

    let assetReused = false;
    if (existsSync(finalAsset)) {
      const finalInfo = await stat(finalAsset);
      const finalSha = await sha256File(finalAsset);
      if (finalInfo.size !== sourceInfo.size || finalSha !== sourceSha) {
        throw new Error('不可变资产路径已存在且内容不同：' + finalAsset);
      }
      assetReused = true;
      console.log('[publish] 复用已存在且校验一致的资产');
    } else {
      tempAsset = finalAsset + '.upload-' + process.pid + '-' + randomBytes(6).toString('hex');
      console.log('[publish] 复制安装包到不可变路径 …');
      await copyFile(sourceFile, tempAsset);
      const uploadInfo = await stat(tempAsset);
      const uploadSha = await sha256File(tempAsset);
      if (uploadInfo.size !== sourceInfo.size || uploadSha !== sourceSha) {
        throw new Error('上传后大小或 SHA-256 与源文件不一致');
      }
      const handle = await open(tempAsset, 'r');
      try { await handle.sync(); } finally { await handle.close(); }
      await rename(tempAsset, finalAsset);
      tempAsset = null;
      const finalInfo = await stat(finalAsset);
      const finalSha = await sha256File(finalAsset);
      if (finalInfo.size !== sourceInfo.size || finalSha !== sourceSha) {
        throw new Error('落盘后复核大小或 SHA-256 失败');
      }
      console.log('[publish] 资产落盘并复核通过');
    }

    const record = {
      schema: 1,
      channel,
      latestVersion: version,
      publishedAt: existing && compareVersions(version, existing.record.latestVersion) === 0
        ? existing.record.publishedAt
        : publishedAt,
      releaseNotes,
      asset: {
        url: assetUrl,
        kind,
        platform,
        arch,
        size: sourceInfo.size,
        sha256: sourceSha,
      },
    };
    validateReleaseRecord(record, { platform, arch, channel, publicOrigin });
    const manifestFile = join(root, 'manifests', platform + '-' + arch + '-' + channel + '.json');
    tempManifest = manifestFile + '.tmp-' + process.pid + '-' + randomBytes(6).toString('hex');
    const body = JSON.stringify(toPublicManifest(record), null, 2) + '\n';
    const handle = await open(tempManifest, 'wx');
    try {
      await handle.writeFile(body, 'utf8');
      await handle.sync();
    } finally {
      await handle.close();
    }
    await rename(tempManifest, manifestFile);
    tempManifest = null;
    try {
      await appendAudit(root, {
        at: formatPublishedAt(),
        action: 'publish',
        platform,
        arch,
        channel,
        version,
        size: sourceInfo.size,
        sha256: sourceSha,
        kind,
        operator,
      });
    } catch (error) {
      console.warn('[publish] 警告：审计日志写入失败：' + (error && error.message ? error.message : error));
    }
    console.log('[publish] 清单已原子替换');
    return {
      ...record,
      assetPath,
      manifestFile,
      assetReused,
      sourceFile,
      sourceSize: sourceInfo.size,
      sourceSha256: sourceSha,
    };
  } finally {
    if (tempManifest) {
      try { await rm(tempManifest, { force: true }); } catch { /* ignore */ }
    }
    if (tempAsset) {
      try { await rm(tempAsset, { force: true }); } catch { /* ignore */ }
    }
    await lock.release();
  }
}

async function withdrawRelease(values) {
  const platform = requireOneOf(values.platform, PLATFORMS, 'platform');
  const arch = requireOneOf(values.arch, ARCHES, 'arch');
  const channel = requireOneOf(values.channel || 'stable', CHANNELS, 'channel');
  const root = resolveRoot(values);
  const operator = values.operator || process.env.USER || 'unknown';
  const lock = await acquireLock(root, platform, arch, channel);
  try {
    const existing = await readExistingManifest(root, platform, arch, channel);
    if (!existing) {
      console.log('[withdraw] 该平台/架构/通道当前没有发布记录，未做改动');
      return { withdrawn: false };
    }
    const withdrawnDir = join(root, 'withdrawn');
    await mkdir(withdrawnDir, { recursive: true });
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    const target = join(withdrawnDir, platform + '-' + arch + '-' + channel + '-' + stamp + '.json');
    await rename(existing.file, target);
    try {
      await appendAudit(root, {
        at: formatPublishedAt(),
        action: 'withdraw',
        platform,
        arch,
        channel,
        version: existing.record.latestVersion,
        kind: existing.record.asset ? existing.record.asset.kind : null,
        sha256: existing.record.asset ? existing.record.asset.sha256 : null,
        operator,
      });
    } catch (error) {
      console.warn('[withdraw] 警告：审计日志写入失败：' + (error && error.message ? error.message : error));
    }
    console.log('[withdraw] 已撤下 ' + existing.record.latestVersion + '，原清单移至 ' + target);
    return { withdrawn: true, version: existing.record.latestVersion, file: target };
  } finally {
    await lock.release();
  }
}

async function listReleases(values) {
  const root = resolveRoot(values);
  const manifestDir = join(root, 'manifests');
  const rows = [];
  let names = [];
  try { names = await (await import('node:fs')).promises.readdir(manifestDir); } catch { /* empty */ }
  for (const name of names.filter((item) => item.endsWith('.json')).sort()) {
    let record;
    try { record = JSON.parse(await readFile(join(manifestDir, name), 'utf8')); } catch { rows.push({ manifest: name, error: 'invalid' }); continue; }
    const assetFile = record.asset ? resolve(root, manifestAssetPath(record).assetPath) : null;
    let assetExists = false;
    let actualSize = null;
    if (assetFile) {
      try { const info = await stat(assetFile); assetExists = info.isFile(); actualSize = info.size; } catch { /* missing */ }
    }
    rows.push({
      manifest: name,
      version: record.latestVersion,
      platform: record.asset ? record.asset.platform : null,
      arch: record.asset ? record.asset.arch : null,
      kind: record.asset ? record.asset.kind : null,
      size: record.asset ? record.asset.size : null,
      sha256: record.asset ? record.asset.sha256 : null,
      publishedAt: record.publishedAt,
      assetExists,
      actualSize,
    });
  }
  if (values.json) {
    console.log(JSON.stringify(rows, null, 2));
    return rows;
  }
  if (rows.length === 0) {
    console.log('（没有发布记录）');
    return rows;
  }
  for (const row of rows) {
    console.log(
      row.version + '  ' + row.platform + '/' + row.arch + '  ' + row.kind
      + '  ' + row.size + ' bytes  ' + row.sha256
      + '  asset=' + (row.assetExists ? 'ok' : 'MISSING')
      + '  size=' + row.actualSize
      + '  ' + row.publishedAt,
    );
  }
  return rows;
}

async function verifyReleaseStore(values, logger = console) {
  const root = resolveRoot(values);
  const manifestDir = join(root, 'manifests');
  let names = [];
  try { names = await (await import('node:fs')).promises.readdir(manifestDir); } catch { /* empty */ }
  let ok = true;
  for (const name of names.filter((item) => item.endsWith('.json')).sort()) {
    let record;
    try {
      record = JSON.parse(await readFile(join(manifestDir, name), 'utf8'));
      validateReleaseRecord(record, {
        platform: record.asset && record.asset.platform,
        arch: record.asset && record.asset.arch,
        channel: record.channel,
        publicOrigin: normalizeOrigin(values['public-origin'] || DEFAULT_PUBLIC_ORIGIN),
      });
    } catch (error) {
      ok = false;
      logger.error('[verify] ' + name + ' 清单非法：' + (error && error.message ? error.message : error));
      continue;
    }
    const file = resolve(root, manifestAssetPath(record).assetPath);
    try {
      const info = await stat(file);
      const hash = await sha256File(file);
      if (!info.isFile() || info.size !== record.asset.size || hash !== record.asset.sha256) {
        ok = false;
        logger.error('[verify] ' + name + ' 资产不一致：' + file);
      } else {
        logger.log('[verify] OK ' + name + ' ' + record.latestVersion + ' ' + info.size + ' bytes');
      }
    } catch (error) {
      ok = false;
      logger.error('[verify] ' + name + ' 资产缺失：' + file);
    }
  }
  return ok;
}

async function setMaintenance(root, enabled) {
  const file = join(root, 'maintenance.flag');
  await mkdir(root, { recursive: true });
  if (enabled) {
    await writeFile(file, JSON.stringify({ enabledAt: formatPublishedAt(), reason: 'manual' }) + '\n', 'utf8');
    console.log('[maintenance] 已开启：' + file);
  } else {
    try { await unlink(file); } catch (error) { if (!error || error.code !== 'ENOENT') throw error; }
    console.log('[maintenance] 已关闭：' + file);
  }
}

export { publishRelease, withdrawRelease, listReleases, verifyReleaseStore, setMaintenance };

async function main(argv) {
  const { values, positionals } = parseCli(argv);
  if (values.help || positionals.length === 0) {
    console.log(usage());
    return 0;
  }
  const command = positionals[0];
  if (command === 'publish') {
    const result = await publishRelease(values);
    if (values.json) {
      console.log(JSON.stringify(result, null, 2));
    } else {
      console.log('');
      console.log('发布完成：' + result.asset.platform + '/' + result.asset.arch + ' ' + result.asset.kind + ' ' + result.latestVersion);
      console.log('asset:    ' + result.asset.url);
      console.log('size:     ' + result.asset.size);
      console.log('sha256:   ' + result.asset.sha256);
      console.log('manifest: ' + result.manifestFile);
    }
    return 0;
  }
  if (command === 'withdraw') {
    const result = await withdrawRelease(values);
    if (values.json) console.log(JSON.stringify(result, null, 2));
    return 0;
  }
  if (command === 'list') {
    await listReleases(values);
    return 0;
  }
  if (command === 'verify') {
    const ok = await verifyReleaseStore(values);
    return ok ? 0 : 1;
  }
  if (command === 'maintenance') {
    const action = positionals[1];
    if (action !== 'on' && action !== 'off') throw new Error('maintenance 只能是 on 或 off');
    await setMaintenance(resolveRoot(values), action === 'on');
    return 0;
  }
  throw new Error('未知命令：' + command + '\n' + usage());
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).then((code) => {
    process.exitCode = code || 0;
  }).catch((error) => {
    console.error('[publish] 失败：' + (error && error.message ? error.message : error));
    process.exitCode = 1;
  });
}
