"""End-to-end deliverability checks. Provider responses are local test bytes only."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

import test_video_job_queue as queue
from video_fixture_support import MP4, WEBM
from angemedia_gateway.media_filenames import stable_filename
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.gateway_keys import create_gateway_api_key
from angemedia_gateway.repositories.jobs import create_job, get_job
from angemedia_gateway.server import app
from angemedia_gateway.services import media_service
from angemedia_gateway.services.video_asset_import import VideoAssetImportService
from angemedia_gateway.services.video_execution import VideoPollResult, VideoSubmitResult
from angemedia_gateway.services.video_output_owner import video_storage_id


FIXTURES = Path(__file__).parent / "fixtures"
HOST = "https://platform-outputs.agnes-ai.space"


def _replace_fixture_header(data, before, after):
    """Match a unique complete block header, never a hardcoded byte offset."""
    before, after = bytes.fromhex(before), bytes.fromhex(after)
    if data.count(before) != 1 or len(before) != len(after):
        raise ValueError("source fixture does not match its documented block header")
    return data.replace(before, after)


def _cases():
    # stsz in this fixture still declares 720 and 13 bytes of video sample data.
    mdat = MP4.index(b"mdat") - 4
    short = MP4[:mdat + 9]
    sized = short[:mdat] + (9).to_bytes(4, "big") + short[mdat + 4:]
    eof = short[:mdat] + bytes(4) + short[mdat + 4:]
    # Track 1 is the sole track; preserve framing and change both blocks to 2.
    wrong = _replace_fixture_header(WEBM, "a3ac81000080", "a3ac82000080")
    wrong = _replace_fixture_header(wrong, "a3938100fa00", "a3938200fa00")
    multi = (FIXTURES / "tiny-multitrack.webm").read_bytes()
    # Replace the two SimpleBlocks of video track 2 with equal-length EBML
    # Void elements. Audio track 1 still has real Opus packets, video has none.
    audio = _replace_fixture_header(multi, "a3a082000080", "eca082000080")
    audio = _replace_fixture_header(audio, "a3938200fa00", "ec938200fa00")
    return (
        ("normal-mp4", "mp4", MP4, True),
        ("truncated", "mp4", short, False),
        ("tiny-mdat", "mp4", sized, False),
        ("tiny-mdat-eof", "mp4", eof, False),
        ("normal-webm", "webm", WEBM, True),
        ("wrong-track", "webm", wrong, False),
        ("audio-data-no-video", "webm", audio, False),
        ("multi-track", "webm", multi, True),
        ("fragmented-av", "mp4", (FIXTURES / "tiny-fragmented-av.mp4").read_bytes(), True),
    )


def _http_source(url, ext, payload):
    response = httpx.Response(200, content=payload, request=httpx.Request("GET", url),
                              headers={"Content-Type": "video/" + ext, "Content-Length": str(len(payload))})
    return AsyncMock(return_value=(response, url))


class VideoSampleDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.queue = queue.VideoJobQueueTest()
        self.queue.setUp()
        self.addCleanup(self.queue.tearDown)
        key = create_gateway_api_key(name="isolated-video-sample-check")
        self.client = TestClient(app, headers={"Authorization": "Bearer " + key["key"]})
        self.addCleanup(self.client.close)

    def _worker_delivery(self, name, ext, payload, good, *, landed=False):
        task = "sample-" + name
        url = f"{HOST}/{name}.{ext}"
        exe = queue._FakeVideoExecutor(
            submit=VideoSubmitResult(task, "queued", 1, "2026-06-21T10:00:00+00:00"),
            polls=[VideoPollResult(task, "completed", url),
                   VideoPollResult(task, "completed", None if landed else url)])
        runtime = self.queue.runtime(self.queue.worker(exe, VideoAssetImportService()))
        admitted = self.queue.submit(prompt=task)
        job_id = admitted.job["id"]
        def run(dispatch):
            return runtime.handle(self.queue.message(dispatch).to_dict())
        run(admitted.dispatch)
        run(self.queue.next_dispatch(job_id))
        storage_id = video_storage_id(get_job(job_id), task)
        local_name = stable_filename("video_agnes", "", "." + ext, stable_id=storage_id)
        if landed:
            (self.queue.config.OUTPUT_DIR / local_name).write_bytes(payload)
        http = _http_source(url, ext, payload)
        with patch("angemedia_gateway.media._send_public_get", http):
            run(self.queue.next_dispatch(job_id))
            public = self.client.get("/v1/videos/" + task)
        self.assertEqual(public.status_code, 200)
        body = public.json()
        self.assertEqual((exe.submit_calls, exe.poll_calls, http.await_count),
                         (1, 2, 0 if landed else 1))
        assets = list_assets(job_id=job_id)
        self.assertEqual(body["provider_status"], "completed")
        self.assertEqual((body["status"] == "completed", get_job(job_id)["status"] == "succeeded",
                          len(assets), bool(body.get("video_url"))),
                         (good, good, int(good), good))
        blob = self.client.get("/generated/" + local_name)
        self.assertEqual(blob.status_code, 200 if good else 404)
        if good:
            self.assertEqual(blob.content, payload)
            self.assertEqual(assets[0]["job_id"], job_id)
        else:
            self.assertTrue(get_job(job_id)["error_code"])
            if not landed:
                self.assertFalse((self.queue.config.OUTPUT_DIR / local_name).exists())

    def test_queue_and_public_receipt_require_a_readable_video_sample(self):
        for case in _cases():
            with self.subTest(sample=case[0]):
                self._worker_delivery(*case)

    def test_recovery_checks_finished_files_even_if_the_remote_link_is_gone(self):
        for case in _cases():
            if case[0] in {"tiny-mdat-eof", "wrong-track", "fragmented-av"}:
                with self.subTest(sample=case[0]):
                    self._worker_delivery(*case, landed=True)

    def test_legacy_collection_reports_provider_done_but_only_publishes_real_video(self):
        for name, ext, payload, good in _cases():
            if name not in {"tiny-mdat", "audio-data-no-video", "multi-track"}:
                continue
            with self.subTest(sample=name):
                url = f"{HOST}/{name}.{ext}"
                task = "historical-" + name
                job = create_job(kind="video", status="running", provider="agnes_video",
                                 model="agnes-video-v2.0", prompt=name, external_task_id=task)
                poll = AsyncMock(return_value={"status": "completed", "video_url": url})
                http = _http_source(url, ext, payload)
                with patch.object(media_service, "agnes_video", SimpleNamespace(poll_task=poll)), \
                     patch("angemedia_gateway.media._send_public_get", http):
                    reply = self.client.get("/v1/videos/" + task)
                self.assertEqual(reply.status_code, 200)
                body = reply.json()
                self.assertEqual((poll.await_count, http.await_count), (1, 1))
                self.assertEqual(body["provider_status"], "completed")
                self.assertEqual((body["status"] == "completed", bool(body.get("video_url")),
                                  get_job(job["id"])["status"] == "succeeded",
                                  len(list_assets(job_id=job["id"]))), (good, good, good, int(good)))
