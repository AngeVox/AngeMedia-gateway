# AngeMedia Gateway

[English](README.md) | [简体中文](README_CN.md)

Use AngeMedia on your computer or NAS to make images and videos with the providers you connect. Generation runs at the provider, so your NAS needs no GPU. Keep your jobs, reference images and finished work together in Studio.

**Source version: v0.2.16** · [Published downloads](https://github.com/AngeVox/AngeMedia-gateway/releases)

- [Make your first image or video](docs/STUDIO_CREATION.md): connect a provider, choose reference images and find the result.
- [Connect an application](#api-examples): generate images or submit video jobs using a gateway key.
- [Upgrade an existing install](docs/UPGRADE_PREFLIGHT.md): keep a copy of your database, configuration and media that you can restore with the previous version.

The assistant can refine your prompt or prepare a proposal for your chosen model. Applying a prompt keeps your model and settings. Only confirming a proposal submits generation. Access and pricing depend on your provider account.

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

Install source dependencies from `requirements.lock` to use the pinned versions.

Open Web Studio:

```text
http://localhost:9890/studio
```

Check the service:

```bash
curl http://localhost:9890/health
```

`/v1/models` may list `mock` and `mock-model`. These names refer to the same local test adapter, not to two configured online models. Studio and automatic model selection do not recommend it.

## Docker Compose

Each new release lists its Docker Hub image and multi-platform digest. For a reproducible installation use the `repository@sha256:…` reference from that release. Once the Redis image and that exact gateway image are cached, set `ANGEMEDIA_IMAGE` to the digest reference (or a verified imported tag) that `docker image inspect` resolves on your host, and run `docker compose up -d --no-build --pull never`. No registry access is needed to start the stack this way. Media generation still needs a configured, reachable provider.

The included Compose stack starts the gateway, Redis, dispatcher, and worker. The container listens on port `8000`; the default Compose file maps host port `9892` to `8000`.
Published release images support both `linux/amd64` and `linux/arm64`; Docker automatically selects the matching architecture.

```bash
export ADMIN_USERNAME=admin
export ADMIN_DEFAULT_PASSWORD='replace-with-a-long-random-password'
export GATEWAY_API_KEY='replace-with-a-long-random-api-key'
export PUBLIC_BASE_URL='https://media.example.com'
docker compose up -d --build
```

Set `PUBLIC_BASE_URL` to the address API clients use. For a reverse proxy, use its HTTPS address. For LAN access, use the host IP and published port, such as `http://YOUR_NAS_IP:9892`. If the variable is unset or empty, Compose keeps the existing default of `http://localhost:9892`, so the missing variable does not block starts or upgrades. That address is only suitable for clients on the gateway host. Other devices, or installations using a different published port, should set an explicit URL in their Compose environment (for example, the `.env` file).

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

The native fnOS/FYGO package requires fnOS `1.2.1200` or later for dynamic port checks. Its HTTP service defaults to port `9892`; you can choose another available port during installation. On older fnOS versions, keep the installed package until the system is compatible. If the host provides a unified gateway or reverse-proxy feature, it may be placed in front of AngeMedia as an optional deployment adapter:

```text
fnOS gateway / reverse proxy -> AngeMedia :9892
```

Do not make provider logic, authentication, queue workers, media storage, or API routing depend on the host gateway. Direct access to the selected port (default `9892`) remains the recovery and compatibility path. When enabling a host gateway, verify streaming responses, multipart uploads, forwarded headers, body-size/timeouts, and authenticated `/generated/*` / `/uploads/*` access.

Starting with v0.2.13, fresh fnOS installs use the brokerless local queue and no longer require the fnOS Redis application or port 6379. Existing installs keep their current queue backend during upgrade, so deployments already using Redis/Celery continue unchanged. Redis/Celery remains available as an optional advanced backend for users who need higher concurrency or already operate their own Redis service. On the managed fnOS package, Studio > System can detect the saved Redis target or local `127.0.0.1:6379`, validate a manually entered Redis URL, and switch between Local Queue and Redis/Celery only when no jobs/dispatches are active; failed process transitions automatically restore the previous backend.

Saving the fnOS App Center configuration resets the administrator username and password and revokes existing sign-in sessions, even if you only change the port. It does not change queue backend or provider settings.

Before uninstalling, back up the database, settings and media, including shared folders. The default option does not delete data from the app side. Choosing Delete clears database, media, logs, runtime files and the Python environment within the package data directory. AngeMedia does not directly delete other shared folders or settings directories; fnOS may handle those separately. Check your data after uninstalling.

When upgrading an existing installation, including v0.2.13 or v0.2.15, follow the [upgrade checklist](docs/UPGRADE_PREFLIGHT.md#upgrade-checklist) before replacing the running version. Recheck provider connections after upgrading. SDK clients using administrator cookies must send the session context; see the [SDK compatibility guide](docs/SDK_COMPATIBILITY.md). To roll back, restore the full pre-upgrade backup with the old version.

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

ANGE_ASSISTANT_ENABLED=false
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
- For Studio image jobs, upload a file or choose one from the library. Studio does not import external image links. For models that require public URLs, configure an External HTTP Reference Relay to send a short-lived link to the stored image. You can still pass a public image URL to the direct image generation API if the model supports it.
- User-supplied remote media downloads remain under the stricter SSRF/redirect validation path; Provider endpoint authorization and reference relay do not weaken that boundary.

Run `python scripts/audit_upstream_models.py` for a read-only upstream model drift report. It never rewrites or auto-enables catalog models. New jobs retain the catalog version used at submission; catalog changes do not overwrite user-configured providers or credentials. See [Model resolution](docs/MODEL_RESOLUTION_REFERENCE.md) for details.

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
  -d '{"model":"agnes-video-2.5","prompt":"A cinematic shot of a cat walking through a neon rainy street, smooth camera tracking, filmic lighting.","seconds":"5","size":"720P","aspect_ratio":"16:9","mode":"text"}'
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
- Generate Video: choose from the modes, durations, resolutions and reference inputs declared for the selected model.
- Jobs: paginated status, safe detail, events, attempts, diagnostics, and linked assets.
- Assets: generated and uploaded media with job and model summaries.
- Providers: configure built-in and custom providers, and test the connection.
- Diagnostics: runtime, queue, media, and failure summaries.
- Assistant: scoped AngeMedia help with optional OpenAI-compatible LLM settings.
- API Keys: create and revoke API-mode keys.

**Using the Assistant and cleanup controls**

- The media-model control starts at **Auto** for each turn. You can select an exact image or video model from the catalog, with its channel and upstream model shown. This does not change the Assistant's chat model. If the catalog changes, choose again rather than submitting a different model. The model selection is not consent to generate.
- Review the proposal card (model, parameters, references and cost notes), then confirm to submit. Edits require renewed review; stopping chat does not stop an already queued job. Chat text is not an execution receipt: a proposal revision is not a generated work, and a completed conversation is not a completed media job. Use the card, Jobs and Assets for current state.
- [Web search](docs/ASSISTANT_WEB_SEARCH.md) is off by default and approved one public query at a time. Use a separate turn for media-model selection. Routine assistant diagnostics do not run external channel probes; use the manual connection test in Providers when needed. An API client must ask for approval of a particular diagnostic and channel before sending a probe.
- Jobs and Dashboard clean only the selected terminal task records. Diagnostics can review old terminal tasks and inactive conversations in a bounded batch. Preview the exact IDs and effects, then confirm with the displayed phrase. A changed scope, expired preview or new login requires a fresh preview. These record cleanups keep media and assets. Use Assets for individual removals; legacy bulk history/file deletion is unavailable. A removed gallery entry does not necessarily mean its file was deleted.

[Assistant and cleanup API details](docs/SDK_COMPATIBILITY.md#助手请求与断线恢复)

Studio is plain static JavaScript and does not require a frontend build step.

## Channels

Image channels include:

- SiliconFlow: use Kolors for text-to-image or image-to-image. Check access and pricing in your provider account.
- ModelScope: Qwen Image, FLUX Krea, Z-Image, and Z-Image Turbo.
- OpenAI-compatible Image: explicit high-quality paid or private endpoints.
- Pollinations and ByteDance Seedream: optional experimental channels.
- Agnes Image: configure the channel with your API key, then select the Agnes image model you want.

Requests that omit a video model keep the legacy Agnes Video v2.0 default. For a new job, select a model your account can use. Wan 2.2 Fast on Pollinations produces five-second, silent 480p clips; you can add a last frame after selecting the first.

The English Studio labels the provider settings page **Providers**. API clients use the `provider` field where the request supports it.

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
- [Video adapter contribution guide](docs/video_channels/ADAPTER_CONTRACT.md).
- [docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md](docs/ANGE_ASSISTANT_OUTPUT_SCHEMA.md): assistant output schema.

Runtime assistant resources live under `docs/assistant/`; they are used by the application and are not a second public skill package. The distributable agent skill package lives under `skill/`.

## License

AngeMedia is licensed under Apache-2.0. See [third-party notices and licenses](docs/THIRD_PARTY_NOTICES.md) for bundled dependencies.
