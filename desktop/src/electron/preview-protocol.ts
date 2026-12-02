/**
 * media-preview:// 自定义协议。
 *
 * 渲染层永远拿不到本地文件路径：主进程在 sidecar 返回预览结果后登记
 * token -> { 文件路径, MIME }，只把 media-preview://preview/<token> 暴露给页面。
 * 协议处理器按 token 精确查表，支持 Range 请求（视频拖动依赖 206 + Content-Range），
 * 未知/过期 token 一律 404，绝不接受 URL 里的任意路径。
 */
import { protocol } from "electron";
import { createReadStream, promises as fsPromises, type Stats } from "node:fs";
import path from "node:path";
import { Readable } from "node:stream";
import { PREVIEW_SCHEME, type MediaKind } from "../shared/contract";

const PREVIEW_HOST = "preview";
/** token 白名单：sidecar 使用 secrets.token_urlsafe(18)，只允许 URL 安全字符。 */
const PREVIEW_TOKEN_PATTERN = /^[A-Za-z0-9_-]{16,128}$/;
/** 与 sidecar 的 MAX_PREVIEWS=4 相比留一点余量，超出后淘汰最旧条目。 */
const MAX_PREVIEW_ENTRIES = 8;
const ALLOWED_MIME_TYPES: ReadonlySet<string> = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "video/mp4",
  "video/quicktime",
  "video/webm",
  "video/x-matroska",
]);

/** 判断字符串是否是合法的预览 token（渲染层与主进程共用同一白名单）。 */
export function isPreviewToken(value: unknown): value is string {
  return typeof value === "string" && PREVIEW_TOKEN_PATTERN.test(value);
}

export interface PreviewEntry {
  readonly token: string;
  readonly filePath: string;
  readonly mime: string;
  readonly kind: MediaKind;
}

/**
 * 必须在 app ready 之前调用，注册 media-preview 为特权协议。
 * standard + secure 让页面把它当作安全来源；stream 允许流式响应；
 * corsEnabled 让 fetch/img 在自定义协议下正常工作。
 */
export function registerPreviewScheme(): void {
  protocol.registerSchemesAsPrivileged([
    {
      scheme: PREVIEW_SCHEME,
      privileges: {
        standard: true,
        secure: true,
        supportFetchAPI: true,
        stream: true,
        corsEnabled: true,
      },
    },
  ]);
}

type ParsedRange = { readonly start: number; readonly end: number } | null | "invalid";

/** 解析单段 Range 头；无法识别或多段范围返回 "invalid"，缺省返回 null。 */
function parseRangeHeader(header: string | null, size: number): ParsedRange {
  if (header === null) return null;
  const value = header.trim();
  if (value.length === 0) return null;
  if (!value.startsWith("bytes=")) return "invalid";
  const spec = value.slice("bytes=".length).trim();
  if (spec.length === 0 || spec.includes(",")) return "invalid";
  const match = /^(\d*)-(\d*)$/.exec(spec);
  if (!match) return "invalid";
  const rawStart = match[1];
  const rawEnd = match[2];
  if (rawStart === "" && rawEnd === "") return "invalid";
  let start: number;
  let end: number;
  if (rawStart === "") {
    const suffixLength = Number(rawEnd);
    if (!Number.isFinite(suffixLength) || suffixLength <= 0) return "invalid";
    start = Math.max(0, size - suffixLength);
    end = size - 1;
  } else {
    start = Number(rawStart);
    if (!Number.isFinite(start) || start < 0) return "invalid";
    if (rawEnd === "") {
      end = size - 1;
    } else {
      end = Number(rawEnd);
      if (!Number.isFinite(end) || end < start) return "invalid";
    }
    if (start >= size) return "invalid";
    end = Math.min(end, size - 1);
  }
  return { start, end };
}

/** 把文件流包装成可传给 Response 的 Web 流，并在请求取消时销毁底层句柄。 */
function createFileStream(
  filePath: string,
  range: { readonly start: number; readonly end: number } | null,
  signal: AbortSignal,
): ReadableStream {
  const nodeStream =
    range === null ? createReadStream(filePath) : createReadStream(filePath, { start: range.start, end: range.end });
  const abort = (): void => {
    nodeStream.destroy();
  };
  if (signal.aborted) {
    abort();
  } else {
    signal.addEventListener("abort", abort, { once: true });
    nodeStream.once("close", () => signal.removeEventListener("abort", abort));
  }
  return Readable.toWeb(nodeStream) as unknown as ReadableStream;
}

function textResponse(status: number, message: string): Response {
  return new Response(message, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function notFoundResponse(): Response {
  return textResponse(404, "预览已释放或链接无效。");
}

/** 预览 token 注册表 + 协议处理器。 */
export class PreviewProtocol {
  private readonly entries = new Map<string, PreviewEntry>();
  private installed = false;

  /** 在 app ready 之后调用一次，挂载 media-preview 协议处理器。 */
  install(): void {
    if (this.installed) return;
    protocol.handle(PREVIEW_SCHEME, (request: Request) => this.handleRequest(request));
    this.installed = true;
  }

  /**
   * 登记一个预览令牌。只接受主进程内部从 sidecar 拿到的绝对路径；
   * 同时校验 token 白名单、MIME 白名单与文件是否存在。
   */
  async register(token: string, filePath: string, mime: string, kind: MediaKind): Promise<void> {
    if (!isPreviewToken(token)) throw new Error("预览令牌不合法，已拒绝。");
    if (!ALLOWED_MIME_TYPES.has(mime)) throw new Error("不支持的预览媒体类型。");
    if (!path.isAbsolute(filePath) || filePath.includes("\u0000")) {
      throw new Error("预览文件路径不合法，已拒绝。");
    }
    const resolvedPath = path.resolve(filePath);
    let stat: Stats | null = null;
    try {
      stat = await fsPromises.stat(resolvedPath);
    } catch {
      stat = null;
    }
    if (stat === null || !stat.isFile() || stat.size <= 0) {
      throw new Error("预览文件不可用，请重新打开媒体。");
    }
    if (!this.entries.has(token) && this.entries.size >= MAX_PREVIEW_ENTRIES) {
      const oldestToken = this.entries.keys().next().value;
      if (typeof oldestToken === "string") this.entries.delete(oldestToken);
    }
    this.entries.set(token, { token, filePath: resolvedPath, mime, kind });
  }

  get(token: string): PreviewEntry | undefined {
    return this.entries.get(token);
  }

  release(token: string): boolean {
    return this.entries.delete(token);
  }

  /** 当前登记的预览令牌数量（自检与诊断用，不暴露路径）。 */
  count(): number {
    return this.entries.size;
  }

  clear(): void {
    this.entries.clear();
  }

  private async handleRequest(request: Request): Promise<Response> {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return textResponse(405, "不支持的预览请求方法。");
    }
    let url: URL;
    try {
      url = new URL(request.url);
    } catch {
      return notFoundResponse();
    }
    if (url.host !== PREVIEW_HOST) return notFoundResponse();
    // token 必须是 pathname 的唯一一段；不做百分号解码，编码过的值直接拒绝。
    const token = url.pathname.replace(/^\/+/, "");
    if (!PREVIEW_TOKEN_PATTERN.test(token)) return notFoundResponse();
    const entry = this.entries.get(token);
    if (!entry) return notFoundResponse();

    let stat: Stats;
    try {
      stat = await fsPromises.stat(entry.filePath);
    } catch {
      this.entries.delete(token);
      return notFoundResponse();
    }
    if (!stat.isFile() || stat.size <= 0) {
      this.entries.delete(token);
      return notFoundResponse();
    }
    const fileSize = stat.size;
    const range = parseRangeHeader(request.headers.get("range"), fileSize);
    if (range === "invalid") {
      return new Response("请求的媒体范围无效。", {
        status: 416,
        headers: {
          "Content-Type": "text/plain; charset=utf-8",
          "Accept-Ranges": "bytes",
          "Content-Range": "bytes */" + String(fileSize),
        },
      });
    }
    const commonHeaders: Record<string, string> = {
      "Content-Type": entry.mime,
      "Accept-Ranges": "bytes",
      "Cache-Control": "no-store",
      "Content-Disposition": "inline",
      // 标注导出需要把预览图画进 canvas：没有 CORS 头会污染画布，toDataURL 直接抛错。
      // 协议只在主进程内的自定义 scheme 上使用，令牌是随机且一次性的，放开来源不会暴露额外文件。
      "Access-Control-Allow-Origin": "*",
    };
    if (range === null) {
      const body = request.method === "HEAD" ? null : createFileStream(entry.filePath, null, request.signal);
      return new Response(body, {
        status: 200,
        headers: { ...commonHeaders, "Content-Length": String(fileSize) },
      });
    }
    const contentLength = range.end - range.start + 1;
    const body = request.method === "HEAD" ? null : createFileStream(entry.filePath, range, request.signal);
    return new Response(body, {
      status: 206,
      headers: {
        ...commonHeaders,
        "Content-Range": "bytes " + String(range.start) + "-" + String(range.end) + "/" + String(fileSize),
        "Content-Length": String(contentLength),
      },
    });
  }
}
