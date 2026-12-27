import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import type { UpdateCheckResult } from "../src/shared/update.ts";
import {
  formatUpdatePublishedAt,
  formatUpdateSize,
  parseSkippedUpdateVersion,
  serializeSkippedUpdateVersion,
  shouldAutoCheckUpdate,
  shouldShowUpdateBadge,
  shouldShowUpdatePrompt,
} from "../src/renderer/settings/updatePrompt.ts";

function makeUpdate(overrides: Partial<UpdateCheckResult> = {}): UpdateCheckResult {
  return {
    currentVersion: "0.1.54",
    latestVersion: "0.1.55",
    updateAvailable: true,
    publishedAt: "2026-12-27T06:00:00Z",
    releaseNotes: "修复若干问题。\n新增更新提示弹窗。",
    asset: {
      url: "http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.55/Phone-Media-0.1.55-arm64.dmg",
      kind: "dmg",
      platform: "macos",
      arch: "arm64",
      size: 134_138_564,
      sha256: "a".repeat(64),
    },
    ...overrides,
  };
}

test("跳过版本号解析与序列化严格校验语义版本", () => {
  assert.equal(parseSkippedUpdateVersion(null), null);
  assert.equal(parseSkippedUpdateVersion(""), null);
  assert.equal(parseSkippedUpdateVersion("not-json"), null);
  assert.equal(parseSkippedUpdateVersion("[]"), null);
  assert.equal(parseSkippedUpdateVersion('{"skippedVersion":"v0.1.55"}'), null);
  assert.equal(parseSkippedUpdateVersion('{"skippedVersion":"01.2.3"}'), null);
  assert.equal(parseSkippedUpdateVersion('{"skippedVersion":null}'), null);
  assert.equal(parseSkippedUpdateVersion(serializeSkippedUpdateVersion("0.1.55")), "0.1.55");
  assert.equal(serializeSkippedUpdateVersion("bad"), '{"skippedVersion":null}');
  assert.equal(serializeSkippedUpdateVersion(null), '{"skippedVersion":null}');
});

test("启动自动检查更新仅在 macOS/Windows 且非自检模式启用", () => {
  assert.equal(shouldAutoCheckUpdate({ platform: "darwin", selfCheck: false }, true), true);
  assert.equal(shouldAutoCheckUpdate({ platform: "win32" }, true), true);
  assert.equal(shouldAutoCheckUpdate({ platform: "darwin", selfCheck: true }, true), false);
  assert.equal(shouldAutoCheckUpdate({ platform: "win32", selfCheck: true }, true), false);
  assert.equal(shouldAutoCheckUpdate({ platform: "linux", selfCheck: false }, true), false);
  assert.equal(shouldAutoCheckUpdate(null, true), false);
  assert.equal(shouldAutoCheckUpdate({ platform: "darwin", selfCheck: false }, false), false);
});

test("弹窗与顶栏角标遵循跳过版本与本会话稍后提醒状态", () => {
  const update = makeUpdate();
  assert.equal(shouldShowUpdatePrompt(update, null, false), true);
  assert.equal(shouldShowUpdateBadge(update, null), true);

  assert.equal(shouldShowUpdatePrompt(update, null, true), false);
  assert.equal(shouldShowUpdateBadge(update, null), true);

  assert.equal(shouldShowUpdatePrompt(update, "0.1.55", false), false);
  assert.equal(shouldShowUpdateBadge(update, "0.1.55"), false);

  assert.equal(shouldShowUpdatePrompt(update, "0.1.56", false), false);
  assert.equal(shouldShowUpdateBadge(update, "0.1.56"), false);

  assert.equal(shouldShowUpdatePrompt(update, "0.1.54", false), true);
  assert.equal(shouldShowUpdateBadge(update, "0.1.54"), true);

  assert.equal(shouldShowUpdatePrompt(makeUpdate({ updateAvailable: false }), null, false), false);
  assert.equal(shouldShowUpdatePrompt(makeUpdate({ asset: null }), null, false), false);
  assert.equal(shouldShowUpdatePrompt(null, null, false), false);
});

test("更新体积与发布日期格式化", () => {
  assert.equal(formatUpdateSize(0), "");
  assert.equal(formatUpdateSize(512), "512 B");
  assert.equal(formatUpdateSize(2048), "2 KB");
  assert.equal(formatUpdateSize(134_138_564), "127.9 MB");
  assert.equal(formatUpdatePublishedAt("invalid-date"), "invalid-date");
  assert.match(formatUpdatePublishedAt("2026-12-27T06:00:00Z"), /2026/);
});

test("更新提示弹窗、主进程 selfCheck 与 App 接线完整", () => {
  const dialog = readFileSync(new URL("../src/renderer/settings/UpdatePromptDialog.tsx", import.meta.url), "utf8");
  const app = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");
  const contract = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
  const main = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");

  assert.match(contract, /selfCheck\?: boolean;/);
  assert.match(main, /selfCheck: IS_SELF_CHECK,/);

  assert.match(dialog, /role="dialog"/);
  assert.match(dialog, /aria-modal="true"/);
  assert.match(dialog, /aria-labelledby="update-prompt-title"/);
  assert.match(dialog, /跳过此版本/);
  assert.match(dialog, /稍后提醒/);
  assert.match(dialog, /立即更新/);
  assert.match(dialog, /window\.desktop\s*\.downloadUpdate\(\{ apiOrigin \}\)/);
  assert.match(dialog, /resolveUpdateReadyStatus\(result\.installMode\)/);

  assert.match(app, /if \(settingsOpen \|\| qrToolOpen\) \{/);
  assert.match(app, /if \(updatePromptOpen\) \{\s*return;\s*\}/);
  assert.match(app, /shouldAutoCheckUpdate\(environment, typeof window\.desktop\.checkUpdate === "function"\)/);
  assert.match(app, /className="topbar-action topbar-update-pill"/);
  assert.match(app, /<UpdatePromptDialog/);
  assert.match(app, /onUpdateChecked=\{handleSettingsUpdateChecked\}/);
});
