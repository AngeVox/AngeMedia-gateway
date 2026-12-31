"""真实业务读取、主体/数据库绑定、只读强制与线程取消收尾合同。"""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
import sqlite3
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_run_support import RunFixture
import angemedia_gateway.config as C
from angemedia_gateway.assistant_execution import RunExecution
from angemedia_gateway.assistant_runtime_contract import RunLeaseLost
from angemedia_gateway.db.connection import db_connect, db_transaction
from angemedia_gateway.db.readonly_scope import readonly_database
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.repositories.assets import save_asset
from angemedia_gateway.repositories.jobs import create_job
from angemedia_gateway.repositories.settings import get_config, set_config, set_config_many
from angemedia_gateway.services.assistant_business_executor import execute_business_tool
from angemedia_gateway.services.assistant_business_policy import AssistantPolicyDenied
from angemedia_gateway.services.assistant_business_specs import BUSINESS_TOOLS
from angemedia_gateway.services.assistant_tools import AssistantToolDefinition


class ReadScopeTest(RunFixture, unittest.IsolatedAsyncioTestCase):
    def second_database(self):
        other = self.temp / "other.db"
        original = C.DB_FILE
        C.DB_FILE = other
        try:
            init_db()
            set_config("ANGE_LLM_MODEL", "other-db")
        finally:
            C.DB_FILE = original
        return other

    async def test_scope_is_read_only_and_explicit_paths_cannot_escape(self):
        other = self.second_database()
        set_config("ANGE_LLM_MODEL", "original-db")
        with readonly_database(self.repo.db_path):
            self.assertEqual(get_config("ANGE_LLM_MODEL"), "original-db")
            with self.assertRaises(sqlite3.OperationalError):
                set_config("ANGE_LLM_MODEL", "must-not-write")
            with self.assertRaises(ValueError):
                db_connect(path=other)
            with self.assertRaises(ValueError):
                with readonly_database(other):
                    pass
        set_config("ANGE_LLM_MODEL", "outside-can-write")
        self.assertEqual(get_config("ANGE_LLM_MODEL"), "outside-can-write")

    async def test_concurrent_tasks_and_threads_have_independent_database_bindings(self):
        other = self.second_database()
        set_config("ANGE_LLM_MODEL", "original-db")
        async def read(path):
            with readonly_database(path):
                await asyncio.sleep(0.01)
                return await asyncio.to_thread(get_config, "ANGE_LLM_MODEL")
        self.assertEqual(await asyncio.gather(read(self.repo.db_path), read(other)), ["original-db", "other-db"])
        self.assertEqual(get_config("ANGE_LLM_MODEL"), "original-db")

    async def test_scope_resets_after_cancellation(self):
        other = self.second_database()
        entered = asyncio.Event()
        async def wait():
            with readonly_database(other):
                entered.set()
                await asyncio.Event().wait()
        task = asyncio.create_task(wait())
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        set_config("ANGE_LLM_MODEL", "still-original")
        self.assertEqual(get_config("ANGE_LLM_MODEL"), "still-original")


class BusinessReadsTest(RunFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        set_config_many({"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_MODEL": "fixture", "ANGE_LLM_BASE_URL": "http://127.0.0.1:1/v1"})
        run = self.repo.admit(self.session, uuid4().hex, {"message": "读取实际状态"}).run
        self.context = RunExecution(self.repo.claim(run["id"]), {"message": "读取实际状态"}, run["deadline_ms"], self.repo)
        self.job = create_job(kind="image", stage="image_generate", provider="siliconflow", model="Kwai-Kolors/Kolors",
                              prompt="private-prompt", input_json='{"api_key":"private-input-key"}')
        for asset_id, media in (("asset-image", "image"), ("asset-video", "video")):
            save_asset(id=asset_id, filename=asset_id, storage_area="output", relative_path=asset_id,
                url_path="/generated/" + asset_id, media_type=media, source="generated", job_id=self.job["id"], prompt="private-prompt")

    async def call(self, name, args=None):
        return await execute_business_tool(self.context, name, {} if args is None else args)

    async def test_real_job_followed_by_asset_query_uses_persisted_ids(self):
        job = await self.call("job_safe_summary", {"job_id": self.job["id"]})
        self.assertEqual(job["data"]["job_id"], self.job["id"])
        self.assertEqual(job["data"]["asset_count"], 2)
        assets = await self.call("asset_search", {"job_id": job["data"]["job_id"], "media_type": "video"})
        self.assertEqual([item["id"] for item in assets["data"]["items"]], ["asset-video"])
        for secret in ("private-prompt", "private-input-key", "input_json", "relative_path"):
            self.assertNotIn(secret, str(job) + str(assets))

    async def test_linked_asset_count_and_latest_dispatch_are_not_truncated_by_page_limits(self):
        for index in range(10):
            identifier = f"additional-asset-{index}"
            save_asset(id=identifier, filename=identifier, storage_area="output", relative_path=identifier,
                       url_path="/generated/" + identifier, media_type="image", source="generated",
                       job_id=self.job["id"])
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with db_transaction() as conn:
            for index in range(101):
                timestamp = (start + timedelta(seconds=index)).isoformat()
                status = "failed" if index == 100 else "published"
                conn.execute(
                    "INSERT INTO job_dispatches (id,job_id,topic,payload_json,status,available_at,created_at,updated_at,last_error)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (f"test-dispatch-{index:03}", self.job["id"], "fixture", '{"private":"payload-secret"}',
                     status, timestamp, timestamp, timestamp, "latest dispatch failed" if status == "failed" else None),
                )
        result = await self.call("job_safe_summary", {"job_id": self.job["id"]})
        self.assertEqual(result["status"], "done", result)
        data = result["data"]
        self.assertEqual(data["asset_count"], 12)
        self.assertEqual(data["asset_count_scope"], "local_linked_records")
        self.assertEqual(data["asset_page_count"], 10)
        self.assertTrue(data["asset_has_more"])
        self.assertEqual(len(data["asset_paths"]), 10)
        self.assertEqual(data["dispatch"]["total"], 101)
        self.assertEqual(data["dispatch"]["status_counts"], {"published": 100, "failed": 1})
        self.assertEqual(data["dispatch"]["latest_status"], "failed")
        self.assertEqual(data["dispatch"]["latest_error"], "latest dispatch failed")
        self.assertNotIn("payload-secret", str(result))
        page = (await self.call("asset_search", {"job_id": self.job["id"], "limit": 10}))["data"]
        self.assertEqual(page["count"], 10)
        self.assertTrue(page["has_more"])
        remainder = (await self.call("asset_search", {"job_id": self.job["id"], "limit": 10,
                                                      "offset": page["next_offset"]}))["data"]
        self.assertEqual(remainder["count"], 2)
        self.assertFalse(remainder["has_more"])
        self.assertEqual(len({item["id"] for item in page["items"] + remainder["items"]}), 12)

    async def test_legacy_timeout_is_only_inferred_and_not_retry_permission(self):
        job = create_job(kind="video", status="failed", stage="finalize", provider="agnes_video", model="agnes-video-v2.0",
                         error_code="legacy_timeout", error_message="agnes_video submit failed: timeout",
                         retryable=False)
        result = await self.call("failure_diagnostic", {"job_id": job["id"]})
        self.assertEqual(result["status"], "done", result)
        self.assertEqual(result["data"]["classification_source"], "legacy_text_inference")
        self.assertFalse(result["data"]["retryable"])
        self.assertFalse(result["data"]["external_task_present"])
        self.assertIn("扣费", result["data"]["human_hint"])
        self.assertNotIn("error_message", result["data"])
        observed = create_job(kind="video", status="failed", stage="finalize", provider="agnes_video",
                              error_category="ambiguous_submit", retryable=False,
                              external_task_id="opaque-fixture-id")
        diagnosis = await self.call("failure_diagnostic", {"job_id": observed["id"]})
        self.assertEqual(diagnosis["data"]["classification_source"], "recorded")
        self.assertTrue(diagnosis["data"]["external_task_present"])
        self.assertFalse(diagnosis["data"]["retryable"])
        self.assertNotIn("opaque-fixture-id", str(diagnosis))

    async def test_missing_record_is_structured_error_without_fake_success(self):
        for name, args in (("job_safe_summary", {"job_id": "missing"}), ("asset_search", {"asset_id": "missing"}),
                           ("catalog_model_capabilities", {"model": "missing"})):
            self.assertEqual((await self.call(name, args))["code"], "not_found")

    async def test_strict_public_parameters_reject_control_fields_and_wrong_types(self):
        for args in ({"job_id": self.job["id"], "runtime": None}, {"job_id": self.job["id"], "username": "bob"},
                     {"job_id": self.job["id"], "db_path": "other.db"}, {"job_id": 123}):
            self.assertEqual((await self.call("job_safe_summary", args))["code"], "invalid_tool_arguments")
        self.assertEqual((await self.call("asset_search", {"limit": True}))["code"], "invalid_tool_arguments")

    async def test_channel_and_catalog_reads_do_not_claim_generation_verified(self):
        channel = await self.call("channel_safe_summary", {"provider_id": "siliconflow"})
        self.assertFalse(channel["data"]["channels"][0]["connection_evidence"]["generation_verified"])
        model = await self.call("catalog_model_capabilities", {"model": "gpt-image-2.5-sunburst"})
        self.assertTrue(model["data"]["capabilities"]["text_to_image"])

    async def test_binding_ignores_later_global_database_change(self):
        original = C.DB_FILE
        C.DB_FILE = self.temp / "other.db"
        try:
            init_db()
            self.assertEqual((await self.call("job_safe_summary", {"job_id": self.job["id"]}))["data"]["job_id"], self.job["id"])
        finally:
            C.DB_FILE = original

    async def test_disabled_assistant_and_lost_lease_cannot_read(self):
        set_config("ANGE_ASSISTANT_ENABLED", "false")
        with self.assertRaises(AssistantPolicyDenied):
            await self.call("job_safe_summary", {"job_id": self.job["id"]})
        set_config("ANGE_ASSISTANT_ENABLED", "true")
        self.repo.cancel(self.context.lease.run_id)
        with self.assertRaises(RunLeaseLost):
            await self.call("job_safe_summary", {"job_id": self.job["id"]})

    async def test_worker_cannot_write_config_even_if_handler_attempts_it(self):
        def write(_args):
            set_config("ANGE_LLM_MODEL", "must-not-write")
            return {}, "bad"
        with patch("angemedia_gateway.services.assistant_business_executor.AssistantToolRegistry.get",
                   return_value=AssistantToolDefinition("local_knowledge_base", write)):
            result = await self.call("local_knowledge_base", {"query": "流程"})
        self.assertEqual(result["code"], "business_read_failed")
        self.assertEqual(get_config("ANGE_LLM_MODEL"), "fixture")

    async def test_cancel_waits_for_read_worker_before_returning(self):
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()
        def wait(_args):
            entered.set()
            release.wait(3)
            exited.set()
            return {}, "done"
        with patch("angemedia_gateway.services.assistant_business_executor.AssistantToolRegistry.get",
                   return_value=AssistantToolDefinition("local_knowledge_base", wait)):
            task = asyncio.create_task(self.call("local_knowledge_base", {"query": "流程"}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                task.cancel()
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(exited.is_set())

    async def test_disable_during_read_drops_result_before_next_model_call(self):
        entered, release = threading.Event(), threading.Event()
        def wait(_args):
            entered.set()
            release.wait(3)
            return {"private": "read-result"}, "done"
        with patch("angemedia_gateway.services.assistant_business_executor.AssistantToolRegistry.get",
                   return_value=AssistantToolDefinition("local_knowledge_base", wait)):
            task = asyncio.create_task(self.call("local_knowledge_base", {"query": "流程"}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                set_config("ANGE_ASSISTANT_ENABLED", "false")
            finally:
                release.set()
            with self.assertRaises(AssistantPolicyDenied):
                await task

    async def test_diagnostics_do_not_walk_media_directories(self):
        with patch("angemedia_gateway.services.dashboard_summary._directory_size", side_effect=AssertionError("不应扫描")):
            result = await self.call("diagnostics_summary")
        self.assertEqual(result["status"], "done")
        self.assertTrue(result["data"]["database"]["reachable"])

    async def test_logs_redact_exact_configured_keys_and_bound_output(self):
        secret = "bare-channel-credential-123456"
        set_config("SILICONFLOW_API_KEY", secret)
        logs = self.temp / "logs"
        logs.mkdir()
        (logs / "api.log").write_text(("普通创作记录 " + secret + " " + "x"*600 + "\n")*100, encoding="utf-8")
        with patch.dict(os.environ, {"ANGEMEDIA_LOG_DIR": str(logs)}):
            result = await self.call("recent_logs", {"source": "all", "line_limit": 3})
        self.assertNotIn(secret, str(result))
        self.assertIn("普通创作记录", str(result))
        self.assertLess(len(str(result)), 8000)

    async def test_capabilities_declare_external_effects_separately(self):
        specs = {spec.name: spec for spec in BUSINESS_TOOLS}
        self.assertEqual(len(specs), 13)
        self.assertEqual(specs["web_search"].effects, ("external_public_search",))
        self.assertIn("provider_model_list_request", specs["provider_connection_test"].effects)
        self.assertEqual(specs["job_safe_summary"].effects, ("database_read",))

    async def test_search_jobs_without_id_is_filtered_bounded_and_safe(self):
        from angemedia_gateway.repositories.jobs import update_job_status
        update_job_status(self.job['id'], status='failed', error_code='provider_error')
        result = await self.call('job_search', {'status': 'failed', 'kind': 'image', 'limit': 1})
        self.assertEqual(result['status'], 'done', result)
        self.assertEqual(result['data']['items'][0]['id'], self.job['id'])
        for private in ('private-prompt', 'private-input-key', 'input_json', 'request_hash'):
            self.assertNotIn(private, str(result))
        empty = await self.call('job_search', {'status': 'succeeded'})
        self.assertEqual(empty['data']['items'], [])
        self.assertEqual((await self.call('job_search', {'limit': 11}))['code'], 'invalid_tool_arguments')

    async def test_job_search_counts_failure_event_in_local_calendar_half_open_range(self):
        filters = {"status": "failed", "kind": "video", "provider": "fixture", "model": "example"}
        bounds = {"time_field": "completed_at", "start_at": "2026-12-25T00:00:00+08:00",
                  "end_at": "2026-12-26T00:00:00+08:00"}
        cases = {"at-start": "2026-12-24T16:00:00Z", "last-micro": "2026-12-25T15:59:59.999999Z",
                 "at-end": bounds["end_at"], "before": "2026-12-25T00:00:00.100+09:00",
                 "unknown-end": None, "no-zone": "2026-12-25T12:00:00", "invalid": "out of range"}
        with db_transaction() as conn:
            from angemedia_gateway.repositories.jobs import insert_job
            for job_id, timestamp in cases.items():
                insert_job(conn, job_id=job_id, completed_at=timestamp, **filters)
            insert_job(conn, job_id="wrong-provider", completed_at=cases["at-start"], **{**filters, "provider": "other"})
            conn.execute("UPDATE jobs SET created_at='2026-12-01T00:00:00Z'")
        query = {**filters, **bounds, "limit": 1}
        first = (await self.call("job_search", query))["data"]
        self.assertEqual((first["count"], first["matched_total"], first["items"][0]["id"]), (1, 2, "last-micro"))
        self.assertEqual(first["time_range"]["start_at"], "2026-12-24T16:00:00.000000+00:00")
        self.assertEqual(first["sort"], "completed_at_desc")
        self.assertTrue(first["time_range"]["missing_or_invalid_excluded"])
        second = (await self.call("job_search", {**query, "offset": first["next_offset"]}))["data"]
        self.assertEqual(second["items"][0]["id"], "at-start")
        self.assertFalse(second["has_more"])
        empty = (await self.call("job_search", {**query, "offset": 10}))["data"]
        self.assertEqual((empty["count"], empty["matched_total"]), (0, 2))
        created = (await self.call("job_search", {**query, "time_field": "created_at"}))["data"]
        self.assertEqual(created["matched_total"], 0)
        unbounded = (await self.call("job_search", filters))["data"]
        self.assertEqual(unbounded["matched_total"], len(cases))

    async def test_job_search_rolling_window_and_invalid_bounds(self):
        result = (await self.call("job_search", {"last_hours": 24}))["data"]
        window = result["time_range"]
        start, end = map(datetime.fromisoformat, (window["start_at"], window["end_at"]))
        self.assertEqual(end - start, timedelta(hours=24))
        fixed = {"start_at": window["start_at"], "end_at": window["end_at"]}
        again = (await self.call("job_search", fixed))["data"]
        self.assertEqual((result["items"], result["matched_total"]), (again["items"], again["matched_total"]))
        self.assertIn(self.job["id"], [row["id"] for row in result["items"]])
        for bad in ({"last_hours": 0}, {"time_field": "updated_at"}, {"start_at": fixed["start_at"]},
                    {**fixed, "end_at": fixed["start_at"]}, {**fixed, "last_hours": 24},
                    {**fixed, "start_at": "2026-12-25T12:00:00"}, {**fixed, "end_at": "2026-12-25T24:30:00Z"}):
            with self.subTest(bad=bad):
                self.assertEqual((await self.call("job_search", bad))["code"], "invalid_tool_arguments")

    async def test_job_search_total_and_detail_share_snapshot_during_concurrent_change(self):
        # A second real WAL connection commits after COUNT, immediately before the detail read.
        changed = []
        def connect_with_hook(**kwargs):
            conn = db_connect(**kwargs)
            def writer(query):
                if "SELECT id,kind,status,stage,model,provider" in query and not changed:
                    with closing(sqlite3.connect(self.repo.db_path, isolation_level=None)) as other:
                        other.execute("UPDATE jobs SET status='failed' WHERE id=?", (self.job["id"],))
                    changed.append(True)
            conn.set_trace_callback(writer)
            return conn
        with patch("angemedia_gateway.db.connection.db_connect", side_effect=connect_with_hook):
            first = (await self.call("job_search", {"status": "queued"}))["data"]
        self.assertEqual(changed, [True])
        self.assertEqual(first["matched_total"], 1)
        self.assertEqual([(r["id"], r["status"]) for r in first["items"]], [(self.job["id"], "queued")])
        newer = (await self.call("job_search", {"status": "queued"}))["data"]
        self.assertEqual((newer["matched_total"], newer["items"]), (0, []))

    async def test_job_search_page_scope_preserves_filters_and_never_claims_global_count(self):
        jobs = [create_job(kind="video", status="failed", stage="finalize", provider="agnes_video",
                           model="agnes-video-v2.0") for _ in range(6)]
        create_job(kind="video", status="succeeded", stage="finalize", provider="agnes_video",
                   model="agnes-video-v2.0")
        filters = {"kind": "video", "status": "failed", "provider": "agnes_video", "model": "agnes-video-v2.0"}
        first = (await self.call("job_search", {**filters, "limit": 5}))["data"]
        self.assertEqual(first["scope"], "local_database_page")
        self.assertEqual(first["filters"], filters)
        self.assertEqual(first["sort"], "created_at_desc")
        self.assertEqual(first["count"], 5)
        self.assertTrue(first["has_more"])
        self.assertEqual(first["page_created_at_range"]["newest"], first["items"][0]["created_at"])
        self.assertEqual(first["page_created_at_range"]["oldest"], first["items"][-1]["created_at"])
        self.assertLessEqual(datetime.fromisoformat(first["page_created_at_range"]["newest"]),
                             datetime.fromisoformat(first["observed_at"]))
        last = (await self.call("job_search", {**filters, "limit": 5, "offset": first["next_offset"]}))["data"]
        self.assertEqual(last["count"], 1)
        self.assertFalse(last["has_more"])
        self.assertIsNone(last["next_offset"])
        self.assertEqual({item["id"] for item in first["items"] + last["items"]}, {job["id"] for job in jobs})


if __name__ == "__main__":
    unittest.main()
