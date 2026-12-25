/**
 * F3 截图与投屏截屏的提示文案（纯函数，便于单测）。
 *
 * 主进程在写电脑剪贴板成功后，若开启存入相册还会带回 gallery 状态；
 * 失败时文案必须同时说明剪贴板已成功与相册失败原因，不能只报「成功」。
 */
import type { CaptureScreenResult } from "../shared/contract.ts";

export type CaptureFeedbackTone = "success" | "error";

export interface CaptureFeedback {
  message: string;
  tone: CaptureFeedbackTone;
}

export const CAPTURE_COPIED_MESSAGE = "屏幕截图已复制到剪贴板。";
export const CAPTURE_GALLERY_SAVED_MESSAGE = "屏幕截图已复制到剪贴板，并已存入手机相册。";
export const CAPTURE_GALLERY_UNSUPPORTED_IPHONE_MESSAGE = "iPhone 不支持写入手机相册。";
export const CAPTURE_GALLERY_UNSUPPORTED_DEVICE_MESSAGE = "当前设备不支持将截图保存到手机相册。";
export const CAPTURE_GALLERY_FALLBACK_ERROR_MESSAGE = "保存到手机相册失败，请稍后重试。";

/** 把主进程截图结果转成 toast 文案；gallery 省略表示未请求存入相册。 */
export function captureScreenFeedback(result: CaptureScreenResult): CaptureFeedback {
  if (!result.ok) {
    return { message: "截图失败，请重试。", tone: "error" };
  }
  if (result.gallery === undefined) {
    return { message: CAPTURE_COPIED_MESSAGE, tone: "success" };
  }
  if (result.gallery.saved) {
    return { message: CAPTURE_GALLERY_SAVED_MESSAGE, tone: "success" };
  }
  const detail = (result.gallery.error ?? "").trim() || CAPTURE_GALLERY_FALLBACK_ERROR_MESSAGE;
  return {
    message: "屏幕截图已复制到剪贴板，但未能存入手机相册：" + detail,
    tone: "error",
  };
}

/** 只需提示「剪贴板成功但此设备不能写相册」时的统一结果。 */
export function captureGalleryUnsupported(error: string): CaptureScreenResult {
  return { ok: true, gallery: { saved: false, error } };
}
