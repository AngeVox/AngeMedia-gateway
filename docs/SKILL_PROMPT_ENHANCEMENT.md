# 提示词增强 / Prompt drafting

先确认用户想做什么，不要把短稿机械扩写成统一的电影感风格。清楚、可编辑的工作提示词比形容词数量重要。详细描述只在必要时翻译、理顺语序；短稿可补充与用途直接相关的视觉选择，保留用户明确的范围、关系、文字和禁忌。英文是工作稿常用语言，不需要牺牲完整原意来翻译。未配置语言模型或模型不可用时，本地建议可能只保留原文，不自动加入构图、光线、镜头和负面条件。

## 图片 / Images

把主体、关键关系和用途写成画面上的具体位置。比如用户只说“社区市集海报”，一个可用的处理是：竖版、下部集中展示摊位图形、上部留一块干净区域给标题。若用户指定横版或明确要无字图，就不要替换。要精确图文，可先生成底图再排字；若用户要求画出标题，应保留标题原语言及布局，并提示成品校字。

Start with the subject, its relationships to other elements, and a visible arrangement that serves the use. A community-market poster could group stall illustrations near the bottom and leave a clear heading area above. Respect an explicitly different crop. Keep exact artwork copy in its original language; separate background creation from exact typesetting when needed.

## 局部修改与系列 / Edits and sets

将“保留、修改、删除”分开。例如：只把桌面换成蓝布，保持杯子形状、标签文字和拍摄角度；不要把用户要求替换的旧标题继续印在画面上。多张系列图可使用同一张角色参考图和简短设定卡（发型、轮廓、服装标记等），再分别写本次变化；参考图有助减少漂移，不锁定身份或保证像素不变。

Keep, change and remove are different instructions. A new headline replaces the old one unless both were requested. For an edit, state the target region and preserve the rest. For a series, reuse the same reference and identity details when supported, changing only the features desired for each version. For exact logos or labels, composite the unchanged original pixels with the new background using an image editor.

## 视频 / Video

先写起点、主体的变化和结束状态，再描述必要的镜头。用户要求固定机位或跳切时照做，不自动加推拉镜头。描述时长和节奏不等同于参数；选择型号后核对实际支持的时长和画幅。若要求多个场景，分别写镜头内容，以便单独生成、剪接。

Describe a starting view, the desired change over time and the ending state. Respect a locked shot, stillness or requested cuts. For several locations, describe each shot separately instead of inventing transitions. Choose supported duration and aspect ratio on the actual generation form.

## 素材与工作台 / References and Studio

- `first_frame` / `last_frame` 是起止帧；普通外观参考并不指定开始或结束。
- `subject`（生成表单中的主体图）、普通参考、蒙版和标注分别按当前型号所提供的角色使用，不随意交换。仅选中的素材数量不能说明助手看过画面。
- 先选支持该操作的型号，再按实际目录和表单确认画幅、素材组合及数量。未知能力就不给具体参数保证。
- “提示词助手”和“智能规划”给出可核对的草稿，应用只替换主提示词，不改变独立负向词、选型或素材，也不会生成。中文预览仅帮助核对，应以实际应用的工作稿为准。原稿可靠且细致时，保留它也是正当选择。

A first or last frame sets an intended endpoint; an appearance reference does not. Source images, masks and markups have distinct roles. The planner receives role/count metadata, not the selected image contents. Applying a draft replaces only the main prompt; inspect the actual working text and the generation form before submitting. A model suggestion is not an access, cost or quality guarantee.
