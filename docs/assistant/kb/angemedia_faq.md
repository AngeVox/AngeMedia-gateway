# AngeMedia 常见问题 / FAQ

## AngeMedia 是什么？能用来做什么？

AngeMedia Gateway 是可部署在自己电脑、服务器或 NAS 上的图片和视频生成网关。你可以在 Web Studio 输入创意、选择模型或渠道，管理排队中的任务，以及查看下载生成的作品。其他支持 OpenAI 兼容接口的软件和 Agent 也可以接入。

## What is AngeMedia?

AngeMedia Gateway is a self-hosted image and video generation gateway and Web Studio for a computer, server or NAS. Use it to choose models and providers, submit generation jobs, and view or download your creations. Compatible applications and agents can also use its API.

## AngeMedia 由谁开发？项目作者和维护者是谁？

AngeMedia 由安歌（AngeVox）开发和维护。项目在 [GitHub](https://github.com/AngeVox/AngeMedia-gateway) 开源，采用 Apache-2.0 许可证。[AngeHub](https://angehub.com) 是项目网站。你在工作台里使用的图片、视频和聊天模型来自所选服务商。

## Who created and maintains AngeMedia?

AngeMedia is developed and maintained by 安歌 (AngeVox). The project is open source under Apache-2.0 on [GitHub](https://github.com/AngeVox/AngeMedia-gateway), with its project website at [AngeHub](https://angehub.com). The connected image, video and chat models come from the providers you choose.

## 怎么切回旧版布局？可以单独换深色或浅色主题吗？

打开顶部的 **主题 → 布局风格 → 经典工作台**，就能用回原来的横向导航。想用分组侧栏，选 **新版工作台**。深色和浅色在同一菜单的 **外观** 里单独选。布局和明暗只保存在当前浏览器，不会修改模型或任务。

## How do I switch back to the classic layout or change dark mode?

Open **Appearance → Studio layout → Classic Studio** for the familiar horizontal navigation, or choose **Modern Studio** for a grouped sidebar. Select light or dark separately under **Color scheme**. These choices are saved in this browser and do not change any model or job.

## 小助手是什么模型？你用的是哪一个模型？

小助手是 AngeMedia 的创作和使用助手。聊天模型由管理员在“小助手 → 设置”选择，应用没有固定绑定某个大模型。可以查看当前配置的模型名称，但兼容接口可能使用别名或路由，因此不能仅凭名称断言接口背后的真实性能、厂商或底层模型。

## Which model are you using?

The Assistant uses the chat model selected in Assistant → Settings. AngeMedia does not bundle a fixed conversational LLM. A configured model name is a request alias, not verified evidence of the underlying model, its vendor, or its performance.

## 知识库记录了什么？Skill 文件夹里的文档能查吗？

小助手可检索随应用发布的公开常见问题和使用、排障资料，包括海报排版、角色一致性、局部改图、视频分镜，以及任务、作品、渠道与安装问题。模型支持哪些操作、参数及参考素材则以模型目录为准。独立 Agent Skill 面向接入 AngeMedia 的外部 Agent，提供接口调用和媒体创作参考；检索只读随应用发布的公开资料，不会浏览你电脑上的其他文件。

## What is in the knowledge base and Skill?

The Assistant searches bundled public FAQs and troubleshooting material, including poster layouts, character consistency, local image edits, shot planning, jobs, assets, channels and installation. The model catalog is the source for declared supported operations, parameters, and references. The separate Agent Skill helps external agents use AngeMedia APIs; the local knowledge search does not read arbitrary files on your computer.

## 模型有哪些能力，各自擅长做什么？怎么选择图片和视频模型？

在 Web Studio 选择图片或视频后查看模型对应的能力和可填写选项。文生图适合从文字构图，图生图可以参考已有图片，图像编辑需要确认目标模型支持编辑与相应参考图或遮罩。文生视频适合描述动作、运镜和场景，图生视频可从现有图片出发。首尾帧、多图、音频和视频参考只有支持相应操作的模型才可用。不要把某一模型的尺寸或参考上限套到其他模型；账号能用哪些型号和额度，请在服务商后台查看。小助手可按具体模型查询目录。

## What can the image and video models do?

Choose a model in Studio according to the operation you need: text-to-image for composition from a description, image-to-image for working from a reference, image editing when edits and masks are supported, text-to-video for a scene or camera movement, or image-to-video to animate existing media. Keyframes, multiple images, audio and video references depend on the selected model's operation. The model catalog contains the declared limits; an account can still lack access or balance.

## 怎么查看生成结果、任务和作品？

打开“任务”（Jobs），查看生成是否在排队、处理中、失败或已完成，以及这条任务关联的作品。打开“作品”（Assets）可浏览生成或上传的素材。渠道完成但没有视频时，原任务仍等待输出；已取得链接但未保存作品时，检查下载状态。可以刷新原任务，不要重新生成，避免重复计费。

## Where are my jobs and generated assets?

Open Jobs to view the queued, running, failed or completed status and related assets. Open Assets to browse generated or uploaded media. A provider saying generation is complete does not mean a video is ready. When the link is missing, the job waits for its output; if saving the video fails, check the download status. Refresh the existing task rather than making a new billable request.

## 渠道怎么配置？如何获取模型、测试连接？

在“渠道”页面设置使用的图片或视频服务商，填写所需的接口地址、密钥和模型，按页面提供的连通性检查验证配置。API Key 不会明文回显。连接成功后，再到服务商后台确认生成权限、可用额度和地区限制。

聊天里只问状态不会触发主动诊断。需要探测时，在渠道设置页手动选择“测试连接”；模型列表请求会使用该渠道的配置凭据，DNS/TCP/TLS 连通性探测不带凭据。API 客户端只有在操作者明确选择渠道、探测类型并同意相应的外部请求后，才可在当前运行传入 `diagnostic_approval`（例如 `tool=provider_connection_test`、`provider_id=openai_image`，无凭据网络探测使用 `network_probe`）。最多一次探测；不得与联网搜索或精确媒体型号选择混用。

## How do I configure a channel or test a connection?

Use Channels to configure the media provider, required keys and model. A connection test or model list checks connectivity. Check your account for generation access, quota and region limits. API keys are write-only.

Normal assistant runs have no active probe permission. Test Connection in Channels is manual. For an authenticated run, an API client may pass `diagnostic_approval: {"tool":"provider_connection_test","provider_id":"openai_image"}` only after explicit operator selection and consent to send this channel's configured credential. For credential-free DNS/TCP/TLS select `network_probe` instead. The exact channel and action allow at most one attempt per run and cannot be combined with web search or exact media-model selection.

## 小助手怎么设置语言模型？如何使用提示词优化？

顶栏“小助手” → 设置 → 填写 OpenAI 兼容的 API 调用地址、API Key 和聊天模型 → 获取模型或测试连接 → 保存设置。保存时不填写新密钥会保留已设置的密钥，除非明确选择清除。你可以告诉助手想表现什么画面、角色和风格，请它整理提示词。创作描述可以使用熟悉的语言；助手按目标渠道和模型支持的输入方式帮助整理，不必强制所有提示词都使用英语。

## How do I configure the assistant's language model or improve prompts?

Open Assistant → Settings. Enter an OpenAI-compatible API base URL, API key and chat model. Fetch Models or Test Connection before saving; saving with an empty key keeps the stored key unless you choose to clear it. Describe the desired scene, subject or style to the assistant; it can help refine prompts for the selected model and provider.

## 应用优化后的提示词会改变我选择的型号吗？

不会。在创作页点击“应用英文提示词”只替换提示词，已选渠道、型号、尺寸和参考素材保持不变。想使用其他型号时，请手动选择并核对费用。

## Does applying an improved prompt change the model?

No. Apply English Prompt changes only the prompt. The selected provider, model, size, and references stay the same. Change the model yourself after checking its capabilities and account costs.

## 小助手能联网搜索吗？

可以，管理员先配置 SearXNG 或 Brave Search，再在小助手中打开本轮的“联网搜索”开关。默认关闭，下一轮自动关闭；只发送本轮已确认的公开问题，不发送聊天历史、任务数据或渠道配置。请勿填写密码、密钥、任务编号等私人信息；系统能拦截常见敏感搜索词，但不能识别所有私人信息。搜索被拦截后，请修改问题再重新开启联网。搜索返回摘要和来源链接，不保证原文已核实。重新打开旧回答不会重新搜索。

## Can the Assistant search the web?

Yes, after configuring optional SearXNG or Brave Search. Search is off by default and authorized one question at a time. Only the approved public query goes to the search service. Do not include passwords, keys, task IDs or other private information; the privacy filter cannot detect all sensitive content. If a search is blocked, edit the question before enabling search again. Sources and snippets belong to that answer, and viewing its history does not search again. Results are snippets, not verified full-page reads.

## 自动选哪个型号？能指定图片或视频型号吗？

可以。输入框附近的媒体型号默认“自动”，从已启用并适合本次需求的候选中选择。想指定型号时，打开选择器，核对渠道和上游型号。该选择只用于当前轮的提案，不会改变聊天模型。能否调用、是否计费，请在渠道账号中查看。如果目录变化，请刷新并重新选择；不支持所需能力时请调整需求或选型，不自动换成其他型号。修改已有提案时，如果没有主动重选，原路由保持不变。

## How does Auto choose a model? Can I select an exact image or video model?

Yes. Auto selects from enabled models that fit the request. To specify a model, choose the catalog entry and check its channel and upstream model. This does not change the chat LLM or establish access or cost. Refresh and choose again if the catalog changes. Incompatible capabilities require an adjusted request or a new selection, not a silent substitute. A revision without a new choice preserves the reviewed route.

## 生成方案为什么需要确认？停止助手会取消任务吗？

直接告诉助手你想做什么，检查生成方案中的描述、设置、渠道和费用说明，确认无误后再点击“确认，开始生成”。保存或修改方案不会自动生成；修改会产生新版本，需要再次核对。回复中的业务记录反映本轮实际提交的提案修订，不是生成或扣费回执。旧回复没有完整回执时显示未知，而不是零。停止助手只是结束对话运行，关闭或归档对话也不等于取消已入队的任务。取消或恢复生成应查看任务页提供的操作。

## Why do I need to confirm a generation proposal?

Describe what you want and review the proposal's prompt, settings, channel and cost notes. A saved draft does not start generation; edits create a new version that needs review. The reply's business record reports actual proposal revisions in that turn, not generation or billing. Historical replies without complete receipts have unknown counts, not zero. Stopping the assistant or closing a conversation does not cancel already queued media jobs. Check the Jobs page for available actions.

## 任务进度、超时与重复提交怎么理解？

“消息已收到”只表示助手接收了对话；确认方案后，才会进入排队、发送请求、等待结果和保存作品。查询超时不等于上游生成失败，若服务商可能已经受理或扣费，先核对已有任务，避免重复提交。如果连接认证失败，检查渠道凭据和账号权限，而不是反复改提示词。若视频型号在旧请求中保留为默认值，不表示现在仍能生成。

## How should I interpret progress or timeout?

Receiving a chat message does not start media generation. After confirmation, a job is queued, submitted, monitored, and its result imported. A timeout does not establish upstream failure. Check an existing task and the provider's records before resubmitting a possibly accepted, billable request. An old model may remain a compatibility default without current verified availability.

## 怎样安全清理任务、旧会话或作品？

小助手不能删除记录或文件。请在任务页、仪表盘或诊断页使用人工记录清理：先预览精确清单，核对关联影响，再输入确认短语。预览两分钟内有效，范围变化、重新登录或取消后需重新预览。正在运行的任务和助手会话会保留，清理记录不删除作品和媒体文件。旧批量清空历史、删除孤立文件接口暂不可用；单件作品可从资产页管理，若文件被引用或生成正在进行，图库条目移除后仍可能保留文件。看到聊天文字“已清理”并不能证明任何删除发生。

## How do I safely remove records or assets?

The Assistant cannot delete records or files. Use the manual record cleanup in Jobs, Dashboard or Diagnostics: preview the exact IDs and related effects, then type the confirmation phrase. Previews are valid for two minutes; a changed scope, different login or cancellation requires a new preview. Active work is retained, and record cleanup keeps assets and media files. Legacy bulk history/orphan deletion is unavailable. Manage individual assets in Assets; a referenced file or a file needed during generation may be retained after its gallery entry is removed. Chat text claiming deletion is not evidence that anything was deleted.
