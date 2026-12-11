/** 旧配置只授权 Android；扩大设备范围必须重新开启并换令牌。 */
export const MCP_CONSENT_SCOPE = "android-and-iphone";

/** MCP 授权由主进程管理；iPhone 的本地输入开关还可以收紧当前会话。 */
export interface McpState {
  supported: boolean;
  enabled: boolean;
  phase: "off" | "starting" | "on" | "stopping" | "error";
  busy: boolean;
  url: string | null;
  error: string | null;
}

export interface McpScreenshotMetadata {
  captureId: string;
  width: number;
  height: number;
  rotation: number;
  capturedAt: string;
  expiresInMs: number;
}

export interface McpScreenshot extends McpScreenshotMetadata {
  data: string;
}

/** phone_ocr 的模式：accurate 为默认，fast 适合低延迟但准确率较低。 */
export type McpOcrMode = "accurate" | "fast";

/** 像素框使用截图左上角原点；normalized 为 0..1 的同方向框。 */
export interface McpOcrBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface McpOcrItem {
  text: string;
  confidence: number;
  box: McpOcrBox;
  normalized: McpOcrBox;
}

export interface McpOcrResult extends McpScreenshotMetadata {
  items: McpOcrItem[];
  elapsedMs: number;
}

export interface McpInteraction {
  captureId: string;
  action: "tap" | "long_press" | "swipe" | "drag";
  x: number;
  y: number;
  endX?: number;
  endY?: number;
  durationMs?: number;
}

export interface McpInteractionResult {
  completed: true;
  captureId: string;
  action: McpInteraction["action"];
  verification: string;
}
