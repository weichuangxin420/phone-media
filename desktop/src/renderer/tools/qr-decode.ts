/**
 * 二维码离线解码：jsQR 1.4.0（Apache-2.0）在本机 canvas 像素上识别。
 * 不读取文件、不发网络请求、不写日志；图片必须来自主进程剪贴板 IPC 的 PNG data URL。
 */
import { fitQrDecodeSize } from "../../shared/qr-tool";

/** 解码失败时只带中文提示，调用方可直接展示，不会带出文件路径。 */
export class QrDecodeError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "QrDecodeError";
  }
}

function loadImage(dataUrl: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new QrDecodeError("图片无法读取，请重新复制图片后再试。"));
    image.src = dataUrl;
  });
}

/**
 * 把图片画到有像素上限的 canvas，再交给 jsQR。
 * 返回 null 表示没有识别到二维码（不是错误）；加载/画布失败抛 QrDecodeError。
 */
export async function decodeQrFromDataUrl(dataUrl: string): Promise<string | null> {
  const image = await loadImage(dataUrl);
  const size = fitQrDecodeSize(image.naturalWidth, image.naturalHeight);
  if (size === null) {
    throw new QrDecodeError("图片尺寸超出限制，请先缩小图片后再试。");
  }
  const canvas = document.createElement("canvas");
  canvas.width = size.width;
  canvas.height = size.height;
  try {
    const context = canvas.getContext("2d", { willReadFrequently: true });
    if (context === null) throw new QrDecodeError("无法创建画布，请重试。");
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
    context.drawImage(image, 0, 0, size.width, size.height);
    const pixels = context.getImageData(0, 0, size.width, size.height);
    /* jsQR 只在真正解析时才加载（Vite 代码分割），不拖慢主界面首屏。 */
    const { default: jsQR } = await import("jsqr");
    const decoded = jsQR(pixels.data, size.width, size.height, { inversionAttempts: "attemptBoth" });
    if (decoded === null) return null;
    return decoded.data.length > 0 ? decoded.data : null;
  } finally {
    /* 及时释放 canvas 后备内存，避免连续粘贴多张大图时累积。 */
    canvas.width = 0;
    canvas.height = 0;
  }
}
