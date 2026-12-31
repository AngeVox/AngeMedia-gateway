# Ange 小助手规划输出

Studio 调用 `POST /v1/assistant/plan` 得到的是**草稿**。它与对话回复、待确认提案和已提交任务不同；创建草稿不会生成、扣费或保存作品。

## Studio 收到什么

下例是返回值中的主要字段。模型名称和参数来自调用时的目录；`null` 表示本次未返回候选型号或参数。

```json
{
  "media_type": "image",
  "requires_user_confirmation": true,
  "assistant_message": "这份图片草稿可以继续改。应用只会填写提示词，不会开始生成。",
  "route": {"target_page": "generate-image", "model": null, "provider": null, "selection_source": "default_chain", "recommendation": null},
  "prompt": {"user_display_prompt": "靛蓝封面上只有一行标题“晚渡”。", "user_display_prompt_zh": "靛蓝封面上只有一行标题“晚渡”。", "model_prompt_en": "An indigo cover with only the title “晚渡”."},
  "suggested_params": {"size": "1024x1024", "aspect_ratio": null, "duration": null},
  "work_steps": ["确认画面描述和模型设置", "应用到图片生成页面或继续编辑", "用户手动点击生成后才进入队列"],
  "warnings": []
}
```

- `prompt.model_prompt_en` 是兼容字段名。工作提示词使用英文描述时，用户指定的画面文案保持原语言。本地词表不能完整覆盖中文时，草稿保留原文并在 `warnings` 提醒核对，不冒充完整翻译。
- `context.selected_model` 表示生成页的选择。图片中 `route.selection_source` 区分用户选型、建议和默认链；`route.recommendation` 可能是另一个建议，不会自动替换选择。未知图片选型返回 HTTP 400（`invalid_model_selector`）；已登记的自定义图片连接可用 `custom:连接ID`。明确选择而不受助手策略允许时不改用替代型号。
- 图片计划的 `suggested_params.size` 依据已选/建议型号的操作规格及用户明确画幅核对；无法确认时为 null，表单原设置不变。
- 视频计划的 `suggested_params` 按所选型号给出 `input_mode` 以及适用的 `size`、`seconds`、`mode`、`aspect_ratio` 等。未知或不合适的建议不会触发自动换型。明确选择不支持的尺寸或参考数超限时检查 `warnings`，不要自行截掉参考图。旧型号只在明确选择时保留兼容参数。
- 外层还有 `plan_id`、`mode`、`assistant_status`、`actions` 和 `input_summary`。模型响应无效或传输失败时可以回退到本地草稿；状态与提示会区分来源。当前目录列出型号，不表示账号有权限或已经生成。

## 提示词助手请求

`POST /v1/assistant/prompt-copilot` 接收主提示词，以及可选的 `style`、`strength`（auto/light/standard/medium/strong）、`negative_prompt`。生成表单可提供当前目录选型 `selected_model` 和 `reference_context`。例如：

```json
{"prompt":"只换桌布为深蓝色","media_type":"image","strength":"light","reference_context":{"operation":"image_edit","roles":{"image":1,"mask":1}}}
```

参考上下文仅传递支持的操作、角色与数量，不能携带图片内容、路径或 URL；所选组合还需匹配型号的输入规格。模型建议未核对兼容性时省略，草稿生成不替换已选型号。轻度改写应保留其余细节；强扩写只补充用户没有确定的视觉选择。本地翻译能力有限，未理解的内容会保留原文，而不是生成片段译稿。

## 创作草稿的应用边界

- `can_apply=false` 表示当前没有完整可用的建议，应用和复制候选稿需禁用，保留表单原稿；`warnings` 给出核对建议。原样引文按完整引号内容检查；排除条件按明确的原文限制核对；无法逐字核对的改写可在合适的否定草稿中独立保留原始限制为优先要求，提示人工核对。此检查不能验证任意翻译或完整语义等价。
- 用户填写的独立 `negative_prompt`（最多 1000 字符）保留原值；模型建议不能覆盖该字段。Studio 应用正向提示词不改变已经填写的负向参数。
- 规划接口可带 `context.current_prompt`。助手请求仍限定 4000 字符。超出助手模型预算的旧稿不会被截断交给模型或作为可应用建议；32000 字符以内可完整返回以供核对。更长旧稿保留在原表单，不返回残稿。明确、唯一的原样引文替换可以直接完成；局部修改可按原稿中的独立片段替换，无法准确合并时保留原稿。手工核对哪些内容被保留、修改和删除。

## 模型端与对话端的区别

规划模型返回的简化 JSON（`media_type`、`prompt`、可选 `model`、中文预览和媒体参数）会由后端校正后才成为上述 Studio 结构。操作步骤由服务端提供；模型文本不能产生任务号或完成状态。

普通创作对话可以直接给一个构思、提示词或修改意见，不要求 JSON。需要正式生成时，对话助手可以创建或修改提案；只有用户确认当前提案才能提交。目录精确选型只约束型号，不等于授权。搜索、诊断授权、回执和断线恢复参见 [SDK 兼容说明](SDK_COMPATIBILITY.md#助手请求与断线恢复)。
