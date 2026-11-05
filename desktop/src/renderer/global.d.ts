import type { DesktopBridge, RendererState } from "../shared/contract";

declare global {
  interface Window {
    /** preload 暴露的真实桥接，禁止在渲染层伪造或覆盖。 */
    desktop: DesktopBridge;
    /** Electron --self-check 读取的渲染层状态。 */
    __PMD_STATE__?: RendererState;
  }
}

export {};
