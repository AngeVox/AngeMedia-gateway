# Optional assistant web search

[简体中文](#简体中文)

AngeMedia can search public web information in the Assistant without running a browser. This feature is off by default and does not affect local knowledge, image/video generation, or normal conversations. It is available after you configure the Assistant's usual language model and a supported search backend.

## Choose a search service

Set these environment variables for the API service, then recreate or restart that service. The included Compose templates pass them through; keep any API key out of source control.

| Backend | Configuration |
| --- | --- |
| Disabled (default) | `ANGE_WEB_SEARCH_BACKEND=disabled` |
| Your own SearXNG | `ANGE_WEB_SEARCH_BACKEND=searxng`, `ANGE_WEB_SEARCH_SEARXNG_URL=http://searxng:8080` |
| Brave Search | `ANGE_WEB_SEARCH_BACKEND=brave`, `ANGE_WEB_SEARCH_BRAVE_API_KEY` set to your own search API key |

The SearXNG URL must point to a service you trust and can reach from the AngeMedia API container. Enable JSON responses in its search settings (`search.formats` includes `json`). AngeMedia uses its fixed `/search` endpoint. A public SearXNG instance may reject JSON requests or be unreliable, so your own instance is recommended. Even a self-hosted instance may forward queries to external search engines. See [SearXNG Search API](https://docs.searxng.org/dev/search_api.html).

Brave Search requires separate credentials and may incur charges under your plan. It does not reuse any media-generation or chat API key. See [Brave Search API](https://api-dashboard.search.brave.com/documentation/services/web-search).

## When to use it

In the Assistant, turn on **Search the web** for the current question (up to 300 characters). This sends the current question as the public search query. The switch resets after this turn. Use general topics or public model names, not local paths, account details, private messages, passwords, keys, task or request IDs, or diagnostic logs. The external search service receives only this turn’s approved query, not the conversation history, job data or provider configuration. Query protection rejects common sensitive inputs, but cannot recognize all private information. If a search is blocked, remove private details and enable search again after editing. AngeMedia does not rewrite or automatically send a rejected query.

Each conversation turn may make at most one bounded search request. Results contain a short excerpt and source link, not a verified full-page reading. Opening a source link is your choice; the gateway never follows result links. Search may be unavailable or rate-limited, and an empty or failed search does not prove a model or feature has been retired. Search mode does not run media-generation or local diagnostic tools; use a separate normal turn for those tasks. Exact media-model selection and diagnostic approval cannot be combined with a search turn.

Each answer keeps its own sources and lookup time in the conversation. Reopening an earlier answer or loading older messages does not start a new search. If the app restarts after reserving the search but before recording its result, the Assistant cannot confirm whether it was sent.

## API

Authenticated Studio clients can check `GET /v1/admin/assistant/web-search/status`. The response is `{"enabled":true}` when a backend is configured; it does not guarantee upstream service availability.

In a search turn, the chat model receives the approved query and language, then the returned snippets. The gateway quotes excerpts from the current source cards. Model interpretations are shown separately with numbered source references and are not independently verified. Historical operational context retains only search status and source numbers/domains, not external snippets or model interpretations. Normal conversations still send bounded chat history to the configured chat model; disabling web search does not disable model traffic.

When submitting `POST /v1/admin/assistant/conversations/{session_id}/runs`, send an optional `web_search_query` string (maximum 300 characters) only after the user explicitly approves it. Omit it for a normal turn. A repeated request must use the original request key and unchanged body; search is not reissued automatically after a worker restart. An invalid or sensitive approved query is rejected with HTTP 422 and `detail.code: invalid_public_search_query`; ask the user to edit and approve again rather than silently changing the query. Completed runs expose the safe observation under `run.output.web_search`.

# 简体中文

AngeMedia 小助手可以联网查询公开资料，不需要安装浏览器。此功能默认关闭，不影响本地知识库、平时聊天和图片、视频生成。先配置小助手平时使用的语言模型，再按需要选择一个搜索服务。

## 配置搜索服务

在 API 服务的环境变量中设置以下选项，并重新创建或启动该服务。项目提供的 Docker Compose 配置已支持这些变量。API 密钥请勿写入公开仓库。

| 搜索服务 | 配置 |
| --- | --- |
| 关闭（默认） | `ANGE_WEB_SEARCH_BACKEND=disabled` |
| 自建 SearXNG | `ANGE_WEB_SEARCH_BACKEND=searxng`，`ANGE_WEB_SEARCH_SEARXNG_URL=http://searxng:8080` |
| Brave Search | `ANGE_WEB_SEARCH_BACKEND=brave`，将自己的搜索密钥写入 `ANGE_WEB_SEARCH_BRAVE_API_KEY` |

请选择可信且可从 AngeMedia API 服务访问的 SearXNG 地址。请在 SearXNG 的搜索设置中启用 JSON 输出（`search.formats` 包含 `json`）。AngeMedia 只使用固定的 `/search` 接口。公共实例可能禁用 JSON 或限制访问。可使用自己的实例。即使是自建服务，也可能把搜索词交给外部搜索引擎。参阅 [SearXNG 搜索接口说明](https://docs.searxng.org/dev/search_api.html)。

Brave Search 需要单独的搜索密钥，可能按你的套餐收费，和原来的图像、视频或聊天模型密钥无关。参阅 [Brave Search 接口说明](https://api-dashboard.search.brave.com/documentation/services/web-search)。

## 如何使用

在小助手中按需打开 **联网搜索** 开关（问题最多 300 字）。开启后将本轮问题作为公开搜索词发送给搜索服务，下一轮自动关闭。可以查询普通问题、公开模型名称和使用资料，但请不要填内网地址、账号信息、私密对话、密码、密钥、任务或请求编号以及故障日志。搜索服务只收到本轮确认的问题，不会收到聊天历史、任务信息或渠道配置。系统会拦截常见的敏感内容，但无法识别所有私人信息。搜索被拦截时，请移除私密内容，修改问题后重新开启联网。AngeMedia 不会自动改写或发送被拒绝的查询。

每轮最多发送一次搜索请求。回答附搜索摘要、时间和来源链接；需要核实原文时，请手动打开来源。没有搜到结果时，可直接向服务商查询该型号。联网查询这一轮不会同时调用生成或本地诊断工具；需要排查任务或生成媒体时，另起一轮正常对话即可。联网查询、精确媒体型号选择和主动诊断授权不能同时用于一轮。

来源和查询时间跟着对应的回答保存，重新打开会话或翻看旧消息不会再次搜索。如果服务在预留搜索后中断，且没有记录到结果，助手会说明无法确认是否已发送。

## API 接入

已登录的 Studio 客户端可以调用 `GET /v1/admin/assistant/web-search/status` 查询是否配置了搜索服务；`enabled=true` 表示开关已开启；上游能否返回结果取决于实际搜索请求。

搜索轮的对话模型仅接收批准的查询与语言，随后接收本轮搜索摘要。答复引用本轮来源卡原摘要，单独展示模型对这些摘要的解读及来源编号。解读未经独立核实，不是操作授权。普通轮的历史上下文只保留搜索状态、来源编号和域名，不带回来源指令或模型解读。普通对话仍会向所配置的推理端发送有界历史，关闭搜索不等于关闭模型流量。

调用 `POST /v1/admin/assistant/conversations/{session_id}/runs` 时，只在用户明确同意后传入可选的 `web_search_query` 字符串（最多 300 字符）。普通对话不传该字段。重放同一请求必须保持原请求标识和内容，后台服务重启后不会自动重发搜索请求。查询格式无效或含常见私密内容时返回 HTTP 422，`detail.code` 为 `invalid_public_search_query`；客户端应请用户修改并重新授权，而非自动改写发送。已完成运行的安全搜索结果位于 `run.output.web_search`。
