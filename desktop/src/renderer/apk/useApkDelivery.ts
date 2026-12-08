/**
 * APK 拖放/系统“打开方式”安装：覆盖提示、安装中状态与 onApkEvent 结果更新。
 *
 * 只有当前选中设备是可用 Android（kind=android 且有真实设备 ID）时才接受；
 * 主进程会再校验一次路径/.apk/PK 头和当前设备，这里只负责交互与中文反馈。
 * 安装目标在 drop 时固定，安装期间切换设备不会改变目标（与 Tk 版一致）。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { DragEvent as ReactDragEvent } from "react";
import type { ApkInstallEvent, DeviceInfo } from "../../shared/contract";
import { decideApkOpen } from "./apkOpen";

export type ApkToastTone = "info" | "success" | "error";

export type ApkPushToast = (text: string, tone?: ApkToastTone) => void;

export interface ApkInstallView {
  /** 安装目标设备名（drop 时固定）。 */
  deviceName: string;
}

export interface ApkDropHandlers {
  onDragEnter: (event: ReactDragEvent<HTMLDivElement>) => void;
  onDragOver: (event: ReactDragEvent<HTMLDivElement>) => void;
  onDragLeave: (event: ReactDragEvent<HTMLDivElement>) => void;
  onDrop: (event: ReactDragEvent<HTMLDivElement>) => void;
}

export interface ApkDeliveryController {
  /** 当前是否有文件正拖在窗口上（仅 Android 且空闲时显示覆盖层）。 */
  dragActive: boolean;
  /** 覆盖层是否可见：Android 可用且不在安装中。 */
  dragHintVisible: boolean;
  /** 覆盖层显示的设备名（当前选中 Android）。 */
  dragDeviceName: string | null;
  /** 安装中状态；null 表示空闲。 */
  install: ApkInstallView | null;
  /** 挂到主容器（.app-shell）的拖放处理器。 */
  dropHandlers: ApkDropHandlers;
}

interface ApkTarget {
  key: string;
  name: string;
}

interface PendingInstall {
  deviceKey: string;
  deviceName: string;
}

const SUPPORTED_MESSAGE = "当前设备不支持安装 Android APK。";
const BUSY_MESSAGE = "已有 APK 正在安装，请稍候。";
const MULTIPLE_MESSAGE = "一次只能安装一个 APK 安装包。";
const NOT_APK_MESSAGE = "请拖入 .apk 安装包。";
const PATH_MESSAGE = "无法读取拖入的 APK 文件路径。";
/* 主进程若丢失安装终态事件，界面不能永久停在「安装中」；超时后落失败态并允许重试。 */
const APK_RESULT_TIMEOUT_MS = 180000;

/** 去掉 Electron IPC 包装，保留主进程给出的中文错误；end 为空时给兜底文案。 */
function sanitizeApkError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return cleaned.length > 0 ? cleaned : "安装 APK 失败，请重试。";
}

/** 只有真实可用的 Android 才接受 APK；iPhone/HarmonyOS/无设备/缺 ID 都不接受。 */
function apkTargetOf(device: DeviceInfo | null): ApkTarget | null {
  if (!device || device.kind !== "android") {
    return null;
  }
  if (device.identifier.trim().length === 0) {
    return null;
  }
  return { key: device.key, name: device.name };
}

function hasDraggedFiles(event: ReactDragEvent<HTMLDivElement>): boolean {
  const types = event.dataTransfer?.types;
  if (!types) {
    return false;
  }
  for (let index = 0; index < types.length; index += 1) {
    if (types[index] === "Files") {
      return true;
    }
  }
  return false;
}

export function useApkDelivery(
  activeDevice: DeviceInfo | null,
  pushToast: ApkPushToast,
  deviceListReady: boolean,
): ApkDeliveryController {
  const [dragActive, setDragActive] = useState(false);
  const [install, setInstall] = useState<ApkInstallView | null>(null);
  const dragDepthRef = useRef(0);
  const pendingRef = useRef<PendingInstall | null>(null);
  const switchNotifiedRef = useRef(false);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const deviceRef = useRef<DeviceInfo | null>(activeDevice);
  deviceRef.current = activeDevice;
  const activeKeyRef = useRef<string | null>(activeDevice?.key ?? null);
  activeKeyRef.current = activeDevice?.key ?? null;
  const deviceListReadyRef = useRef(deviceListReady);
  deviceListReadyRef.current = deviceListReady;
  /* 系统“打开方式”交来的 APK：设备列表未就绪时暂存，ready 后按当前选中设备安装。 */
  const pendingOpenPathRef = useRef<string | null>(null);
  const openStartedAtRef = useRef(0);
  const openPollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const attemptOpenRef = useRef<() => void>(() => undefined);

  /** 安装终态或启动失败时清理超时计时器，避免残留定时器误报超时。 */
  const clearResultTimeout = useCallback(() => {
    if (timeoutRef.current !== null) {
      clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
  }, []);

  const resetInstall = useCallback(() => {
    clearResultTimeout();
    pendingRef.current = null;
    switchNotifiedRef.current = false;
    setInstall(null);
  }, [clearResultTimeout]);

  /* 主进程推送安装状态；installing 可能早于 installApk promise resolve。 */
  useEffect(() => {
    const unsubscribe = window.desktop.onApkEvent((event: ApkInstallEvent) => {
      if (event.status === "installing") {
        const pending = pendingRef.current;
        if (pending !== null) {
          setInstall({ deviceName: pending.deviceName });
        }
        return;
      }
      clearResultTimeout();
      const pending = pendingRef.current;
      pendingRef.current = null;
      switchNotifiedRef.current = false;
      setInstall(null);
      if (event.status === "succeeded") {
        pushToast(
          pending !== null ? "APK 已安装到 " + pending.deviceName + "。" : "APK 安装完成。",
          "success",
        );
      } else {
        pushToast(event.error ?? "APK 安装失败。", "error");
      }
    });
    return unsubscribe;
  }, [pushToast, clearResultTimeout]);

  /* 卸载时清掉计时器，避免在已卸载组件上更新状态。 */
  useEffect(() => () => clearResultTimeout(), [clearResultTimeout]);

  /* 拖放期间阻止 Electron 把文件当作导航目标打开（app-shell 之外也兜底）。 */
  useEffect(() => {
    const preventFileDrop = (event: DragEvent): void => {
      if (event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files")) {
        event.preventDefault();
      }
    };
    window.addEventListener("dragover", preventFileDrop);
    window.addEventListener("drop", preventFileDrop);
    return () => {
      window.removeEventListener("dragover", preventFileDrop);
      window.removeEventListener("drop", preventFileDrop);
    };
  }, []);

  /* 安装期间切换设备：目标已经固定，提示一次并继续等待结果。 */
  useEffect(() => {
    const pending = pendingRef.current;
    if (pending === null || switchNotifiedRef.current) {
      return;
    }
    if (activeDevice?.key !== pending.deviceKey) {
      switchNotifiedRef.current = true;
      pushToast(
        "安装目标已固定为 " + pending.deviceName + "，完成后会提示安装结果。",
        "info",
      );
    }
  }, [activeDevice?.key, pushToast]);

  const startInstall = useCallback(
    (target: ApkTarget, filePath: string) => {
      pendingRef.current = { deviceKey: target.key, deviceName: target.name };
      switchNotifiedRef.current = false;
      setInstall({ deviceName: target.name });
      clearResultTimeout();
      /* 终态事件可能丢失；超时后主动结束等待并提示重试，而不是永久「安装中」。 */
      timeoutRef.current = setTimeout(() => {
        timeoutRef.current = null;
        if (pendingRef.current === null) {
          return;
        }
        pendingRef.current = null;
        switchNotifiedRef.current = false;
        setInstall(null);
        pushToast("安装结果未返回，已停止等待；请重新拖入 APK 重试。", "error");
      }, APK_RESULT_TIMEOUT_MS);
      void window.desktop
        .installApk({ deviceKey: target.key, path: filePath })
        .then((result) => {
          if (result.started) {
            return;
          }
          resetInstall();
          pushToast("启动 APK 安装失败，请重试。", "error");
        })
        .catch((error: unknown) => {
          resetInstall();
          pushToast(sanitizeApkError(error), "error");
        });
    },
    [pushToast, resetInstall, clearResultTimeout],
  );

  const clearOpenPoll = useCallback(() => {
    if (openPollTimerRef.current !== null) {
      window.clearInterval(openPollTimerRef.current);
      openPollTimerRef.current = null;
    }
  }, []);

  const clearOpenRequest = useCallback(() => {
    pendingOpenPathRef.current = null;
    clearOpenPoll();
  }, [clearOpenPoll]);

  /**
   * 尝试消费“打开方式”请求：目标 Android 可用就复用拖放安装流程；
   * 设备列表还没回来就每 250 ms 复查一次，避免冷启动时把请求误判成不支持。
   */
  const attemptOpenInstall = useCallback(() => {
    const filePath = pendingOpenPathRef.current;
    if (filePath === null) {
      return;
    }
    if (pendingRef.current !== null) {
      pendingOpenPathRef.current = null;
      clearOpenPoll();
      pushToast(BUSY_MESSAGE, "info");
      return;
    }
    const decision = decideApkOpen(
      deviceRef.current,
      deviceListReadyRef.current,
      Date.now() - openStartedAtRef.current,
    );
    if (decision.action === "wait") {
      if (openPollTimerRef.current === null) {
        openPollTimerRef.current = window.setInterval(() => attemptOpenRef.current(), 250);
      }
      return;
    }
    pendingOpenPathRef.current = null;
    clearOpenPoll();
    if (decision.action === "reject") {
      pushToast(decision.message, "error");
      return;
    }
    const target = apkTargetOf(deviceRef.current);
    if (target === null) {
      pushToast(SUPPORTED_MESSAGE, "error");
      return;
    }
    startInstall(target, filePath);
  }, [clearOpenPoll, pushToast, startInstall]);
  attemptOpenRef.current = attemptOpenInstall;

  /* 主进程把系统“打开方式”请求转发进来；错误文案由主进程校验后提供。 */
  useEffect(() => {
    const unsubscribe = window.desktop.onApkOpenRequest((request) => {
      if (request.error !== null && request.error.length > 0) {
        clearOpenRequest();
        pushToast(request.error, "error");
        return;
      }
      if (request.path.length === 0) {
        return;
      }
      pendingOpenPathRef.current = request.path;
      openStartedAtRef.current = Date.now();
      if (pendingRef.current !== null) {
        pendingOpenPathRef.current = null;
        pushToast(BUSY_MESSAGE, "info");
        return;
      }
      attemptOpenRef.current();
    });
    return unsubscribe;
  }, [clearOpenRequest, pushToast]);

  /* 卸载时清掉“打开方式”轮询，避免在已卸载组件上更新状态。 */
  useEffect(() => () => clearOpenPoll(), [clearOpenPoll]);

  const handleDragEnter = useCallback(
    (event: ReactDragEvent<HTMLDivElement>) => {
      if (!hasDraggedFiles(event)) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      dragDepthRef.current += 1;
      if (dragDepthRef.current === 1) {
        setDragActive(true);
      }
    },
    [],
  );

  const handleDragOver = useCallback((event: ReactDragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(event)) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const allowed = apkTargetOf(deviceRef.current) !== null && pendingRef.current === null;
    if (event.dataTransfer) {
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
    }
  }, []);

  const handleDragLeave = useCallback((event: ReactDragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(event)) {
      return;
    }
    if (dragDepthRef.current > 0) {
      dragDepthRef.current -= 1;
    }
    if (dragDepthRef.current === 0) {
      setDragActive(false);
    }
  }, []);

  const handleDrop = useCallback(
    (event: ReactDragEvent<HTMLDivElement>) => {
      if (!hasDraggedFiles(event)) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      dragDepthRef.current = 0;
      setDragActive(false);
      const files = Array.from(event.dataTransfer?.files ?? []);
      if (files.length === 0) {
        return;
      }
      if (pendingRef.current !== null) {
        pushToast(BUSY_MESSAGE, "info");
        return;
      }
      const target = apkTargetOf(deviceRef.current);
      if (target === null) {
        pushToast(SUPPORTED_MESSAGE, "info");
        return;
      }
      if (files.length > 1) {
        pushToast(MULTIPLE_MESSAGE, "info");
        return;
      }
      const file = files[0];
      if (!file.name.toLowerCase().endsWith(".apk")) {
        pushToast(NOT_APK_MESSAGE, "info");
        return;
      }
      let filePath = "";
      try {
        filePath = window.desktop.getDroppedFilePath(file);
      } catch {
        filePath = "";
      }
      if (filePath.length === 0) {
        pushToast(PATH_MESSAGE, "error");
        return;
      }
      startInstall(target, filePath);
    },
    [pushToast, startInstall],
  );

  const target = apkTargetOf(activeDevice);
  return {
    dragActive,
    dragHintVisible: dragActive && target !== null && install === null,
    dragDeviceName: target?.name ?? null,
    install,
    dropHandlers: {
      onDragEnter: handleDragEnter,
      onDragOver: handleDragOver,
      onDragLeave: handleDragLeave,
      onDrop: handleDrop,
    },
  };
}
