"""Isolated SQLite + real separate Python process: catalog version and rollback contracts."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from angemedia_gateway import config as C
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.providers.catalog import snapshot as S


class CatalogSnapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.db"
        p = patch.object(C, "DB_FILE", self.db)
        p.start()
        self.addCleanup(p.stop)
        init_db()
        self.a = S.current_snapshot()

    def child(self, code, *args):
        env = {**os.environ, "ANGEMEDIA_DB_FILE": str(self.db),
               "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "scripts"), "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, "-c", code, *args], env=env,
                              check=False, capture_output=True, text=True, timeout=50)

    def test_external_activate_old_scope_and_cold_restart(self):
        with S.catalog_scope():
            self.assertEqual(S.get_snapshot().digest, self.a.digest)
            result = self.child("""
import json, sys
from angemedia_gateway.providers.catalog.snapshot import current_snapshot,activate_local_snapshot
s=current_snapshot()
v=activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"User label B"}}',
                          expected_digest=s.digest,expected_generation=s.generation)
print(json.dumps([v.digest,v.generation]))
""")
            self.assertEqual(result.returncode, 0, result.stderr)
            b, gen = json.loads(result.stdout)
            self.assertNotEqual(b, self.a.digest)
            with S.catalog_scope():
                self.assertEqual(S.get_snapshot().digest, self.a.digest)
            with S.catalog_scope(b):
                self.assertEqual(S.get_catalog().models_by_id["kolors"].display_name, "User label B")
            self.assertEqual(S.get_snapshot().digest,self.a.digest)
        self.assertEqual(S.current_snapshot().digest,b)
        self.assertEqual(S.snapshot_for_digest(self.a.digest).catalog.models_by_id["kolors"].display_name,"Kolors")
        init_db()
        self.assertEqual(S.current_snapshot().digest,b)
        restored=S.select_existing_snapshot(self.a.digest, expected_digest=b,expected_generation=gen)
        self.assertEqual(restored.digest,self.a.digest)
        self.assertGreater(restored.generation,gen)
        self.assertEqual(S.snapshot_for_digest(b).digest,b)
        with self.assertRaises(S.CatalogSelectionConflict):
            S.activate_local_snapshot(b'{"schema_version":1,"models":{}}',expected_digest=self.a.digest,
                                      expected_generation=self.a.generation)

    def test_competing_processes_compare_generation(self):
        from concurrent.futures import ThreadPoolExecutor
        code = """
import json, sys
from angemedia_gateway.providers.catalog.snapshot import activate_local_snapshot, CatalogSelectionConflict
try:
    candidate=json.dumps({"schema_version":1,"models":{"kolors":sys.argv[3]}}).encode("utf-8")
    activate_local_snapshot(candidate,expected_digest=sys.argv[1],expected_generation=int(sys.argv[2]))
except CatalogSelectionConflict:
    sys.exit(9)
"""
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.child, code, self.a.digest, str(self.a.generation), name)
                       for name in ("Left", "Right")]
            children = [f.result() for f in futures]
        self.assertEqual(sorted(p.returncode for p in children), [0, 9], [p.stderr for p in children])
        self.assertIn(S.current_snapshot().catalog.models_by_id["kolors"].display_name, ("Left", "Right"))
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("select count(*) from catalog_snapshots").fetchone()[0], 2)


    def test_process_crash_between_blob_and_activation(self):
        result=self.child("""
import os
from angemedia_gateway.providers.catalog import snapshot_store as store
original=store._insert
def crash_after_insert(conn,snapshot,docs):
    original(conn,snapshot,docs)
    os._exit(77)
store._insert=crash_after_insert
store.activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Uncommitted"}}',
                              expected_digest=store.read_snapshot().digest, expected_generation=store.read_snapshot().generation)
""")
        self.assertEqual(result.returncode,77,result.stderr)
        self.assertEqual(S.current_snapshot().digest,self.a.digest)
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute("select count(*) from catalog_snapshots").fetchone()[0],1)

    def test_warm_cache_does_not_hide_corruption_or_missing_pin(self):
        self.assertEqual(S.snapshot_for_digest(self.a.digest).digest,self.a.digest)
        with self.assertRaises(S.CatalogSnapshotUnavailable):
            S.snapshot_for_digest("f"*64)
        with closing(sqlite3.connect(self.db)) as c, c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("update catalog_snapshots set models=x'00'")
            c.execute("drop trigger catalog_snapshot_immutable")
            c.execute("update catalog_snapshots set models=x'00'")
        for fn in (S.current_snapshot, lambda:S.snapshot_for_digest(self.a.digest)):
            with self.assertRaisesRegex(S.CatalogSnapshotUnavailable,"mismatch"):
                fn()

    def test_never_reseed_corrupt_selector(self):
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("delete from catalog_selection")
        with self.assertRaisesRegex(S.CatalogSnapshotUnavailable,"selector_missing"):
            init_db()
        with self.assertRaises(S.CatalogSnapshotUnavailable):
            S.current_snapshot()

    def test_readonly_empty_store_nested_immutability_and_legacy_anchor(self):
        absent=self.db.parent/"not-created.db"
        with S.catalog_scope(path=absent):
            with self.assertRaisesRegex(S.CatalogSnapshotUnavailable, "uninitialized"):
                S.get_snapshot()
        v=S.current_snapshot(path=absent)
        self.assertFalse(absent.exists())
        with self.assertRaisesRegex(S.CatalogSnapshotUnavailable, "revision_missing"):
            S.snapshot_for_digest(S.LEGACY_V5_DIGEST, path=absent)
        self.assertFalse(absent.exists())
        self.assertEqual(v.digest,S.LEGACY_V5_DIGEST)
        with self.assertRaises(TypeError):
            v.catalog.models[0].capabilities["other"]=True
        with self.assertRaises(TypeError):
            v.catalog.models_by_id["kolors"].operations["text_to_image"].params["other"]=True
        from angemedia_gateway.providers.catalog.immutability import to_plain
        projection=to_plain(v.catalog.models[0])
        projection["capabilities"]["other"]=True
        self.assertNotIn("other",v.catalog.models[0].capabilities)

    def test_parse_not_under_writer(self):
        from angemedia_gateway.providers.catalog import snapshot_store as store
        validate=store.apply_display_overlay
        def external_writer(*args,**kwargs):
            with closing(sqlite3.connect(self.db,timeout=0)) as c, c:
                c.execute("BEGIN IMMEDIATE"); c.rollback()
            return validate(*args,**kwargs)
        with patch.object(store,"apply_display_overlay",side_effect=external_writer):
            S.activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Another label"}}',
                                      expected_digest=self.a.digest, expected_generation=self.a.generation)

    def test_bootstrap_reader_uses_one_database_snapshot(self):
        from threading import Thread
        from angemedia_gateway.db.catalog_snapshots import migrate_catalog_snapshots
        from angemedia_gateway.providers.catalog import snapshot_store as store
        race = self.db.parent / "uninitialized.db"
        with closing(sqlite3.connect(race, isolation_level=None)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            migrate_catalog_snapshots(conn)
            conn.execute("COMMIT")
        failures = []

        def seed():
            try:
                store.ensure_catalog_initialized(path=race)
            except Exception as exc:
                failures.append(exc)

        # Force another real writer to finish after selector read and before the
        # next read in the same logical request. Reader must see one coherent revision.
        with store._reader(race) as read:
            class Barrier:
                def execute(self, sql, *args):
                    cursor = read.execute(sql, *args)
                    if sql.startswith("SELECT digest,generation"):
                        row = cursor.fetchone()
                        child = Thread(target=seed)
                        child.start()
                        child.join(10)
                        self_test.assertFalse(child.is_alive())
                        self_test.assertFalse(failures)
                        class OneRow:
                            def fetchone(self):
                                return row
                        return OneRow()
                    return cursor
            self_test = self
            self.assertEqual(store._selector(Barrier()), (None, 0))
        self.assertEqual(S.current_snapshot(path=race).generation, 1)

    def test_rollback_valid_retained_revision_when_current_corrupt(self):
        b = S.activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Label B"}}',
                                      expected_digest=self.a.digest, expected_generation=self.a.generation)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DROP TRIGGER catalog_snapshot_immutable")
            conn.execute("UPDATE catalog_snapshots SET models=x'01' WHERE digest=?", (b.digest,))
        selection = S.current_selection()
        self.assertEqual((selection.digest, selection.generation), (b.digest, b.generation))
        with self.assertRaisesRegex(S.CatalogSnapshotUnavailable, "digest_mismatch"):
            S.activate_local_snapshot(b'{"schema_version":1,"models":{}}',
                                      expected_digest=selection.digest, expected_generation=selection.generation)
        # The operation cannot be used to revalidate a corrupt target or ignore CAS.
        with self.assertRaises(S.CatalogSnapshotUnavailable):
            S.select_existing_snapshot(b.digest, expected_digest=b.digest, expected_generation=b.generation)
        with self.assertRaises(S.CatalogSelectionConflict):
            S.select_existing_snapshot(self.a.digest, expected_digest=b.digest, expected_generation=b.generation - 1)
        restored = S.select_existing_snapshot(self.a.digest, expected_digest=selection.digest,
                                               expected_generation=selection.generation)
        self.assertEqual(restored.digest, self.a.digest)
        init_db()
        self.assertEqual(S.current_snapshot().digest, self.a.digest)
        with self.assertRaises(S.CatalogSnapshotUnavailable):
            S.snapshot_for_digest(b.digest)
