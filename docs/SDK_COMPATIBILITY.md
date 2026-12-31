# 从 v0.2.13 迁移旧 SDK

从 v0.2.13 升级后，请先更新管理员登录会话，再核对任务查询、型号选择和媒体下载。网关 API 密钥和管理员 Cookie 用于不同的接口。

## 管理 Cookie 请求

登录响应和已认证的 `GET /v1/admin/session` 返回 `session_context`。管理请求以及通过 Cookie 访问的生成、下载接口，携带同一会话的 `X-Studio-Session-Context` 请求头。原生 EventSource 可在支持的管理流入口用 `studio_session_context` 查询参数。网关 API Key 继续用于网关接口，管理接口仍要求管理会话。

收到 `409 session_context_required` 时，先确认当前登录并取得会话标记。收到 `409 session_context_changed` 时，重新确认账户和待操作内容后再提交写入。不要把旧写入自动重放到新会话。[详细协议](admin-session-context.md)

## 视频任务状态

提交时保存原返回的 `task_id`，以及响应包含的 `job_id`。网关客户端可用 `GET /v1/videos/{task_id}` 查询有本地身份的任务。Studio 队列可通过管理端 `GET /v1/admin/jobs/{job_id}` 读取本地进度，原 worker 负责后续处理。

- `404 video_task_record_unavailable` 表示网关缺少匹配任务及缓存。它无法证明上游失败。需要回查时，先用原环境或原平台记录核对任务与账号归属，避免重复提交。
- 若返回 `record_only: true` 和 `origin_verified: false`，客户端可展示留存状态，把结果标记为本地记录，并仅在有 `video_url` 时提供作品入口。独立核验上游结果时仍需原始归属证据。
- `409 video_task_identity_ambiguous` 表示同一个外部任务号匹配多条视频任务。先核对本地任务和原渠道记录，再决定后续处理。
- 异步提交和 `GET /v1/videos/{task_id}` 的 `provider_status` 是渠道回执。例如渠道已返回 `completed`，但视频还在下载，顶层 `status` 仍是 `running`。不必重新提交，继续查询原任务即可。
- 只有拿到可交付的 `video_url` 才显示完成。启用本地下载时，链接对应已保存的视频；同步请求关闭本地下载时也可以直接返回渠道链接。仅剩旧记录或文件不可读时，不应把它当成可播放的作品。

[视频升级前盘点](VIDEO_UPGRADE_PREFLIGHT.md)

## 图片模型选择

图片路由预览用 `POST /v1/media/route`。不传 `requested_model` 时自动选型。`GET /v1/models` 列出图片别名和自定义图片渠道；管理员可用 `GET /v1/admin/catalog` 查看包含视频的完整目录。图片选择出错时处理 `400 invalid_model_selector`，让用户修改型号或指定 `渠道::上游模型ID`。[模型路由](SKILL_MEDIA_ROUTING.md)

视频路由预览可指定目录 ID、上游型号、别名或 `渠道::型号`。同名有歧义或找不到型号时返回 HTTP 400，不改用其他型号。仅在省略型号时沿用 Agnes Video v2.0 兼容默认值；新任务请从渠道账号已开通的型号中选择。

管理目录响应增加顶层 `catalog_digest`，是标识该内置目录版本的 SHA-256 摘要，由 64 个十六进制字符组成，不包含账号权限信息。普通生成请求无需传入摘要；下述对话运行的显式媒体型号选择须携带对应摘要。`GET /v1/models` 保持原有响应格式。

目录不可读取时，需要目录的接口可能返回 `503 catalog_snapshot_unavailable`。查询旧视频任务若需要访问上游，也可能返回 `409 catalog_snapshot_unavailable`。此时保留原任务号，待恢复对应目录后再查询；不要自动发起新的生成请求。

当前目录不可读取时，管理员仍可关闭渠道或清除其本地配置覆盖；响应中的 `catalog_available=false` 表示目录不可用，其他状态字段反映实际配置。清除覆盖后仍可能使用环境变量中的配置，如需停止渠道调用，请关闭渠道。

### 公共图片 POST 的提交与重放

`POST /v1/images/generations` 支持可选 `Idempotency-Key`（1–128 个可见 ASCII 字符）。键仅在当前已认证的调用者及该端点内生效，不必也不应把真实凭据作为提交键。发送一次新生成意图前生成一个新键；请求的显式字段（含扩展字段）和键保持不变，即便网络断开也可用原键重放。

- 同键、同意图且已有可交付原结果：HTTP 200，返回原 job_id 与原本地图片 URL 或 Base64。此响应不含外部签名 URL、上游原始元数据或服务器绝对路径。
- 同键、异意图：409 `image_idempotency_conflict`，不会生成。
- 原提交尚未收敛或进程中断：409 `image_idempotency_unresolved`；原键不会成为再次提交许可。
- 已有终态但原结果不可交付、被清理或内容已变化：410 `image_idempotency_result_unavailable`；若首次成功响应不能安全保存则直接返回 502 同代码，均不再生成。
- 显式使用不同的键表示独立生成意图，不用相同 prompt 自动合并。无键请求沿用在途内容去重；旧客户端不自动拥有跨终态幂等保护。

默认链只在有明确未受理证据的候选间回退，已返回生成结果后取图失败为 `image_delivery_failed`；读/写超时、不能证明受理失败为 `image_submit_ambiguous`；已收到提交响应但原结果不明为 `image_provider_result_unresolved`。这些情形 `retryable=false`，不要重新生成；如需恢复请核对原任务/渠道，不要把换模型视作重试下载。本同步图片 API 并不保证所有渠道提供独立可恢复的远端回执。

成功重放记录按任务清理：Base64 成功回复有界保存在本地 SQLite（单图现有大小上限），URL 成功回复绑定原任务本地文件和字节摘要。删除任务将删除重放素材，但保留键/意图摘要以防旧客户端重放变成新生成。不保存原始提交键或原始渠道凭据。此合同仅针对公共图片生成端点；Studio/助手的确认与视频任务仍沿用各自的原任务合同。

## 助手请求与断线恢复

`POST /v1/assistant/chat` 和 `POST /v1/assistant/chat/stream` 接收 `message`、可选 `session_id`、可选 UUID `request_key` 和可选 `language`（`zh` 或 `en`）。将客户端自定义字段留在本地，服务端对未声明字段返回 `400 invalid_assistant_request`。

持久助手运行可用时，用同一 `request_key` 重试同一提交。已有运行断线时保留 `run_id`，使用 `GET /v1/admin/assistant/runs/{run_id}/stream` 和原 `Last-Event-ID` 接续读取。能读取旧会话但收到 `409 legacy_session_read_only` 时，先通过 `POST /v1/admin/assistant/conversations` 创建自己的会话，再用新会话号提交。[会话与流式鉴权](admin-session-context.md)

新 Studio 对话通过 `POST /v1/admin/assistant/conversations/{session_id}/runs` 提交。基本参数为 `request_key`（UUID）、`message` 和可选 `language`（`zh` 或 `en`）。以下三项是**互斥的当轮选项**；普通轮全部省略，同时传入多个选项返回 `422 conflicting_external_scopes`。

| 当轮选项 | 仅在何时使用 |
| --- | --- |
| `model_selection: {"catalog_id":"…","catalog_digest":"…"}` | 用户从 `GET /v1/admin/catalog` 选择了精确的可选媒体型号。使用目录中的 `id` 与顶层摘要，不是显示名、别名或自由文字。 |
| `web_search_query: "…"` | 用户批准这一条最多 300 字符的公开查询。默认关闭，下一轮需要重新批准。 |
| `diagnostic_approval: {"tool":"provider_connection_test","provider_id":"openai_image"}` | 用户明确批准指定内置渠道的模型列表/连接测试（会使用该渠道配置的凭据）。只做 DNS/TCP/TLS 检查时使用 `network_probe`，不发送渠道凭据。 |

不传 `model_selection` 即自动模式；已明确选型时提案绑定该型号和渠道，不会用不兼容的型号替代。不支持所需参数时，请用户调整需求或重新选型。目录变更返回 `409 model_selection_catalog_changed`（也可能出现在运行终态错误中），需重新获取目录并由用户明确选择；未知/不可选型号返回 `invalid_model_selection`。同一请求的恢复必须保留原始选项和 `request_key`，新选择用新请求键。修改已有提案时未重新选择型号，原已核对的路由不变。选择媒体型号只约束提案，不授权生成或扣费。

普通轮可读取本地诊断摘要，但无主动探测权限。结构化探测授权最多一次，仅限指定渠道和操作；普通对话中的“确认”不能代替授权。Studio 用户可以去渠道页主动测试连接。已完成运行的搜索状态见 `run.output.web_search`，模型解读可能在 `run.output.search_interpretation`；历史消息包含对应的来源，分页不会重放搜索。详见 [联网搜索](ASSISTANT_WEB_SEARCH.md#简体中文)。

`run.status=succeeded` 表示对话运行完成，不是媒体或清理执行成功。若存在 `run.output.business_observation`，或对应历史消息中的 `business_observation`，请独立展示它：`answer_is_receipt=false` 表示自由文字不是业务回执；`proposal_revision_count` 与 `proposal_revisions` 表示本轮提交的提案修订，不表示任务生成、文件交付或费用；`null` 表示历史回执不完整，不能当作零。媒体提交仍需用户确认当前提案卡。真实完成状态以关联任务和作品为准；助手没有清理工具。

确认旧助手提案时若返回 `409 action_environment_changed`，请重新编辑、核对并确认方案。升级前未记录目录版本的提案不会沿用旧确认；已经提交的任务仍使用原任务记录。

重试已被新版替代的提案修订会返回 `created=false`、`action.status=superseded`：`version` 仍是原修订，`current_version` 指向当前版本。旧修订的方案参数和费用估算仅供回顾，不包含新版本的任务或确认回执。请读取 `GET /v1/admin/assistant/actions/{action_id}` 查看最新方案，不要自动再次提交。已撤回的方案内容不会恢复。

### Assistant run options (English)

Use the authenticated conversation run endpoint above. Omit all optional scopes for a normal turn. At most one of `model_selection` (catalog ID and current digest), `web_search_query` (one approved public query, at most 300 characters), or `diagnostic_approval` (one named built-in channel and one approved test) may be present. A connection/model-list test sends the channel credential; a DNS/TCP/TLS `network_probe` does not. Do not infer permission from model text. For Studio, use the manual channel test if needed.

The default media choice is Auto, separate from the chat LLM. Refresh the catalog and ask the user to choose again on `model_selection_catalog_changed`; do not substitute a model. Existing exact retries keep the same request key and body, and a new choice uses a new key. A selected model constrains proposals only, not generation. Edits require review and human confirmation. Treat `run.output.business_observation` (or the same field on the linked historical message) as proposal-revision evidence, NOT an execution or billing receipt. Unknown historical counts are `null`, not zero. Conversation success only means the conversation finished. Use the action card, original job and deliverable asset to establish media state; the Assistant cannot clean records or files.

Retrying an older proposal revision after it was replaced returns `created=false` and `action.status=superseded`. The `version` identifies that revision; `current_version` identifies the latest one. Its review and cost estimate are historical, not the newer revision’s job or approval receipt. Read `GET /v1/admin/assistant/actions/{action_id}` to retrieve the current proposal without resubmitting. Withdrawn proposal contents remain erased.

## 媒体下载与自动生成的 SDK

`/generated/{filename}`、`/uploads/{filename}` 和 `/v1/admin/media/{area}/{filename}` 各自提供 GET、HEAD。新版 OpenAPI 为这两种方法提供固定的独立操作名，后缀分别是 `__get` 和 `__head`。如果 SDK 从旧 OpenAPI 生成，请重新生成并确认下载调用实际发送 GET。现有 HTTP 路径和鉴权方式继续适用。

GET 的 200 和 206 响应请读取文件字节。HEAD 通过响应头提供元数据，响应体为空。分段下载仍用 `Range` 请求头，并读取响应的 `Content-Range`。

## SVG 和参考图

旧上传目录中的 SVG 和 SVGZ 返回 404。参考图如果来自已有 SVG，可先把可信文件转换为 PNG，再走正常上传。经过静态 SVG 检查的生成作品走产物目录下载。已发布的分层图片组继续通过作品和任务详情读取，撤下层组后其成员也不再可用。

## 管理记录清理 / Administrative record cleanup

| 操作 | 只读目标预览 | 执行 / 取消 |
| --- | --- | --- |
| 已选终态任务记录 | `POST /v1/admin/jobs/cleanup/preview`，传非空 `job_ids` 列表（最多 500）；可选非空终态 `statuses` 与正整数 `limit`（不得小于选择数量） | `POST /v1/admin/jobs/cleanup` / `POST /v1/admin/jobs/cleanup/cancel` |
| 保留策略 | `POST /v1/admin/maintenance/retention/preview`，可选 `older_than_days`（默认 30）、`limit`（每类默认 500，最多 5000）、`include_jobs`、`include_assistant_sessions`（布尔值，均默认 true） | `POST /v1/admin/maintenance/retention/clean` / `POST /v1/admin/maintenance/retention/cancel` |

这两类操作仅供当前有效管理员会话使用，网关 API Key 不适用。第一步获取 `data.preview_id`、精确任务/会话 ID 清单、关联影响、`expires_at` 和 `requires_confirm`；保留策略还返回冻结的绝对截止时间。同时获得 `csrf_token`。完整展示目标后，用户必须再次主动确认。第二步仅提交 `{"preview_id":"…","confirm":"CLEAN"}`（保留策略短语为 `CLEAN_OLD_RECORDS`），并带 `X-AngeMedia-Action-CSRF`、管理会话 Cookie 与会话上下文头；取消只传 `preview_id`，同样需要认证和 CSRF。令牌不要写入日志、URL 或聊天模型输入。

预览最多有效 120 秒，与当前登录会话和操作种类绑定；范围或关联变化、过期、重新登录、取消或重复确认均不可再次使用。同类新预览会使旧票据失效。收到 `cleanup_preview_unavailable`、`cleanup_scope_changed` 等错误，请重新预览和人工确认；`cleanup_scope_too_large` 请缩小批次。空清单和运行中任务不可清理；活跃助手运行不纳入保留清理。旧只传筛选条件和确认短语的请求不再有效。记录清理保留作品及本地媒体文件，可解除其任务关联；并非清空生成历史。

For both record-only operations above, a current administrator session is required. Display the exact IDs, related changes and expiry returned by the preview; only after explicit human confirmation send the preview ID, required phrase and returned CSRF header with the same session. Cancel sends the preview ID with the same header. Previews expire in 120 seconds and cannot be reused after scope changes, a different login, cancellation or consumption. Refresh and ask again, or lower the batch size if it is too large. A legacy phrase-only or filter-only request is rejected. Active work is retained; records may be removed or unlinked, but these operations do not delete assets or media files.

## 生成历史与文件清理 / History and file cleanup

旧的 `DELETE /v1/generated-files/orphans`、`DELETE /v1/history`（包括 `also_delete_files=false`）返回 HTTP 409，`detail.code=bulk_file_cleanup_requires_preview`。读取生成历史和清单的 GET 接口保持可用；孤立文件清单仅供查看，不是删除授权。不要重试旧接口、将错误当成成功，或循环单文件 DELETE 模拟批量清理。需要减少任务记录时用上面的预览流程；要处理单件作品时从资产页核对并删除。

单件 `DELETE /v1/generated-files/{filename}` 仅删除没有作品/生成历史引用的普通顶层独立文件；生成正在运行、引用无法确认或文件受保护时拒绝，返回 `409 generated_file_protected` 等错误。不会连带删除历史记录，成功响应 `file_status=deleted`、`deleted_records=0`。单件 `DELETE /v1/assets/{asset_id}` 继续独立处理图库条目，`file_status` 区分 `deleted`（文件删除）、`already_missing`（文件已缺失）、`retained_referenced`（有其他引用，保留文件）、`retained_generation_in_progress`（生成过程中保留文件）。分层作品通过原有组操作处理。被报错的文件/记录不应宣称已清理，文件与数据库操作不保证跨存储介质一起回滚。

Legacy bulk DELETE endpoints for orphans and history (with or without files) return HTTP 409 / `bulk_file_cleanup_requires_preview`. Their GET inventory/history endpoints remain available; an orphan listing is not delete authorization. Use reviewed record cleanup or individual asset management instead; never emulate bulk deletion by looping individual requests. The single generated-file endpoint only removes an eligible standalone unreferenced file and never deletes history records. Generation in progress or a protected reference can block it. Individual asset removal distinguishes actual deletion, already missing, and a file retained because it is referenced or generation is in progress. Check `file_status` and actual records rather than treating every successful response as physical deletion.
