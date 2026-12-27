# AngeMedia Gateway

[English](README.md) | [简体中文](README_CN.md)

AngeMedia Gateway is a self-hosted image and video generation gateway for AI agents, OpenAI-compatible clients, New API deployments, NAS boxes, and private media workflows.

It provides a stable API surface for generation, provider routing, queued execution, protected local media storage, and an operator-focused Web Studio.

This branch contains the v0.2.15 source. Find installable packages and tagged versions on the [GitHub Releases page](https://github.com/AngeVox/AngeMedia-gateway/releases).

## Features

- OpenAI-compatible image generation at `POST /v1/images/generations`.
- Asynchronous video generation at `POST /v1/videos` with status lookup at `GET /v1/videos/{task_id}`.
- Cost-aware image routing across SiliconFlow Kolors, ModelScope models, Pollinations, OpenAI-compatible image endpoints, ByteDance Seedream, and explicit Agnes Image channels.
- Catalog-driven image editing across declared capabilities such as SiliconFlow/Kolors, Qwen Image Edit, OpenAI GPT Image 2.5, Seedream 5, and Pollinations Edit.
- Agnes Video 2.5 and 2.5 Flash can be selected explicitly. Video v2.0 remains the request default for compatibility. Check model access with your provider account.
- The offline fnOS/FYGO package includes dependencies for x86_64 and ARM64. Package settings provide administrator credential recovery with a database backup.
- DockerHub release images publish a single multi-architecture manifest for `linux/amd64` and `linux/arm64`.
- Queue-first execution with durable SQLite job state, a brokerless local backend for single-node installs, and optional Redis/Celery workers for higher concurrency.
- Protected local media import under `/generated/*` and `/uploads/*`.
- Web Studio for generation, jobs, assets, channels, diagnostics, API keys, and assistant settings.
- Prompt Copilot and AngeMedia Assistant for media planning, tool-assisted troubleshooting, and generation proposals that you review and confirm.

## Quick Start

Python 3.11 or newer is required. The fnOS package uses Python 3.12; Docker uses Python 3.11.

```bash
git clone https://github.com/AngeVox/angemedia-gateway.git
cd angemedia-gateway
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='replace-with-a-long-random-password'
python -m uvicorn scripts.angemedia_gateway.server:app --host 127.0.0.1 --port 9890
```

The dependency set validated for v0.2.15 retains the v0.2.13 baseline pins and adds the native assistant runtime. The application, CI, Docker, and fnOS share `requirements.lock`. Use `requirements.txt` only when intentionally refreshing dependency ranges.

Open Web Studio:

```text
http://localhost:9890/studio
```

Check the service:

```bash
curl http://localhost:9890/health
```

## Docker Compose

The included Compose stack starts the gateway, Redis, dispatcher, and worker. The container listens on port `8000`; the default Compose file maps host port `9892` to `8000`.
Published release images support both `linux/amd64` and `linux/arm64`; Docker automatically selects the matching architecture.

```bash
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='replace-with-a-long-random-password'
export GATEWAY_API_KEY='replace-with-a-long-random-api-key'
export PUBLIC_BASE_URL='https://media.example.com'
docker compose up -d --build
```

Set `PUBLIC_BASE_URL` to the address API clients use. For a reverse proxy, use its HTTPS address. For LAN access, use the host IP and published port, such as `http://192.168.1.10:9892`. If the variable is unset or empty, Compose keeps the existing default of `http://localhost:9892`, so the missing variable does not block starts or upgrades. That address is only suitable for clients on the gateway host. Other devices, or installations using a different published port, should set an explicit URL in their Compose environment (for example, the `.env` file).

If you previously saved a public URL in Studio → System, keep it consistent with the Compose setting. After changing the environment variable, run `docker compose up -d` to recreate the affected services. Studio → Diagnostics shows the effective generated-file URL prefix; check it before using the API from another device.

Open Studio at the client-facing address with `/studio` appended. From a different machine, set `GATEWAY_API_KEY`, then run the following with `curl` and `jq` after enabling a text-to-image provider and local output storage.

```bash
BASE=https://media.example.com
url=$(curl -fsS "$BASE/v1/images/generations" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"A cat on a windowsill","response_format":"url"}' | jq -er '.data[0].url')
case "$url" in "$BASE"/generated/*) ;; *) printf 'Unexpected media URL: %s\n' "$url" >&2; exit 1 ;; esac
curl -fsS -H "Authorization: Bearer $GATEWAY_API_KEY" "$url" -o result.png
```

Runtime data is stored in volumes mounted at `/app/state`, `/app/generated`, and `/app/uploads`.

## fnOS / FYGO deployment

The fnOS/FYGO package keeps AngeMedia's own HTTP service on port `9892`. If the host provides a unified gateway or reverse-proxy feature, it may be placed in front of AngeMedia as an optional deployment adapter:

```text
fnOS gateway / reverse proxy -> AngeMedia :9892
```

Do not make provider logic, authentication, queue workers, media storage, or API routing depend on the host gateway. Direct access to `:9892` remains the recovery and compatibility path. When enabling a host gateway, verify streaming responses, multipart uploads, forwarded headers, body-size/timeouts, and authenticated `/generated/*` / `/uploads/*` access.

Starting with v0.2.13, fresh fnOS installs use the brokerless local queue and no longer require the fnOS Redis application or port 6379. Existing installs keep their current queue backend during upgrade, so deployments already using Redis/Celery continue unchanged. Redis/Celery remains available as an optional advanced backend for users who need higher concurrency or already operate their own Redis service. On the managed fnOS package, Studio > System can detect the saved Redis target or local `127.0.0.1:6379`, validate a manually entered Redis URL, and switch between Local Queue and Redis/Celery only when no jobs/dispatches are active; failed process transitions automatically restore the previous backend.

For an upgrade from v0.2.13, follow the [upgrade checklist](docs/UPGRADE_PREFLIGHT.md#upgrade-checklist) before replacing the running version. API clients can refer to the [SDK compatibility guide](docs/SDK_COMPATIBILITY.md).

## Configuration

Copy `.env.example` or set environment variables directly. Configure only the channels you plan to use.

```env
ADMIN_USERNAME=admin
ADMIN_DEFAULT_PASSWORD=replace-with-a-long-random-password
GATEWAY_API_KEY=replace-with-a-long-random-api-key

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

Provider credentials are runtime secrets. Do not commit real keys, local databases, generated media, or `.env.*` files.

### Provider networking and reference delivery

- Admin-saved Provider endpoints may use localhost, private/LAN addresses, CGNAT/ULA, split DNS, or public relays. These are explicit administrator-authorized endpoints, not user-supplied media URLs.
- Provider requests are direct by default. If a Provider needs a proxy, configure the global or per-provider `explicit_proxy` transport in Web Studio. AngeMedia keeps `trust_env=False`, so ambient `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` variables are not inherited silently.
- Local uploads and gateway assets can be used as references even for URL-only upstream models. When an External HTTP Reference Relay is configured, AngeMedia uploads the controlled local image to the relay and passes the short-lived public URL upstream automatically. Public URL fields remain available as an advanced fallback.
- User-supplied remote media downloads remain under the stricter SSRF/redirect validation path; Provider endpoint authorization and reference relay do not weaken that boundary.

Run `python scripts/audit_upstream_models.py` for a read-only upstream model drift report. It never rewrites or auto-enables catalog models.

## API Examples

Generate an image:

```bash
curl -X POST http://localhost:9890/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"prompt":"a cinematic orange cat wearing sunglasses on a neon city street","size":"1024x1024","response_format":"url"}'
```

Generate an image from a reference image with SiliconFlow/Kolors:

```bash
curl -X POST http://localhost:9890/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"kolors","prompt":"keep the main subject and composition, convert the image into a clean cinematic poster style","image":"https://example.com/input.png","size":"1024x1024","response_format":"url"}'
```

Submit an Agnes Video task:

```bash
curl -X POST http://localhost:9890/v1/videos \
  -H "Content-Type: application/json" \
  -d '{"model":"agnes-video-v2.0","prompt":"A cinematic shot of a cat walking through a neon rainy street, smooth camera tracking, filmic lighting.","width":1152,"height":768,"num_frames":121,"frame_rate":24}'
```

Route a media prompt before generation:

```bash
curl -X POST http://localhost:9890/v1/media/route \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Create a realistic commercial portrait with neon city lighting"}'
```

When `GATEWAY_API_KEY` is configured, API-mode requests should include:

```http
Authorization: Bearer <GATEWAY_API_KEY>
```

Gateway API keys are not admin session credentials.

## Web Studio

Web Studio is available at `GET /studio` and `GET /`.

- Dashboard: queue status, recent jobs, failures, assets, and storage summary.
- Generate Image: channel, model, operation, size, references, Prompt Copilot, and result preview.
- Generate Video: catalog-aware Agnes Video v2.0 stable default plus explicit Video 2.5 text/keyframe/reference support when the account has model access.
- Jobs: paginated status, safe detail, events, attempts, diagnostics, and linked assets.
- Assets: generated and uploaded media with job and model summaries.
- Channels: built-in and custom channel configuration with connection tests.
- Diagnostics: runtime, queue, media, and failure summaries.
- Assistant: scoped AngeMedia help with optional OpenAI-compatible LLM settings.
- API Keys: create and revoke API-mode keys.

Studio is plain static JavaScript and does not require a frontend build step.

## Channels

Image channels include:

- SiliconFlow/Kolors: default-chain image generation and the stable image-to-image path.
- ModelScope: Qwen Image, FLUX Krea, Z-Image, and Z-Image Turbo.
- OpenAI-compatible Image: explicit high-quality paid or private endpoints.
- Pollinations and ByteDance Seedream: optional experimental channels.
- Agnes Image: explicit channel for Agnes image models; use it intentionally, not as the default image-to-image promise.

The compatibility request default remains Agnes Video v2.0; this does not establish current availability. The catalog exposes dated public policy separately from account access and generation evidence. Other video adapters should be treated as future channel work unless they are backed by a real adapter, catalog entry, and tests.

The UI uses "Channel" for users. The backend still accepts the historical `provider` field for compatibility.

## Security Notes

- Admin APIs require an HttpOnly admin session.
- Gateway API keys are limited to API-mode generation and protected media access.
- `/generated/*` and `/uploads/*` are controlled media paths and require authentication.
- Provider signed URLs are downloaded server-side and localized before being returned.
- Public and admin summaries avoid raw provider responses, request hashes, signed URLs, data URLs, API keys, authorization headers, and local filesystem paths.
- Real provider keys belong in local runtime configuration only.

## Documentation

- [CHANGELOG.md](CHANGELOG.md): release notes.
- [Migration guide for v0.2.13 SDK clients](docs/SDK_COMPATIBILITY.md)
- [SKILL.md](SKILL.md): agent-facing skill entry.
- [docs/SKILL_IMAGE_GENERATION.md](docs/SKILL_IMAGE_GENERATION.md): image generation guidance.
- [docs/SKILL_VIDEO_GENERATION.md](docs/SKILL_VIDEO_GENERATION.md): video generation guidance.
- [docs/SKILL_MEDIA_ROUTING.md](docs/SKILL_MEDIA_ROUTING.md): channel and model routing.
- [docs/SKILL_PROMPT_ENHANCEMENT.md](docs/SKILL_PROMPT_ENHANCEMENT.md): prompt enhancement rules.
- [docs/MODEL_RESOLUTION_REFERENCE.md](docs/MODEL_RESOLUTION_REFERENCE.md): size and resolution reference.
- [docs/AGNES_VIDEO_CALL_EXAMPLES.md](docs/AGNES_VIDEO_CALL_EXAMPLES.md): Agnes Video examples.
- [docs/VIDEO_ADAPTER_DESIGN.md](docs/VIDEO_ADAPTER_DESIGN.md) and [docs/video_channels/ADAPTER_CONTRACT.md](docs/video_channels/ADAPTER_CONTRACT.md): contributor notes for video adapters.
- [docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md](docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md): assistant output schema.

Runtime assistant resources live under `docs/assistant/`; they are used by the application and are not a second public skill package. The distributable agent skill package lives under `skill/`.

## License

Apache-2.0 License.
