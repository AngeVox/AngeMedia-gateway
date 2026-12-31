---
name: angemedia-gateway
description: "当用户表达生成图片、画图、文生图、图生图、生成封面/海报/头像，或表达文生视频、图生视频、关键帧视频，并且需要通过 AngeMedia Gateway 调用图片/视频生成接口时使用。优先按意图触发，而不是只靠工具名触发。"
version: v0.2.16
compatible_gateway: ">=v0.2.1 <v0.3.0"
author: AngeVox (安歌)
license: Apache-2.0
metadata:
  hermes:
    tags: [image-generation, video-generation, openai-compatible, ai-agent, prompt-routing, model-routing]
---

# AngeMedia Gateway Agent Skill

这个 Skill 只负责指导 Agent 如何调用 AngeMedia Gateway 生成图片和视频。  
本入口聚焦接口调用、模型路由和提示词增强。附带的 docs/ 目录提供公开参考文档，按当前问题选择阅读相关页面，无需整体加载。

## 一、触发条件

满足任一情况就使用本技能：

- 用户要求生成图片、画图、文生图、图生图、头像、封面、海报、商品图；
- 用户要求生成视频、文生视频、图生视频、关键帧视频、让图片动起来；
- 用户提示词很短，需要 Agent 先补全和优化；
- 用户明确要求通过 AngeMedia Gateway、OpenAI-compatible 图片接口或本地媒体生成网关生成。

## 二、Agent 主流程

1. 判断任务类型：图片还是视频。
2. 判断输入模式：纯文本、单图、首尾帧、多参考图。
3. 做模型路由：优先成本低且适配的模型，尊重用户明确指定的型号；若不支持所需能力，先说明差异并征得同意再换。
4. 做提示词增强：短提示词扩写，详细提示词只轻度整理。
5. 调用 AngeMedia Gateway。
6. 优先使用返回的本地化 URL 或受控媒体路径。

## 三、接口入口

图片：

```text
POST /v1/images/generations
```

视频：

```text
POST /v1/videos           # 提交视频任务
GET  /v1/videos/{task_id} # 查询任务状态（供 Web Studio 使用，Agent 不应主动轮询）
```

路由：

```text
POST /v1/media/route
```

提示词整理由 Agent 在调用生成接口前完成；当前 v0.2.16 Skill 不依赖普通提示词增强或小助手生成路由。

如果配置了 `GATEWAY_API_KEY`，请求要带：

```http
Authorization: Bearer <GATEWAY_API_KEY>
```

或：

```http
X-API-Key: <GATEWAY_API_KEY>
```

## 四、模型路由速查

直接调用图片生成 API 时，未选定型号的请求按以下顺序考虑已启用的候选。聊天小助手的自动选型会根据本次需求选择已启用、输入能力适合的型号。能否生成、是否计费，以相应渠道账号为准：

```text
kolors → qwen → flux → z-image → z-turbo
```

`pollinations` 为实验性渠道，默认关闭，不在默认降级链中。需要在 `.env` 中手动启用后，显式指定 `model: "pollinations"` 才会调用。

| 别名 | 适合场景 |
|---|---|
| `kolors` | 默认通用图片 |
| `qwen` / `qwen-image` | 中文海报、二次元、带字图片 |
| `flux` / `flux-krea` | 产品图、风景、自然光、家居 |
| `z-image` | 创意概念、超现实 |
| `z-turbo` | 写实人像、商业摄影、真人写真 |
| `qwen-edit` / `qwen-image-edit` | ModelScope 多参考图编辑；实验性显式模型 |
| `siliconflow-qwen-edit` | SiliconFlow Qwen 编辑；实验性显式模型 |
| `pollinations` / `pollinations-edit` | 实验性，默认关闭，需手动启用 |
| `agnes-image` / `agnes-2.5` | Agnes Image 2.5 Flash；显式调用，不进默认链 |
| `openai-image` / `gpt-image-2.5-sunburst` | OpenAI 当前高质量生成/编辑；显式付费 |
| `openai-flare` | OpenAI 2.5 Flare 快速生成/编辑 |
| `gpt-image-2.6-sunburst` / `gpt-image-2.6-flare` | 2.6 实验性显式生成/编辑，能力按目录 |
| `seedream` / `seedream-5-lite` | BytePlus Seedream 5 Lite；显式调用 |
| `seedream-5-pro` | BytePlus Seedream 5 Pro；显式调用 |
| `seedream-5-flash` | BytePlus Seedream 5 Flash；显式调用 |
| `seedream-5-5`（别名 `seedream-5.5`） | BytePlus Seedream 5.5；实验性显式调用，能力按目录 |
| `agnes-video-2.5` | Agnes 视频标准版：text / keyframe / reference |
| `agnes-video-2.5-flash` | Flash：720P，支持图片和音频参考 |
| `agnes-video-v2.0` | 旧帧数式 Agnes 视频兼容模型 |

## 五、图片最小请求

```json
{
  "prompt": "一只戴墨镜的猫，赛博朋克风格，霓虹灯背景，电影感光影",
  "size": "1024x1024",
  "response_format": "url"
}
```

指定模型：

```json
{
  "model": "z-turbo",
  "prompt": "现实风格人像写真，雨夜霓虹街头，电影感，浅景深",
  "size": "1024x1024",
  "response_format": "url"
}
```

图生图 / 参考图：

```json
{
  "model": "kolors",
  "prompt": "保持人物身份和构图，改成电影海报风格",
  "image": "https://example.com/input.png",
  "size": "1024x1024",
  "response_format": "url"
}
```

## 六、视频最小请求

异步提交：

```json
{
  "model": "agnes-video-2.5",
  "prompt": "一只猫在雨夜霓虹街头缓慢前进，镜头平滑跟随，电影感",
  "seconds": "5",
  "size": "720P",
  "aspect_ratio": "16:9",
  "mode": "text",
  "wait_for_completion": false
}
```

提交后返回 `job_id` / `task_id`，提示用户稍后到 Web Studio 的 Jobs / Assets 页面查看结果。Agent 不应轮询 API。

新视频任务请显式选择 2.5 或 2.5 Flash，并核对渠道账号权限。v2.0 只为旧调用保留兼容默认值，其当前可用性未确认。2.5 系列的图片参考最终需要公开 `http(s)` URL；受保护的本地资产可以通过已配置的 Reference Relay 转为短时公开链接。未配置时请说明条件，不自动换型号。渠道返回完成状态却没有可用视频时，继续查询原任务，不重新生成。详见 [视频调用指南](docs/SKILL_VIDEO_GENERATION.md)。

图生视频：

```json
{
  "model": "agnes-video-2.5",
  "prompt": "让画面中的人物慢慢回头，头发被微风吹动，镜头稳定",
  "images": ["https://example.com/reference.png"],
  "mode": "reference",
  "seconds": "5",
  "size": "720P",
  "aspect_ratio": "16:9"
}
```

首尾帧视频：

```json
{
  "model": "agnes-video-2.5",
  "prompt": "从第一张图平滑过渡到第二张图，镜头运动自然，画面无跳变",
  "first_frame": "https://example.com/first.png",
  "last_frame": "https://example.com/last.png",
  "mode": "keyframe",
  "seconds": "5",
  "size": "720P",
  "aspect_ratio": "16:9"
}
```

## 七、提示词增强原则

- 短稿可补一个与用途相关的视觉处理；详情充足时只做必要的翻译和整理，不堆画质词。
- 将保留、修改、删除区分，精确标题和台词原样保留；用户要换掉旧标题就不再印旧字。
- “不要文字 / 不要人物 / 保留构图”等限制必须保留。局部编辑明确区域与不变处；模型不能保证其余像素原样。
- 视频写清起始、变化与结束，尊重静止、固定机位、跳切或其他明确要求。明确素材角色和目录能力再组织请求，不声称看过未读取的素材。

## 八、返回结果使用规则

优先级：

1. 本地化后的 `url` 或 `video_url`
2. `/generated/*` 或 `/uploads/*` 受控路径
3. 仅在宿主系统内部使用远端临时 URL，不展示给用户

如果响应里有：

```json
"localized": false
```

说明本地化失败或未开启。Agent 应提醒用户远端 URL 可能过期。


## 九、兼容网关版本

本 Skill 兼容 AngeMedia Gateway `>=v0.2.1 <v0.3.0`。如果网关接口升级到 v0.3 或更高版本，应同步更新 Skill 包。
