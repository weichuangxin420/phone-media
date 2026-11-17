# 诊断日志上传接口协议

状态：**v1**（请求体 `schema: 1`）

对应客户端：Phone Media TypeScript 桌面端（Electron `0.1.0`，IPC 协议 9）

机器可读定义：[log-upload-api.schema.json](log-upload-api.schema.json)

本协议只约束「设置 → 上传诊断日志」使用的 HTTP 接口。客户端只在用户点击「上传日志」时调用它，不自动上传、不后台定时上传。

## 1. 端点

```text
POST {apiOrigin}/logs
```

- `apiOrigin` 是用户在设置页填写的后端域名，只允许 `http` / `https`、可带端口；客户端会把它归一化为 origin（例如输入 `https://example.com/msg` 也会归一化为 `https://example.com`），实际请求固定为 `{origin}/logs`。
- 路径固定为 `/logs`，不带查询串、不带 fragment。
- 只支持 `POST`；其他方法返回 `405`。
- 生产环境建议使用 HTTPS。客户端目前也接受 HTTP，便于本地联调。

## 2. 请求

### 2.1 请求头

客户端**显式设置**的请求头只有：

```http
Content-Type: application/json; charset=utf-8
Accept: application/json
```

`Content-Length` 由 Electron 网络栈自动生成；可能还会自动附加 `User-Agent`、`Accept-Encoding` 等标准头。请求体本身不压缩，也不使用 `multipart/form-data`。

**当前不带鉴权**：客户端不设置 `Authorization`，也不要求 Cookie。服务端不要依赖某个客户端身份头来识别用户。若必须鉴权，需要先扩展客户端（见 §10）。

### 2.2 请求体

UTF-8 编码的 JSON 对象，结构固定为：

```json
{
  "schema": 1,
  "meta": {
    "generatedAt": "2026-11-06T08:48:52.123Z",
    "appVersion": "0.1.0",
    "electronVersion": "45.0.0",
    "platform": "darwin",
    "arch": "arm64",
    "protocolVersion": 9,
    "activeDeviceKind": "android"
  },
  "logs": [
    {
      "name": "sidecar.log",
      "text": "2026-11-06 16:48:52 sidecar start protocol=8 …\n2026-11-06 16:48:53 devices changed …\n"
    },
    {
      "name": "connection.log",
      "text": "2026-11-06 16:48:52 sidecar start protocol=8 …\n2026-11-06 16:48:53 devices changed …\n"
    }
  ]
}
```

客户端使用 `JSON.stringify(payload, null, 2)` 生成请求体（两空格缩进），但服务端必须按 JSON 解析，不能依赖空白格式。

### 2.3 字段定义

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `schema` | integer | 是 | 请求体结构版本，当前固定为 `1`。不是 IPC `protocolVersion`。 |
| `meta` | object | 是 | 本次上传的环境快照。 |
| `meta.generatedAt` | string | 是 | 客户端生成时间，ISO 8601 / UTC，带毫秒和 `Z`。客户端时钟不保证准确，服务端应另记接收时间。 |
| `meta.appVersion` | string | 是 | Electron 应用版本，当前为 `0.1.0`；不是 Tk 主应用的 `0.7.0`。 |
| `meta.electronVersion` | string | 是 | Electron 版本，例如 `45.0.0`。 |
| `meta.platform` | string | 是 | `darwin` / `win32` / `linux`。 |
| `meta.arch` | string | 是 | 进程架构，例如 `arm64` / `x64`。 |
| `meta.protocolVersion` | integer | 是 | 桌面端 IPC 契约协议，当前为 `9`；仅作诊断参考。 |
| `meta.activeDeviceKind` | string \| null | 否 | 上传时当前设备的类型：`iphone` / `android` / `harmony` / `wpd` / `unsupported`；没有当前设备时省略或为 `null`。 |
| `logs` | array | 是 | 1–2 个日志文件。当前顺序固定为 `sidecar.log` 在前、`connection.log` 在后；服务端不要依赖顺序。 |
| `logs[].name` | string | 是 | 固定为 `sidecar.log` 或 `connection.log`。 |
| `logs[].text` | string | 是 | 已脱敏的 UTF-8 日志文本，保留原始换行 `\n`；可能以 `[日志仅保留最后 1 MB]\n` 开头。 |

`logs` 中至少有一项；如果两个日志文件都不存在或为空，客户端会在本地报错，不会发起请求。

### 2.4 大小与截断

- 单个日志文件最多读取 **1 MiB**（1,048,576 字节）；超过时只取文件末尾 1 MiB，并在 `text` 开头加一行 `[日志仅保留最后 1 MB]`。截断后仍可能从一个多字节字符中间开始，服务端应按普通文本处理。
- 整个请求体按 UTF-8 序列化后的字节数最多 **2 MiB**（2,097,152 字节）。超过时客户端本地报错「诊断日志超过 2 MB，请清理日志后重试。」，**不会发起请求**。
- 服务端仍应独立执行 2 MiB 请求体上限，不能只依赖客户端。

## 3. 响应

### 3.1 成功

客户端只检查 HTTP 状态码：**任意 2xx 都视为成功**，响应正文最多读取 4,096 字节后丢弃，不展示、不解析、不写日志。

推荐返回：

```http
HTTP/1.1 200 OK
Content-Type: application/json; charset=utf-8
Cache-Control: no-store

{"ok":true,"id":"log_01JABCDEF"}
```

也接受 `204 No Content`（本机联调后端已用 204 验证）。响应体不要超过 4 KiB，不需要返回上传内容。

### 3.2 失败

非 2xx 视为失败。客户端会丢弃响应正文，只把状态码展示给用户：

```text
日志后端返回 HTTP 500，请稍后重试。
```

服务端错误正文不会进入界面或日志，因此可以返回简洁的 JSON 错误，但不要依赖它被用户看到。

### 3.3 状态码约定

| 状态码 | 含义 | 客户端行为 |
| --- | --- | --- |
| `200` / `201` / `202` / `204` | 已接收 | 显示「已上传 X 诊断日志」 |
| `400` | JSON 格式错误 | 显示「日志后端返回 HTTP 400」，不重试 |
| `413` | 请求体超过 2 MiB | 显示「日志后端返回 HTTP 413」，不重试 |
| `415` | `Content-Type` 或 `schema` 不支持 | 显示「日志后端返回 HTTP 415」，不重试 |
| `422` | 字段校验失败 | 显示「日志后端返回 HTTP 422」，不重试 |
| `429` | 频率限制 | 显示「日志后端返回 HTTP 429」，用户可手动重试 |
| `500` / `502` / `503` | 服务端错误 | 显示对应状态码，用户可手动重试 |
| `3xx` | 重定向 | 不要使用；Electron 网络栈可能跟随重定向，最终 2xx 会被当成成功 |

### 3.4 网络错误与超时

- 连接失败、DNS 失败、TLS 失败等：客户端显示「无法连接日志后端，请检查域名和网络后重试。」
- 超过 **30 秒**：客户端中止请求，显示「日志上传超时（30 秒）。」
- 客户端**不自动重试**；同一时刻只允许一个上传，重复点击会提示「日志正在上传，请稍候。」

## 4. 服务端处理要求

1. 只接受 `POST /logs`，校验 `Content-Type` 为 `application/json`（允许带 `charset=utf-8`）。
2. 读取请求体时强制 2 MiB 上限；超限返回 `413`，不要继续读入内存。
3. 按 UTF-8 解析 JSON；解析失败返回 `400`。`schema` 不等于 `1` 时返回 `415`。
4. 校验 `meta` 是对象、`logs` 是 1–2 项数组、每项 `name` 和 `text` 是非空字符串；失败返回 `422`。
5. 在返回 2xx 前把数据落到持久存储或可靠队列；不要把「已接收」建立在内存里尚未落盘的数据上。
6. 建议服务端生成上传 ID 并记录服务端接收时间；客户端不发送幂等键，重复点击可能产生重复记录。
7. 响应保持简短（≤4 KiB），不要返回日志内容、设备标识或内部堆栈。
8. 设置 `Cache-Control: no-store`；不要用 3xx 做登录跳转或业务跳转。
9. 不需要为 Electron 主进程配置 CORS；如果服务前置了浏览器页面，再按需配置。
10. 服务端应允许 `logs` 中出现 `[已隐藏]`、`[日志仅保留最后 1 MB]` 等占位文本，不要把它们当作错误。

## 5. 隐私与脱敏

客户端在上传前会做**尽力而为**的脱敏：

- 当前设备列表里的设备 key、identifier、name，以及当前媒体列表里的文件名，整串替换为 `[已隐藏]`；
- 形如 `00008150-000648420EC0401C` 的 UDID（8 位十六进制 + `-` + 16 位以上十六进制）替换为 `[已隐藏]`；
- 40 位以上连续十六进制 ID 替换为 `[已隐藏]`；
- 带图片/视频扩展名的 token（`.jpg`、`.heic`、`.mp4`、`.mov` 等）替换为 `[已隐藏]`。

这不能保证日志中不存在其他敏感信息：日志仍可能包含本机路径、用户名、软件版本、网络错误文本等。服务端必须按敏感运维数据保护：限制访问、加密存储/传输、设定保留期，不要把上传内容再转发到第三方。客户端不读取、不上传媒体文件本身。

## 6. 超时、并发与重试

| 项目 | 客户端实现 |
| --- | --- |
| 超时 | 30,000 ms，AbortController 中止 |
| 重试 | 不自动重试 |
| 并发 | 同一时刻最多一个上传请求 |
| 频率 | 仅用户手动触发，无定时任务 |
| 成功判定 | 任意 2xx |
| 响应正文 | 最多读 4,096 字节后丢弃 |

服务端可以返回 `429` 并附 `Retry-After`，但客户端目前不会自动遵守；用户需要自行等待后重试。

## 7. 请求示例

```bash
curl -sS -X POST "https://example.com/logs" \\
  -H 'Content-Type: application/json; charset=utf-8' \\
  -H 'Accept: application/json' \\
  --data-binary @diagnostic-upload.json
```

成功响应示例：

```json
{"ok":true,"id":"log_01JABCDEF"}
```

## 8. 参考实现（伪代码）

```python
MAX_BODY = 2 * 1024 * 1024

def handle_logs(request):
    raw = request.body
    if len(raw) > MAX_BODY:
        return 413
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400
    if data.get("schema") != 1:
        return 415
    meta = data.get("meta")
    logs = data.get("logs")
    if not isinstance(meta, dict) or not isinstance(logs, list) or not 1 <= len(logs) <= 2:
        return 422
    for item in logs:
        if item.get("name") not in ("sidecar.log", "connection.log"):
            return 422
        if not isinstance(item.get("text"), str):
            return 422
    upload_id = store_upload(meta, logs, received_at=now_utc())
    return 200, {"ok": True, "id": upload_id}
```

## 9. 兼容性

- `schema: 1` 是当前唯一支持的请求体版本。服务端遇到未知 `schema` 应返回 `415`，不要猜测解析。
- 同一 `schema` 内新增字段属于兼容变更：服务端应忽略不认识的字段，不要因为多一个字段就拒绝整个请求。
- 客户端不读取响应体，因此响应字段可以自由扩展；新增字段不会影响旧客户端。
- 路径 `/logs` 本身没有版本号；如果未来需要不兼容变更，优先通过 `schema` 升级和新的服务端路由策略处理。

## 10. 已知限制与后续扩展

- **没有鉴权**：当前协议没有 token、签名或客户端证书。若后端暴露在公网，必须自行加网关鉴权、IP allowlist、速率限制和请求体上限；客户端若要携带 token，需要新增设置项与请求头，属于协议升级。
- **没有幂等键**：重复上传会产生多条记录，服务端应按每次 POST 新建记录。
- **重定向**：不建议使用；客户端可能跟随重定向，最终 2xx 会被误判为成功。
- **压缩**：请求体不压缩；如未来需要压缩，应新增请求头并用 `schema` 或新路径区分，避免旧服务端把压缩字节当 JSON。
- **诊断信息有限**：`meta.activeDeviceKind` 只表示设备类型，不包含设备 ID；客户端不会上传媒体内容或文件名。
