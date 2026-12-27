# Phone Media 桌面端更新接口与后端需求

> 文档版本：1.0（2026-11-09）
>
> 客户端：Phone Media TypeScript 桌面端（Electron 45）
>
> 当前桌面端版本：`0.1.0`
>
> 本文档绝对路径：`/Volumes/ExtSSD/dev/CodeHome/iphone-media-desktop/desktop/docs/update-api.md`
>
> 交付对象：负责后端与发布产物的 agent；实现前端联调所需的最小接口。

## 1. 目标与范围

桌面端需要一个「检查更新 → 下载 → 校验 → 自动覆盖安装」的闭环。后端负责两件事：

1. 提供更新清单接口，告诉客户端**当前平台/架构可用的最新稳定版本**和安装包元数据。
2. 托管安装包文件（或提供可公开下载的绝对 URL），并保证清单中的 `size`、`sha256` 与文件一致。

本期明确不做：

- 不做静默自动下载/自动替换（启动后仅静默检查一次并弹窗提示，只在用户点击「立即更新」或设置页「下载并安装」后才下载并覆盖安装）、不做强制升级、不做增量/差分更新。
- `--self-check` 自检模式与非 macOS/Windows 平台跳过启动自动检查；「跳过此版本」仅保存在本机 `localStorage`（`phone-media.update-prompt.v1`），不会阻止更高版本再次提醒，也不影响设置页手动检查。
- 不做账号体系、不做设备绑定、不接收设备 ID 或媒体信息。
- 不做预发布通道；只支持 `stable`。
- 下载完成后默认自动覆盖安装；自动安装无法启动时才回退为调用系统打开安装包。

## 2. 客户端身份与请求来源

客户端在检查时只知道以下信息：

| 字段 | 取值 | 说明 |
| --- | --- | --- |
| `platform` | `macos` 或 `windows` | 由 Electron 的 `process.platform` 映射；不支持 Linux。 |
| `arch` | `arm64` 或 `x64` | 由 `process.arch` 映射。 |
| `currentVersion` | `X.Y.Z` | 来自 `app.getVersion()`，当前为 `0.1.0`。 |
| `channel` | `stable` | 固定值。 |

请求由 Electron 主进程发出，**不经过浏览器页面，不需要 CORS**。更新接口与「传输文字」共用设置页里的后端域名（默认 `http://hanshousang-hss.test.net`）；用户在设置页改域名时，更新请求也会跟着改。

生产环境必须使用 HTTPS。当前默认域名是明文 HTTP，仅适合内网联调；明文 HTTP 下 SHA-256 只能说明文件没被截断/损坏，不能证明来源可信。

## 3. 接口一：读取最新版本清单

### 3.1 请求

```http
GET /update/desktop/latest?platform=macos&arch=arm64&currentVersion=0.1.0&channel=stable HTTP/1.1
Accept: application/json
User-Agent: PhoneMedia/0.1.0
```

查询参数：

| 参数 | 必填 | 取值 | 说明 |
| --- | --- | --- | --- |
| `platform` | 是 | `macos` / `windows` | 其他值返回 400。 |
| `arch` | 是 | `arm64` / `x64` | 其他值返回 400。 |
| `currentVersion` | 是 | `X.Y.Z` | 只能是三个非负整数，禁止前导零、`v` 前缀、预发布后缀。非法返回 400。 |
| `channel` | 是 | `stable` | 其他值返回 400。 |

客户端只使用 `GET`，不会发送 Cookie、Authorization 或设备标识。后端可以按 IP 做基础限流，但不要把限流错误伪装成 200。

### 3.2 成功响应

状态码 `200`，`Content-Type: application/json; charset=utf-8`，`Cache-Control: no-store`。

有可用新版本时：

```json
{
  "schema": 1,
  "channel": "stable",
  "latestVersion": "0.2.0",
  "publishedAt": "2026-11-10T08:00:00Z",
  "releaseNotes": "修复设备切换后的媒体列表刷新问题。\n新增更新检查。",
  "asset": {
    "url": "https://downloads.example.com/phone-media/Phone-Media-0.2.0-arm64.dmg",
    "kind": "dmg",
    "platform": "macos",
    "arch": "arm64",
    "size": 266338304,
    "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
  }
}
```

当前已是最新（或客户端版本更新）时，`asset` 必须是 `null`：

```json
{
  "schema": 1,
  "channel": "stable",
  "latestVersion": "0.1.0",
  "publishedAt": "2026-11-01T08:00:00Z",
  "releaseNotes": "",
  "asset": null
}
```

字段约束：

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `schema` | integer | 必须精确等于 `1`。 |
| `channel` | string | 必须精确等于 `stable`。 |
| `latestVersion` | string | 必须匹配 `^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$`。**必须是请求的 platform/arch 实际可下载的最新稳定版**，不是全平台统一的最大版本号。 |
| `publishedAt` | string | ISO 8601；客户端用 `Date.parse` 校验，建议统一 UTC 的 `YYYY-MM-DDTHH:MM:SSZ`。 |
| `releaseNotes` | string | 纯文本，最多 4000 个字符（按 JavaScript 字符串长度）；允许空字符串；用 `\n` 换行，不要放 HTML/Markdown，客户端按纯文本展示。 |
| `asset` | object | null | 见下。 |

`asset` 对象：

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `url` | string | 绝对 `http(s)` URL，最多 2048 字符；不能包含用户名/密码；必须带主机名。客户端允许重定向，但最终 URL 仍必须是 http(s)。 |
| `kind` | string | macOS：`dmg` 或 `pkg`；Windows：`exe` 或 `msi`。必须与 `platform` 匹配。 |
| `platform` | string | 必须等于请求的 `platform`。 |
| `arch` | string | 必须等于请求的 `arch`。 |
| `size` | integer | 文件精确字节数；`1 .. 1073741824`（1 GiB）；必须是安全整数。 |
| `sha256` | string | 64 位十六进制，大小写均可；客户端会转小写后比较。 |

### 3.3 关键规则

1. **`latestVersion` 必须对应请求的平台/架构。** 例如 Windows 还没有 0.2.0 时，Windows 请求应返回 Windows 当前可用的 0.1.0 + `asset:null`，不能返回 macOS 的 0.2.0。
2. **只要 `latestVersion` 比 `currentVersion` 新，就必须给 `asset`。** 客户端会把「新版本但无安装包」视为整份清单非法，用户看到「数据格式不正确」。因此发布中的版本不要提前露出新版本号。
3. 版本比较是纯数字三元组比较，客户端不识别 `v0.2.0`、`0.2`、`0.2.0-beta`、构建号或日期版本。
4. 客户端不会降级。回滚只能发布一个更高版本号的修复包，或临时撤下清单。
5. 清单建议控制在 8 KB 以内；客户端硬上限 64 KB，超过直接拒绝。

### 3.4 错误响应

客户端只按 HTTP 状态码给中文提示，**不会展示错误响应正文**；正文可以是最简 JSON。

| 状态码 | 使用场景 | 客户端提示 |
| --- | --- | --- |
| `400` | platform/arch/channel/currentVersion 非法或缺失 | 更新服务返回 HTTP 400，请稍后重试。 |
| `404` | 当前平台/架构/通道没有发布 | 更新服务尚未发布当前平台的版本。 |
| `405` | 非 GET；响应应带 `Allow: GET` | 更新服务返回 HTTP 405，请稍后重试。 |
| `429` | 限流（可选） | 更新服务返回 HTTP 429，请稍后重试。 |
| `503` | 维护中；建议带 `Retry-After` | 更新服务返回 HTTP 503，请稍后重试。 |
| `500` | 服务端错误 | 更新服务返回 HTTP 500，请稍后重试。 |

错误响应不要返回 HTML 登录页或 302 跳转；客户端不会跟随业务跳转。

## 4. 安装包托管要求

- 必须是**可直接下载的完整安装包**：macOS `.dmg` / `.pkg`，Windows `.exe` / `.msi`。
- URL 必须能长期访问；建议按版本号生成不可变路径，禁止用同一个 URL 覆盖不同版本的文件。
- 响应必须支持普通 HTTP GET；不要求 Range。客户端会按流式读取，最大 1 GiB，超时 15 分钟。
- 建议返回精确的 `Content-Length`；客户端仍会以实际读取字节数和 SHA-256 为准。
- 文件必须是最终产物，不要在下载过程中动态打包。
- 当前 macOS 安装包是 ad-hoc 签名，未做 Developer ID 签名/公证；Windows 安装包未签名。客户端只能校验 SHA-256 并自动覆盖安装（macOS 退出后换包重启，Windows 静默 `/S` 覆盖并重启），系统可能弹出「未知开发者/未知发布者」提示。正式分发前应补齐代码签名与公证，这需要单独的前端/发布流程变更。

## 5. 客户端行为（后端需要知道的边界）

检查更新：

1. 主进程用 `net.fetch` 请求清单，10 秒超时。
2. 响应最多读取 64 KB；非 2xx 只保留状态码，不读取/展示正文。
3. 校验清单后返回：当前版本、最新版本、是否有更新、发布时间、更新说明、安装包元数据。
4. 只有用户点击「检查更新」才发请求，不做后台自动轮询。

下载更新：

1. 主进程会**重新请求一次清单**，不信任渲染层缓存的 URL。
2. 同一时间只允许一个下载任务；安装包写入系统临时目录 `phone-media-updates/<version>/` 的 `.part` 文件。
3. 边下边算 SHA-256；实际字节数必须精确等于 `asset.size`，摘要必须等于 `asset.sha256`，否则删除临时文件并报错。
4. 校验成功后改名为最终文件，随后尝试自动覆盖安装：macOS 挂载 dmg、校验 bundle id 与版本后把 `.app` 复制到当前应用旁，脚本在应用退出后换包并重新打开；Windows 由隐藏 cmd 脚本以 `/S` 覆盖安装并重启（就绪握手失败时不继续）。
5. 自动安装无法启动或系统未能打开安装包时，文件会保留，界面提示用户到临时目录手动运行。
6. 安装过程不需要用户在系统安装器里逐步确认，但系统可能弹出「未知开发者/未知发布者」提示。

## 6. 安全与隐私要求

- 检查请求只包含 `platform`、`arch`、`currentVersion`、`channel`；**不得要求或接收设备 ID、设备名、媒体文件名、手机型号、用户标识**。
- 不要把 token、签名密钥或用户信息放进查询参数；安装包 URL 也不允许带账号密码。
- 安装包建议公开可下载；如需临时签名 URL，URL 本身也不能包含用户名/密码，且必须在清单有效期内可用。
- 生产环境使用 HTTPS。SHA-256 只保证完整性，不提供来源认证；真正的来源认证依赖 HTTPS + 代码签名。
- 建议服务端只记录必要的访问日志，不长期保存完整 IP 与 User-Agent。
- 不要根据 `currentVersion` 返回可执行脚本、HTML 或非安装包文件；客户端只接受声明的 `kind` 并交给系统打开。

## 7. 后端实现建议

1. 以「平台 + 架构 + 通道」为键维护发布记录，每条记录包含版本号、发布时间、更新说明、安装包 URL、大小、SHA-256、kind。
2. 安装包上传完成并校验 `size`/`sha256` 后，再原子替换清单；清单生成与文件发布要可重入。
3. 清单接口只读，不根据客户端版本动态生成安装包 URL（除非 URL 本身是稳定的）。
4. 发布前用真实文件计算：
   ```bash
   shasum -a 256 "Phone-Media-0.2.0-arm64.dmg"
   stat -f%z "Phone-Media-0.2.0-arm64.dmg"   # macOS
   stat -c%s "Phone-Media-0.2.0-arm64.dmg"   # Linux
   ```
5. 建议返回：
   ```http
   Content-Type: application/json; charset=utf-8
   Cache-Control: no-store
   ```
6. 如果使用 CDN/对象存储，确认重定向后的最终 URL 仍是 http(s)，且不带账号密码。
7. 维护窗口返回 503；不要返回 200 空对象。

## 8. 验收清单（后端 agent 必须自测）

以下命令把域名替换为实际测试域名。

### 8.1 macOS arm64 有更新

```bash
curl -sS -D - \
  'https://updates.example.com/update/desktop/latest?platform=macos&arch=arm64&currentVersion=0.1.0&channel=stable'
```

通过标准：

- HTTP 200，`Content-Type: application/json`，`Cache-Control: no-store`。
- `schema=1`、`channel=stable`。
- `latestVersion` 严格大于 `0.1.0` 且为 `X.Y.Z`。
- `asset.kind` 是 `dmg` 或 `pkg`，`asset.platform=macos`，`asset.arch=arm64`。
- `asset.size` 与真实文件字节数一致。
- `asset.sha256` 与 `shasum -a 256` 输出一致（忽略大小写）。
- `releaseNotes` 长度不超过 4000。

### 8.2 Windows x64 有更新

```bash
curl -sS -D - \
  'https://updates.example.com/update/desktop/latest?platform=windows&arch=x64&currentVersion=0.1.0&channel=stable'
```

通过标准同上，`asset.kind` 为 `exe` 或 `msi`，`asset.platform=windows`，`asset.arch=x64`。

### 8.3 无更新

把 `currentVersion` 换成该平台当前最新版本：

```bash
curl -sS \
  'https://updates.example.com/update/desktop/latest?platform=macos&arch=arm64&currentVersion=0.2.0&channel=stable'
```

通过标准：HTTP 200，`asset` 为 `null`（或省略），`latestVersion` 仍为该平台最新稳定版；客户端不应提示更新。

### 8.4 错误路径

```bash
# 400：非法 platform
curl -sS -o /dev/null -w '%{http_code}\n' \
  'https://updates.example.com/update/desktop/latest?platform=linux&arch=arm64&currentVersion=0.1.0&channel=stable'

# 404：合法平台但未发布（按实际未发布的平台/架构造）
curl -sS -o /dev/null -w '%{http_code}\n' \
  'https://updates.example.com/update/desktop/latest?platform=windows&arch=x64&currentVersion=0.1.0&channel=stable'

# 405：方法错误，并检查 Allow: GET
curl -sS -X POST -D - -o /dev/null \
  'https://updates.example.com/update/desktop/latest?platform=macos&arch=arm64&currentVersion=0.1.0&channel=stable'

# 503：维护态（按发布时间窗口测试）
curl -sS -o /dev/null -w '%{http_code}\n' \
  'https://updates.example.com/update/desktop/latest?platform=macos&arch=arm64&currentVersion=0.1.0&channel=stable'
```

### 8.5 安装包真实可下载

```bash
curl -L --fail --max-time 900 -o /tmp/update-asset \
  'https://downloads.example.com/phone-media/Phone-Media-0.2.0-arm64.dmg'
shasum -a 256 /tmp/update-asset
stat -f%z /tmp/update-asset
```

通过标准：两者与清单一致；重定向后仍是 HTTPS；下载过程中没有登录/Cookie 要求。

## 9. 联调与交付

前端已经完成的部分：

- 共享校验：`desktop/src/shared/update.ts`。
- 主进程：`desktop/src/electron/main.ts` 的 `handleCheckUpdate` / `handleDownloadUpdate`。
- IPC：协议 16，`pmd:check-update`、`pmd:download-update`。
- 设置页「软件更新」组：检查、显示版本/更新说明、下载并在完成后提示。

后端交付后，前端联调只需要：

1. 在设置页把「文案后端域名」指向后端测试 origin（或让默认域名生效）。
2. 点击「检查更新」，确认返回的版本与安装包元数据。
3. 点击「下载更新」，确认客户端自动覆盖安装并重启为最新版本（失败时才回退为打开安装包）。

如果后端暂时没有真实安装包，可以返回 `asset:null` 的当前版本清单用于检查链路，但**不要返回一个比当前版本新、却没有安装包的清单**，否则客户端会判定清单非法。

## 10. 待确认项

- 正式下载域名与 macOS/Windows 安装包命名规则（建议含版本号与架构）。
- macOS 安装包采用 `.dmg` 还是 `.pkg`；Windows 采用 `.exe` 还是 `.msi`。
- 是否需要在清单里增加最低系统版本（当前客户端未解析该字段，增加前必须先改前端）。
- 生产 HTTPS 证书与代码签名/公证流程。

以上字段若要扩展，必须同时改前端 `desktop/src/shared/update.ts` 的校验与本文档；只加后端字段不会生效。
