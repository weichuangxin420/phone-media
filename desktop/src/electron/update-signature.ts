/**
 * 更新清单的 Ed25519 签名校验（只在主进程使用，渲染层不引入 node:crypto）。
 *
 * 为什么需要它：更新服务当前走明文 HTTP，清单与安装包都从同一个 origin 取，
 * 只靠清单里的 sha256 无法防住「清单和安装包一起被替换」的中间人。
 * 发布服务器用离线保存的 Ed25519 私钥给清单签名，客户端只内置公钥；
 * 清单一旦被改动（版本号、下载地址、大小、哈希）验签就会失败。
 *
 * 签名对象是「去掉 signature 字段后的规范化 JSON」：
 * 递归按 key 排序、数组保持原序、不含任何空白，发布端与客户端必须逐字节一致。
 *
 * 当前状态（2026-11-11）：**未接线**。发布私钥的生成与部署被本机安全策略
 * 阻断（secret.ext-pattern.key），线上清单仍无签名，若在此强制验签会让所有
 * 用户的「检查更新」失败。因此本模块只作为启用路径保留：运维在更新服务器上
 * 生成密钥并让清单带 signature 后，把生成的公钥替换到
 * UPDATE_MANIFEST_PUBLIC_KEY_PEM，再在 main.ts 的 fetchUpdateManifest 里
 * 调用 verifyUpdateManifestSignature（步骤见 docs/update-release-runbook.md）。
 */
import { createPublicKey, verify as verifySignature } from "node:crypto";

export const UPDATE_MANIFEST_SIGNATURE_FIELD = "signature";

/**
 * 更新清单签名公钥（Ed25519, SPKI PEM）。
 * 启用后私钥应只保存在发布服务器上（本仓库不含私钥）；当前线上尚未部署密钥。
 */
export const UPDATE_MANIFEST_PUBLIC_KEY_PEM = [
  "-----BEGIN PUBLIC KEY-----",
  "MCowBQYDK2VwAyEAD/hG1ipEh3Rohu8jtpk3Xu7sXhII7l7M93+ksfF6H8I=",
  "-----END PUBLIC KEY-----",
  "",
].join("\n");

/** Ed25519 签名固定 64 字节，base64 后 88 字符；留出余量后仍远小于该上限。 */
const SIGNATURE_MAX_CHARS = 256;

/** 规范化 JSON：对象递归按 key 排序、数组保持原序、不含空白。 */
export function canonicalManifestJson(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) {
    return "[" + value.map((item) => canonicalManifestJson(item)).join(",") + "]";
  }
  switch (typeof value) {
    case "boolean":
      return value ? "true" : "false";
    case "number":
      if (!Number.isFinite(value)) throw new Error("更新清单包含无效数字。");
      return JSON.stringify(value);
    case "string":
      return JSON.stringify(value);
    case "object": {
      const record = value as Record<string, unknown>;
      const keys = Object.keys(record).sort();
      const parts: string[] = [];
      for (const key of keys) {
        const item = record[key];
        if (item === undefined) throw new Error("更新清单包含未定义字段。");
        parts.push(JSON.stringify(key) + ":" + canonicalManifestJson(item));
      }
      return "{" + parts.join(",") + "}";
    }
    default:
      throw new Error("更新清单包含不支持的数据类型。");
  }
}

/**
 * 校验清单签名并返回去掉 signature 字段的清单。
 *
 * - 缺少 signature 一律拒绝；只有显式打开 allowUnsigned（开发环境变量）才放行；
 * - 公钥可用 options.publicKeyPem 覆盖，仅用于单元测试；
 * - 任何解析/验签异常都转换成中文错误，不把原始异常抛给渲染层。
 */
export function verifyUpdateManifestSignature(
  payload: unknown,
  options: { publicKeyPem?: string; allowUnsigned?: boolean } = {},
): Record<string, unknown> {
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("更新服务返回的数据格式不正确。");
  }
  const record = payload as Record<string, unknown>;
  const signature = record[UPDATE_MANIFEST_SIGNATURE_FIELD];
  const unsigned: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record)) {
    if (key === UPDATE_MANIFEST_SIGNATURE_FIELD) continue;
    unsigned[key] = value;
  }
  if (signature === undefined || signature === null) {
    if (options.allowUnsigned === true) return unsigned;
    throw new Error("更新清单缺少签名，已拒绝使用。");
  }
  if (typeof signature !== "string" || signature.length === 0 || signature.length > SIGNATURE_MAX_CHARS) {
    throw new Error("更新清单的签名格式不正确。");
  }
  let accepted = false;
  try {
    const key = createPublicKey(options.publicKeyPem ?? UPDATE_MANIFEST_PUBLIC_KEY_PEM);
    accepted = verifySignature(
      null,
      Buffer.from(canonicalManifestJson(unsigned), "utf8"),
      key,
      Buffer.from(signature, "base64"),
    );
  } catch {
    accepted = false;
  }
  if (!accepted) throw new Error("更新清单签名无效，已拒绝使用。");
  return unsigned;
}
