# 图片生成子技能

> 本文档处理“Agent 如何更聪明地生图”。重点不是图片 API 本身，而是：**怎么理解用户意图、怎么选模型、怎么补提示词、怎么提交给网关。**

## 一、图片任务工作流

1. 判断任务是不是图片任务。
2. 识别需求类型：海报、封面、头像、商品图、风景、人物写真、二次元插画、概念艺术、图生图。
3. 提取硬约束：
   - 主体
   - 风格
   - 场景
   - 比例 / 尺寸
   - 画面文字
   - 不能出现的内容
4. 根据 `docs/SKILL_MEDIA_ROUTING.md` 选模型。
5. 根据 `docs/SKILL_PROMPT_ENHANCEMENT.md` 增强提示词。
6. 生成最终请求体。
7. 提交到 `/v1/images/generations`。
8. 如果失败，保留需求和已增强的提示词，先查看具体原因。换型号或可能计费的重新生成需要用户确认。

图片生成成功后，网关会尝试把远端临时 URL 本地化到 `/generated/`，并写入 Assets。返回的 `/generated/*` 地址是受认证保护的媒体地址，宿主或 Agent 需要带 Gateway API Key 或管理会话访问；已认证请求可以用 `HEAD` 检查文件是否存在。

---

## 二、模型选择

图片模型路由不要在本文件重复维护。执行图片任务时，按 `docs/SKILL_MEDIA_ROUTING.md` 的能力矩阵、别名表和 Cost-first 规则选择模型。

---


---

## 三、尺寸选择速查

详细尺寸上限和来源见 `docs/MODEL_RESOLUTION_REFERENCE.md`。图片任务里 Agent 先按下面的安全默认值走：

| 场景 | 推荐模型 | 推荐尺寸 | 备注 |
|---|---|---|---|
| 通用图 | 默认链 / `kolors` | `1024x1024` | 最稳 |
| 竖屏海报 | `kolors` | `960x1280` 或 `768x1024` | Kolors 官方固定尺寸 |
| 手机竖屏 | `kolors` | `720x1280` | 9:16 |
| 中文海报 / 带字图 | `qwen` | catalog 预设 | ModelScope 会透传 catalog 允许的尺寸 |
| 写实人像 | `z-turbo` | `1024x1024` | 使用当前 catalog 已验证尺寸 |
| 图生图 / 参考图 | `kolors` | `1024x1024` | 通过硅基流动使用 Kolors，先确认账号可调用该型号 |
| Agnes 当前图 | `agnes-2.5` | `1K` / `2K` / `3K` / `4K` 或已验证 legacy 尺寸 | 显式 Agnes 2.5 Flash |
| 多参考编辑 | `qwen-edit` / `openai-image` | 由对应 catalog 决定 | 使用统一 `operation=edit` + `reference_images[]` |
| OpenAI 付费图 | `openai-image` / `gpt-image-2.5-sunburst` | catalog 支持预设与自由尺寸 | Sunburst 和 Flare 的生成/编辑按 catalog 能力校验 |

不要把用户随口说的“高清”自动理解成必须最大尺寸。只有用户明确说“4K、打印、大幅海报、高清大图”时，再考虑更大尺寸。

## 四、图生图与编辑任务

如果用户上传了图片，不要直接当纯文生图处理。工作台的图片任务只能使用上传文件或素材库图片；同步 API 仅在模型支持时接受公开参考图 URL。需要公开链接的渠道可使用已配置的 Reference Relay。

### 图生图

适用：

- “参考这张图重画”
- “把这张图改成插画风”
- “保留构图，改成电影感”

优先思路：

- 图生图可选择已配置的 SiliconFlow/Kolors；额度和费用在硅基流动账户中查看。
- Agnes 图生图能力只在用户或宿主明确选择 Agnes 时使用，参考 `docs/AGNES_IMAGE_CALL_EXAMPLES.md`。

### 局部编辑 / 重绘

适用：

- “把图里的花换成白色郁金香”
- “只改背景，不改人物”

需要：

- 主图角色：`subject`
- 蒙版角色：`mask`

---

## 五、推荐请求结构

### A. 通用图片

```json
{
  "model": "qwen",
  "prompt": "现代科技风中文公众号封面，深蓝色未来感背景，中心是发光的 AI AngeMedia 网关枢纽图标，周围有模型路由线条和图片卡片。标题文字：『给 AI Agent 接上文生图』，标题位于上方居中，粗体中文字体，高对比度，留白充足，4:3 构图，不要人物，不要水印。",
  "size": "1024x1024",
  "response_format": "url"
}
```

### B. 写实摄影

```json
{
  "model": "z-turbo",
  "prompt": "写实电影感人像摄影，一位成年女性模特站在雨夜城市街头，霓虹灯和湿润路面反射在背景中，柔和轮廓光，自然皮肤质感，85mm 镜头感，浅景深，半身构图，高级商业摄影风格。不要：文字、水印、夸张塑料感。",
  "size": "1024x1024",
  "response_format": "url"
}
```

### C. Kolors 图生图

```json
{
  "model": "kolors",
  "prompt": "保留主体轮廓和整体构图，把这张图改成高级电影感海报风格，冷色调，体积光明显，细节更丰富。",
  "image": "https://example.com/input.jpg",
  "size": "1024x1024",
  "response_format": "url"
}
```

---

## 六、失败重试规则

1. 未指定型号的图片请求可由网关按默认链处理；已显式指定的模型不因提示词优化而改变。
2. 效果不理想时可以提出其他型号建议，由用户决定。
3. 图生图失败时优先检查模型能力、参考图、账户权限及任务状态。
4. 提交结果不明确时先核对原任务和渠道账单，避免重复计费。不要把超时当作明确失败。
5. 保留原需求和提示词，用户无须从头描述。


---

## 七、本地化返回

图片生成成功后，网关默认会尝试把远端 URL 下载到 `OUTPUT_DIR`，并把 `data[0].url` 改成本地稳定地址：

```text
/generated/xxx.png
```

响应里可能同时包含：

```json
{
  "url": "http://localhost:9890/generated/xxx.png",
  "remote_url": "[server-internal temporary URL redacted]",
  "localized": true
}
```

Agent 应优先使用本地化后的 `url` 给用户发送文件，不要展示远端临时 URL 或本地 filesystem path。

注意：`/generated/*` 和 `/uploads/*` 不是公开裸链。它们需要认证访问，并支持 authenticated `HEAD`。如果要把媒体交给不带鉴权的外部系统，需要由宿主系统自己做安全转发或下载。
