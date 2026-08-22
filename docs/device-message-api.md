# 传输文字接口

## 基本信息

- 域名：`http://hanshousang-charles_goods_data.test.net`
- 编码：UTF-8
- `{device_id}`：当前选中手机的真实设备 ID，需要进行 URL 编码

## 获取文案

```http
GET /msg/{device_id}
```

成功响应：

```json
{
  "message": "传输的文字"
}
```

示例：

```bash
curl 'http://hanshousang-charles_goods_data.test.net/msg/emulator-5554'
```

## 发送文案

```http
POST /msg/{device_id}
Content-Type: application/json; charset=utf-8
```

请求体：

```json
{
  "message": "需要保存的文字"
}
```

成功响应：

```json
{
  "message": "需要保存的文字"
}
```

示例：

```bash
curl \
  -X POST \
  -H 'Content-Type: application/json; charset=utf-8' \
  -d '{"message":"需要保存的文字"}' \
  'http://hanshousang-charles_goods_data.test.net/msg/emulator-5554'
```

## 约定

- 同一设备再次发送时覆盖之前的文案。
- 文案 UTF-8 编码后不超过 64 KB。
- 建议查询不到文案时返回 `404`，参数错误返回 `400`，服务异常返回 `500`。
- 当前前端也兼容获取接口直接返回 UTF-8 纯文本。
- 当前域名是明文 HTTP，暂时不要传输敏感内容，正式环境建议改为 HTTPS。
