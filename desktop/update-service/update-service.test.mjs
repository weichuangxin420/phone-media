import assert from 'node:assert/strict';
import { chmod, mkdtemp, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createUpdateService, compareVersions, parseVersion } from './update-service.mjs';
import { publishRelease, withdrawRelease } from './publish.mjs';

const ORIGIN = 'http://update.test';
const silentLogger = { log() {}, warn() {}, error() {} };

function listen(server) {
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve(server.address().port));
  });
}

async function withHarness(fn) {
  const root = await mkdtemp(join(tmpdir(), 'phone-media-update-'));
  const sourceFile = join(root, 'source.exe');
  const bytes = Buffer.alloc(128 * 1024);
  for (let i = 0; i < bytes.length; i += 1) bytes[i] = (i * 37) & 0xff;
  await writeFile(sourceFile, bytes);
  const service = createUpdateService({ rootDir: root, publicOrigin: ORIGIN, logger: silentLogger });
  const server = createServer((request, response) => { void service.handle(request, response); });
  const port = await listen(server);
  const base = 'http://127.0.0.1:' + port;
  try {
    await fn({ root, sourceFile, bytes, service, base });
  } finally {
    server.closeAllConnections?.();
    await new Promise((resolve) => server.close(resolve));
    await rm(root, { recursive: true, force: true });
  }
}

function updateUrl(base, params) {
  const search = new URLSearchParams(params);
  return base + '/update/desktop/latest?' + search.toString();
}

function publicManifest(root, platform, arch) {
  return readFile(join(root, 'manifests', platform + '-' + arch + '-stable.json'), 'utf8').then(JSON.parse);
}

test('版本比较与严格版本号', () => {
  assert.deepEqual(parseVersion('0.1.1'), { major: 0, minor: 1, patch: 1 });
  assert.equal(parseVersion('v0.1.1'), null);
  assert.equal(parseVersion('0.01.1'), null);
  assert.equal(parseVersion('0.1'), null);
  assert.equal(compareVersions('0.1.9', '0.1.10'), -1);
  assert.equal(compareVersions('1.0.0', '0.9.9'), 1);
  assert.equal(compareVersions('0.1.1', '0.1.1'), 0);
});

test('Windows 发布、契约查询与真实下载', async () => {
  await withHarness(async ({ root, sourceFile, bytes, base }) => {
    const result = await publishRelease({
      platform: 'windows', arch: 'x64', version: '0.1.1', file: sourceFile,
      notes: '修复设备切换后的媒体列表刷新问题。\n新增 Windows 更新支持。',
      root, 'public-origin': ORIGIN, operator: 'test',
    });
    assert.equal(result.latestVersion, '0.1.1');
    assert.equal(result.asset.kind, 'exe');
    assert.equal(result.asset.platform, 'windows');
    assert.equal(result.asset.arch, 'x64');
    assert.equal(result.asset.size, bytes.length);
    assert.match(result.asset.sha256, /^[0-9a-f]{64}$/);
    assert.equal(result.asset.url, ORIGIN + '/phone-media/windows/x64/0.1.1/Phone-Media-0.1.1-x64.exe');

    const response = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-type'), 'application/json; charset=utf-8');
    assert.equal(response.headers.get('cache-control'), 'no-store');
    const body = await response.json();
    assert.equal(body.schema, 1);
    assert.equal(body.channel, 'stable');
    assert.equal(body.latestVersion, '0.1.1');
    assert.equal(body.asset.url, result.asset.url);
    assert.equal(body.asset.size, bytes.length);
    assert.equal(body.asset.sha256, result.asset.sha256);

    const noUpdate = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.1', channel: 'stable',
    }));
    assert.equal(noUpdate.status, 200);
    assert.equal((await noUpdate.json()).asset, null);

    const newerClient = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.2.0', channel: 'stable',
    }));
    assert.equal(newerClient.status, 200);
    assert.equal((await newerClient.json()).asset, null);

    const download = await fetch(base + '/phone-media/windows/x64/0.1.1/Phone-Media-0.1.1-x64.exe');
    assert.equal(download.status, 200);
    assert.equal(download.headers.get('content-length'), String(bytes.length));
    assert.equal(download.headers.get('cache-control'), 'public, max-age=31536000, immutable');
    assert.deepEqual(Buffer.from(await download.arrayBuffer()), bytes);

    const head = await fetch(base + '/phone-media/windows/x64/0.1.1/Phone-Media-0.1.1-x64.exe', { method: 'HEAD' });
    assert.equal(head.status, 200);
    assert.equal(head.headers.get('content-length'), String(bytes.length));

    assert.equal((await stat(join(root, 'manifests', 'windows-x64-stable.json'))).isFile(), true);
  });
});

test('未发布平台 404，参数错误 400，方法错误 405', async () => {
  await withHarness(async ({ sourceFile, base, root }) => {
    await publishRelease({
      platform: 'windows', arch: 'x64', version: '0.1.1', file: sourceFile,
      root, 'public-origin': ORIGIN, operator: 'test',
    });
    const notPublished = await fetch(updateUrl(base, {
      platform: 'macos', arch: 'arm64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(notPublished.status, 404);

    const badPlatform = await fetch(updateUrl(base, {
      platform: 'linux', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(badPlatform.status, 400);
    const badVersion = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: 'v0.1.0', channel: 'stable',
    }));
    assert.equal(badVersion.status, 400);
    const missing = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', channel: 'stable',
    }));
    assert.equal(missing.status, 400);

    const post = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }), { method: 'POST' });
    assert.equal(post.status, 405);
    assert.equal(post.headers.get('allow'), 'GET');

    const badAssetMethod = await fetch(base + '/phone-media/windows/x64/0.1.1/Phone-Media-0.1.1-x64.exe', { method: 'POST' });
    assert.equal(badAssetMethod.status, 405);
    assert.match(badAssetMethod.headers.get('allow'), /GET/);

    const traversal = await fetch(base + '/phone-media/windows/x64/0.1.1/%2e%2e%2f%2e%2e%2fmanifest.json');
    assert.equal(traversal.status, 404);
  });
});

test('维护开关返回 503，撤下后 404', async () => {
  await withHarness(async ({ root, sourceFile, base }) => {
    await publishRelease({
      platform: 'windows', arch: 'x64', version: '0.1.1', file: sourceFile,
      root, 'public-origin': ORIGIN, operator: 'test',
    });
    await writeFile(join(root, 'maintenance.flag'), '{}');
    const maintenance = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(maintenance.status, 503);
    assert.equal(maintenance.headers.get('retry-after'), '120');
    await rm(join(root, 'maintenance.flag'));

    const withdrawn = await withdrawRelease({
      platform: 'windows', arch: 'x64', root, operator: 'test',
    });
    assert.equal(withdrawn.withdrawn, true);
    const after = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(after.status, 404);
    const auditLines = (await readFile(join(root, 'audit', 'publish-log.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse);
    assert.equal(auditLines[0].action, 'publish');
    assert.equal(auditLines[0].version, '0.1.1');
    assert.equal(auditLines[1].action, 'withdraw');
    assert.equal(auditLines[1].version, '0.1.1');
    assert.equal(JSON.stringify(auditLines).includes('device'), false);
  });
});

test('发布原子性：清单写失败时旧清单仍可服务', async () => {
  await withHarness(async ({ root, sourceFile, base }) => {
    await publishRelease({
      platform: 'windows', arch: 'x64', version: '0.1.1', file: sourceFile,
      root, 'public-origin': ORIGIN, operator: 'test',
    });
    const manifestDir = join(root, 'manifests');
    const manifestFile = join(manifestDir, 'windows-x64-stable.json');
    const before = await readFile(manifestFile, 'utf8');
    await chmod(manifestDir, 0o555);
    let failed = false;
    try {
      await publishRelease({
        platform: 'windows', arch: 'x64', version: '0.1.2', file: sourceFile,
        notes: '失败注入', root, 'public-origin': ORIGIN, operator: 'test',
      });
    } catch (error) {
      failed = true;
      assert.match(String(error.message), /permission|EACCES|失败|EACCES/i);
    } finally {
      await chmod(manifestDir, 0o755);
    }
    assert.equal(failed, true);
    assert.equal(await readFile(manifestFile, 'utf8'), before);
    const body = await (await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }))).json();
    assert.equal(body.latestVersion, '0.1.1');
    assert.equal(body.asset.size, (await stat(sourceFile)).size);
    const notVisible = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.1', channel: 'stable',
    }));
    assert.equal((await notVisible.json()).latestVersion, '0.1.1');
  });
});

test('清单被篡改或资产缺失时返回 500，不返回 200', async () => {
  await withHarness(async ({ root, sourceFile, base }) => {
    await publishRelease({
      platform: 'windows', arch: 'x64', version: '0.1.1', file: sourceFile,
      root, 'public-origin': ORIGIN, operator: 'test',
    });
    const manifestFile = join(root, 'manifests', 'windows-x64-stable.json');
    const original = await readFile(manifestFile, 'utf8');
    const tampered = JSON.parse(original);
    tampered.asset.size += 1;
    await writeFile(manifestFile, JSON.stringify(tampered));
    const response = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(response.status, 500);

    await writeFile(manifestFile, original);
    await rm(join(root, 'assets', 'windows', 'x64', '0.1.1', 'Phone-Media-0.1.1-x64.exe'));
    const missing = await fetch(updateUrl(base, {
      platform: 'windows', arch: 'x64', currentVersion: '0.1.0', channel: 'stable',
    }));
    assert.equal(missing.status, 500);
  });
});
