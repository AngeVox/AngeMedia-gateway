# Changelog / 版本记录

## [v0.2.16]

### 中文

- 工作台提供新版侧栏与经典布局，明暗主题可单独切换。参考图可上传，也可按原文件名从素材库搜索；翻页后保留已选图片。
- 小助手可以为你选定的型号起草生成方案，确认后才提交。只优化提示词时，原来的渠道、型号、尺寸和参考图保持不变。遇到无法建卡的参数时给出提示，可以修改后继续。
- 按需搜索公开资料，默认关闭，每轮单独开启，搜索来源随原回答保存。也可让助手查询指定时间内的全部任务，例如过去 24 小时的失败任务。
- 区分视频处理、下载和已生成作品。渠道结果缺失或下载到损坏文件时，不会显示为可用作品；继续查看原任务即可。
- 改善中断后的任务恢复和渠道错误提示。提交结果未知、余额异常时，先到对应渠道核对原请求和账单，避免重复计费。
- 显式选择图片或视频型号、渠道后，不会悄悄换成其他型号。API 的路由预览也保留所选型号。

**升级已有安装（含 v0.2.15）：** 停止写入，备份数据库、配置和素材，升级后重新检查渠道连接。旧版 SDK 使用管理员 Cookie 时需带上会话标记；使用 OpenAPI 生成的客户端需更新媒体 GET/HEAD 方法。回退需用旧版恢复升级前的完整备份，飞牛可能禁止直接降级。[升级步骤](https://github.com/AngeVox/AngeMedia-gateway/blob/main/docs/UPGRADE_PREFLIGHT.md) · [SDK 迁移](https://github.com/AngeVox/AngeMedia-gateway/blob/main/docs/SDK_COMPATIBILITY.md)

### English

- Choose a modern sidebar or the classic layout, separately from light and dark mode. Upload a reference image or search the library by original filename; selections stay in place as you browse pages.
- Ask the assistant to prepare a proposal for your chosen model and confirm to submit. Applying a prompt preserves the provider, model, size and references. If proposal parameters need correction, the assistant explains the issue so you can continue.
- Search public information on demand. Search is off by default and enabled for one turn at a time; sources stay with the original answer. Ask for job totals over a specified time range, such as failures in the past 24 hours.
- Video processing, downloads and finished works have separate statuses. Missing results or damaged downloaded files cannot be opened as finished works; check the original job.
- Improved job recovery after interruptions and clearer channel errors. When submission or billing is uncertain, check the original request and billing record at the provider before submitting again.
- Explicit image or video model and channel selections are preserved, including in the API routing preview.

**Upgrading an existing install (including v0.2.15):** Stop writes, back up the database, configuration and media, and recheck provider connections after upgrading. Older SDK clients using admin cookies need the session context; regenerate OpenAPI clients for updated media GET/HEAD methods. To roll back, restore the pre-upgrade backup with the old version. fnOS may block a direct downgrade. [Upgrade steps](https://github.com/AngeVox/AngeMedia-gateway/blob/main/docs/UPGRADE_PREFLIGHT.md) · [SDK migration](https://github.com/AngeVox/AngeMedia-gateway/blob/main/docs/SDK_COMPATIBILITY.md)

## [v0.2.15] - 2026-11-27

- 精简创作页，按账号显示魔搭可选型号，图片编辑缺参考图时提示；双语任务和作品详情更清楚。
- Agnes 视频提交最多等待 45 秒取得任务号。队列已满或提交未确认时分别提示，均不会自动重提。
- 助手支持按账号保存会话、恢复活动和使用工具，确认提案后才提交生成。
- 升级工具区分已拒绝的旧提交与结果未知的任务；媒体读取和清理使用受保护的存储位置。
- Studio adds a compact creation view, account-aware ModelScope model choices, missing-reference prompts and clearer bilingual job and asset details.
- Agnes video waits up to 45 seconds for a task ID. A full queue or uncertain submission will not trigger an automatic resubmission.
- The assistant adds account-scoped conversations, resumable activity and tools. Generation proposals require confirmation.
- Upgrade inventory distinguishes rejected submissions from unknown results. Media reads and cleanup use protected storage locations.

[Release v0.2.15](https://github.com/AngeVox/AngeMedia-gateway/releases/tag/v0.2.15)

## [v0.2.13] - 2026-09-13

- 飞牛新装默认使用本地队列，无需 Redis。已有 Redis/Celery 安装保留原后端；可在系统设置中管理队列。
- 可分别设置各渠道的地址和代理。需要公网参考图的模型可以使用参考图中转。保存的密钥和代理凭据不会显示在状态页。
- New fnOS installs use the local queue without Redis. Existing Redis/Celery installs keep their queue. Manage the backend in System settings.
- Set addresses and proxies per provider. A reference relay can serve local images to models that require public URLs. Stored credentials stay hidden in provider and relay status.

## [v0.2.12] - 2026-09-12

- 增加图片编辑、遮罩与多参考图输入，按型号显示可用选项。兼容渠道仅在显式配置后支持编辑；新增 Agnes Image 2.5 Flash、Agnes Video 2.5 等型号。
- 修复 Agnes 任务号处理和视频查询，延长魔搭异步任务的轮询窗口。图片和视频渠道可分别设置地址。
- Image editing adds ordered reference images and masks where supported. Custom providers must explicitly enable editing. New choices include Agnes Image 2.5 Flash and Agnes Video 2.5.
- Fixed Agnes task identifiers and video polling, extended the polling window for ModelScope, and separated image and video endpoint settings.

## [v0.2.11] - 2026-07-22

- 支持 Agnes 视频结果的新格式，区分缺失与不可用的链接；提交返回 503 且未获得任务号时，不会自动重提。更新 Agnes Image 2.1 的尺寸和比例选项。
- 飞牛设置支持重置管理员凭据，先备份数据库再注销旧会话。飞牛离线包和 Docker 镜像支持 x86_64、ARM64。
- Updated Agnes video status and result links, including guidance for a 503 without a task ID. Updated size and aspect ratio settings for Agnes Image 2.1.
- fnOS can back up the database and reset admin credentials, invalidating old sessions. fnOS packages and Docker images support x86_64 and ARM64.

## [v0.2.1] - 2026-07-03

- 工作台加入图片与视频生成、任务、素材、渠道、诊断和 API 密钥管理。图片及视频任务按队列执行，上传和生成的文件受访问控制保护。
- Studio adds image and video creation, jobs, assets, channels, diagnostics and API keys. Generation runs through a queue. Uploaded and generated media require authenticated access.
