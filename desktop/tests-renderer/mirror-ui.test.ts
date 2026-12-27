import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  SESSION_LOSS_CLOSE_ROUNDS,
  apkDragBanner,
  canPrepareIosMirrorOnError,
  canStartMirrorWindowDrag,
  DEVICE_LOSS_CLOSE_ROUNDS,
  extractAppleUsbSerial,
  formatMirrorRecordingDuration,
  formatMirrorRecordingSize,
  mirrorControlsHint,
  windowsIphoneControlLabel,
  mirrorLossAction,
  mirrorRecordingAutoStopMessage,
  mirrorRecordingSummaryMeta,
  nextSessionLossRounds,
  apkDropDecision,
  deviceSessionLost,
  iosControlInputEnabled,
  nextDeviceLossRounds,
  sameMirrorPhysicalDevice,
  shouldReportIosMcpPolicy,
  shouldAutoConnectIosControl,
  shouldRetryIosAutoControl,
  iosAutoControlRetryDelayMs,
  IOS_AUTO_CONTROL_MAX_ATTEMPTS,
  shouldShowIosPrepareRecovery,
  iosAutoControlFailureToast,
  IOS_PREPARE_SUCCESS_TOAST,
  isApkFileName,
  mirrorCaptureShortcut,
  mirrorAudioUrl,
  mirrorEscapeAction,
  mirrorQualityFallbackNotice,
  shouldShowMirrorScriptEntry,
  shouldOpenMirrorAutomationPanel,
  shouldUnmountMirrorAutomationPanel,
} from "../src/renderer/mirror/mirror-ui.ts";

test("Esc 对 Android 发送返回键、iPhone 走左边缘返回手势", () => {
  assert.equal(mirrorEscapeAction("android"), "android-back");
  assert.equal(mirrorEscapeAction("iphone"), "ios-back");
  assert.equal(mirrorEscapeAction(null), "close");
  assert.equal(mirrorEscapeAction("harmony"), "close");
  assert.equal(mirrorEscapeAction("wpd"), "close");
});

test("仅在实际画质被自动降低时提示编码器降级", () => {
  assert.equal(
    mirrorQualityFallbackNotice("native", "1080p"),
    "设备编码器不支持当前画质，已自动降低画质（1080p）。",
  );
  assert.equal(
    mirrorQualityFallbackNotice("native", "720p"),
    "设备编码器不支持当前画质，已自动降低画质（720p）。",
  );
  assert.equal(
    mirrorQualityFallbackNotice("1080p", "720p"),
    "设备编码器不支持当前画质，已自动降低画质（720p）。",
  );
  assert.equal(mirrorQualityFallbackNotice("native", "native"), null);
  assert.equal(mirrorQualityFallbackNotice("1080p", "1080p"), null);
  assert.equal(mirrorQualityFallbackNotice("720p", "native"), null);
  assert.equal(mirrorQualityFallbackNotice("1080p", "native"), null);
});

test("投屏侧边栏脚本入口仅在实验功能开启且主进程支持时显示", () => {
  assert.equal(shouldShowMirrorScriptEntry(true, true), true);
  assert.equal(shouldShowMirrorScriptEntry(false, true), false);
  assert.equal(shouldShowMirrorScriptEntry(true, false), false);
  assert.equal(shouldShowMirrorScriptEntry(false, false), false);
});

test("投屏内嵌脚本面板仅在实验功能开启时允许展开/恢复，关闭时卸载空闲面板", () => {
  assert.equal(shouldOpenMirrorAutomationPanel(true, true), true);
  assert.equal(shouldOpenMirrorAutomationPanel(false, true), false);
  assert.equal(shouldOpenMirrorAutomationPanel(true, false), false);
  assert.equal(shouldOpenMirrorAutomationPanel(false, false), false);

  assert.equal(shouldUnmountMirrorAutomationPanel(false, true, false), true);
  assert.equal(shouldUnmountMirrorAutomationPanel(false, true, true), false);
  assert.equal(shouldUnmountMirrorAutomationPanel(false, false, false), false);
  assert.equal(shouldUnmountMirrorAutomationPanel(true, true, false), false);
});

test("主窗口与投屏窗口在实验功能关闭时拦截打开并自动收起/卸载空闲面板", () => {
  const windowSource = readFileSync(new URL("../src/renderer/mirror/MirrorWindow.tsx", import.meta.url), "utf8");
  const appSource = readFileSync(new URL("../src/renderer/App.tsx", import.meta.url), "utf8");

  assert.match(windowSource, /experimentalFeaturesRef/);
  assert.match(windowSource, /if \(!shouldOpenMirrorAutomationPanel\(experimentalFeaturesRef\.current, true\)\) \{\s*return;\s*\}/);
  assert.match(windowSource, /if \(!experimentalFeaturesRef\.current\) \{\s*setAutomationPanelOpen\(false\);\s*return;\s*\}/);
  assert.match(windowSource, /shouldOpenMirrorAutomationPanel\(\s*experimentalFeaturesRef\.current,\s*next\.automationPanelOpen === true,?\s*\)/);
  assert.match(windowSource, /shouldUnmountMirrorAutomationPanel\(\s*preferences\.experimentalFeatures,\s*automationPanelMounted,\s*automationRunning,?\s*\)/);
  assert.match(windowSource, /shortcutsEnabled=\{!settingsOpen && preferences\.experimentalFeatures\}/);
  assert.match(appSource, /const openAutomationConsole = useCallback\(\(\) => \{\s*if \(!preferences\.experimentalFeatures\) \{\s*return;\s*\}/);
});

test("投屏侧边栏脚本入口接线：底部固定区按钮展开/收起同窗面板", () => {
  const dock = readFileSync(new URL("../src/renderer/mirror/MirrorDock.tsx", import.meta.url), "utf8");
  const windowSource = readFileSync(new URL("../src/renderer/mirror/MirrorWindow.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/renderer/styles/mirror.css", import.meta.url), "utf8");

  assert.match(dock, /scriptEntryVisible: boolean;/);
  assert.match(dock, /scriptPanelOpen: boolean;/);
  assert.match(dock, /scriptRunning: boolean;/);
  assert.match(dock, /onOpenScripts: \(\) => void;/);
  assert.match(
    dock,
    /<div className="mirror-dock-footer">[\s\S]{0,200}scriptEntryVisible \? \(\s*<DockButton\s+label="自动化脚本"\s+pressed=\{scriptPanelOpen\}\s+attention=\{scriptRunning && !scriptPanelOpen\}\s+onClick=\{onOpenScripts\}/,
  );
  assert.match(windowSource, /canLaunchAutomationConsole\(\)/);
  assert.match(windowSource, /shouldShowMirrorScriptEntry\(\s*automationEntryVisible,\s*preferences\.experimentalFeatures,?\s*\)/);
  assert.match(windowSource, /import \{ AutomationPanel \} from "\.\.\/automation\/AutomationPanel";/);
  assert.match(windowSource, /window\.desktop\.onMirrorAutomationOpen/);
  assert.match(windowSource, /const toggleAutomationScripts = useCallback\(\(\) => \{/);
  assert.match(windowSource, /scriptPanelOpen=\{automationPanelOpen\}/);
  assert.match(windowSource, /scriptRunning=\{automationRunning\}/);
  assert.match(windowSource, /onOpenScripts=\{toggleAutomationScripts\}/);
  assert.match(windowSource, /data-automation-open=\{automationPanelOpen \? "true" : "false"\}/);
  assert.match(windowSource, /<AutomationPanel\s+visible=\{automationPanelOpen\}/);
  assert.doesNotMatch(windowSource, /automationBridge\.openConsole\(\)/);
  assert.match(css, /\.mirror-dock-footer\s*\{[^}]*flex-direction:\s*column;/s);
});

test("同窗脚本面板在投屏窗口内并排渲染，关闭确认框不随面板隐藏", () => {
  const panel = readFileSync(new URL("../src/renderer/automation/AutomationPanel.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/renderer/styles/automation-panel.css", import.meta.url), "utf8");
  const mainTsx = readFileSync(new URL("../src/renderer/main.tsx", import.meta.url), "utf8");
  const mainSource = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
  const contract = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
  const preload = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
  const footer = readFileSync(new URL("../src/renderer/automation/components/ConsoleFooter.tsx", import.meta.url), "utf8");

  assert.match(mainTsx, /import "\.\/styles\/automation-panel\.css";/);
  assert.match(panel, /useAutomationSession\(\)/);
  assert.match(panel, /className="mirror-automation-panel"/);
  assert.match(panel, /hidden=\{!visible\}/);
  assert.match(panel, /<\/aside>\s*<ConfirmCloseDialog/);
  assert.match(panel, /shortcutsEnabled/);
  assert.match(panel, /onRunningChange\?\.\(running\)/);
  assert.match(panel, /onDialogOpenChange\?\.\(session\.closeRequested\)/);
  assert.match(footer, /embedded\?: boolean;/);
  assert.match(footer, /关闭投屏窗口会停止正在运行的脚本；收起面板不会中断/);

  assert.match(css, /\.mirror-shell \{\s*--mirror-automation-panel-width:\s*420px;/);
  assert.match(css, /\.mirror-automation-panel \{[^}]*flex: 0 0 var\(--mirror-automation-panel-width\);/s);
  assert.match(css, /\.mirror-automation-panel\[hidden\] \{\s*display: none;/);
  assert.match(css, /\.mirror-shell\[data-fullscreen="true"\] \.mirror-automation-panel \{[^}]*position: absolute;[^}]*right: 44px;/s);

  assert.match(mainSource, /const MIRROR_WINDOW_AUTOMATION_PANEL_WIDTH = 420;/);
  assert.match(mainSource, /function closeIdleAutomationConsole\(\)/);
  assert.match(mainSource, /function openAutomationPanelInMirror\(\)/);
  assert.match(mainSource, /function sendAutomationEventToWindow\b/);
  assert.match(mainSource, /handleCloseAutomationConsole\(forceValue: unknown, sender: WebContents\)/);
  assert.match(mainSource, /function handleListAutomationScripts\(\): AutomationScriptOption\[\]/);
  assert.match(mainSource, /handleIpc\(IPC\.automationListScripts,/);
  assert.doesNotMatch(mainSource, /handleChooseAutomationScript/);
  assert.match(mainSource, /await handleCloseAutomationConsole\(force, event\.sender\);/);
  assert.match(mainSource, /IPC\.mirrorAutomationOpen/);
  assert.match(mainSource, /handleStopAutomation\(\)/);
  assert.match(mainSource, /mirrorWindowCloseApproved = true;/);
  assert.match(mainSource, /const ownsAutomationPanel = mirrorChromeState\.automationPanelMounted;/);
  assert.match(contract, /mirrorAutomationOpen: "pmd:mirror-automation-open"/);
  assert.match(contract, /automationPanelOpen: boolean;/);
  assert.match(contract, /automationPanelOpen\?: boolean;/);
  assert.match(contract, /automationPanelMounted\?: boolean;/);
  assert.match(contract, /onMirrorAutomationOpen\(listener: \(\) => void\): \(\) => void;/);
  assert.match(preload, /onMirrorAutomationOpen: \(listener: \(\) => void\): \(\(\) => void\) =>/);
  assert.match(preload, /ipcRenderer\.on\(IPC\.mirrorAutomationOpen/);
});

test("Windows 和 macOS 的 iPhone H.264 会话都上报 MCP 策略", () => {
  assert.equal(shouldReportIosMcpPolicy("darwin", "iphone", "h264"), true);
  assert.equal(shouldReportIosMcpPolicy("win32", "iphone", "h264"), true);
  assert.equal(shouldReportIosMcpPolicy("linux", "iphone", "h264"), false);
  assert.equal(shouldReportIosMcpPolicy(null, "iphone", "h264"), false);
  assert.equal(shouldReportIosMcpPolicy("win32", "android", "h264"), false);
  assert.equal(shouldReportIosMcpPolicy("win32", "iphone", "mjpeg"), false);
});

test("iPhone 音轨晚到或断开时只更新本会话的音频地址", () => {
  const session = { sessionId: "s2", deviceKey: "iphone", audioUrl: "initial" };
  const ownStatus = { sessionId: "s2", deviceKey: "iphone", active: true };
  assert.equal(mirrorAudioUrl(session, ownStatus), "initial");
  assert.equal(mirrorAudioUrl(session, { ...ownStatus, audioUrl: null }), undefined);
  assert.equal(mirrorAudioUrl(session, { ...ownStatus, audioUrl: "ready" }), "ready");
  assert.equal(mirrorAudioUrl(session, { ...ownStatus, sessionId: "s1", audioUrl: "old" }), "initial");
  assert.equal(mirrorAudioUrl(session, { ...ownStatus, active: false, audioUrl: "ready" }), undefined);
  assert.equal(mirrorAudioUrl(null, ownStatus), undefined);
});

test("isApkFileName 只接受单个 .apk 扩展名", () => {
  assert.equal(isApkFileName("app.apk"), true);
  assert.equal(isApkFileName("APP.APK"), true);
  assert.equal(isApkFileName("我的应用-1.2.3.apk"), true);
  assert.equal(isApkFileName("app.apk.zip"), false);
  assert.equal(isApkFileName("app"), false);
  assert.equal(isApkFileName(".apk"), false);
  assert.equal(isApkFileName(""), false);
  assert.equal(isApkFileName(null), false);
  assert.equal(isApkFileName(undefined), false);
});

test("apkDropDecision 按设备、连接状态、文件数量与扩展名给出提示", () => {
  const streaming = { deviceKind: "android" as const, streaming: true, fileCount: 1, fileName: "app.apk" };
  assert.deepEqual(apkDropDecision(streaming), { accept: true });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: null }), {
    accept: false,
    message: "请先连接手机后再拖入 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: "iphone" }), {
    accept: false,
    message: "只有 Android 设备支持安装 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, deviceKind: "harmony" }), {
    accept: false,
    message: "只有 Android 设备支持安装 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, streaming: false }), {
    accept: false,
    message: "请等待投屏连接完成后再拖入 APK。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileCount: 0, fileName: null }), {
    accept: false,
    message: "没有读取到文件。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileCount: 2, fileName: "a.apk" }), {
    accept: false,
    message: "一次只能安装一个 APK 安装包。",
  });
  assert.deepEqual(apkDropDecision({ ...streaming, fileName: "app.zip" }), {
    accept: false,
    message: "请拖入 .apk 安装包。",
  });
});

test("apkDragBanner 可安装时显示设备名，不可安装时说明原因", () => {
  assert.deepEqual(apkDragBanner({ deviceKind: "android", streaming: true, deviceLabel: "Xiaomi 14" }), {
    acceptable: true,
    title: "松开安装 APK 到 Xiaomi 14",
    hint: "仅支持一个 .apk 安装包",
  });
  const connecting = apkDragBanner({ deviceKind: "android", streaming: false, deviceLabel: "Xiaomi 14" });
  assert.equal(connecting.acceptable, false);
  assert.match(connecting.title, /投屏连接完成后/);
  const empty = apkDragBanner({ deviceKind: null, streaming: false, deviceLabel: "当前设备" });
  assert.equal(empty.acceptable, false);
  assert.match(empty.title, /还没有连接手机/);
  const iphone = apkDragBanner({ deviceKind: "iphone", streaming: true, deviceLabel: "iPhone" });
  assert.equal(iphone.acceptable, false);
  assert.match(iphone.title, /不支持安装 APK/);
});

test("投屏窗口与主窗口共用自定义截屏键，受输入、弹层和在途状态保护", () => {
  const event = {
    key: "F3", code: "F3", metaKey: false, ctrlKey: false, shiftKey: false, altKey: false,
    repeat: false, isComposing: false, keyCode: 114,
  };
  const base = {
    event,
    screenshotShortcut: "F3",
    dialogOpen: false,
    editableTarget: false,
    deviceKind: "android" as const,
    capturing: false,
  };
  assert.equal(mirrorCaptureShortcut(base), "capture");
  assert.equal(mirrorCaptureShortcut({ ...base, screenshotShortcut: null }), null);
  assert.equal(mirrorCaptureShortcut({ ...base, screenshotShortcut: "Ctrl+Alt+A" }), null);
  const custom = { ...base, screenshotShortcut: "Ctrl+Alt+A",
    event: { ...event, key: "a", code: "KeyA", ctrlKey: true, altKey: true } };
  assert.equal(mirrorCaptureShortcut(custom), "capture");
  for (const patch of [{ repeat: true }, { isComposing: true }, { keyCode: 229 }, { shiftKey: true }, { altKey: false }]) {
    assert.equal(mirrorCaptureShortcut({ ...custom, event: { ...custom.event, ...patch } }), null);
  }
  assert.equal(mirrorCaptureShortcut({ ...custom, dialogOpen: true }), null);
  assert.equal(mirrorCaptureShortcut({ ...custom, editableTarget: true }), null);
  assert.equal(mirrorCaptureShortcut({ ...custom, capturing: true }), null);
  assert.equal(mirrorCaptureShortcut({ ...custom, deviceKind: "iphone" }), "capture");
  assert.equal(mirrorCaptureShortcut({ ...custom, deviceKind: "harmony" }), "unsupported");
  assert.equal(mirrorCaptureShortcut({ ...custom, deviceKind: null }), null);
});


test("deviceSessionLost 只在设备消失或被切换时判定为断连", () => {
  const sessionDevice = {
    key: "android:d490e50d",
    kind: "android" as const,
    identifier: "d490e50d",
    name: "Xiaomi 14",
    detail: "USB 调试已连接",
  };
  const otherDevice = { ...sessionDevice, key: "android:other", name: "另一台手机" };
  assert.equal(
    deviceSessionLost({ devices: [sessionDevice], activeKey: sessionDevice.key }, sessionDevice.key),
    false,
  );
  assert.equal(
    deviceSessionLost({ devices: [sessionDevice, otherDevice], activeKey: otherDevice.key }, sessionDevice.key),
    true,
  );
  assert.equal(
    deviceSessionLost({ devices: [otherDevice], activeKey: otherDevice.key }, sessionDevice.key),
    true,
  );
  assert.equal(deviceSessionLost(null, sessionDevice.key), false);
});


test("nextDeviceLossRounds 连续确认断连，设备回来就清零", () => {
  const device = {
    key: "android:d490e50d",
    kind: "android" as const,
    identifier: "d490e50d",
    name: "Xiaomi 14",
    detail: "USB 调试已连接",
  };
  const present = { devices: [device], activeKey: device.key };
  const absent = { devices: [], activeKey: null };
  assert.equal(nextDeviceLossRounds(0, present, device.key), 0);
  assert.equal(nextDeviceLossRounds(1, absent, device.key), 2);
  assert.equal(nextDeviceLossRounds(1, present, device.key), 0);
  assert.equal(nextDeviceLossRounds(1, null, device.key), 0);
  assert.equal(nextDeviceLossRounds(0, absent, device.key) >= DEVICE_LOSS_CLOSE_ROUNDS, false);
  assert.equal(nextDeviceLossRounds(1, absent, device.key) >= DEVICE_LOSS_CLOSE_ROUNDS, true);
});

test("投屏中断处置：出过画面直接退出，启动阶段失败保留重试", () => {
  assert.equal(mirrorLossAction("streaming"), "exit");
  for (const phase of ["idle", "starting", "connecting", "error"] as const) {
    assert.equal(mirrorLossAction(phase), "retry");
  }
});

test("iPhone 投屏控制：开关与通道就绪同时满足才接受输入", () => {
  assert.equal(iosControlInputEnabled(true, true), true);
  assert.equal(iosControlInputEnabled(false, true), false);
  assert.equal(iosControlInputEnabled(true, false), false);
  assert.equal(iosControlInputEnabled(true, null), false);
  assert.equal(iosControlInputEnabled(true, undefined), false);
});

test("iPhone 自动连接 USB 控制：只在画面出来后、未试过且通道空闲时触发一次", () => {
  const base = {
    deviceKind: "iphone" as const,
    phase: "streaming" as const,
    controlPhase: "idle",
    controlSupported: true,
    attempted: false,
  };
  assert.equal(shouldAutoConnectIosControl(base), true);
  assert.equal(shouldAutoConnectIosControl({ ...base, controlPhase: "stopped" }), true);
  assert.equal(shouldAutoConnectIosControl({ ...base, controlPhase: null }), true);
  // 已连接/正在连接/失败都好，不再自动重连。
  for (const controlPhase of ["starting", "pairing", "connecting", "connected", "error"]) {
    assert.equal(shouldAutoConnectIosControl({ ...base, controlPhase }), false);
  }
  // 本会话已经自动试过，失败后不无限重试。
  assert.equal(shouldAutoConnectIosControl({ ...base, attempted: true }), false);
  // 只有 iPhone streaming 才自动连，Android 与启动阶段都不碰。
  assert.equal(shouldAutoConnectIosControl({ ...base, deviceKind: "android" }), false);
  for (const phase of ["idle", "starting", "connecting", "error"] as const) {
    assert.equal(shouldAutoConnectIosControl({ ...base, phase }), false);
  }
  // 状态还没读到时先等下一次轮询，不能按「支持」盲连。
  assert.equal(shouldAutoConnectIosControl({ ...base, controlSupported: undefined }), false);
  assert.equal(shouldAutoConnectIosControl({ ...base, controlSupported: null }), false);
  // 明确不支持 USB 控制时不白试。
  assert.equal(shouldAutoConnectIosControl({ ...base, controlSupported: false }), false);
});

test("iPhone 自动控制重试：仅 error 时退避重试，有上限且不抢用户主动断开", () => {
  const base = {
    deviceKind: "iphone" as const,
    phase: "streaming" as const,
    controlPhase: "error",
    controlSupported: true,
    attempts: 1,
  };
  assert.equal(shouldRetryIosAutoControl(base), true);
  assert.equal(shouldRetryIosAutoControl({ ...base, controlPhase: "idle" }), false);
  // 本会话曾经连上过控制，helper 中途退出留下 idle 时要接回。
  assert.equal(shouldRetryIosAutoControl({ ...base, controlPhase: "idle", everConnected: true }), true);
  assert.equal(shouldRetryIosAutoControl({ ...base, controlPhase: "stopped" }), false);
  // 需要用户准备开发者镜像、开发者模式/信任/系统版本不满足时不空转 helper。
  assert.equal(shouldRetryIosAutoControl({ ...base, controlNeedsPreparation: true }), false);
  assert.equal(
    shouldRetryIosAutoControl({ ...base, controlMessage: "请先在 iPhone 设置中开启开发者模式，再重新连接。" }),
    false,
  );
  assert.equal(
    shouldRetryIosAutoControl({ ...base, controlMessage: "当前纯 USB 投屏与高级控制需要 iOS 27 或更新版本。" }),
    false,
  );
  assert.equal(shouldRetryIosAutoControl({ ...base, controlPhase: "connected" }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, controlPhase: "starting" }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, attempts: IOS_AUTO_CONTROL_MAX_ATTEMPTS }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, phase: "connecting" }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, deviceKind: "android" }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, controlSupported: false }), false);
  assert.equal(shouldRetryIosAutoControl({ ...base, controlSupported: undefined }), false);
  // 首次立即发起，第 2/3/4/5/6 次按 1.5/3/6/6/6 秒退避，之后保持 6 秒且不会返回负数。
  assert.equal(iosAutoControlRetryDelayMs(1), 0);
  assert.equal(iosAutoControlRetryDelayMs(2), 1500);
  assert.equal(iosAutoControlRetryDelayMs(3), 3000);
  assert.equal(iosAutoControlRetryDelayMs(4), 6000);
  assert.equal(iosAutoControlRetryDelayMs(5), 6000);
  assert.equal(iosAutoControlRetryDelayMs(6), 6000);
  assert.equal(iosAutoControlRetryDelayMs(9), 6000);
  assert.equal(iosAutoControlRetryDelayMs(0), 0);
  assert.equal(iosAutoControlRetryDelayMs(Number.NaN), 0);
  assert.equal(IOS_AUTO_CONTROL_MAX_ATTEMPTS, 6);
});

test("缺开发者镜像的控制失败显示恢复卡片，稍后只隐藏当前会话", () => {
  const base = {
    deviceKind: "iphone" as const,
    phase: "streaming" as const,
    controlNeedsPreparation: true,
    sessionId: "session-1",
    dismissedSessionId: null,
  };
  assert.equal(shouldShowIosPrepareRecovery(base), true);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, dismissedSessionId: "session-1" }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, dismissedSessionId: "session-0" }), true);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, controlNeedsPreparation: false }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, controlNeedsPreparation: undefined }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, deviceKind: "android" }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, deviceKind: null }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, phase: "connecting" }), false);
  assert.equal(shouldShowIosPrepareRecovery({ ...base, sessionId: null }), false);

  const prepareToast = iosAutoControlFailureToast(true);
  assert.match(prepareToast, /准备并连接控制/);
  assert.match(prepareToast, /不会生效/);
  assert.ok(!prepareToast.includes("可在右侧 Dock 点「重新连接」"));
  const retryToast = iosAutoControlFailureToast(false);
  assert.match(retryToast, /重新连接/);
  assert.match(retryToast, /准备 USB 控制/);
  const devModeToast = iosAutoControlFailureToast(
    false,
    "请先在 iPhone 设置中开启开发者模式，再重新连接。应用不会代为开启或重启手机。",
    true,
  );
  assert.match(devModeToast, /开启开发者模式/);
  assert.ok(!devModeToast.includes("准备 USB 控制"));
  const installedToast = iosAutoControlFailureToast(
    false,
    "开发者镜像已存在，但服务尚未就绪；请保持手机解锁后重新连接。",
    false,
  );
  assert.match(installedToast, /开发者镜像已存在/);
  assert.match(installedToast, /重新连接/);
  assert.ok(!installedToast.includes("准备 USB 控制"));
  assert.match(IOS_PREPARE_SUCCESS_TOAST, /临时镜像/);
  assert.match(IOS_PREPARE_SUCCESS_TOAST, /重启/);
});

test("会话结束需要连续两轮确认才退出投屏", () => {
  assert.equal(SESSION_LOSS_CLOSE_ROUNDS, 2);
  assert.equal(nextSessionLossRounds(0, false), 1);
  assert.equal(nextSessionLossRounds(1, false), 2);
  assert.equal(nextSessionLossRounds(1, true), 0);
  assert.equal(nextSessionLossRounds(9, true), 0);
});

test("extractAppleUsbSerial 与 sameMirrorPhysicalDevice 识别同一台物理 iPhone 的 WPD/AFC 形态", () => {
  const serial = "000081300011223344556677";
  const udidKey = "iphone:00008130-0011223344556677";
  const wpdKeyMi00 = `wpd:\\\\?\\usb#vid_05ac&pid_12a8&mi_00#${serial}#{6ac27878-a6fa-4155-ba85-f98f491d4f33}`;
  const wpdKeyMi01 = `wpd:\\\\?\\usb#vid_05ac&pid_12a8&mi_01#${serial}#{6ac27878-a6fa-4155-ba85-f98f491d4f33}`;
  const otherIphone = "iphone:00008130-9999999999999999";

  assert.equal(extractAppleUsbSerial(udidKey), serial);
  assert.equal(extractAppleUsbSerial(wpdKeyMi00), serial);
  assert.equal(extractAppleUsbSerial("wpd:6&123456&0&0000"), null);
  assert.equal(extractAppleUsbSerial("android:d490e50d"), null);

  assert.equal(sameMirrorPhysicalDevice(wpdKeyMi00, udidKey, "00008130-0011223344556677"), true);
  assert.equal(sameMirrorPhysicalDevice(wpdKeyMi00, wpdKeyMi01), true);
  assert.equal(sameMirrorPhysicalDevice(wpdKeyMi00, otherIphone, "00008130-9999999999999999"), false);
  assert.equal(sameMirrorPhysicalDevice("wpd:6&123456&0&0000", udidKey), false);
});

test("Windows iPhone QuickTime 重枚举与 WPD/AFC 通道切换不会误判为断连关窗", () => {
  const serial = "000081300011223344556677";
  const wpdKey = `wpd:\\\\?\\usb#vid_05ac&pid_12a8&mi_00#${serial}#{6ac27878-a6fa-4155-ba85-f98f491d4f33}`;
  const afcDevice = {
    key: "iphone:00008130-0011223344556677",
    kind: "iphone" as const,
    identifier: "00008130-0011223344556677",
    name: "iPhone",
    detail: "iPhone · USB 已信任",
  };
  const emptySnapshot = { devices: [], activeKey: null };

  // WPD 会话期间枚举退回到同一台手机的 AFC key：不应视为断连。
  assert.equal(
    deviceSessionLost({ devices: [afcDevice], activeKey: afcDevice.key }, wpdKey),
    false,
  );
  // QuickTime USB 重枚举导致 WPD 短暂为空，但底层采集流仍存活：不应误关窗。
  assert.equal(
    nextDeviceLossRounds(1, emptySnapshot, wpdKey, { windowsIosSessionActive: true }),
    0,
  );
  // 真正拔线导致采集流已结束（windowsIosSessionActive=false）时，照常判定断连。
  assert.equal(
    nextDeviceLossRounds(1, emptySnapshot, wpdKey, { windowsIosSessionActive: false }),
    2,
  );
});

test("Windows iPhone 在其他设备被选中时退出旧会话，即使采集流仍在运行", () => {
  const other = { key: "wpd:other", kind: "wpd" as const, identifier: "other", name: "iPhone", detail: "" };
  assert.equal(deviceSessionLost(
    { activeKey: other.key, devices: [other] }, "wpd:selected", { windowsIosSessionActive: true },
  ), true);
});

test("Windows 顶栏仅在控制开启且已连接时标明可控制", () => {
  const connected = { supported: true, phase: "connected" as const, ready: true };
  assert.equal(windowsIphoneControlLabel(true, undefined), "正在连接控制…");
  assert.equal(windowsIphoneControlLabel(true, connected), "USB 可控制");
  assert.equal(windowsIphoneControlLabel(false, connected), "仅查看");
  assert.equal(windowsIphoneControlLabel(true, { supported: false, phase: "unsupported", ready: false }), "仅查看");
  assert.equal(windowsIphoneControlLabel(true, { supported: true, phase: "error", ready: false }), "控制未连接");
  assert.equal(canPrepareIosMirrorOnError("无法连接 Apple 移动设备服务。", "win32"), false);
});

test("mirrorControlsHint 区分 Windows CoreDevice 控制与不支持控制的后备通道", () => {
  assert.equal(
    mirrorControlsHint({
      hasSession: true,
      deviceKind: "iphone",
      platform: "win32",
      iphoneControlEnabled: false,
      controlSupported: false,
      controlPhase: "unsupported",
      controlMessage: "当前平台不支持 iPhone 控制。",
    }),
    "当前平台不支持 iPhone 控制。",
  );
  assert.equal(
    mirrorControlsHint({
      hasSession: true,
      deviceKind: "iphone",
      platform: "win32",
      iphoneControlEnabled: true,
      controlSupported: true,
      controlPhase: "starting",
    }),
    "正在连接 iPhone USB 控制…",
  );
  assert.equal(
    mirrorControlsHint({
      hasSession: true,
      deviceKind: "iphone",
      platform: "win32",
      iphoneControlEnabled: false,
      controlSupported: true,
      controlPhase: "connected",
    }),
    "iPhone 投屏控制已在设置中关闭，当前只能查看画面。",
  );
  assert.equal(
    mirrorControlsHint({
      hasSession: true,
      deviceKind: "iphone",
      platform: "linux",
      iphoneControlEnabled: true,
    }),
    "当前平台不支持 iPhone 控制。",
  );
  assert.equal(
    mirrorControlsHint({
      hasSession: true,
      deviceKind: "iphone",
      platform: "darwin",
      iphoneControlEnabled: false,
    }),
    "iPhone 投屏控制已在设置中关闭，当前只能查看画面。",
  );
  assert.equal(
    canPrepareIosMirrorOnError(
      "未发现 iPhone 开发投屏与控制服务。请先在手机设置中开启开发者模式，再点击“准备 USB 投屏与控制”。",
      "win32",
    ),
    true,
  );
  assert.equal(canPrepareIosMirrorOnError("手机正在使用相机或麦克风", "win32"), false);
  assert.equal(canPrepareIosMirrorOnError("未发现 iPhone 开发投屏与控制服务", "linux"), false);
  // 缺少开发者镜像（已开启开发者模式）应直接提供准备入口；镜像已存在但服务未就绪则只需解锁重连。
  assert.equal(
    canPrepareIosMirrorOnError(
      "这台 iPhone 已开启开发者模式，但还没有准备好开发者镜像。请点击“准备并连接控制”；临时镜像在手机重启后失效。",
      "darwin",
    ),
    true,
  );
  assert.equal(
    canPrepareIosMirrorOnError("本机缺少 Xcode 开发者镜像，请先通过 Xcode 安装设备支持。", "darwin"),
    true,
  );
  assert.equal(
    canPrepareIosMirrorOnError("开发者镜像已存在，但服务尚未就绪；请保持手机解锁后重新连接。", "darwin"),
    false,
  );
});

test("投屏录屏时长、体积、摘要与自动收尾提示格式化", () => {
  assert.equal(formatMirrorRecordingDuration(0), "00:00");
  assert.equal(formatMirrorRecordingDuration(-500), "00:00");
  assert.equal(formatMirrorRecordingDuration(9_400), "00:09");
  assert.equal(formatMirrorRecordingDuration(125_000), "02:05");
  assert.equal(formatMirrorRecordingDuration(3_661_000), "1:01:01");

  assert.equal(formatMirrorRecordingSize(0), "0 B");
  assert.equal(formatMirrorRecordingSize(512), "512 B");
  assert.equal(formatMirrorRecordingSize(2048), "2.0 KB");
  assert.equal(formatMirrorRecordingSize(4.5 * 1024 * 1024), "4.5 MB");

  assert.equal(
    mirrorRecordingSummaryMeta({
      durationMs: 14_200,
      size: 4.2 * 1024 * 1024,
      width: 1179,
      height: 2556,
    }),
    "00:14 · 4.2 MB · 1179×2556",
  );
  assert.equal(
    mirrorRecordingSummaryMeta({
      durationMs: 300,
      size: 1024,
      width: null,
      height: null,
    }),
    "00:01 · 1.0 KB",
  );

  assert.equal(mirrorRecordingAutoStopMessage(null), null);
  assert.equal(mirrorRecordingAutoStopMessage(undefined), null);
  assert.match(mirrorRecordingAutoStopMessage("rotation") ?? "", /屏幕方向/);
  assert.match(mirrorRecordingAutoStopMessage("size_limit") ?? "", /500 MB/);
  assert.match(mirrorRecordingAutoStopMessage("duration_limit") ?? "", /30 分钟/);
});

test("macOS 投屏窗顶栏只允许非全屏、左键主指针在非交互元素上起拖", () => {
  const base = {
    platform: "darwin",
    fullscreen: false,
    button: 0,
    isPrimary: true,
    interactive: false,
  };
  assert.equal(canStartMirrorWindowDrag(base), true);
  for (const platform of ["win32", "linux", "", null, undefined]) {
    assert.equal(canStartMirrorWindowDrag({ ...base, platform }), false);
  }
  assert.equal(canStartMirrorWindowDrag({ ...base, fullscreen: true }), false);
  assert.equal(canStartMirrorWindowDrag({ ...base, button: 1 }), false);
  assert.equal(canStartMirrorWindowDrag({ ...base, button: 2 }), false);
  assert.equal(canStartMirrorWindowDrag({ ...base, isPrimary: false }), false);
  assert.equal(canStartMirrorWindowDrag({ ...base, interactive: true }), false);
});

test("投屏窗顶栏拖动接线：撤掉原生 drag，改走仅投屏窗口可用的 IPC", () => {
  const contract = readFileSync(new URL("../src/shared/contract.ts", import.meta.url), "utf8");
  const preload = readFileSync(new URL("../src/electron/preload.ts", import.meta.url), "utf8");
  const main = readFileSync(new URL("../src/electron/main.ts", import.meta.url), "utf8");
  const windowSource = readFileSync(new URL("../src/renderer/mirror/MirrorWindow.tsx", import.meta.url), "utf8");
  const css = readFileSync(new URL("../src/renderer/styles/mirror.css", import.meta.url), "utf8");

  assert.match(contract, /mirrorDragStart: "pmd:mirror-drag-start"/);
  assert.match(contract, /mirrorDragEnd: "pmd:mirror-drag-end"/);
  assert.match(contract, /startMirrorWindowDrag\(\): Promise<boolean>;/);
  assert.match(contract, /endMirrorWindowDrag\(\): Promise<void>;/);
  assert.match(preload, /ipcRenderer\.invoke\(IPC\.mirrorDragStart\)/);
  assert.match(preload, /ipcRenderer\.invoke\(IPC\.mirrorDragEnd\)/);

  // 两条 IPC 都先断言投屏窗口 sender；start 交给主进程拖动助手，end 幂等。
  assert.match(main, /handleIpc\(IPC\.mirrorDragStart[\s\S]{0,220}assertMirrorWindowSender\(event\);\s*return handleStartMirrorWindowDrag\(\)/);
  assert.match(main, /handleIpc\(IPC\.mirrorDragEnd[\s\S]{0,220}assertMirrorWindowSender\(event\);\s*endMirrorWindowDrag\("renderer"\)/);
  assert.match(main, /screen\.getCursorScreenPoint\(\)/);
  assert.match(main, /if \(target\.isDestroyed\(\)\) \{[\s\S]{0,80}endMirrorWindowDrag\("destroyed"\)/);
  assert.match(main, /window\.on\("blur", \(\) => endMirrorWindowDrag\("blur"\)\)/);
  assert.match(main, /window\.on\("hide", \(\) => endMirrorWindowDrag\("hide"\)\)/);
  assert.match(main, /window\.on\("closed", \(\) => \{\s*endMirrorWindowDrag\("closed"\)/);
  assert.match(main, /window\.on\("enter-full-screen", \(\) => endMirrorWindowDrag\("fullscreen"\)\)/);
  assert.match(main, /if \(enabled\) endMirrorWindowDrag\("fullscreen"\)/);

  // 顶栏自身不再是原生 drag；Windows/按钮/全屏的 no-drag 安全网保留。
  const topbarBlock = css.match(/\.mirror-topbar\s*\{[^}]*\}/)?.[0] ?? "";
  assert.ok(topbarBlock.length > 0);
  assert.doesNotMatch(topbarBlock, /-webkit-app-region:\s*drag/);
  assert.match(css, /body\[data-platform="win32"\] \.mirror-topbar \{[^}]*-webkit-app-region: no-drag/);
  assert.match(css, /\.mirror-topbar button \{\s*-webkit-app-region: no-drag;\s*\}/);
  assert.match(css, /\.mirror-shell\[data-fullscreen="true"\] \.mirror-topbar \{[^}]*-webkit-app-region: no-drag/);

  // 渲染层：pointerdown 入口、指针捕获、出窗/取消/失焦收尾与 IPC 调用。
  assert.match(windowSource, /canStartMirrorWindowDrag/);
  assert.match(windowSource, /onPointerDown=\{handleMirrorTopbarPointerDown\}/);
  assert.match(windowSource, /setPointerCapture\(event\.pointerId\)/);
  assert.match(windowSource, /onLostPointerCapture=/);
  assert.match(windowSource, /addEventListener\("pointerup", onPointerEnd, true\)/);
  assert.match(windowSource, /addEventListener\("pointercancel", onPointerEnd, true\)/);
  assert.match(windowSource, /addEventListener\("blur", onBlur\)/);
  assert.match(windowSource, /startMirrorWindowDrag\(\)/);
  assert.match(windowSource, /endMirrorWindowDrag\(\)/);
});
