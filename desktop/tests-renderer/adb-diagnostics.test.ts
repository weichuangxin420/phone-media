import assert from "node:assert/strict";
import { test } from "node:test";

import type { AdbDiagnostics } from "../src/shared/contract.ts";
import { adbConflictText } from "../src/renderer/devices/adb-diagnostics.ts";

function diagnostics(overrides: Partial<AdbDiagnostics> = {}): AdbDiagnostics {
  return {
    adbConflict: false,
    adbConflictMessage: null,
    adbClientVersion: "37.0.1",
    adbServerVersion: null,
    lastProbeMs: 42,
    lastError: null,
    ...overrides,
  };
}

test("没有冲突或没有诊断时不显示提示", () => {
  assert.equal(adbConflictText(null), null);
  assert.equal(adbConflictText(undefined), null);
  assert.equal(adbConflictText(diagnostics()), null);
});

test("冲突时优先使用后端返回的中文说明", () => {
  const message = "检测到其他 ADB 工具冲突（server 36.0.0 / client 37.0.1）。";
  assert.equal(
    adbConflictText(
      diagnostics({ adbConflict: true, adbConflictMessage: message }),
    ),
    message,
  );
});

test("冲突说明为空时回退到固定中文提示", () => {
  assert.equal(
    adbConflictText(diagnostics({ adbConflict: true, adbConflictMessage: "  " })),
    "检测到其他 ADB 工具冲突，请关闭其他 adb/手机助手后重试。",
  );
});
