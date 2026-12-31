"""Integration boundaries for pinned jobs use temporary SQLite and a fake media provider only."""
from image_fixture_support import PNG
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_run_support import RunFixture
from angemedia_gateway import config as C
from angemedia_gateway.db.connection import db_connect, db_transaction
from angemedia_gateway.helpers import now_iso
from angemedia_gateway.job_submission import JobSubmissionKey
from angemedia_gateway.providers.catalog.snapshot import activate_local_snapshot, catalog_scope, get_snapshot
from angemedia_gateway.queue.messages import JobStageMessage
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.jobs import get_job
from angemedia_gateway.schemas import ImageRequest
from angemedia_gateway.services.image_execution import ImageExecutionResult
from angemedia_gateway.services.image_job_admission import ImageJobAdmissionService
from angemedia_gateway.services.image_job_worker import ImageJobWorker
from angemedia_gateway.services.job_admission import JobAdmissionService
from angemedia_gateway.services.job_catalog import job_catalog_scope, resume_catalog_holds
from angemedia_gateway.services.job_control import cancel_before_start
from angemedia_gateway.services.job_stage_registry import JobStageRegistry
from angemedia_gateway.services.worker_runtime import WorkerRuntime


class PinnedCatalogJobs(RunFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.out = self.temp / "outputs"
        self.out.mkdir()
        for attr,value in (("OUTPUT_DIR",self.out),("SILICONFLOW_API_KEY","fixture-only-catalog-key")):
            p=patch.object(C,attr,value)
            p.start()
            self.addCleanup(p.stop)
        self.a = get_snapshot().digest

    def switch(self):
        return activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Local new name"}}',
                                       expected_digest=self.a,expected_generation=get_snapshot().generation).digest

    def prepare(self):
        return ImageJobAdmissionService().prepare(ImageRequest(prompt="a cat",model="kolors")).arguments()

    @staticmethod
    def msg(result):
        d=result.dispatch
        return JobStageMessage(job_id=d["job_id"],stage="image_generate",attempt=1,
                               dispatch_id=d["id"],trace_id=d["id"]).to_dict()

    def runtime(self, calls):
        async def execute(req,plan):
            calls.append((get_snapshot().digest,plan.routes))
            path=self.out/"cat.png"; path.write_bytes(PNG)
            return ImageExecutionResult({"data":[{"url":C.PUBLIC_BASE_URL+"/generated/cat.png","local_path":str(path)}]},
                "siliconflow","Kwai-Kolors/Kolors",req.model,"explicit_model",1,now_iso())
        domain=ImageJobWorker(executor=SimpleNamespace(execute=execute))
        return WorkerRuntime(registry=JobStageRegistry({"image_generate":domain.handle}),runtime_refresher=lambda:None)

    def hide(self):
        # Simulate partial historical restore on the disposable database. No repository data is modified.
        with db_transaction(immediate=True) as c:
            before=tuple(c.execute("select * from catalog_snapshots where digest=?",(self.a,)).fetchone())
            c.execute("drop trigger catalog_snapshot_retained")
            c.execute("delete from catalog_snapshots where digest=?",(self.a,))
        return before

    @staticmethod
    def restore(before):
        with db_transaction(immediate=True) as c:
            c.execute("insert into catalog_snapshots values(?,?,?,?,?)",before)

    def test_prepared_at_a_admitted_and_consumed_at_b_without_changed_identity(self):
        args=self.prepare(); b=self.switch()
        key=JobSubmissionKey("test_catalog_pin",uuid4().hex)
        first=JobAdmissionService().admit(**args,submission_key=key)
        self.assertEqual(first.job["catalog_digest"],self.a)
        replay=JobAdmissionService().admit(**self.prepare(),submission_key=key)
        self.assertEqual((replay.created,replay.job["id"]),(False,first.job["id"]))
        calls=[]; rt=self.runtime(calls); msg=self.msg(first)
        with catalog_scope(b):
            self.assertEqual(rt.handle(msg)["status"],"succeeded")
            self.assertEqual(get_snapshot().digest,b)
        self.assertEqual(rt.handle(msg)["status"],"duplicate")
        self.assertEqual(calls,[(self.a,(("siliconflow","Kwai-Kolors/Kolors"),))])
        new=JobAdmissionService().admit(**self.prepare())
        self.assertEqual(new.job["catalog_digest"],b)
        with db_transaction(immediate=True) as c:
            with self.assertRaisesRegex(sqlite3.IntegrityError,"immutable"):
                c.execute("update jobs set catalog_digest=? where id=?",(b,first.job["id"]))

    def test_original_dispatch_is_held_twice_restored_once_without_new_attempt(self):
        first=JobAdmissionService().admit(**self.prepare()); self.switch()
        saved=self.hide(); calls=[]; rt=self.runtime(calls); msg=self.msg(first)
        with db_transaction(immediate=True) as c:
            c.execute("update job_dispatches set status='published' where id=?",(first.dispatch["id"],))
        for _ in range(2):
            self.assertEqual(rt.handle(msg)["status"],"catalog_snapshot_unavailable")
        with closing(db_connect()) as c:
            self.assertEqual((c.execute("select count(*) from job_catalog_holds").fetchone()[0],
                              c.execute("select count(*) from job_attempts").fetchone()[0]),(1,0))
        self.assertEqual(get_job(first.job["id"])["error_code"],"catalog_snapshot_unavailable")
        resume_catalog_holds(limit=10,now=now_iso())
        self.assertEqual(calls,[])
        self.restore(saved)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: resume_catalog_holds(limit=10,now=now_iso()),range(2)))
        with closing(db_connect()) as c:
            self.assertEqual(tuple(c.execute("select id,status,attempt_count from job_dispatches").fetchone()),
                             (first.dispatch["id"],"pending",0))
            self.assertEqual(c.execute("select count(*) from job_catalog_holds").fetchone()[0],0)
            self.assertEqual(c.execute("select count(*) from job_events where event_type='catalog_snapshot_restored'").fetchone()[0],1)
        self.assertEqual(rt.handle(msg)["status"],"succeeded")
        self.assertEqual(rt.handle(msg)["status"],"duplicate")
        self.assertEqual(len(list_assets(job_id=first.job["id"])),1)
        self.assertEqual(len(calls),1)

    def test_live_publication_lease_and_cancellation_survive_restore(self):
        first=JobAdmissionService().admit(**self.prepare()); self.switch()
        saved=self.hide()
        msg=self.msg(first); rt=self.runtime([]); future=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
        with db_transaction(immediate=True) as c:
            c.execute("update job_dispatches set status='publishing',claim_token='owner',claim_expires_at=? where id=?",
                      (future,first.dispatch["id"]))
        rt.handle(msg)
        self.restore(saved)
        resume_catalog_holds(limit=10,now=now_iso())
        with db_transaction(immediate=True) as c:
            self.assertEqual(tuple(c.execute("select status,claim_token from job_dispatches").fetchone()),("publishing","owner"))
            self.assertEqual(c.execute("select count(*) from job_catalog_holds").fetchone()[0],1)
            job=get_job(first.job["id"],conn=c)
            cancel_before_start(c,job,job["version"])
        resume_catalog_holds(limit=10,now=now_iso())
        self.assertEqual(rt.handle(msg)["status"],"terminal")
        with closing(db_connect()) as c:
            self.assertEqual(c.execute("select count(*) from job_attempts").fetchone()[0],0)
            self.assertEqual(c.execute("select count(*) from job_catalog_holds").fetchone()[0],0)
            self.assertNotEqual(c.execute("select status from job_dispatches").fetchone()[0],"pending")

    def test_legacy_uses_exact_v5_not_current(self):
        b=self.switch()
        with catalog_scope(b), job_catalog_scope({"catalog_digest":None}):
            self.assertEqual(get_snapshot().digest,self.a)

    def test_accepted_receipt_after_switch_and_missing_pin_only_resumes_original_poll(self):
        from angemedia_gateway.services.video_job_worker import VideoJobWorker
        from angemedia_gateway.services.video_job_admission import VideoJobAdmissionService
        from angemedia_gateway.services.video_execution import VideoSubmitResult, VideoPollResult
        from angemedia_gateway.services.video_asset_import import VideoAssetImportResult
        from angemedia_gateway.schemas import VideoRequest
        from video_fixture_support import MP4

        request=VideoRequest(prompt="local video",model="agnes-video-v2.0",wait_for_completion=False)
        job=VideoJobAdmissionService(provider_enabled_func=lambda _:True).submit(request)
        calls=[]
        async def submit(req):
            calls.append(("submit",get_snapshot().digest))
            return VideoSubmitResult("offline-receipt","queued",1,now_iso())
        async def poll(receipt,**_):
            self.assertEqual(receipt,"offline-receipt")
            calls.append(("poll",get_snapshot().digest))
            return VideoPollResult(receipt,"completed","https://example.invalid/offline.mp4")
        async def finish(receipt,result,*,storage_id):
            calls.append(("import",get_snapshot().digest))
            asset=self.out/"offline.mp4"; asset.write_bytes(MP4)
            return VideoAssetImportResult({"task_id":receipt,"status":"completed",
                "video_url":C.PUBLIC_BASE_URL+"/generated/offline.mp4", "local_path":str(asset),"localized":True},1)
        wk=VideoJobWorker(executor=SimpleNamespace(submit=submit,poll=poll),asset_importer=SimpleNamespace(import_completed=finish))
        rt=WorkerRuntime(registry=JobStageRegistry({"video_submit":wk.handle_submit,
            "video_poll":wk.handle_poll,"asset_import":wk.handle_asset_import}),runtime_refresher=lambda:None)
        def message(stage):
            with closing(db_connect()) as c:
                d=c.execute("""select * from job_dispatches where job_id=?
                               and json_extract(payload_json,'$.stage')=?""",(job.job["id"],stage)).fetchone()
            return JobStageMessage(job_id=job.job["id"],stage=stage,attempt=json.loads(d["payload_json"])["attempt"],
                                   dispatch_id=d["id"],trace_id=d["id"]).to_dict()
        submit_msg=message("video_submit")
        self.assertEqual(rt.handle(submit_msg)["status"],"scheduled")
        self.assertEqual(get_job(job.job["id"])["external_task_id"],"offline-receipt")
        self.switch(); saved=self.hide(); follow=message("video_poll")
        self.assertEqual(rt.handle(follow)["status"],"catalog_snapshot_unavailable")
        self.assertEqual(rt.handle(submit_msg)["status"],"duplicate")
        self.assertEqual(calls,[("submit",self.a)])
        self.restore(saved)
        resume_catalog_holds(limit=10,now=now_iso())
        self.assertEqual(rt.handle(follow)["status"],"scheduled")
        self.assertEqual(rt.handle(message("asset_import"))["status"],"succeeded")
        self.assertEqual(calls,[("submit",self.a),("poll",self.a),("poll",self.a),("import",self.a)])
        self.assertEqual(len(list_assets(job_id=job.job["id"])),1)
