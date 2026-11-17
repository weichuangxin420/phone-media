/**
 * 「传输文字」的状态与请求控制。
 *
 * 网络请求全部由 Electron 主进程完成（明文 HTTP 接口），渲染层只调用
 * window.desktop.getText/sendText，不直接 fetch 外部域。
 * 请求开始时固定设备 key：切换设备后到达的旧响应只写回目标设备的草稿，
 * 不会写进当前设备的输入框（与 Tk 版 device_view_states.message_text 一致）。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { DEVICE_TEXT_MAX_MESSAGE_BYTES } from "../../shared/contract";
import type { DeviceInfo } from "../../shared/contract";

export type DeviceTextToastTone = "info" | "success" | "error";

export type DeviceTextPushToast = (text: string, tone?: DeviceTextToastTone) => void;

export interface DeviceTextController {
  /** 当前设备的输入框文案（未连接设备时为空）。 */
  value: string;
  /** 修改文案并写入当前设备草稿。 */
  changeValue(next: string): void;
  /** 是否有请求正在进行（输入框与发送/获取按钮在请求中禁用）。 */
  busy: boolean;
  /** 当前设备是否有真实设备 ID，可发起文字请求。 */
  canUse: boolean;
  /** 当前设备名，用于按钮提示与成功提示。 */
  deviceName: string | null;
  /** GET 文案；成功后主进程已写入系统剪贴板。 */
  fetchText(): void;
  /** POST 输入框文案；失败时保留输入内容。 */
  sendText(): void;
}

/** 去掉 Electron IPC 包装的前缀，保留主进程给出的中文提示。 */
function sanitizeDeviceTextError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const cleaned = raw
    .replace(/^Error invoking remote method '[^']*':\s*/u, "")
    .replace(/^Error:\s*/u, "")
    .trim();
  return cleaned.length > 0 ? cleaned : "操作失败，请重试。";
}

function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

function targetOf(device: DeviceInfo | null): { key: string; name: string } | null {
  if (!device || device.identifier.trim() === "") {
    return null;
  }
  return { key: device.key, name: device.name };
}

const NO_DEVICE_MESSAGE = "请先连接并选择手机。";
const BUSY_MESSAGE = "文字请求正在进行，请稍候。";

export function useDeviceText(
  activeDevice: DeviceInfo | null,
  pushToast: DeviceTextPushToast,
  apiOrigin: string,
): DeviceTextController {
  const [value, setValueState] = useState("");
  const [busy, setBusy] = useState(false);
  const draftsRef = useRef<Record<string, string>>({});
  const requestPendingRef = useRef(false);
  const deviceRef = useRef<DeviceInfo | null>(activeDevice);
  deviceRef.current = activeDevice;
  const activeKeyRef = useRef<string | null>(activeDevice?.key ?? null);
  activeKeyRef.current = activeDevice?.key ?? null;
  const valueRef = useRef(value);
  valueRef.current = value;

  /* 切换设备时载入该设备的草稿；没有设备时清空输入框。 */
  useEffect(() => {
    const key = activeDevice?.key ?? null;
    setValueState(key ? (draftsRef.current[key] ?? "") : "");
  }, [activeDevice?.key]);

  const changeValue = useCallback((next: string) => {
    setValueState(next);
    const key = activeKeyRef.current;
    if (key) {
      draftsRef.current[key] = next;
    }
  }, []);

  const fetchText = useCallback(() => {
    if (requestPendingRef.current) {
      pushToast(BUSY_MESSAGE, "info");
      return;
    }
    const target = targetOf(deviceRef.current);
    if (!target) {
      pushToast(NO_DEVICE_MESSAGE, "info");
      return;
    }
    requestPendingRef.current = true;
    setBusy(true);
    void window.desktop
      .getText({ deviceKey: target.key, apiOrigin })
      .then((result) => {
        const targetKey = result.deviceKey || target.key;
        draftsRef.current[targetKey] = result.text;
        if (activeKeyRef.current === targetKey) {
          setValueState(result.text);
        }
        pushToast(
          result.clipboardCopied
            ? "已获取并复制到剪贴板"
            : "文案已获取，但复制到剪贴板失败",
          result.clipboardCopied ? "success" : "info",
        );
      })
      .catch((error: unknown) => {
        pushToast(sanitizeDeviceTextError(error), "error");
      })
      .finally(() => {
        requestPendingRef.current = false;
        setBusy(false);
      });
  }, [pushToast, apiOrigin]);

  const sendText = useCallback(() => {
    if (requestPendingRef.current) {
      pushToast(BUSY_MESSAGE, "info");
      return;
    }
    const target = targetOf(deviceRef.current);
    if (!target) {
      pushToast(NO_DEVICE_MESSAGE, "info");
      return;
    }
    const message = valueRef.current;
    if (message.trim() === "") {
      pushToast("请输入要发送的文案。", "info");
      return;
    }
    if (utf8Bytes(message) > DEVICE_TEXT_MAX_MESSAGE_BYTES) {
      pushToast("文案超过 64 KB，未发送。", "error");
      return;
    }
    requestPendingRef.current = true;
    setBusy(true);
    void window.desktop
      .sendText({ deviceKey: target.key, message, apiOrigin })
      .then(() => {
        pushToast("已发送 " + target.name + " 的文字", "success");
      })
      .catch((error: unknown) => {
        pushToast(sanitizeDeviceTextError(error), "error");
      })
      .finally(() => {
        requestPendingRef.current = false;
        setBusy(false);
      });
  }, [pushToast, apiOrigin]);

  const canUse = targetOf(activeDevice) !== null;

  return {
    value,
    changeValue,
    busy,
    canUse,
    deviceName: activeDevice?.name ?? null,
    fetchText,
    sendText,
  };
}
