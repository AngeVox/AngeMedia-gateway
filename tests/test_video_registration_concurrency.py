"""Register verified local video without holding a writer during slow media reads."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import os
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import test_video_job_queue as queue
from video_direct_support import DirectVideoFixture
from angemedia_gateway.media_filenames import stable_filename
from angemedia_gateway.services.video_asset_import import VideoAssetImportService
from angemedia_gateway.services.video_execution import VideoPollResult, VideoSubmitResult
from angemedia_gateway.services.video_output_owner import video_storage_id
from video_fixture_support import MP4
from angemedia_gateway import config as C, video_container
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.jobs import create_job, get_job
from angemedia_gateway.services.video_job_refresh import VideoJobRefreshService


class VideoRegistrationConcurrencyTest(DirectVideoFixture, unittest.TestCase):
    def localize(self, name):
        path = self.output / name
        path.write_bytes(MP4)

        async def localized(result, **kwargs):
            return {**result, "localized": True, "local_path": str(path),
                    "video_url": f"{C.PUBLIC_BASE_URL}/generated/{name}"}
        return localized

    def old_job(self, name="legacy.mp4"):
        receipt = "legacy-receipt"
        job = create_job(kind="video", status="running", model="agnes-video-v2.0",
                         provider="agnes_video", external_task_id=receipt, prompt="archived")
        poll = AsyncMock(return_value={"task_id": receipt, "status": "completed",
                                       "video_url": "https://example.invalid/old.mp4"})
        svc = VideoJobRefreshService(poll_task_func=poll, localize_video_result_func=self.localize(name),
                                     min_poll_interval_seconds=0)
        return job["id"], lambda: asyncio.run(svc.refresh(job["id"])), poll

    @contextmanager
    def expect_unlocked_parses(self, *, fresh_download=False):
        """The real demuxer cannot proceed until the independent writer returns."""
        with closing(sqlite3.connect(C.DB_FILE)) as conn:
            conn.execute("CREATE TABLE register_probe (ok INTEGER NOT NULL)")
            conn.commit()
        writes = []
        verify = video_container.verify_mp4

        def other_writer():
            with closing(sqlite3.connect(C.DB_FILE, timeout=0)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("INSERT INTO register_probe VALUES (1)")
                conn.commit()

        with ThreadPoolExecutor(max_workers=1) as other:
            def gated(probe):
                handle = os.fstat(probe.stream.fileno())
                phase = "temporary" if any(os.path.samestat(handle, part.stat())
                                           for part in (C.OUTPUT_DIR / ".tmp").glob("*.part")) else "landed"
                try:
                    other.submit(other_writer).result(timeout=5)
                    writes.append((phase, "committed"))
                except sqlite3.OperationalError as error:
                    writes.append((phase, str(error)))
                return verify(probe)
            with patch.object(video_container, "verify_mp4", gated):
                yield
        expected = [("temporary", "committed")] if fresh_download else []
        self.assertEqual(writes, [*expected, ("landed", "committed")],
                         "one verification per boundary, never while SQLite holds its writer")
        with closing(sqlite3.connect(C.DB_FILE)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM register_probe").fetchone()[0], len(writes))

    def check_queue_import(self, *, already_landed):
        case = queue.VideoJobQueueTest()
        case.setUp()
        self.addCleanup(case.tearDown)
        task = "concurrency-video"
        url = "https://platform-outputs.agnes-ai.space/concurrency.mp4"
        exe = queue._FakeVideoExecutor(
            submit=VideoSubmitResult(task, "queued", 1, "2026-06-21T10:00:00+00:00"),
            polls=[VideoPollResult(task, "completed", url),
                   VideoPollResult(task, "completed", None if already_landed else url)])
        runtime = case.runtime(case.worker(exe, VideoAssetImportService()))
        admitted = case.submit()
        jid = admitted.job["id"]

        def run(dispatch):
            return runtime.handle(case.message(dispatch).to_dict())

        run(admitted.dispatch)
        run(case.next_dispatch(jid))
        if already_landed:
            key = video_storage_id(get_job(jid), task)
            name = stable_filename("video_agnes", "", ".mp4", stable_id=key)
            (case.config.OUTPUT_DIR / name).write_bytes(MP4)
        response = httpx.Response(200, content=MP4, request=httpx.Request("GET", url),
                                  headers={"Content-Type": "video/mp4"})
        fetch = AsyncMock(return_value=(response, url))
        # Fresh downloads can also undergo a separate check before atomic publication.
        with patch("angemedia_gateway.media._send_public_get", fetch), self.expect_unlocked_parses(
                fresh_download=not already_landed):
            run(case.next_dispatch(jid))
        self.assertEqual(get_job(jid)["status"], "succeeded")
        self.assertEqual(len(list_assets(job_id=jid)), 1)
        self.assertEqual((exe.submit_calls, exe.poll_calls, fetch.await_count), (1, 2, int(not already_landed)))

    def test_worker_registration_leaves_writer_free(self):
        self.check_queue_import(already_landed=False)

    def test_landed_recovery_verifies_once_without_repeating_the_download(self):
        self.check_queue_import(already_landed=True)

    def test_synchronous_registration_leaves_writer_free(self):
        provider, calls = self.provider()
        with patch.object(C, "AUTO_DOWNLOAD_GENERATED", True), self.expect_unlocked_parses():
            result = self.create_direct(provider, wait_for_completion=True, localize=self.localize("sync.mp4"))
        job, = self.direct_rows()
        self.assertEqual((job["status"], result["status"]), ("succeeded", "completed"))
        self.assertEqual(len(list_assets(job_id=job["id"])), 1)
        self.assertEqual([e["operation"] for e in calls], ["submit", "poll"])

    def test_legacy_registration_leaves_writer_free(self):
        job_id, collect, poll = self.old_job()
        with self.expect_unlocked_parses():
            result = collect()
        self.assertEqual((result["refresh_status"], get_job(job_id)["status"]), ("completed", "succeeded"))
        self.assertEqual(len(list_assets(job_id=job_id)), 1)
        self.assertEqual(poll.await_count, 1)

    def assert_changed_file_never_registered(self, *, replace):
        name = "changing.mp4"
        path = self.output / name
        job_id, collect, poll = self.old_job(name)
        checked, mutations = [], []
        original_verify, original_connect = video_container.verify_mp4, sqlite3.connect

        def mark_parsed(probe):
            original_verify(probe)
            checked.append(True)

        def on_query(statement):
            if not checked or mutations or statement.upper() != "BEGIN IMMEDIATE":
                return
            try:
                if replace:
                    other = path.with_suffix(".next")
                    other.write_bytes(bytes(len(MP4)))
                    os.replace(other, path)
                else:
                    path.write_bytes(bytes(len(MP4)))
            except PermissionError:
                mutations.append("filesystem prevented replacement")
            else:
                mutations.append("changed")

        def traced_connect(*args, **kwargs):
            conn = original_connect(*args, **kwargs)
            conn.set_trace_callback(on_query)
            return conn

        with patch.object(video_container, "verify_mp4", mark_parsed), patch.object(sqlite3, "connect", traced_connect):
            collect()
        self.assertTrue(checked)
        self.assertEqual(len(mutations), 1, "expected a short write transaction after verification")
        if mutations == ["changed"]:
            self.assertEqual(path.read_bytes(), bytes(len(MP4)))
            self.assertNotEqual(get_job(job_id)["status"], "succeeded")
            self.assertEqual(list_assets(job_id=job_id), [])
            path.write_bytes(MP4)
            self.assertEqual(collect()["refresh_status"], "completed")
            self.assertEqual(poll.await_count, 2)
        else:
            self.assertEqual(path.read_bytes(), MP4)
            self.assertEqual(poll.await_count, 1)
        self.assertEqual(len(list_assets(job_id=job_id)), 1)

    def test_same_size_overwrite_between_validation_and_commit(self):
        self.assert_changed_file_never_registered(replace=False)

    def test_path_replacement_between_validation_and_commit(self):
        self.assert_changed_file_never_registered(replace=True)

    def test_job_version_superseded_during_verification_cannot_publish(self):
        job_id, collect, poll = self.old_job()
        verify = video_container.verify_mp4
        committed = []

        def supersede(probe):
            verify(probe)
            if not committed:
                with closing(sqlite3.connect(C.DB_FILE, timeout=0)) as other:
                    other.execute("UPDATE jobs SET version=version+1, status='canceled' WHERE id=?", (job_id,))
                    other.commit()
                committed.append(True)
        with patch.object(video_container, "verify_mp4", supersede):
            result = collect()
        self.assertEqual(committed, [True])
        self.assertEqual((result["refresh_status"], get_job(job_id)["status"]), ("superseded", "canceled"))
        self.assertEqual(list_assets(job_id=job_id), [])
        self.assertEqual(poll.await_count, 1)
