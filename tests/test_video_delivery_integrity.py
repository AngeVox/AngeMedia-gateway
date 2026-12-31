"""Structural validation, scoped output reuse, and durable receipt ownership."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
from contextlib import closing

import httpx

from video_fixture_support import MP4, WEBM
from assistant_action_worker_support import ActionWorkerFixture
from angemedia_gateway import config as C
from angemedia_gateway.media import download_remote_media
from angemedia_gateway.video_container import validate_video_file, InvalidVideoContainer
from angemedia_gateway.media_filenames import stable_filename
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.jobs import get_job, cleanup_jobs
from angemedia_gateway.repositories.video_tasks import upsert_video_task, get_video_task
from angemedia_gateway.services.video_asset_import import VideoAssetImportService, VideoResultMissingUrl
from angemedia_gateway.services.video_execution import VideoPollResult
from angemedia_gateway.services.video_job_refresh import VideoJobRefreshError
from angemedia_gateway.services.video_generation import get_video
from angemedia_gateway.db.connection import db_connect


class VideoContainerTests(unittest.TestCase):
    def test_complete_track_and_payload_needed_for_mp4_and_webm(self):
        with TemporaryDirectory() as tmp:
            for ext, valid in (("mp4", MP4), ("webm", WEBM)):
                path = Path(tmp)/("sample."+ext)
                path.write_bytes(valid)
                validate_video_file(path)
                for broken in (b"", b"<html>not media</html>", valid[:32], valid[:-9]):
                    with self.subTest(format=ext, bytes=len(broken)):
                        path.write_bytes(broken)
                        with self.assertRaises(InvalidVideoContainer):
                            validate_video_file(path)

    def test_bad_length_or_container_never_enters_public_directory(self):
        url = "https://fixture.invalid/report.mp4"
        with TemporaryDirectory() as tmp, patch.object(C, "OUTPUT_DIR", Path(tmp)):
            for payload, declared in ((MP4, len(MP4)+1), (MP4[:-32], len(MP4)-32), (WEBM, len(WEBM))):
                resp = httpx.Response(200, headers={"content-type":"video/mp4","content-length":str(declared)},
                                      request=httpx.Request("GET",url), content=payload)
                with self.subTest(length=declared), patch("angemedia_gateway.media._send_public_get",
                          new=AsyncMock(return_value=(resp,url))), self.assertRaises(RuntimeError):
                    asyncio.run(download_remote_media(url,"video_agnes",".mp4",stable_id="test",force=True))
                self.assertFalse(list(Path(tmp).glob("*.mp4")))
                self.assertFalse(list((Path(tmp)/".tmp").iterdir()))


class ScopedVideoDeliveryTests(ActionWorkerFixture, unittest.TestCase):
    def test_only_same_owner_valid_artifact_recovers_without_url(self):
        poll = VideoPollResult("receipt","completed",None)
        importer = VideoAssetImportService(localize_video_result_func=AsyncMock(side_effect=AssertionError("no download")))
        for identity in ("other job", "receipt"):
            (self.output / stable_filename("video_agnes","",".mp4",identity)).write_bytes(MP4)
        own = self.output / stable_filename("video_agnes","",".mp4","current job")
        for content in (None, b"", MP4[:-25]):
            if content is not None: own.write_bytes(content)
            with self.assertRaises(VideoResultMissingUrl):
                asyncio.run(importer.import_completed("receipt",poll,storage_id="current job"))
        own.write_bytes(MP4)
        result = asyncio.run(importer.import_completed("receipt",poll,storage_id="current job")).result
        self.assertEqual((Path(result["local_path"]),result["localized"]),(own, True))

    def test_deleted_job_does_not_let_later_job_claim_reused_receipt(self):
        first=self.job(self.video_action());rt=self.video_runtime()
        for _ in range(3): rt.handle(self.message(first["id"]))
        original=list_assets(job_id=first["id"])[0]
        cleanup_jobs(job_ids=[first["id"]])
        second=self.job(self.video_action());rt=self.video_runtime()
        for _ in range(3): rt.handle(self.message(second["id"]))
        self.assertNotEqual(get_job(second["id"])["status"],"succeeded")
        self.assertFalse(list_assets(job_id=second["id"]))
        self.assertEqual([(a["id"],a["prompt"]) for a in list_assets()],[(original["id"],original["prompt"])])
        with self.assertRaises(VideoJobRefreshError) as err:
            asyncio.run(get_video("action-video-task",agnes_video_provider=object()))
        self.assertEqual(err.exception.status_code,409)

    def test_v2_known_asset_can_establish_cache_owner(self):
        job=self.job(self.video_action());rt=self.video_runtime()
        for _ in range(3): rt.handle(self.message(job["id"]))
        asset=list_assets(job_id=job["id"])[0];receipt=get_job(job["id"])["external_task_id"]
        with closing(db_connect()) as conn:
            conn.execute("UPDATE video_tasks SET owner_job_id=NULL,owner_asset_id=NULL WHERE task_id=?",(receipt,))
        upsert_video_task(receipt,"","", "completed",{"video_url":asset["url_path"]})
        cache=get_video_task(receipt)
        self.assertEqual((cache["owner_job_id"],cache["owner_asset_id"],cache["ambiguous"]),(job["id"],asset["id"],0))

    def test_history_and_legacy_task_lists_refuse_missing_or_damaged_delivery(self):
        from angemedia_gateway.services.video_readback import list_delivery_rows
        job=self.job(self.video_action());rt=self.video_runtime()
        for _ in range(3): rt.handle(self.message(job["id"]))
        receipt=get_job(job["id"])["external_task_id"]
        asset=list_assets(job_id=job["id"])[0]
        for present in (True, False):
            if not present:
                (self.output/asset["relative_path"]).write_bytes(b"not a video")
            for history in (True,False):
                row=next(x for x in list_delivery_rows(history=history,limit=5) if x.get("task_id")==receipt)
                self.assertEqual(row["provider_status"],"completed")
                self.assertEqual(row["status"],"completed" if present else "unavailable")
                self.assertEqual(bool(row.get("result_url" if history else "video_url")),present)


    def test_unregistered_scoped_file_is_recoverable_but_not_public(self):
        from fastapi import HTTPException
        from angemedia_gateway.routes.storage import _generated_location, list_generated_files, list_orphan_generated_files
        from angemedia_gateway.repositories.assets import save_asset
        path=self.output/stable_filename("video_agnes","",".mp4","private output owner")
        path.write_bytes(MP4)
        with self.assertRaises(HTTPException) as exc:
            _generated_location(path.name)
        self.assertEqual(exc.exception.status_code,404)
        self.assertFalse(asyncio.run(list_generated_files(limit=10))["data"])
        self.assertFalse(asyncio.run(list_orphan_generated_files(limit=10))["data"])
        save_asset(id="owned",filename=path.name,storage_area="output",relative_path=path.name,
                   url_path="/generated/"+path.name,media_type="video",source="generated",size=len(MP4))
        root,parts=_generated_location(path.name)
        self.assertEqual(root.joinpath(*parts),path)
