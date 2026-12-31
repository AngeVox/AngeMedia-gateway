from __future__ import annotations

import sys
import socket
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from angemedia_gateway.providers.base import BackendUnavailable, RouteTarget  # noqa: E402
from angemedia_gateway.providers.errors import (  # noqa: E402
    ProviderProtocolError,
    ProviderTimeout,
    RateLimited,
)
from angemedia_gateway.providers.custom import generate_custom_openai_image  # noqa: E402
from angemedia_gateway.providers.http import provider_client  # noqa: E402
from angemedia_gateway.providers.image import (  # noqa: E402
    AgnesImageProvider,
    ByteDanceImageProvider,
    ModelScopeProvider,
    OpenAICompatibleImageProvider,
    PollinationsProvider,
    SiliconFlowProvider,
)
from angemedia_gateway.providers.image.bytedance import build_bytedance_image_payload  # noqa: E402
from angemedia_gateway.providers.catalog.validation import CatalogOperationValidationError
from angemedia_gateway.providers.image.siliconflow import build_siliconflow_image_payload  # noqa: E402
from angemedia_gateway.providers.image import modelscope as modelscope_module  # noqa: E402
from angemedia_gateway.schemas import ImageRequest  # noqa: E402


SECRET_MARKERS = (
    "sk-secret",
    "Bearer secret",
    "Authorization",
    "api_key",
    "token",
    "password",
    "SECRET_HTML",
)


class FakeAsyncClient:
    def __init__(self, *, post=None, get=None) -> None:
        self.post_values = list(post if isinstance(post, list) else [post])
        self.get_values = list(get if isinstance(get, list) else [get])
        self.post_calls: list[tuple[str, dict]] = []
        self.get_calls: list[tuple[str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url: str, **kwargs):
        self.post_calls.append((url, kwargs))
        return self._next(self.post_values)

    async def get(self, url: str, **kwargs):
        self.get_calls.append((url, kwargs))
        return self._next(self.get_values)

    @staticmethod
    def _next(values):
        value = values.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def _response(status_code: int, *, json_data=None, text: str | None = None) -> httpx.Response:
    if json_data is not None:
        return httpx.Response(status_code, json=json_data)
    return httpx.Response(status_code, content=(text or "").encode("utf-8"))


class ProviderHttpFoundationMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._dns_patch = patch(
            "socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        )
        self._dns_patch.start()

    def tearDown(self) -> None:
        self._dns_patch.stop()

    def assert_safe_error(self, exc: Exception) -> None:
        text = str(exc)
        for marker in SECRET_MARKERS:
            self.assertNotIn(marker, text)

    def test_provider_client_disables_trust_env(self) -> None:
        with patch("httpx.AsyncClient") as async_client:
            provider_client(timeout=3)

        self.assertFalse(async_client.call_args.kwargs["trust_env"])
        self.assertIsInstance(async_client.call_args.kwargs["timeout"], httpx.Timeout)

    def test_openai_image_generation_uses_current_json_contract(self) -> None:
        result = {"data": [{"b64_json": "U0VFRA=="}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))

        async def run() -> dict:
            with self._openai_patches(fake):
                req = ImageRequest(
                    prompt="test",
                    model="gpt-image-2.5-sunburst",
                    size="1536x1024",
                    quality="max",
                    user="u1",
                )
                return await OpenAICompatibleImageProvider().generate(req, self._openai_target())

        import asyncio

        self.assertEqual(asyncio.run(run()), result)
        self.assertEqual(fake.post_calls[0][0], "https://openai.example.test/v1/images/generations")
        payload = fake.post_calls[0][1]["json"]
        headers = fake.post_calls[0][1]["headers"]
        self.assertEqual(
            payload,
            {
                "model": "gpt-image-2.5-sunburst",
                "prompt": "test",
                "n": 1,
                "size": "1536x1024",
                "quality": "max",
                "user": "u1",
            },
        )
        self.assertNotIn("response_format", payload)
        self.assertEqual(headers["Authorization"], "Bearer sk-openai-config-secret")

    def test_openai_image_edit_uses_ordered_multipart_references_and_mask(self) -> None:
        import asyncio
        import base64

        from io import BytesIO
        from PIL import Image

        def png(mode, color):
            out = BytesIO()
            Image.new(mode, (2, 2), color).save(out, format="PNG")
            return out.getvalue()

        # Real PNG bytes, with distinct image and mask pixels, not fake signatures.
        png_a = png("RGB", (255, 0, 0))
        png_b = png("RGB", (0, 255, 0))
        mask = png("RGBA", (0, 0, 0, 0))
        data_url = lambda value: "data:image/png;base64," + base64.b64encode(value).decode("ascii")
        fake = FakeAsyncClient(post=_response(200, json_data={"data": [{"b64_json": "U0VFRA=="}]}))

        async def run() -> None:
            with self._openai_patches(fake):
                req = ImageRequest(
                    prompt="edit",
                    model="gpt-image-2.5-sunburst",
                    operation="edit",
                    size="1024x1024",
                    quality="high",
                    reference_images=[data_url(png_a), data_url(png_b)],
                    mask=data_url(mask),
                )
                await OpenAICompatibleImageProvider().generate(req, self._openai_target())

        asyncio.run(run())
        url, kwargs = fake.post_calls[0]
        self.assertEqual(url, "https://openai.example.test/v1/images/edits")
        self.assertNotIn("json", kwargs)
        self.assertEqual(kwargs["data"]["model"], "gpt-image-2.5-sunburst")
        self.assertEqual(kwargs["data"]["quality"], "high")
        self.assertNotIn("Content-Type", kwargs["headers"])
        files = kwargs["files"]
        self.assertEqual([name for name, _ in files], ["image[]", "image[]", "mask"])
        self.assertEqual(files[0][1][1], png_a)
        self.assertEqual(files[1][1][1], png_b)
        self.assertEqual(files[2][1][1], mask)

    def test_pollinations_keyed_generation_uses_unified_openai_endpoint(self) -> None:
        result = {"data": [{"url": "https://example.test/polli.png"}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))

        async def run() -> dict:
            with patch("httpx.AsyncClient", return_value=fake), patch(
                "angemedia_gateway.config.POLLINATIONS_API_KEY", "polli-test"
            ):
                req = ImageRequest(prompt="test", model="pollinations", size="1024x1024", response_format="url")
                target = RouteTarget(provider="pollinations", model="zimage")
                return await PollinationsProvider().generate(req, target)

        import asyncio
        self.assertEqual(asyncio.run(run()), result)
        self.assertEqual(fake.post_calls[0][0], "https://gen.pollinations.ai/v1/images/generations")
        self.assertEqual(fake.post_calls[0][1]["json"], {
            "prompt": "test",
            "model": "zimage",
            "n": 1,
            "size": "1024x1024",
            "response_format": "url",
        })

    def test_pollinations_edit_uses_json_edit_endpoint_and_data_url_reference(self) -> None:
        data_url = "data:image/png;base64,iVBORw0KGgo="
        result = {"data": [{"b64_json": "U0VFRA=="}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))

        async def run() -> dict:
            with patch("httpx.AsyncClient", return_value=fake), patch(
                "angemedia_gateway.config.POLLINATIONS_API_KEY", "polli-test"
            ):
                req = ImageRequest(
                    prompt="edit",
                    model="pollinations-edit",
                    size="1024x1024",
                    quality="high",
                    operation="edit",
                    reference_images=[data_url],
                )
                target = RouteTarget(provider="pollinations", model="p-image-edit")
                return await PollinationsProvider().generate(req, target)

        import asyncio
        self.assertEqual(asyncio.run(run()), result)
        self.assertEqual(fake.post_calls[0][0], "https://gen.pollinations.ai/v1/images/edits")
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(payload["image"], [{"image_url": data_url}])
        self.assertEqual(payload["quality"], "high")
        self.assertNotIn("response_format", payload)

    def test_pollinations_edit_without_key_does_not_fall_back_to_legacy_get(self) -> None:
        async def run() -> None:
            with patch("angemedia_gateway.config.POLLINATIONS_API_KEY", ""):
                req = ImageRequest(
                    prompt="edit", model="pollinations-edit", operation="edit",
                    reference_images=["data:image/png;base64,iVBORw0KGgo="],
                )
                with self.assertRaises(BackendUnavailable):
                    await PollinationsProvider().generate(
                        req, RouteTarget(provider="pollinations", model="p-image-edit")
                    )

        import asyncio
        asyncio.run(run())

    def test_openai_compatible_errors_are_safe(self) -> None:
        async def http_500() -> None:
            fake = FakeAsyncClient(post=_response(500, text="SECRET_HTML sk-secret Authorization: Bearer secret"))
            with self._openai_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await OpenAICompatibleImageProvider().generate(self._image_request(), self._openai_target())
            self.assertEqual(ctx.exception.status_code, 500)
            self.assert_safe_error(ctx.exception)

        async def invalid_json() -> None:
            fake = FakeAsyncClient(post=_response(200, text="not json sk-secret token password"))
            with self._openai_patches(fake):
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await OpenAICompatibleImageProvider().generate(self._image_request(), self._openai_target())
            self.assert_safe_error(ctx.exception)

        async def rate_limit() -> None:
            fake = FakeAsyncClient(post=_response(429, text="sk-secret token password"))
            with self._openai_patches(fake):
                with self.assertRaises(RateLimited) as ctx:
                    await OpenAICompatibleImageProvider().generate(self._image_request(), self._openai_target())
            self.assertEqual(ctx.exception.status_code, 429)
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(http_500())
        asyncio.run(invalid_json())
        asyncio.run(rate_limit())

    def test_bytedance_seedream_payload_auth_and_success_shapes(self) -> None:
        expected_payload = {
            "model": "seedream-3-0-t2i-250415",
            "prompt": "test",
            "size": "1280x720",
            "seed": 42,
            "response_format": "b64_json",
        }
        req = ImageRequest(
            prompt="test",
            model="seedream-3",
            size="1280x720",
            seed=42,
            aspect_ratio="16:9",
            image="https://example.test/reference.png",
            negative_prompt="unsupported",
            guidance=7.5,
        )
        self.assertEqual(build_bytedance_image_payload(req, self._bytedance_target()), expected_payload)

        import asyncio

        for item in ({"b64_json": "U0VFRA=="}, {"url": "https://example.test/seedream.png"}):
            with self.subTest(item=item):
                result = {"data": [item]}
                fake = FakeAsyncClient(post=_response(200, json_data=result))

                async def run() -> dict:
                    with self._bytedance_patches(fake):
                        clean_req = ImageRequest(
                            prompt="test", model="seedream-3", size="1280x720", seed=42
                        )
                        return await ByteDanceImageProvider().generate(clean_req, self._bytedance_target())

                self.assertEqual(asyncio.run(run()), result)
                self.assertEqual(fake.post_calls[0][0], "https://ark.example.test/api/v3/images/generations")
                self.assertEqual(fake.post_calls[0][1]["json"], expected_payload)
                self.assertEqual(
                    fake.post_calls[0][1]["headers"]["Authorization"],
                    "Bearer bytedance-test-key",
                )

    def test_byteplus_seedream_5_lite_multi_reference_payload_uses_current_contract(self) -> None:
        req = ImageRequest(
            prompt="replace the outfit",
            model="seedream-5-lite",
            size="2K",
            response_format="url",
            output_format="png",
            watermark=False,
            operation="edit",
            reference_images=[
                "https://example.test/reference-a.png",
                "https://example.test/reference-b.png",
            ],
        )
        target = RouteTarget(provider="bytedance", model="seedream-5-0-lite-260128")
        payload = build_bytedance_image_payload(req, target)
        self.assertEqual(payload, {
            "model": "seedream-5-0-lite-260128",
            "prompt": "replace the outfit",
            "size": "2K",
            "response_format": "url",
            "output_format": "png",
            "watermark": False,
            "image": [
                "https://example.test/reference-a.png",
                "https://example.test/reference-b.png",
            ],
        })

    def test_byteplus_seedream_5_rejects_non_public_reference_before_request(self) -> None:
        req = ImageRequest(
            prompt="edit",
            model="seedream-5-pro",
            size="1K",
            operation="edit",
            reference_images=["/uploads/private.png"],
        )
        target = RouteTarget(provider="bytedance", model="dola-seedream-5-0-pro-260628")
        with self.assertRaises(BackendUnavailable):
            build_bytedance_image_payload(req, target)

    def test_bytedance_seedream_errors_are_safe(self) -> None:
        import asyncio

        cases = [
            (_response(500, text="SECRET_HTML sk-secret Authorization: Bearer secret"), BackendUnavailable),
            (_response(200, json_data={"data": [{}]}), ProviderProtocolError),
        ]
        for response, error_type in cases:
            with self.subTest(error=error_type.__name__):
                fake = FakeAsyncClient(post=response)

                async def run() -> None:
                    with self._bytedance_patches(fake):
                        with self.assertRaises(error_type) as ctx:
                            await ByteDanceImageProvider().generate(
                                self._image_request(), self._bytedance_target()
                            )
                    self.assert_safe_error(ctx.exception)

                asyncio.run(run())

    def test_openai_compatible_timeout_and_network_errors_are_safe(self) -> None:
        async def timeout_case() -> None:
            fake = FakeAsyncClient(post=httpx.ReadTimeout("sk-secret token password"))
            with self._openai_patches(fake):
                with self.assertRaises(ProviderTimeout) as ctx:
                    await OpenAICompatibleImageProvider().generate(self._image_request(), self._openai_target())
            self.assertEqual(ctx.exception.error_category, "timeout")
            self.assert_safe_error(ctx.exception)

        async def network_case() -> None:
            fake = FakeAsyncClient(post=httpx.ConnectError("sk-secret token password"))
            with self._openai_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await OpenAICompatibleImageProvider().generate(self._image_request(), self._openai_target())
            self.assertEqual(ctx.exception.error_category, "network")
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(timeout_case())
        asyncio.run(network_case())

    def test_custom_provider_success_shape_and_payload_are_unchanged(self) -> None:
        result = {"data": [{"b64_json": "abc"}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))

        async def run() -> dict:
            provider = self._custom_provider()
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(
                    prompt="test",
                    model="ignored",
                    size="1024x1024",
                    response_format="b64_json",
                    quality="high",
                    user="u1",
                    negative_prompt="no blur",
                    seed=123,
                )
                return await generate_custom_openai_image(req, provider)

        import asyncio

        self.assertEqual(asyncio.run(run()), result)
        payload = fake.post_calls[0][1]["json"]
        headers = fake.post_calls[0][1]["headers"]
        self.assertEqual(
            payload,
            {
                "model": "custom-model",
                "prompt": "test",
                "n": 1,
                "size": "1024x1024",
                "response_format": "b64_json",
                "quality": "high",
                "user": "u1",
                "negative_prompt": "no blur",
                "seed": 123,
            },
        )
        self.assertEqual(headers["Authorization"], "Bearer sk-custom-provider-secret")

    def test_custom_provider_runtime_uses_saved_provider_transport_identity(self) -> None:
        result = {"data": [{"b64_json": "abc"}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))
        provider = self._custom_provider()
        provider["id"] = "custom-transport-test"

        async def run() -> dict:
            with patch(
                "angemedia_gateway.providers.custom.provider_client",
                return_value=fake,
            ) as client_factory:
                value = await generate_custom_openai_image(self._image_request(), provider)
            client_factory.assert_called_once_with(provider_id=provider["id"])
            return value

        import asyncio

        self.assertEqual(asyncio.run(run()), result)

    def test_custom_provider_runtime_allows_admin_configured_private_endpoint(self) -> None:
        result = {"data": [{"b64_json": "abc"}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))
        provider = self._custom_provider()
        provider["base_url"] = "http://192.168.1.2:3000/v1"

        async def run() -> dict:
            with patch("httpx.AsyncClient", return_value=fake):
                return await generate_custom_openai_image(self._image_request(), provider)

        import asyncio

        self.assertEqual(asyncio.run(run()), result)
        self.assertEqual(fake.post_calls[0][0], "http://192.168.1.2:3000/v1/images/generations")

    def test_custom_provider_edit_requires_explicit_capability_and_uses_multipart(self) -> None:
        image_data = "data:image/png;base64,iVBORw0KGgo="
        result = {"data": [{"url": "https://example.test/custom-edit.png"}]}
        fake = FakeAsyncClient(post=_response(200, json_data=result))
        provider = self._custom_provider()
        provider["capabilities"] = {
            "text_to_image": True,
            "image_edit": True,
            "max_reference_images": 2,
            "supports_mask": True,
        }

        async def run() -> dict:
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(
                    prompt="edit", model="ignored", operation="edit",
                    reference_images=[image_data], mask=image_data, quality="high",
                )
                return await generate_custom_openai_image(req, provider)

        import asyncio
        self.assertEqual(asyncio.run(run()), result)
        url, kwargs = fake.post_calls[0]
        self.assertEqual(url, "https://example.com/v1/images/edits")
        self.assertNotIn("json", kwargs)
        self.assertEqual(kwargs["data"]["model"], "custom-model")
        self.assertEqual(kwargs["data"]["quality"], "high")
        self.assertEqual([name for name, _part in kwargs["files"]], ["image[]", "mask"])

    def test_custom_provider_edit_is_rejected_when_not_declared(self) -> None:
        req = ImageRequest(
            prompt="edit", model="ignored", operation="edit",
            reference_images=["data:image/png;base64,iVBORw0KGgo="],
        )
        import asyncio
        with self.assertRaises(BackendUnavailable):
            asyncio.run(generate_custom_openai_image(req, self._custom_provider()))

    def test_custom_provider_errors_are_safe(self) -> None:
        async def http_500() -> None:
            fake = FakeAsyncClient(post=_response(500, text="SECRET_HTML sk-custom-provider-secret Authorization: Bearer secret"))
            with patch("httpx.AsyncClient", return_value=fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await generate_custom_openai_image(self._image_request(), self._custom_provider())
            self.assertEqual(ctx.exception.status_code, 500)
            self.assert_safe_error(ctx.exception)
            self.assertNotIn("sk-custom-provider-secret", str(ctx.exception))

        async def invalid_json() -> None:
            fake = FakeAsyncClient(post=_response(200, text="not json sk-custom-provider-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await generate_custom_openai_image(self._image_request(), self._custom_provider())
            self.assert_safe_error(ctx.exception)
            self.assertNotIn("sk-custom-provider-secret", str(ctx.exception))

        async def rate_limit() -> None:
            fake = FakeAsyncClient(post=_response(429, text="sk-custom-provider-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                with self.assertRaises(RateLimited) as ctx:
                    await generate_custom_openai_image(self._image_request(), self._custom_provider())
            self.assertEqual(ctx.exception.status_code, 429)
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(http_500())
        asyncio.run(invalid_json())
        asyncio.run(rate_limit())

    def test_custom_provider_timeout_and_network_errors_are_safe(self) -> None:
        async def timeout_case() -> None:
            fake = FakeAsyncClient(post=httpx.ReadTimeout("sk-custom-provider-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                with self.assertRaises(ProviderTimeout) as ctx:
                    await generate_custom_openai_image(self._image_request(), self._custom_provider())
            self.assertEqual(ctx.exception.error_category, "timeout")
            self.assert_safe_error(ctx.exception)

        async def network_case() -> None:
            fake = FakeAsyncClient(post=httpx.ConnectError("sk-custom-provider-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await generate_custom_openai_image(self._image_request(), self._custom_provider())
            self.assertEqual(ctx.exception.error_category, "network")
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(timeout_case())
        asyncio.run(network_case())

    def test_siliconflow_qwen_edit_maps_three_references_without_image_size(self) -> None:
        # Distinct references verify exact order, not just count.
        data_urls = [
            "https://example.test/one.png",
            "data:image/png;base64,iVBORw0KGgo=",
            "https://example.test/three.png",
        ]
        req = ImageRequest(
            prompt="combine",
            model="siliconflow-qwen-edit",
            operation="edit",
            reference_images=data_urls,
            negative_prompt="blur",
            seed=42,
            steps=30,
        )
        target = RouteTarget(provider="siliconflow", model="Qwen/Qwen-Image-Edit-2509")
        payload = build_siliconflow_image_payload(req, target)
        self.assertEqual(payload, {
            "model": "Qwen/Qwen-Image-Edit-2509",
            "prompt": "combine",
            "num_inference_steps": 30,
            "negative_prompt": "blur",
            "seed": 42,
            "images": [{"url": ref} for ref in data_urls],
        })
        for forbidden in ("image_size", "batch_size", "guidance_scale", "image", "image2", "image3"):
            self.assertNotIn(forbidden, payload)

    def test_siliconflow_qwen_edit_rejects_more_than_three_references(self) -> None:
        req = ImageRequest(
            prompt="combine", model="siliconflow-qwen-edit", operation="edit",
            reference_images=["https://example.test/a.png"] * 4,
        )
        target = RouteTarget(provider="siliconflow", model="Qwen/Qwen-Image-Edit-2509")
        with self.assertRaises(CatalogOperationValidationError):
            build_siliconflow_image_payload(req, target)

    def test_siliconflow_500_body_is_not_leaked(self) -> None:
        fake = FakeAsyncClient(post=_response(500, text="SECRET_HTML sk-secret Authorization: Bearer secret"))

        async def run() -> None:
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(prompt="test", model="kolors", size="1024x1024")
                target = RouteTarget(provider="siliconflow", model="Kwai-Kolors/Kolors")
                with self.assertRaises(BackendUnavailable) as ctx:
                    await SiliconFlowProvider().generate(req, target)

            self.assertEqual(ctx.exception.status_code, 500)
            self.assertIn("HTTP 500", str(ctx.exception))
            self.assert_safe_error(ctx.exception)

        with (
            patch("angemedia_gateway.config.SILICONFLOW_API_KEY", "sk-test"),
            patch("angemedia_gateway.config.KOLORS_SIZES", {"1024x1024"}),
        ):
            import asyncio

            asyncio.run(run())

    def test_siliconflow_invalid_json_and_rate_limit_are_safe(self) -> None:
        async def invalid_json() -> None:
            fake = FakeAsyncClient(post=_response(200, text="not json sk-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(prompt="test", model="kolors", size="1024x1024")
                target = RouteTarget(provider="siliconflow", model="Kwai-Kolors/Kolors")
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await SiliconFlowProvider().generate(req, target)
            self.assert_safe_error(ctx.exception)
            self.assertIn("invalid JSON", str(ctx.exception))

        async def rate_limit() -> None:
            fake = FakeAsyncClient(post=_response(429, text="sk-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(prompt="test", model="kolors", size="1024x1024")
                target = RouteTarget(provider="siliconflow", model="Kwai-Kolors/Kolors")
                with self.assertRaises(RateLimited) as ctx:
                    await SiliconFlowProvider().generate(req, target)
            self.assertEqual(ctx.exception.status_code, 429)
            self.assert_safe_error(ctx.exception)

        with (
            patch("angemedia_gateway.config.SILICONFLOW_API_KEY", "sk-test"),
            patch("angemedia_gateway.config.KOLORS_SIZES", {"1024x1024"}),
        ):
            import asyncio

            asyncio.run(invalid_json())
            asyncio.run(rate_limit())

    def test_siliconflow_timeout_and_network_errors_are_safe(self) -> None:
        async def timeout_case() -> None:
            fake = FakeAsyncClient(post=httpx.ReadTimeout("sk-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(prompt="test", model="kolors", size="1024x1024")
                target = RouteTarget(provider="siliconflow", model="Kwai-Kolors/Kolors")
                with self.assertRaises(ProviderTimeout) as ctx:
                    await SiliconFlowProvider().generate(req, target)
            self.assertEqual(ctx.exception.error_category, "timeout")
            self.assert_safe_error(ctx.exception)

        async def network_case() -> None:
            fake = FakeAsyncClient(post=httpx.ConnectError("sk-secret token password"))
            with patch("httpx.AsyncClient", return_value=fake):
                req = ImageRequest(prompt="test", model="kolors", size="1024x1024")
                target = RouteTarget(provider="siliconflow", model="Kwai-Kolors/Kolors")
                with self.assertRaises(BackendUnavailable) as ctx:
                    await SiliconFlowProvider().generate(req, target)
            self.assertEqual(ctx.exception.error_category, "network")
            self.assert_safe_error(ctx.exception)

        with (
            patch("angemedia_gateway.config.SILICONFLOW_API_KEY", "sk-test"),
            patch("angemedia_gateway.config.KOLORS_SIZES", {"1024x1024"}),
        ):
            import asyncio

            asyncio.run(timeout_case())
            asyncio.run(network_case())

    def test_modelscope_submit_errors_and_quota_rate_limit_are_safe(self) -> None:
        async def submit_500() -> None:
            fake = FakeAsyncClient(post=_response(500, text="SECRET_HTML sk-secret token password"))
            with self._modelscope_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await ModelScopeProvider().generate(self._image_request(), self._modelscope_target())
            self.assertEqual(ctx.exception.status_code, 500)
            self.assert_safe_error(ctx.exception)

        async def invalid_json() -> None:
            fake = FakeAsyncClient(post=_response(200, text="not json sk-secret token password"))
            with self._modelscope_patches(fake):
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await ModelScopeProvider().generate(self._image_request(), self._modelscope_target())
            self.assert_safe_error(ctx.exception)

        async def rate_limit() -> None:
            fake = FakeAsyncClient(post=_response(429, text="sk-secret token password"))
            with self._modelscope_patches(fake):
                with self.assertRaises(RateLimited) as ctx:
                    await ModelScopeProvider().generate(self._image_request(), self._modelscope_target())
            self.assertEqual(ctx.exception.status_code, 429)
            self.assertIn("submit", str(ctx.exception))
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(submit_500())
        asyncio.run(invalid_json())
        asyncio.run(rate_limit())

    def test_modelscope_submit_forwards_supported_size_only(self) -> None:
        fake = FakeAsyncClient(
            post=_response(200, json_data={"task_id": "task-1"}),
            get=_response(200, json_data={"task_status": "SUCCEED", "output_images": ["https://example.test/out.png"]}),
        )

        async def run() -> None:
            with self._modelscope_patches(fake):
                req = ImageRequest(
                    prompt="test",
                    model="qwen",
                    size="1664x928",
                    negative_prompt="low quality",
                    seed=42,
                    steps=20,
                )
                await ModelScopeProvider().generate(req, self._modelscope_target())

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(
            payload,
            {
                "model": "modelscope-model",
                "prompt": "test",
                "n": 1,
                "size": "1664x928",
                "negative_prompt": "low quality",
                "seed": 42,
                "steps": 20,
            },
        )
        submit_headers = fake.post_calls[0][1]["headers"]
        self.assertEqual(submit_headers["X-ModelScope-Async-Mode"], "true")
        self.assertNotIn("X-ModelScope-Task-Type", submit_headers)
        poll_headers = fake.get_calls[0][1]["headers"]
        self.assertEqual(poll_headers["X-ModelScope-Task-Type"], "image_generation")

    def test_modelscope_edit_uses_multi_reference_field_without_size(self) -> None:
        fake = FakeAsyncClient(
            post=_response(200, json_data={"task_id": "task-edit"}),
            get=_response(200, json_data={"task_status": "SUCCEED", "output_images": ["https://example.test/out.png"]}),
        )

        async def run() -> None:
            with self._modelscope_patches(fake):
                req = ImageRequest(
                    prompt="combine references",
                    model="qwen-edit-2511",
                    operation="edit",
                    reference_images=[
                        "https://example.test/a.png",
                        "https://example.test/b.png",
                    ],
                )
                await ModelScopeProvider().generate(
                    req,
                    RouteTarget(provider="modelscope", model="Qwen/Qwen-Image-Edit-2511"),
                )

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(payload, {
            "model": "Qwen/Qwen-Image-Edit-2511",
            "prompt": "combine references",
            "n": 1,
            "image_url": ["https://example.test/a.png", "https://example.test/b.png"],
        })
        self.assertNotIn("size", payload)
        self.assertNotIn("X-ModelScope-Task-Type", fake.post_calls[0][1]["headers"])

    def test_modelscope_edit_rejects_mixed_local_and_remote_references(self) -> None:
        import base64

        png = b"\x89PNG\r\n\x1a\nlocal"
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        req = ImageRequest(
            prompt="mixed",
            model="qwen-edit-2511",
            operation="edit",
            reference_images=[data_url, "https://example.test/b.png"],
        )
        with self.assertRaises(BackendUnavailable):
            ModelScopeProvider._reference_payload(
                req,
                RouteTarget(provider="modelscope", model="Qwen/Qwen-Image-Edit-2511"),
            )

    def test_modelscope_poll_errors_and_terminal_failed_are_safe(self) -> None:
        async def poll_500() -> None:
            fake = FakeAsyncClient(
                post=_response(200, json_data={"task_id": "task-1"}),
                get=_response(500, text="SECRET_HTML sk-secret token password"),
            )
            with self._modelscope_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await ModelScopeProvider().generate(self._image_request(), self._modelscope_target())
            self.assertEqual(ctx.exception.status_code, 500)
            self.assert_safe_error(ctx.exception)

        async def terminal_failed() -> None:
            fake = FakeAsyncClient(
                post=_response(200, json_data={"task_id": "task-1"}),
                get=_response(200, json_data={"task_status": "FAILED", "error": "sk-secret token password"}),
            )
            with self._modelscope_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await ModelScopeProvider().generate(self._image_request(), self._modelscope_target())
            self.assertEqual(str(ctx.exception), "ModelScope 任务失败")
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(poll_500())
        asyncio.run(terminal_failed())

    def test_agnes_image_http_invalid_json_and_missing_field_are_safe(self) -> None:
        async def http_500() -> None:
            fake = FakeAsyncClient(post=_response(500, text="SECRET_HTML sk-secret token password"))
            with self._agnes_patches(fake):
                with self.assertRaises(BackendUnavailable) as ctx:
                    await AgnesImageProvider().generate(self._image_request(), self._agnes_target())
            self.assertEqual(ctx.exception.status_code, 500)
            self.assert_safe_error(ctx.exception)

        async def invalid_json() -> None:
            fake = FakeAsyncClient(post=_response(200, text="not json sk-secret token password"))
            with self._agnes_patches(fake):
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await AgnesImageProvider().generate(self._image_request(), self._agnes_target())
            self.assert_safe_error(ctx.exception)

        async def missing_expected_field() -> None:
            fake = FakeAsyncClient(post=_response(200, json_data={"error": "sk-secret token password"}))
            with self._agnes_patches(fake):
                with self.assertRaises(ProviderProtocolError) as ctx:
                    await AgnesImageProvider().generate(self._image_request(), self._agnes_target())
            self.assertEqual(str(ctx.exception), "Agnes Image generate failed: protocol")
            self.assert_safe_error(ctx.exception)

        import asyncio

        asyncio.run(http_500())
        asyncio.run(invalid_json())
        asyncio.run(missing_expected_field())

    def test_agnes_text_to_image_payload_uses_only_documented_fields(self) -> None:
        fake = FakeAsyncClient(post=_response(200, json_data={"data": [{"url": "https://example.test/out.png"}]}))

        async def run() -> None:
            with self._agnes_patches(fake):
                req = ImageRequest(
                    prompt="test",
                    model="agnes-image",
                    size="1024x768",
                    response_format="b64_json",
                    negative_prompt="unsupported",
                    seed=42,
                    steps=20,
                    guidance=4.0,
                    reference_image="https://example.test/in.png",
                    api_key="sk-secret",
                )
                await AgnesImageProvider().generate(req, self._agnes_target())

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(
            payload,
            {
                "model": "agnes-image-2.1-flash",
                "prompt": "test",
                "size": "1024x768",
                "return_base64": True,
            },
        )

    def test_agnes_image_to_image_payload_uses_image_array_without_legacy_tag(self) -> None:
        fake = FakeAsyncClient(post=_response(200, json_data={"data": [{"url": "https://example.test/out.png"}]}))

        async def run() -> None:
            with self._agnes_patches(fake):
                req = ImageRequest(
                    prompt="test",
                    model="agnes-2.0",
                    size="768x1024",
                    image="https://example.test/base.png",
                    images=["https://example.test/second.png", "https://example.test/third.png"],
                    seed=7,
                    negative_prompt="unsupported",
                    steps=20,
                )
                await AgnesImageProvider().generate(req, self._agnes_target("agnes-image-2.0-flash"))

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(payload["seed"], 7)
        self.assertNotIn("tags", payload)
        self.assertEqual(
            payload["extra_body"],
            {
                "image": [
                    "https://example.test/base.png",
                    "https://example.test/second.png",
                    "https://example.test/third.png",
                ],
                "response_format": "url",
            },
        )
        for unsupported in ("image", "images", "negative_prompt", "steps"):
            self.assertNotIn(unsupported, payload)

    def test_agnes_materializes_gateway_paths_and_preserves_data_urls(self) -> None:
        fake = FakeAsyncClient(post=_response(200, json_data={"data": [{"url": "https://example.test/out.png"}]}))
        data_url = "data:image/png;base64,iVBORw0KGgo="

        async def run() -> None:
            with self._agnes_patches(fake), patch(
                "angemedia_gateway.providers.reference_delivery.materialize_gateway_image_reference",
                return_value=data_url,
            ):
                req = ImageRequest(
                    prompt="test",
                    model="agnes-2.1",
                    size="1280x720",
                    image="/uploads/source.png",
                    images=[data_url],
                )
                await AgnesImageProvider().generate(req, self._agnes_target())

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertNotIn("tags", payload)
        self.assertEqual(payload["extra_body"]["image"], [data_url, data_url])
        self.assertEqual(payload["extra_body"]["response_format"], "url")

    def test_agnes_accepts_standard_and_legacy_reference_fields_in_order(self) -> None:
        from angemedia_gateway.providers.catalog.validation import validate_image_operation_request
        from angemedia_gateway.providers.image.agnes import build_agnes_image_payload

        refs = [f"https://example.test/ref-{index}.png" for index in range(5)]
        for version in ("2.0", "2.1", "2.5"):
            target = RouteTarget("agnes_image", f"agnes-image-{version}-flash")
            for values in (
                {"image": refs[0], "reference_images": refs[1:3], "images": refs[3:4]},
                {"reference_images": refs[:4]},
                {"images": refs[:4]},
            ):
                with self.subTest(model=target.model, values=values):
                    req = ImageRequest(prompt="combine", **values)
                    validate_image_operation_request(req, [target])
                    payload = build_agnes_image_payload(req, target)
                    self.assertEqual(payload["extra_body"]["image"], refs[:4])
            req = ImageRequest(prompt="a scene")
            validate_image_operation_request(req, [target])
            self.assertNotIn("image", build_agnes_image_payload(req, target)["extra_body"])
            with self.assertRaises(CatalogOperationValidationError):
                validate_image_operation_request(ImageRequest(prompt="combine", reference_images=refs), [target])

    def test_agnes_21_named_size_ratio_and_image_base64_follow_current_api(self) -> None:
        fake = FakeAsyncClient(post=_response(200, json_data={"data": [{"b64_json": "AAAA"}]}))

        async def run() -> None:
            with self._agnes_patches(fake):
                req = ImageRequest(
                    prompt="test",
                    model="agnes-2.1",
                    size="2K",
                    aspect_ratio="16:9",
                    image="https://example.test/base.png",
                    response_format="b64_json",
                )
                await AgnesImageProvider().generate(req, self._agnes_target())

        import asyncio

        asyncio.run(run())
        payload = fake.post_calls[0][1]["json"]
        self.assertEqual(payload["size"], "2K")
        self.assertEqual(payload["ratio"], "16:9")
        self.assertEqual(payload["extra_body"], {
            "image": ["https://example.test/base.png"],
            "response_format": "b64_json",
        })
        self.assertNotIn("return_base64", payload)
        self.assertNotIn("tags", payload)

    @staticmethod
    def _image_request() -> ImageRequest:
        return ImageRequest(prompt="test", model="model", size="1024x1024")

    @staticmethod
    def _openai_target() -> RouteTarget:
        return RouteTarget(provider="openai_image", model="gpt-image-2.5-sunburst")

    @staticmethod
    def _custom_provider() -> dict[str, object]:
        return {
            "enabled": True,
            "base_url": "https://example.com/v1",
            "api_key": "sk-custom-provider-secret",
            "default_model": "custom-model",
        }

    @staticmethod
    def _modelscope_target() -> RouteTarget:
        return RouteTarget(provider="modelscope", model="modelscope-model")

    @staticmethod
    def _agnes_target(model: str = "agnes-image-2.1-flash") -> RouteTarget:
        return RouteTarget(provider="agnes_image", model=model)

    @staticmethod
    def _bytedance_target() -> RouteTarget:
        return RouteTarget(provider="bytedance", model="seedream-3-0-t2i-250415")

    def _modelscope_patches(self, fake: FakeAsyncClient):
        stack = ExitStack()
        stack.enter_context(patch("httpx.AsyncClient", return_value=fake))
        stack.enter_context(patch("angemedia_gateway.config.MODELSCOPE_API_KEY", "ms-test"))
        stack.enter_context(patch("angemedia_gateway.config.POLL_INTERVAL", 0))
        stack.enter_context(patch("angemedia_gateway.config.MAX_POLL_TIME", 0.1))
        stack.enter_context(patch.object(modelscope_module.quota, "try_acquire", AsyncMock(return_value=True)))
        return stack

    def _agnes_patches(self, fake: FakeAsyncClient):
        stack = ExitStack()
        stack.enter_context(patch("httpx.AsyncClient", return_value=fake))
        stack.enter_context(patch("angemedia_gateway.config.AGNES_API_KEY", "agnes-test"))
        stack.enter_context(patch("angemedia_gateway.config.AGNES_BASE_URL", "https://agnes.example.test"))
        return stack

    def _openai_patches(self, fake: FakeAsyncClient):
        stack = ExitStack()
        stack.enter_context(patch("httpx.AsyncClient", return_value=fake))
        stack.enter_context(patch("angemedia_gateway.config.OPENAI_IMAGE_API_KEY", "sk-openai-config-secret"))
        stack.enter_context(patch("angemedia_gateway.config.OPENAI_IMAGE_BASE_URL", "https://openai.example.test/v1"))
        return stack

    def _bytedance_patches(self, fake: FakeAsyncClient):
        stack = ExitStack()
        stack.enter_context(patch("httpx.AsyncClient", return_value=fake))
        stack.enter_context(patch("angemedia_gateway.config.BYTEDANCE_API_KEY", "bytedance-test-key"))
        stack.enter_context(
            patch("angemedia_gateway.config.BYTEDANCE_BASE_URL", "https://ark.example.test/api/v3")
        )
        return stack


if __name__ == "__main__":
    unittest.main()
