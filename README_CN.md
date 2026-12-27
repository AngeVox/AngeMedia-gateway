# AngeMedia Gateway

[English](README.md) | [简体中文](README_CN.md)

AngeMedia Gateway 是一个面向 AI Agent、OpenAI-compatible 客户端、New API、自托管 NAS 和私有媒体工作流的图片/视频生成网关。

它提供稳定的生成接口、渠道路由、队列执行、受保护本地媒体存储，以及面向运维和创作者的 Web Studio。

当前分支包含 v0.2.15 源码。安装包和版本标签请查看 [GitHub Releases](https://github.com/AngeVox/AngeMedia-gateway/releases)。

## 项目简介

AngeMedia Gateway 把多家图片和视频生成渠道收口到同一套 API 与 Web Studio 中。它适合本地部署、私有集成、Agent 工具调用和需要统一管理生成任务的团队使用。

## 核心功能

- OpenAI-compatible 图片生成接口：`POST /v1/images/generations`。
- 异步视频任务接口：`POST /v1/videos`，状态查询：`GET /v1/videos/{task_id}`。
- 面向成本与能力的图片路由：SiliconFlow Kolors、ModelScope、Pollinations、OpenAI-compatible Image、ByteDance Seedream 和显式 Agnes Image 渠道。
- 图片编辑能力由 catalog 驱动：支持 SiliconFlow/Kolors、Qwen Image Edit、OpenAI GPT Image 2.5、Seedream 5、Pollinations Edit 等已声明能力。
- 可显式选择 Agnes Video 2.5 和 2.5 Flash。API 保留 v2.0 作为兼容默认值，使用前请核对渠道账号权限。
- fnOS/FYGO 离线包含 x86_64 和 ARM64 依赖。可在应用设置中恢复管理员凭据，修改前会备份数据库。
- DockerHub 发布镜像使用同一个多架构清单，同时支持 `linux/amd64` 与 `linux/arm64`。
- 队列优先执行：SQLite 持久化任务状态，单机安装可使用无 Broker 的本地队列，高并发场景仍可选 Redis/Celery worker。
- 生成媒体本地化到受控 `/generated/*` 和 `/uploads/*` 路径。
- Web Studio 覆盖生成、任务、资产、渠道、诊断、API 密钥和小助手设置。
- Prompt Copilot 与 AngeMedia 助手支持媒体规划和工具辅助排障。助手提出的生成方案由你确认后执行。

## 快速开始

需要 Python 3.11 或更高版本。fnOS 套件使用 Python 3.12，Docker 使用 Python 3.11。

```bash
git clone https://github.com/AngeVox/angemedia-gateway.git
cd angemedia-gateway
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='换成足够长的随机密码'
python -m uvicorn scripts.angemedia_gateway.server:app --host 127.0.0.1 --port 9890
```

v0.2.15 验证过的依赖组合沿用 v0.2.13 的原始版本，并加入原生助手运行依赖。应用、CI、Docker 与 fnOS 共用 `requirements.lock`。只有在主动刷新依赖范围时才使用 `requirements.txt`。

打开 Web Studio：

```text
http://localhost:9890/studio
```

健康检查：

```bash
curl http://localhost:9890/health
```

## Docker Compose

仓库内 Compose 栈会启动 gateway、Redis、dispatcher 和 worker。容器监听 `8000`，默认 Compose 映射宿主端口 `9892` 到 `8000`。
正式发布镜像同时支持 `linux/amd64` 与 `linux/arm64`，Docker 会自动选择当前设备对应的架构。

```bash
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='换成足够长的随机密码'
export GATEWAY_API_KEY='换成足够长的随机网关密钥'
export PUBLIC_BASE_URL='https://media.example.com'
docker compose up -d --build
```

把 `PUBLIC_BASE_URL` 设成 API 客户端能访问的地址。通过反向代理访问时填外部 HTTPS 地址。局域网直连可以用 `http://192.168.1.10:9892`，端口应与宿主映射一致。未设置或留空时，Compose 沿用原来的默认值 `http://localhost:9892`，不会因为缺少此变量而中断启动或升级。这个默认地址仅适合网关本机访问。如果从其他设备访问或修改过宿主映射端口，请在 Compose 环境变量中（例如 `.env` 文件）明确填写客户端可访问的地址。

如果之前在 Studio → 系统保存过公开访问地址，请与 Compose 中的地址保持一致。修改环境变量后执行 `docker compose up -d`，使受影响的服务重新创建。Studio → 诊断可查看当前生成文件地址的实际前缀；从其他设备调用 API 前建议先核对。

浏览器打开客户端可访问的地址，并在末尾加上 `/studio`。启用文生图渠道和本地保存后，在另一台机器设置 `GATEWAY_API_KEY`，用 `curl` 和 `jq` 验证出图和下载。

```bash
BASE=https://media.example.com
url=$(curl -fsS "$BASE/v1/images/generations" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"A cat on a windowsill","response_format":"url"}' | jq -er '.data[0].url')
case "$url" in "$BASE"/generated/*) ;; *) printf 'Unexpected media URL: %s\n' "$url" >&2; exit 1 ;; esac
curl -fsS -H "Authorization: Bearer $GATEWAY_API_KEY" "$url" -o result.png
```

运行数据通过命名卷挂载到容器内 `/app/state`、`/app/generated` 和 `/app/uploads`。

## fnOS / FYGO 部署

fnOS/FYGO 包继续保留 AngeMedia 自己的 `9892` HTTP 端口。若宿主提供统一网关或反向代理功能，可以把它作为**可选部署适配层**放在 AngeMedia 前面：

```text
fnOS 统一网关 / 反向代理 -> AngeMedia :9892
```

Provider、鉴权、队列、媒体存储和核心 API 路由不能依赖宿主网关；直连 `:9892` 必须始终可作为兼容与故障恢复入口。启用宿主网关后应验证流式响应、multipart 上传、转发头、请求体大小/超时，以及带鉴权的 `/generated/*` / `/uploads/*` 访问。

从 v0.2.13 开始，fnOS 新安装默认使用无 Broker 的本地队列，不再要求安装 fnOS Redis 套件，也不再占用或要求宿主机 6379 端口。已有安装升级时保留原队列后端，因此已经使用 Redis/Celery 的部署不会被自动切换；需要更高并发或已有自管 Redis 的用户仍可继续使用 Redis/Celery 高级后端。受管 fnOS 套件可在 Studio > 系统中检测已保存 Redis 或本机 `127.0.0.1:6379`，也可手工填写 Docker 映射地址；只有没有活跃任务/dispatch 且 Redis PING 通过时才允许切换，进程切换失败会自动恢复原 backend。

从 v0.2.13 升级前请先按[升级步骤](docs/UPGRADE_PREFLIGHT.md)演练。API 客户端可查阅 [SDK 兼容性说明](docs/SDK_COMPATIBILITY.md)。

## 配置

可以复制 `.env.example`，也可以直接设置环境变量。只配置你实际要用的渠道。

```env
ADMIN_USERNAME=admin
ADMIN_DEFAULT_PASSWORD=换成足够长的随机密码
GATEWAY_API_KEY=换成足够长的随机网关密钥

SILICONFLOW_API_KEY=
MODELSCOPE_API_KEY=
POLLINATIONS_API_KEY=
AGNES_API_KEY=

OPENAI_IMAGE_API_KEY=
OPENAI_IMAGE_BASE_URL=https://api.openai.com/v1
OPENAI_IMAGE_MODEL=gpt-image-2.5-sunburst

ANGE_LLM_ENABLED=false
ANGE_LLM_BASE_URL=
ANGE_LLM_API_KEY=
ANGE_LLM_MODEL=

IMAGE_PROVIDER_TIMEOUT=300
VIDEO_PROVIDER_TIMEOUT=900
```

Provider credential 是运行时密钥。不要提交真实密钥、本地数据库、生成媒体或 `.env.*` 文件。

### Provider 网络与参考图传输

- 管理员保存的 Provider endpoint 可以使用 localhost、局域网/私网地址、CGNAT/ULA、split DNS 或公网中转地址。这类地址属于管理员显式授权的 Provider 能力，不等同于用户随意提交的媒体 URL。
- Provider 请求默认直连。需要代理时，请在 Web Studio 中配置全局或单 Provider 的 `explicit_proxy`。AngeMedia 始终保持 `trust_env=False`，不会静默继承宿主机的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`。
- 即使上游模型只接受公网 URL，也可以直接上传本地图或选择 AngeMedia 资产。配置 External HTTP Reference Relay 后，AngeMedia 会自动上传受控本地图并把短时公网 URL 交给上游；手填公网 URL 继续作为高级备用入口。
- 用户提交的远程媒体下载仍走更严格的 SSRF 与重定向校验；Provider endpoint 授权和 Reference Relay 不会放宽这条边界。

只读检查上游模型变化：`python scripts/audit_upstream_models.py`。它只生成审核报告，不会自动修改或启用 catalog 模型。

## API 示例

生成图片：

```bash
curl -X POST http://localhost:9890/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"prompt":"a cinematic orange cat wearing sunglasses on a neon city street","size":"1024x1024","response_format":"url"}'
```

通过 SiliconFlow/Kolors 做图生图：

```bash
curl -X POST http://localhost:9890/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"kolors","prompt":"keep the main subject and composition, convert the image into a clean cinematic poster style","image":"https://example.com/input.png","size":"1024x1024","response_format":"url"}'
```

提交 Agnes Video 任务：

```bash
curl -X POST http://localhost:9890/v1/videos \
  -H "Content-Type: application/json" \
  -d '{"model":"agnes-video-2.5","prompt":"A cinematic shot of a cat walking through a neon rainy street, smooth camera tracking, filmic lighting.","seconds":"5","size":"720P","aspect_ratio":"16:9","mode":"text"}'
```

生成前路由：

```bash
curl -X POST http://localhost:9890/v1/media/route \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Create a realistic commercial portrait with neon city lighting"}'
```

配置 `GATEWAY_API_KEY` 后，API-mode 请求应带：

```http
Authorization: Bearer <GATEWAY_API_KEY>
```

Gateway API Key 不是管理员会话凭据。

## Web Studio

Web Studio 入口是 `GET /studio` 和 `GET /`。

- Dashboard：队列状态、最近任务、失败、资产和存储摘要。
- 生成图片：渠道、模型、操作、尺寸、参考图、Prompt Copilot 和结果预览。
- 生成视频：catalog-aware Agnes Video 2.5 / v2.0，支持 text、keyframe、reference 与旧帧数式合同。
- 任务：分页状态、安全详情、事件、尝试、诊断和关联资产。
- 资产：生成或上传的媒体，以及任务和模型摘要。
- 渠道：内置和自定义渠道配置、连接测试。
- 诊断：运行时、队列、媒体和失败摘要。
- 小助手：限定在 AngeMedia 范围内的帮助，并可配置 OpenAI-compatible LLM。
- API 密钥：创建和撤销 API-mode key。

Studio 是静态 JavaScript，不需要前端构建步骤。

## 渠道

图片渠道包括：

- SiliconFlow/Kolors：默认链图片生成，以及稳定图生图路径。
- ModelScope：Qwen Image、FLUX Krea、Z-Image 和 Z-Image Turbo。
- OpenAI-compatible Image：显式高质量付费或私有端点。
- Pollinations 和 ByteDance Seedream：可选实验渠道。
- Agnes Image：显式 Agnes 图片模型渠道；需要有意选择，不作为默认图生图承诺。

视频请求兼容默认值仍为 Agnes Video v2.0，不代表已确认当前可用。目录将带日期的公开政策与实际账户权限、生成证据分开表达。其他视频适配器应视为后续渠道工作，只有具备真实 adapter、catalog entry 和测试后才应作为可用渠道呈现。

UI 面向用户使用“渠道”；后端仍兼容历史 `provider` 字段。

## 安全说明

- Admin API 需要 HttpOnly 管理员会话。
- Gateway API Key 只用于 API-mode 生成和受保护媒体访问。
- `/generated/*` 和 `/uploads/*` 是受控媒体路径，需要认证访问。
- Provider signed URL 会由服务端下载并本地化后再返回。
- 公开和管理摘要不返回 raw provider response、request hash、signed URL、data URL、API key、Authorization header 或本地文件系统路径。
- 真实 provider key 只应存在于本地运行配置中。

## 更多文档

- [CHANGELOG.md](CHANGELOG.md)：版本记录。
- [旧 SDK 迁移指南](docs/SDK_COMPATIBILITY.md)
- [SKILL.md](SKILL.md)：Agent skill 入口。
- [docs/SKILL_IMAGE_GENERATION.md](docs/SKILL_IMAGE_GENERATION.md)：图片生成说明。
- [docs/SKILL_VIDEO_GENERATION.md](docs/SKILL_VIDEO_GENERATION.md)：视频生成说明。
- [docs/SKILL_MEDIA_ROUTING.md](docs/SKILL_MEDIA_ROUTING.md)：渠道和模型路由。
- [docs/SKILL_PROMPT_ENHANCEMENT.md](docs/SKILL_PROMPT_ENHANCEMENT.md)：提示词增强规则。
- [docs/MODEL_RESOLUTION_REFERENCE.md](docs/MODEL_RESOLUTION_REFERENCE.md)：尺寸和分辨率参考。
- [docs/AGNES_VIDEO_CALL_EXAMPLES.md](docs/AGNES_VIDEO_CALL_EXAMPLES.md)：Agnes Video 示例。
- [docs/VIDEO_ADAPTER_DESIGN.md](docs/VIDEO_ADAPTER_DESIGN.md) 和 [docs/video_channels/ADAPTER_CONTRACT.md](docs/video_channels/ADAPTER_CONTRACT.md)：视频适配器贡献说明。
- [docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md](docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md)：小助手输出 schema。

`docs/assistant/` 下是应用运行时小助手资源，不是第二套公开 skill 包。可分发的 Agent skill 包位于 `skill/`。

## License

Apache-2.0 License。
