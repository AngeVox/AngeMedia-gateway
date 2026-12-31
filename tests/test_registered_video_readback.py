"""Existing output records must not publish an unreadable replacement as a work."""
import json
import unittest

import test_assets_api as support
from video_fixture_support import MP4


class HistoricalVideoDeliveryTest(unittest.TestCase):
    def test_registered_video_rechecked_on_open_and_gallery_without_mutating_history(self):
        case = support.AssetsApiTest()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.login_admin()
        name = "video-agnes-" + "a" * 64 + ".mp4"
        url = "/generated/" + name
        path = case._output_dir / name
        job = support.create_job(kind="video", status="succeeded", model="fixture", provider="agnes_video", prompt="archived",
                                 output_json=json.dumps({"asset_url":url, "asset_count":1, "localized":True}))
        asset_id = "archived-video"
        case._insert_test_asset(asset_id, filename=name, relative_path=name, url_path=url,
                                media_type="video", job_id=job["id"])
        support.record_generation(media_type="video", prompt="archived", enhanced_prompt=None, model="fixture",
                                  status="completed", result={"video_url": url, "local_path": str(path)}, job_id=job["id"])

        # Model what a v3 installation may already contain. Restore valid bytes
        # afterwards: no permanent invalidation, deletion, or job status rewrite.
        mdat = MP4.index(b"mdat") - 4
        damaged = MP4[:mdat] + (9).to_bytes(4, "big") + MP4[mdat+4:mdat+9]
        for video, good in ((MP4, True), (damaged, False), (MP4, True)):
            with self.subTest(deliverable=good, length=len(video)):
                path.write_bytes(video)
                for read_url in (url, "/v1/admin/media/generated/" + name):
                    response = case.client.head(read_url)
                    self.assertEqual((response.status_code, response.content), (200 if good else 404, b""))
                    partial = case.client.get(read_url, headers={"Range": "bytes=0-3"})
                    self.assertEqual(partial.status_code, 206 if good else 404)
                    if good:
                        self.assertEqual(partial.content, MP4[:4])
                listed = case.client.get("/v1/assets").json()
                self.assertEqual(listed["total"], 1)
                detail = case.client.get("/v1/assets/" + asset_id).json()["data"]
                for item in (listed["data"][0], detail):
                    self.assertEqual(item["url_path"], url if good else None)
                    self.assertEqual(item["generation"]["status"], "completed" if good else "unavailable")
                    self.assertEqual(item["generation"]["result_url"], url if good else None)
                    self.assertEqual(item["job"]["status"], "succeeded")  # original execution fact
                record = case.client.get("/v1/generated-files").json()["data"][0]
                self.assertEqual(record["status"], "completed" if good else "unavailable")
                self.assertEqual(bool(record["url"]), good)
                job_detail = case.client.get("/v1/admin/jobs/" + job["id"]).json()["data"]
                self.assertEqual(job_detail["status"], "succeeded")
                self.assertEqual([a["url_path"] for a in job_detail["assets"]], [url] if good else [])
                self.assertEqual(job_detail["output_summary"].get("asset_url"), url if good else None)
                self.assertEqual(job_detail["output_summary"]["asset_count"], int(good))
                self.assertEqual(job_detail["generation"]["status"], "completed" if good else "unavailable")
                self.assertEqual(path.read_bytes(), video)

        # A copied URL (or a row left before asset registration) is not an
        # output of this job even when another job still owns valid bytes.
        legacy = support.create_job(kind="video", status="succeeded", model="fixture", provider="agnes_video",
                                    prompt="old row", output_json=json.dumps({"asset_url": url, "localized": True}))
        support.record_generation(media_type="video", prompt="old row", enhanced_prompt=None, model="fixture",
                                  status="completed", result={"video_url": url}, job_id=legacy["id"])
        legacy_detail = case.client.get("/v1/jobs/" + legacy["id"]).json()["data"]
        self.assertEqual(legacy_detail["status"], "succeeded")
        self.assertFalse(legacy_detail["assets"])
        self.assertNotIn("asset_url", legacy_detail["output_summary"])
        self.assertFalse(legacy_detail["output_summary"]["localized"])
        self.assertEqual(legacy_detail["generation"]["status"], "unavailable")
        self.assertIsNone(legacy_detail["generation"]["result_url"])
