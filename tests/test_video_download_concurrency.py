"""Download-side media validation must not monopolize the API event loop."""
import asyncio
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx

from test_assets_api import app
from video_fixture_support import MP4
from angemedia_gateway import config as C, video_container
from angemedia_gateway.media import download_remote_media
from angemedia_gateway.media_filenames import stable_filename


class VideoDownloadConcurrencyTest(unittest.TestCase):
    URL = "https://fixture.invalid/movie.mp4"
    MODEL_PREFIX = "video_agnes"
    OWNER = "download-concurrency"

    def fake_response(self):
        response = httpx.Response(
            200, headers={"content-type": "video/mp4", "content-length": str(len(MP4))},
            request=httpx.Request("GET", self.URL), content=MP4,
        )
        return patch("angemedia_gateway.media._send_public_get",
                     new=AsyncMock(return_value=(response, self.URL)))

    async def download(self):
        return await download_remote_media(self.URL, self.MODEL_PREFIX, ".mp4",
                                           stable_id=self.OWNER, force=True)

    def test_other_http_response_before_temporary_and_existing_video_validation_finish(self):
        async def check(existing, final):
            loop = asyncio.get_running_loop()
            started = asyncio.Queue()
            releases = [threading.Event() for _ in range(2 if existing else 1)]
            position = 0
            verify = video_container.verify_mp4

            def gated(probe):
                nonlocal position
                index = position
                position += 1
                loop.call_soon_threadsafe(started.put_nowait, index)
                # Stop only when an unrelated response completes on this very event loop.
                if not releases[index].wait(timeout=3):
                    raise AssertionError("download validation blocked the API event loop")
                return verify(probe)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://testserver") as client:
                with self.fake_response(), patch.object(video_container, "verify_mp4", gated):
                    task = asyncio.create_task(self.download())
                    try:
                        for index, release in enumerate(releases):
                            self.assertEqual(await asyncio.wait_for(started.get(), timeout=5), index)
                            health = await client.get("/health")
                            self.assertEqual((health.status_code, health.json()), (200, {"status": "ok"}))
                            release.set()
                    finally:
                        for release in releases:
                            release.set()
                        local_url, local_path = await task
            self.assertEqual(position, len(releases))
            self.assertEqual(Path(local_path), final)
            self.assertEqual(local_url, f"{C.PUBLIC_BASE_URL}/generated/{final.name}")
            self.assertEqual(final.read_bytes(), MP4)
            self.assertFalse(list((final.parent / ".tmp").iterdir()))

        for existing in (False, True):
            with self.subTest(existing=existing), TemporaryDirectory() as tmp, patch.object(C, "OUTPUT_DIR", Path(tmp)):
                final = Path(tmp) / stable_filename(self.MODEL_PREFIX, self.URL, ".mp4", self.OWNER)
                if existing:
                    final.write_bytes(MP4)
                asyncio.run(check(existing, final))

    def test_cancel_waits_for_validation_handle_to_close_and_discards_part(self):
        async def check(root):
            loop = asyncio.get_running_loop()
            started = asyncio.Event()
            release = threading.Event()
            verify = video_container.verify_mp4

            def gated(probe):
                loop.call_soon_threadsafe(started.set)
                if not release.wait(timeout=3):
                    raise AssertionError("validation never yielded to cancellation")
                return verify(probe)

            with self.fake_response(), patch.object(video_container, "verify_mp4", gated):
                task = asyncio.create_task(self.download())
                try:
                    await asyncio.wait_for(started.wait(), timeout=5)
                    for _ in range(2):
                        task.cancel()
                        await asyncio.sleep(0)
                        self.assertFalse(task.done(), "cleanup ran while the media handle was in use")
                finally:
                    release.set()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
            self.assertFalse(list(root.glob("*.mp4")))
            self.assertFalse(list((root / ".tmp").iterdir()))

        with TemporaryDirectory() as tmp, patch.object(C, "OUTPUT_DIR", Path(tmp)):
            asyncio.run(check(Path(tmp)))
