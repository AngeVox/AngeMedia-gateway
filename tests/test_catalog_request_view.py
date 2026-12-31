"""A catalog belongs to one logical read, not one process or one browser session."""
import asyncio
from contextlib import closing
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
os.environ.setdefault("IMAGE_PROXY_STATE_DIR", tempfile.mkdtemp(prefix="angemedia-test-"))
os.environ.setdefault("ADMIN_DEFAULT_PASSWORD", "admin123456")
from studio_test_client import TestClient
from angemedia_gateway import config as C, routing
from angemedia_gateway.providers.catalog import snapshot, snapshot_store
from angemedia_gateway.server import app
from angemedia_gateway.providers.runtime_config import resolve_live_provider_runtime_config
from angemedia_gateway.repositories.settings import builtin_provider_enabled
from angemedia_gateway.services import assistant_tool_planner, assistant_tools, provider_runtime_config
from angemedia_gateway.services import provider_admin_service
from angemedia_gateway.state import ensure_default_admin_user, init_db


class CatalogRequestViewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db = patch.object(C, "DB_FILE", Path(folder.name) / "catalog-test.db")
        db.start()
        self.addCleanup(db.stop)
        init_db()

    def test_studio_and_assistant_use_one_view_during_activation(self):
        with patch.dict(os.environ, {"ADMIN_USERNAME": "admin", "ADMIN_DEFAULT_PASSWORD": "local-test-password"}):
            ensure_default_admin_user()
        client = TestClient(app)
        self.addCleanup(client.close)
        self.assertEqual(200, client.post("/v1/admin/login", json={"username":"admin", "password":"local-test-password"}).status_code)
        a = snapshot.current_snapshot()
        original = provider_runtime_config.ProviderRuntimeConfigService.catalog_response
        observed = {}

        def project(service, catalog):
            overlay = {"schema_version": 1, "providers": {"siliconflow": "Silicon B"}, "models": {"kolors": "Kolors B"}}
            b = snapshot.activate_local_snapshot(json.dumps(overlay).encode(), expected_digest=a.digest,
                                                 expected_generation=a.generation)
            observed["next"] = b.digest
            observed["assistant"] = assistant_tools._catalog_model_capabilities({"model": "kolors"})[0]["display_name"]
            return original(service, catalog)

        with patch.object(provider_runtime_config.ProviderRuntimeConfigService, "catalog_response", project):
            first = client.get("/v1/admin/catalog")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual((first.json()["catalog_digest"], observed["assistant"]), (a.digest, "Kolors"))
        second = client.get("/v1/admin/catalog").json()
        self.assertEqual(second["catalog_digest"], observed["next"])
        self.assertEqual(next(m["display_name"] for m in second["models"] if m["id"] == "kolors"), "Kolors B")
        self.assertEqual(client.get("/v1/admin/providers/siliconflow").json()["data"]["name"], "Silicon B")
        self.assertFalse(assistant_tools._catalog_model_capabilities({"model":"kolors"})[0]["account_access_verified"])

    def test_labels_do_not_shadow_stable_ids_and_unknown_namespace_is_not_writable(self):
        previous = snapshot.current_snapshot()
        overlay = {"schema_version": 1, "providers": {"siliconflow": "modelscope"}, "models": {"kolors": "qwen"}}
        snapshot.activate_local_snapshot(json.dumps(overlay).encode(), expected_digest=previous.digest,
                                         expected_generation=previous.generation)
        self.assertEqual("qwen", assistant_tools._catalog_model_capabilities({"model": "qwen"})[0]["model_id"])
        self.assertEqual("modelscope", assistant_tool_planner.extract_provider_id("modelscope"))
        service = provider_admin_service.ProviderAdminService(None)
        with patch.object(provider_admin_service, "get_catalog", side_effect=snapshot.CatalogSnapshotUnavailable("offline")), \
             patch.object(provider_admin_service, "upsert_custom_provider") as persist:
            with self.assertRaises(provider_admin_service.ProviderAdminError) as denied:
                service.create_provider({"id": "my-adapter"})
            self.assertEqual(denied.exception.status_code, 503)
            persist.assert_not_called()

    def test_corrupt_active_snapshot_cannot_prevent_live_revocation(self):
        with patch.dict(os.environ, {"ADMIN_USERNAME": "admin", "ADMIN_DEFAULT_PASSWORD": "local-test-password"}):
            ensure_default_admin_user()
        client = TestClient(app)
        self.addCleanup(client.close)
        self.assertEqual(client.post("/v1/admin/login", json={"username":"admin", "password":"local-test-password"}).status_code, 200)
        a = snapshot.current_snapshot()
        for provider_id in ("siliconflow", "modelscope"):
            response = client.post(f"/v1/admin/provider-configs/{provider_id}",
                                   json={"enabled": True, "api_key": "fixture-local-key"})
            self.assertEqual(response.status_code, 200, response.text)

        b = snapshot.activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Kolors B"}}',
                                             expected_digest=a.digest, expected_generation=a.generation)
        # Simulate storage damage, not an accepted update or an HTTP capability.
        with closing(sqlite3.connect(C.DB_FILE)) as conn, conn:
            conn.execute("DROP TRIGGER catalog_snapshot_immutable")
            conn.execute("UPDATE catalog_snapshots SET models=? WHERE digest=?", (b'damaged', b.digest))
        self.assertEqual(client.get("/v1/admin/catalog").status_code, 503)

        enabled_path = "/v1/admin/providers/siliconflow/enabled"
        clear_path = "/v1/admin/provider-configs/siliconflow/clear-key"
        with snapshot.catalog_scope(a.digest):
            self.assertTrue(routing.resolve_chain("kolors"))
            self.assertTrue(routing.resolve_chain("qwen"))
        denied = TestClient(app)
        self.addCleanup(denied.close)
        for path, body in [(enabled_path, {"enabled": False}), (clear_path, {})]:
            self.assertIn(denied.post(path, json=body).status_code, (401,403))
        self.assertTrue(builtin_provider_enabled("siliconflow"))
        self.assertEqual(resolve_live_provider_runtime_config("siliconflow").api_key, "fixture-local-key")

        mixed = client.post("/v1/admin/provider-configs/modelscope",
                            json={"enabled": False, "base_url_override": "https://different.example"})
        self.assertEqual(mixed.status_code, 503, mixed.text)
        self.assertTrue(builtin_provider_enabled("modelscope"))
        self.assertFalse(resolve_live_provider_runtime_config("modelscope").base_url_override)

        disabled = client.post(enabled_path, json={"enabled": False})
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertFalse(disabled.json()["data"]["enabled"])
        self.assertFalse(disabled.json()["data"]["catalog_available"])
        self.assertEqual(client.post(enabled_path, json={"enabled": True}).status_code, 503)
        self.assertFalse(builtin_provider_enabled("siliconflow"))

        drawer = client.post("/v1/admin/provider-configs/modelscope",
                             json={"enabled": False, "base_url_override": ""})
        self.assertEqual(drawer.status_code, 200, drawer.text)
        self.assertFalse(drawer.json()["data"]["enabled"])
        self.assertFalse(drawer.json()["data"]["catalog_available"])
        self.assertNotEqual(client.post("/v1/admin/provider-configs/unknown/clear-key", json={}).status_code, 200)
        with snapshot.catalog_scope(a.digest):
            self.assertEqual(routing.resolve_chain("kolors"), [])
            self.assertEqual(routing.resolve_chain("qwen"), [])
        with patch.object(C, "SILICONFLOW_API_KEY", ""):
            cleared = client.post(clear_path, json={})
            self.assertEqual(cleared.status_code, 200, cleared.text)
            self.assertFalse(cleared.json()["data"]["catalog_available"])
            self.assertFalse(cleared.json()["data"]["api_key_configured"])
            self.assertFalse(resolve_live_provider_runtime_config("siliconflow").api_key)
        self.assertNotIn("fixture-local-key", disabled.text + drawer.text + cleared.text)

    def test_cold_catalog_does_not_block_health_or_run_before_auth(self):
        async def run():
            reached = asyncio.get_running_loop().create_future()
            release = threading.Event()
            loop = asyncio.get_running_loop()
            owner = threading.get_ident()
            real_payload = snapshot_store._payload

            def delayed(*args):
                if threading.get_ident() == owner:
                    raise AssertionError("catalog storage read entered the event loop")
                loop.call_soon_threadsafe(reached.set_result, True)
                if not release.wait(20):
                    raise AssertionError("health request did not complete while catalog storage was blocked")
                return real_payload(*args)

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as http:
                with patch.object(C, "GATEWAY_API_KEY", "test-only-gateway-key"), patch.object(snapshot_store, "_payload", delayed):
                    denied = await http.get("/v1/models")
                    self.assertIn(denied.status_code, (401, 403))
                    self.assertFalse(reached.done())
                    request = asyncio.create_task(http.get("/v1/models", headers={"X-API-Key": "test-only-gateway-key"}))
                    try:
                        done, _ = await asyncio.wait((reached, request), timeout=20, return_when=asyncio.FIRST_COMPLETED)
                        self.assertIn(reached, done, "authenticated model list did not request catalog storage")
                        self.assertFalse(request.done(), "model list returned before reading its blocked catalog")
                        self.assertEqual((await http.get("/health")).json(), {"status": "ok"})
                    finally:
                        release.set()
                        response = await request
                    self.assertEqual(response.status_code, 200, response.text)
        asyncio.run(run())

    def test_admin_live_views_batch_off_loop_and_do_not_cache_revocation(self):
        from angemedia_gateway.repositories import provider_runtime_config as overrides
        from angemedia_gateway.repositories.admin_auth import create_admin_session
        from angemedia_gateway.security import admin_session_context

        token, _ = create_admin_session("fixture")
        headers = {"X-Studio-Session-Context": admin_session_context(token)}

        async def scenario():
            loop = asyncio.get_running_loop()
            main_thread = threading.get_ident()
            original = overrides.db_connect
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://offline") as client:
                for path in ("/v1/admin/catalog", "/v1/admin/provider-configs"):
                    with self.subTest(path=path):
                        client.cookies.clear()
                        calls, release = [], threading.Event()
                        entered = asyncio.Event()

                        def first_read(*args, **kwargs):
                            calls.append(threading.get_ident())
                            if len(calls) == 1:
                                self.assertNotEqual(calls[0], main_thread)
                                loop.call_soon_threadsafe(entered.set)
                                self.assertTrue(release.wait(timeout=15), "admin read held /health")
                            return original(*args, **kwargs)

                        with patch.object(overrides, "db_connect", first_read):
                            self.assertIn((await client.get(path)).status_code, (401, 403))
                            self.assertEqual(calls, [])
                            client.cookies.set("am_admin_session", token)
                            read = asyncio.create_task(client.get(path, headers=headers))
                            signal = asyncio.create_task(entered.wait())
                            try:
                                done, _ = await asyncio.wait((read, signal), timeout=15, return_when=asyncio.FIRST_COMPLETED)
                                self.assertIn(signal, done)
                                self.assertFalse(read.done())
                                self.assertEqual((await client.get("/health")).json(), {"status": "ok"})
                            finally:
                                release.set()
                                signal.cancel()
                                response = await read
                            self.assertEqual(response.status_code, 200, response.text)
                            self.assertEqual(len(calls), 1)

                # No display projection is shared between requests or with dispatch-time policy.
                client.cookies.set("am_admin_session", token)
                endpoint = "/v1/admin/provider-configs/siliconflow"
                saved = await client.post(endpoint, json={"enabled": True, "api_key": "fixture-private-key"}, headers=headers)
                self.assertEqual(saved.status_code, 200)
                before = (await client.get("/v1/admin/provider-configs", headers=headers)).json()["data"]
                self.assertTrue(next(x["enabled"] for x in before if x["provider_id"] == "siliconflow"))
                self.assertEqual((await client.post(endpoint, json={"enabled": False}, headers=headers)).status_code, 200)
                after = (await client.get("/v1/admin/catalog", headers=headers)).json()["providers"]
                self.assertFalse(next(x["runtime"]["enabled"] for x in after if x["id"] == "siliconflow"))
                self.assertFalse(routing.resolve_chain("kolors"))

        asyncio.run(scenario())
