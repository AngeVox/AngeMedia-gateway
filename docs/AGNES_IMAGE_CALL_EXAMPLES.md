# Agnes 图片模型调用示例

> 本文档列出 AngeMedia 已适配的 Agnes 图片参数。渠道模型可用性和额度以账号实际权限为准。

## 一、当前网关能力

| 模型别名 | 实际模型 | 当前定位 |
|---|---|---|
| `agnes-image` / `agnes-2.5` | `agnes-image-2.5-flash` | 当前推荐：文生图、1～4 张参考图、命名尺寸档位、宽高比 |
| `agnes-2.1` | `agnes-image-2.1-flash` | 兼容模型；请求合同与 2.5 当前接入保持一致 |
| `agnes-2.0` | `agnes-image-2.0-flash` | 兼容模型；自由尺寸、参考图、`seed` |

统一入口：`POST /v1/images/generations`。

## 二、Agnes Image 2.5 文生图

```json
{
  "model": "agnes-2.5",
  "prompt": "高级产品摄影，一台极简白色无线音箱放在石材桌面上，柔和自然光，浅景深，干净背景。不要文字和水印。",
  "size": "2K",
  "aspect_ratio": "1:1",
  "response_format": "url"
}
```

当前允许的命名尺寸档位：`1K`、`2K`、`3K`、`4K`。

当前宽高比：`1:1`、`3:4`、`4:3`、`16:9`、`9:16`、`2:3`、`3:2`、`21:9`。

为兼容旧调用，catalog 还保留 `1024x768`、`1024x1024`、`768x1024`、`1280x720`、`720x1280`、`1536x1024`、`1024x1536`、`4096x4096` 等已验证值。自由尺寸安全边界由 catalog 统一校验：边长 `512–4096`，像素总量 `262144–16777216`。

## 三、单图 / 多图参考

工作台只接受已上传的图片或素材库中的图片，不能直接粘贴公网链接。最多可用 4 张；同时使用两种来源时，素材库中的图片在前，本次上传的图片在后。

通过同步 API 调用时，可以传单张 `image` 或有序的 `reference_images` 数组，也兼容旧的 `images` 字段。如果同时使用，网关按上述字段顺序发送，合计不超过 4 张。

```json
{
  "model": "agnes-2.5",
  "prompt": "保留人物身份和构图，把画面改成冷色电影海报风格。",
  "image": "/uploads/reference.png",
  "size": "2K",
  "aspect_ratio": "16:9",
  "response_format": "url"
}
```

```json
{
  "model": "agnes-2.5",
  "prompt": "结合人物造型和场景氛围，输出统一风格的商业海报。",
  "reference_images": [
    "/uploads/look.png",
    "/uploads/scene.png"
  ],
  "size": "2K",
  "aspect_ratio": "4:3",
  "response_format": "url"
}
```

同步 API 除了接受 `/uploads/*` 和 `/generated/*` 图片，还可按模型要求接收有效的图片 data URL 或公开图片链接。工作台后台任务不会下载外部链接；若图片在别处，请先保存到本地再上传。

## 四、Agnes Image 2.0 兼容调用

2.0 仍保留 `seed`：

```json
{
  "model": "agnes-2.0",
  "prompt": "梦幻插画风格，一座漂浮在云海中的图书馆，金色晨光。",
  "size": "1024x1024",
  "seed": 42,
  "response_format": "url"
}
```

2.0 当前边界：边长 `512–2048`，最大像素数 `3,145,728`。

## 五、返回 Base64

需要直接拿图片内容时可请求：

```json
{
  "model": "agnes-2.5",
  "prompt": "深蓝色科技品牌主视觉，中心是发光的数据枢纽。",
  "size": "2K",
  "aspect_ratio": "1:1",
  "response_format": "b64_json"
}
```

## 六、严格参数边界

| 模型 | 当前文生图参数 | 当前参考图参数 |
|---|---|---|
| Agnes Image 2.5 | `prompt`、`size`、`aspect_ratio`、`response_format` | 前述参数 + `image` / `reference_images` |
| Agnes Image 2.1 | 与当前 2.5 接入合同一致 | 与当前 2.5 接入合同一致 |
| Agnes Image 2.0 | `prompt`、`size`、`seed`、`response_format` | 前述参数 + `image` / `reference_images` |

`mask`、`strength`、`negative_prompt`、`guidance_scale`、`num_inference_steps` 等参数暂不支持，请不要传入。

## 七、模型选择

- 新 Agnes 图片请求：优先 `agnes-image` / `agnes-2.5`。
- 旧 2.1 / 2.0 调用仍可继续使用。
- 需要固定随机种子：当前显式选择 `agnes-2.0`。
- 使用 Agnes 图片时，请直接选择 Agnes 型号。
