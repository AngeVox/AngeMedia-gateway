"""The Studio asset inspector must not stall other requests on its ASGI loop."""
import asyncio
import threading
import unittest
from unittest.mock import patch

import httpx

import test_assets_api as support
from video_fixture_support import MP4
from angemedia_gateway import video_container


class AssetDetailConcurrencyTest(unittest.TestCase):
    def test_health_responds_on_same_loop_while_asset_video_is_being_checked(self):
        case = support.AssetsApiTest()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.login_admin()
        name = "asset-detail.mp4"
        (case._output_dir / name).write_bytes(MP4)
        case._insert_test_asset("movie", filename=name, relative_path=name,
                                media_type="video", url_path="/generated/" + name)

        async def check(route):
            loop = asyncio.get_running_loop()
            checking = asyncio.Event()
            release = threading.Event()
            real_verify = video_container.verify_mp4

            def delayed_verify(probe):
                loop.call_soon_threadsafe(checking.set)
                # Safety bound only; success requires the other HTTP response to unlock us.
                if not release.wait(timeout=3):
                    raise AssertionError("asset inspection blocked an unrelated HTTP request")
                return real_verify(probe)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=support.app),
                                         base_url="http://testserver", cookies=dict(case.client.cookies),
                                         headers={"X-Studio-Session-Context": case.client._studio_context}) as client:
                with patch.object(video_container, "verify_mp4", delayed_verify):
                    detail = asyncio.create_task(client.get(route))
                    try:
                        await asyncio.wait_for(checking.wait(), timeout=5)
                        health = await client.get("/health")
                        self.assertEqual((health.status_code, health.json()), (200, {"status": "ok"}))
                    finally:
                        release.set()
                        response = await detail
                    self.assertEqual(response.status_code, 200)
                    if route == "/v1/assets/movie":
                        self.assertEqual(response.json()["data"]["url_path"], "/generated/" + name)

        with patch.dict("os.environ", QUEUE_ENABLED="false", QUEUE_BACKEND="disabled"):
            for route in ("/v1/assets/movie", "/v1/admin/dashboard/summary", "/v1/admin/diagnostics/summary"):
                with self.subTest(route=route):
                    asyncio.run(check(route))
