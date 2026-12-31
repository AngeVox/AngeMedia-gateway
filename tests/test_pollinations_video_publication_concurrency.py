"""Ensure publishing an authenticated video never holds SQLite while parsing file content."""
import sqlite3
import threading
import unittest
from contextlib import closing
from unittest.mock import patch

import httpx
import test_pollinations_video_queue as queue
from angemedia_gateway import config, video_container
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.settings import set_builtin_provider_enabled


class PollinationsPublicationTest(unittest.TestCase):
    def setUp(self):
        self.case = queue.PollinationsVideoQueueTest()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.addCleanup(self.case.doCleanups)

    def publish(self, *, cached, revoke=False):
        case = self.case
        if cached:
            case.upstream(case.video())
        else:
            done = httpx.Response(200, json={"id": queue.TASK, "status": "succeeded",
                                             "result_url": queue.STATUS + "/result"})
            case.upstream(case.accepted(), done, case.video())
        job = case.submit()
        self.assertEqual(case.handle(job, "video_submit", 1), "scheduled")
        if not cached:
            self.assertEqual(case.handle(job, "video_poll", 2, advance=7), "scheduled")

        started, finished = threading.Event(), threading.Event()
        outcomes, parses = [], []
        def competing_write():
            try:
                if not started.wait(5):
                    return
                with closing(sqlite3.connect(config.DB_FILE, timeout=0)) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("CREATE TABLE independent_publication_writer(probe TEXT)")
                    conn.commit()
                if revoke:
                    set_builtin_provider_enabled("pollinations", False)
                outcomes.append("committed")
            except Exception as exc:
                outcomes.append(str(exc))
            finally:
                finished.set()

        verify = video_container.verify_mp4
        def gated_parser(probe):
            parses.append(True)
            started.set()
            if not finished.wait(5):
                self.fail("Independent writer did not finish before parser continued")
            return verify(probe)

        writer = threading.Thread(target=competing_write)
        writer.start()
        try:
            with patch.object(video_container, "verify_mp4", side_effect=gated_parser):
                result = case.handle(job, "asset_import", 2 if cached else 3)
        finally:
            started.set()
            writer.join(5)
        self.assertEqual(outcomes, ["committed"])
        self.assertEqual(len(parses), 1, "Expected one sample-map parse per asset import")
        self.assertEqual(len(case.calls), 1 if cached else 3)
        self.assertEqual(result, "failed" if revoke else "succeeded")
        self.assertEqual(len(list_assets(job_id=job["id"])), 0 if revoke else 1)

    def test_cached_receipt_publication(self):
        self.publish(cached=True)

    def test_fresh_download_publication(self):
        self.publish(cached=False)

    def test_disabled_connection_during_validation_does_not_publish(self):
        self.publish(cached=True, revoke=True)

    def test_malformed_fresh_result_leaves_no_asset_or_download(self):
        case = self.case
        done = httpx.Response(200, json={"id": queue.TASK, "status": "succeeded",
                                         "result_url": queue.STATUS + "/result"})
        case.upstream(case.accepted(), done, case.video(queue.MP4[:-1]))
        job = case.submit()
        self.assertEqual(case.handle(job, "video_submit", 1), "scheduled")
        self.assertEqual(case.handle(job, "video_poll", 2, advance=7), "scheduled")
        self.assertEqual(case.handle(job, "asset_import", 3), "failed")
        self.assertEqual(list_assets(job_id=job["id"]), [])
        self.assertFalse(any(path.is_file() for path in config.OUTPUT_DIR.rglob("*")))
        self.assertEqual(len(case.calls), 3)
