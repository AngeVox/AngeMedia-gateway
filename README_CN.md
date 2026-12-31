# AngeMedia Gateway

[English](README.md) | [简体中文](README_CN.md)

在电脑或 NAS 上打开 AngeMedia，选一个渠道，写下想画的内容，就能生成图片或视频。模型在服务商一侧运行，本机不用装显卡。任务、上传的参考图和已保存的作品可以在同一个工作台里找到。

**源码版本：v0.2.16** · [已发布的安装包](https://github.com/AngeVox/AngeMedia-gateway/releases)

- [第一次创作](docs/STUDIO_CREATION_CN.md)：连接渠道，上传参考图，找到生成的作品。
- [接入自己的软件](#api-示例)：用网关密钥调用图片接口或提交视频任务。
- [升级已有安装](docs/UPGRADE_PREFLIGHT.md)：先备份数据库、配置和素材，保留能恢复旧版的副本。

小助手可以整理提示词，或按你选的型号起草一张确认卡。点确认才提交生成；只应用提示词不会改动型号和参数。费用和可用型号由渠道账号决定。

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

源码安装使用 `requirements.lock` 中锁定的依赖版本。

打开 Web Studio：

```text
http://localhost:9890/studio
```

健康检查：

```bash
curl http://localhost:9890/health
```

`/v1/models` 里的 `mock` 和 `mock-model` 是同一个本地测试渠道，不会被自动选中。

## Docker Compose

新版的发布说明会列出 Docker Hub 镜像和多架构摘要。需要固定版本时，请复制该版本的 `仓库名@sha256:…`。若主机已缓存这份网关镜像和 Compose 指定的 Redis 镜像，可把 `ANGEMEDIA_IMAGE` 设为本机能用 `docker image inspect` 找到的摘要引用或已核验的导入标签，再运行 `docker compose up -d --no-build --pull never`。这样启动时不用连接镜像仓库；生成图片或视频仍需要已配置且可访问的渠道。

仓库内 Compose 栈会启动 gateway、Redis、dispatcher 和 worker。容器监听 `8000`，默认 Compose 映射宿主端口 `9892` 到 `8000`。
正式发布镜像同时支持 `linux/amd64` 与 `linux/arm64`，Docker 会自动选择当前设备对应的架构。

```bash
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='换成足够长的随机密码'
export GATEWAY_API_KEY='换成足够长的随机网关密钥'
export PUBLIC_BASE_URL='https://media.example.com'
docker compose up -d --build
```

把 `PUBLIC_BASE_URL` 设成 API 客户端能访问的地址。通过反向代理访问时填外部 HTTPS 地址。局域网直连可以用 `http://YOUR_NAS_IP:9892`，端口应与宿主映射一致。未设置或留空时，Compose 沿用原来的默认值 `http://localhost:9892`，不会因为缺少此变量而中断启动或升级。这个默认地址仅适合网关本机访问。如果从其他设备访问或修改过宿主映射端口，请在 Compose 环境变量中（例如 `.env` 文件）明确填写客户端可访问的地址。

如果之前在 Studio → 系统保存过公开访问地址，请与 Compose 中的地址保持一致。修改环境变量后执行 `docker compose up -d`，使受影响的服务重新创建。Studio → 诊断可查看当前生成文件地址的实际前缀；从其他设备调用 API 前先核对这个地址。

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

原生 fnOS/FYGO 套件要求飞牛系统 `1.2.1200` 或以上，以支持系统动态端口检查。HTTP 端口默认 `9892`，安装时可选择其他空闲端口。较旧系统可继续使用已安装的套件，待系统兼容后再升级。若宿主提供统一网关或反向代理功能，可以把它作为**可选部署适配层**放在 AngeMedia 前面：

```text
fnOS 统一网关 / 反向代理 -> AngeMedia :9892
```

Provider、鉴权、队列、媒体存储和核心 API 路由不能依赖宿主网关；直连所选端口（默认 `9892`）始终可作为兼容与故障恢复入口。启用宿主网关后应验证流式响应、multipart 上传、转发头、请求体大小/超时，以及带鉴权的 `/generated/*` / `/uploads/*` 访问。

从 v0.2.13 开始，fnOS 新安装默认使用无 Broker 的本地队列，不再要求安装 fnOS Redis 套件，也不再占用或要求宿主机 6379 端口。已有安装升级时保留原队列后端，因此已经使用 Redis/Celery 的部署不会被自动切换；需要更高并发或已有自管 Redis 的用户仍可继续使用 Redis/Celery 高级后端。受管 fnOS 套件可在 Studio > 系统中检测已保存 Redis 或本机 `127.0.0.1:6379`，也可手工填写 Docker 映射地址；只有没有活跃任务/dispatch 且 Redis PING 通过时才允许切换，进程切换失败会自动恢复原 backend。

在飞牛应用中心保存配置时，即使只修改端口，也会重置管理员账号和密码，并使已有登录会话失效。队列后端和渠道设置保持不变。

卸载前请备份数据库、配置及素材（包括共享目录）。默认选项不会由本应用主动删除数据。选择删除会清除套件数据目录内的数据库、生成及上传素材、日志、运行文件和 Python 虚拟环境。本应用不主动清理其他共享目录或配置目录，飞牛系统可能另有处理规则，请在卸载后核对所需数据。

升级已有安装前（包括 v0.2.13、v0.2.15），请先按[升级步骤](docs/UPGRADE_PREFLIGHT.md)备份并用副本检查。升级后请重新检查渠道连接。使用管理员 Cookie 的 SDK 需提供会话标记，详见 [SDK 兼容性说明](docs/SDK_COMPATIBILITY.md)。如需回退，请用升级前的完整备份恢复旧版。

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

ANGE_ASSISTANT_ENABLED=false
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
- 在工作台生成图片时，请上传文件或从素材库选图，不支持粘贴外部链接。如果模型只接受公网 URL，需要配置 External HTTP Reference Relay，把已保存的图片转换为短时链接。通过同步图片 API 调用支持公开参考图的模型时，可以直接传公开图片链接。
- 用户提交的远程媒体下载仍走更严格的 SSRF 与重定向校验；Provider endpoint 授权和 Reference Relay 不会放宽这条边界。

只读检查上游模型变化：`python scripts/audit_upstream_models.py`。它只生成审核报告，不会自动修改或启用目录内的模型。新任务保存提交时的目录版本，目录变化不会覆盖用户配置的渠道或凭据。详见[模型规格参考](docs/MODEL_RESOLUTION_REFERENCE.md)。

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
- 生成视频：按型号选择文字、首尾帧或参考素材模式，并查看该型号支持的时长、分辨率等参数。
- 任务：分页状态、安全详情、事件、尝试、诊断和关联资产。
- 资产：生成或上传的媒体，以及任务和模型摘要。
- 渠道：内置和自定义渠道配置、连接测试。
- 诊断：运行时、队列、媒体和失败摘要。
- 小助手：限定在 AngeMedia 范围内的帮助，并可配置 OpenAI-compatible LLM。
- API 密钥：创建和撤销 API-mode key。

**小助手与清理操作**

- 小助手每轮默认使用 **媒体型号：自动**。按需从目录选择精确的图片或视频型号，界面会展示渠道和上游型号；这不会改变小助手的聊天模型。目录变化后需要重新选择，不会自动换型号。选中型号不等于同意生成。
- 检查提案卡中的型号、参数、参考素材和费用说明，再确认提交。修改提案后需要重新核对；停止对话不会停止已经入队的生成任务。确认后到“任务”看进度，到“作品”打开成品。
- [联网搜索](docs/ASSISTANT_WEB_SEARCH.md#简体中文)默认关闭，每次只批准一条公开查询；媒体型号选择需另起一轮。普通助手诊断不会主动向外部渠道探测，必要时可在渠道页手动测试连接。API 客户端发起探测前必须取得对具体渠道和探测类型的明确授权。
- 任务页和仪表盘仅清理所选终态任务记录；诊断页可分批清理旧终态任务和无活动运行的旧会话。先预览精确 ID 与影响，再输入确认短语。范围变化、预览过期或重新登录后须重新预览。记录清理保留媒体和作品。单件作品请从资产页管理；旧批量历史及文件删除入口已停用。已被引用或任务仍需使用的文件会保留。

[小助手与清理 API 说明](docs/SDK_COMPATIBILITY.md#助手请求与断线恢复)

Studio 是静态 JavaScript，不需要前端构建步骤。

## 渠道

图片渠道包括：

- 硅基流动：Kolors 可用于文生图和图生图。先在渠道账号中查看型号权限和费用。
- ModelScope：Qwen Image、FLUX Krea、Z-Image 和 Z-Image Turbo。
- OpenAI-compatible Image：显式高质量付费或私有端点。
- Pollinations 和 ByteDance Seedream：可选实验渠道。
- Agnes Image：在渠道中配置密钥，创作时选择所需的 Agnes 图片型号。

旧客户端未填写视频型号时，API 沿用 Agnes Video v2.0。新任务请选渠道账号已开通的型号。Pollinations 的 Wan 2.2 Fast 生成 5 秒、480p 的无声视频；选了首帧后也可添加尾帧。

API 使用 `provider` 表示渠道。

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
- [视频适配器贡献说明](docs/video_channels/ADAPTER_CONTRACT.md)。
- [docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md](docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md)：小助手输出 schema。

`docs/assistant/` 下是应用运行时小助手资源，不是第二套公开 skill 包。可分发的 Agent skill 包位于 `skill/`。

## License

AngeMedia 采用 Apache-2.0 许可证，第三方依赖的许可与源码来源见[第三方声明](docs/THIRD_PARTY_NOTICES.md)。
