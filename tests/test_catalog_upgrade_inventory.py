"""Offline upgrade checks against a real, explicitly selected SQLite database."""
from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from angemedia_gateway import config as C
from angemedia_gateway.cli.upgrade_preflight import main as preflight
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.db.connection import db_transaction
from angemedia_gateway.providers.catalog import snapshot as S
from angemedia_gateway.providers.catalog.revision import MAX_DOCUMENT_BYTES
from angemedia_gateway.repositories.jobs import create_job
from angemedia_gateway.services.job_control import cancel_before_start


class CatalogInventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(tmp) / "inventory.db"
        self.enterContext(patch.object(C, "DB_FILE", self.db))
        init_db()
        self.a = S.current_selection()

    def activate(self):
        return S.activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Retained B"}}',
                                         expected_digest=self.a.digest, expected_generation=self.a.generation)

    def sql(self, statements):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            for query, args in statements:
                conn.execute(query, args)

    def scan(self, exit_code):
        def logical_dump():
            with closing(sqlite3.connect(self.db)) as conn:
                return tuple(conn.iterdump())
        original = logical_dump()
        with redirect_stdout(StringIO()) as stdout:
            self.assertEqual(preflight(["--database", str(self.db)]), exit_code, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertTrue(result["scan_complete"])
        self.assertFalse(result["deployment_ready"])
        self.assertEqual(logical_dump(), original)
        return result

    def test_active_corrupt_then_rollback_reports_only_retained_history(self):
        b = self.activate()
        self.sql([("DROP TRIGGER catalog_snapshot_immutable", ()),
                  ("UPDATE catalog_snapshots SET models=x'01' WHERE digest=?", (b.digest,))])
        details = self.scan(2)["details"]
        self.assertIn({"reason": "catalog_active_revision_unavailable", "cause": "catalog_digest_mismatch",
                       "catalog_digest": b.digest, "blocks_inventory_gate": True}, details)
        S.select_existing_snapshot(self.a.digest, expected_digest=b.digest, expected_generation=b.generation)
        init_db()
        details = self.scan(0)["details"]
        self.assertIn({"reason": "catalog_history_revision_unavailable", "cause": "catalog_digest_mismatch",
                       "catalog_digest": b.digest, "blocks_inventory_gate": False}, details)

    def test_inflight_legacy_null_and_pinned_jobs_need_the_exact_retained_version(self):
        jobs = [create_job(kind="video", stage="video_submit", catalog_digest=None),
                create_job(kind="image", stage="image_generate", catalog_digest=self.a.digest)]
        self.activate()
        self.sql([("DROP TRIGGER catalog_snapshot_retained", ()),
                  ("DELETE FROM catalog_snapshots WHERE digest=?", (self.a.digest,))])
        result = self.scan(2)
        self.assertEqual(result["reason_counts"]["catalog_inflight_revision_unavailable"], 1)
        self.assertIn({"reason": "catalog_inflight_revision_unavailable", "cause": "catalog_revision_missing",
                       "catalog_digest": self.a.digest, "blocks_inventory_gate": True}, result["details"])
        self.assertNotIn("catalog_active_revision_unavailable", result["reason_counts"])

        with db_transaction(immediate=True) as conn:
            for job in jobs:
                cancel_before_start(conn, job, job["version"])
        terminal = self.scan(0)
        self.assertIn("catalog_history_revision_unavailable", terminal["reason_counts"])
        self.assertNotIn("catalog_inflight_revision_unavailable", terminal["reason_counts"])

    def test_missing_continuation_column_stops_preflight_and_cold_start(self):
        self.sql([("DROP INDEX idx_catalog_hold_check", ()),
                  ("ALTER TABLE job_catalog_holds DROP COLUMN next_check", ())])
        self.assertEqual(self.scan(2)["details"], [{"reason": "catalog_schema_incomplete",
            "blocks_inventory_gate": True, "missing_columns": {"job_catalog_holds": ["next_check"]}}])
        with self.assertRaisesRegex(RuntimeError, r"catalog_schema_incomplete: job_catalog_holds\.next_check"):
            init_db()

    def test_missing_applied_job_pin_stops_preflight_and_cold_start(self):
        job = create_job(kind="video", stage="video_submit", catalog_digest=self.a.digest)
        with db_transaction(immediate=True) as conn:
            cancel_before_start(conn, job, job["version"])
        # A fully quiescent database must pass before testing structural damage.
        self.scan(0)
        # Simulate a partial restore of a migrated database, not a v5 upgrade.
        self.sql([("DROP TRIGGER job_catalog_pin_immutable", ()),
                  ("ALTER TABLE jobs DROP COLUMN catalog_digest", ())])
        report = self.scan(2)
        self.assertEqual(report["blocker_count"], 1)
        self.assertIn({"reason": "catalog_schema_incomplete", "blocks_inventory_gate": True,
                       "missing_columns": {"jobs": ["catalog_digest"]}}, report["details"])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version='job_catalog_pins_v1'"
            ).fetchone()[0], 1)
            original = tuple(conn.iterdump())
        with self.assertRaisesRegex(RuntimeError, r"catalog_schema_incomplete: jobs\.catalog_digest"):
            init_db()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(tuple(conn.iterdump()), original)

    def test_bad_abi_format_or_length_is_reported_without_echoing_storage(self):
        self.sql([("DROP TRIGGER catalog_snapshot_immutable", ())])
        for update, value, expected in (
            ("adapter_abi", "operator-secret", "catalog_revision_incompatible"),
            ("format_version", 999, "catalog_revision_incompatible"),
            ("models", b"X" * (MAX_DOCUMENT_BYTES + 1), "catalog_document_invalid"),
        ):
            with self.subTest(column=update):
                with closing(sqlite3.connect(self.db)) as conn, conn:
                    original = conn.execute(f"SELECT {update} FROM catalog_snapshots").fetchone()[0]
                    conn.execute(f"UPDATE catalog_snapshots SET {update}=?", (value,))
                details = self.scan(2)["details"]
                self.assertEqual(details[0]["cause"], expected)
                self.assertNotIn("operator-secret", json.dumps(details))
                self.sql([(f"UPDATE catalog_snapshots SET {update}=?", (original,))])

    def test_unseeded_and_dangling_selector_do_not_self_initialize(self):
        self.sql([("UPDATE catalog_selection SET digest=?,generation=42", ("e" * 64,))])
        self.assertEqual(self.scan(2)["details"][0]["cause"], "catalog_revision_missing")
        self.sql([("DROP TRIGGER catalog_snapshot_retained", ()),
                  ("DELETE FROM catalog_snapshots", ()),
                  ("UPDATE catalog_selection SET digest=NULL,generation=0", ())])
        self.assertEqual(self.scan(2)["details"], [{"reason": "catalog_selection_unavailable",
            "blocks_inventory_gate": True, "cause": "catalog_store_uninitialized"}])
        self.sql([("DELETE FROM catalog_selection", ())])
        self.assertEqual(self.scan(2)["details"][0]["cause"], "catalog_selector_missing")

    def test_bad_selector_generation_or_extra_row_cannot_read_active(self):
        self.sql([("PRAGMA ignore_check_constraints=ON", ()),
                  ("UPDATE catalog_selection SET generation='private-generation'", ())])
        self.assertEqual(self.scan(2)["details"][0]["cause"], "catalog_selector_invalid")
        with self.assertRaisesRegex(S.CatalogSnapshotUnavailable, "catalog_selector_invalid"):
            init_db()
        self.sql([("PRAGMA ignore_check_constraints=ON", ()),
                  ("UPDATE catalog_selection SET generation=1", ()),
                  ("INSERT INTO catalog_selection VALUES(2,?,2)", (self.a.digest,))])
        self.assertEqual(self.scan(2)["details"][0]["cause"], "catalog_selector_missing")
