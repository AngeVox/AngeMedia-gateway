"""Safety contracts; database fixtures are in-memory and unlink is always inert."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from fastapi import HTTPException
from angemedia_gateway.helpers import safe_unlink_under, storage_file_identity
from angemedia_gateway.repositories.output_references import output_references


class FileProtectionTest(unittest.TestCase):
    def test_references_cover_asset_and_history_local_url_and_multi_output(self):
        from angemedia_gateway import config as C
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            conn.executescript("CREATE TABLE assets(id, storage_area, relative_path, url_path);"
                               "CREATE TABLE generations(local_path, result_url, raw_json);")
            conn.execute("INSERT INTO assets VALUES('one','output','asset.png','/generated/asset.png')")
            conn.execute("INSERT INTO generations VALUES(?,?,?)", (
                str(C.OUTPUT_DIR.absolute() / "history.png"), "/generated/old%20name.png",
                json.dumps({"data":[{"url":"/generated/second.png"}]})))
            refs = output_references(conn)
            for name in ("asset.png", "history.png", "old name.png", "second.png"):
                self.assertTrue(refs.protects(name), name)
            self.assertFalse(refs.protects("loose.png"))
            self.assertFalse(output_references(conn, excluding_asset_id="one").protects("asset.png"))
            conn.execute("INSERT INTO generations VALUES('','','not-json')")
            self.assertTrue(output_references(conn).protects("loose.png"))

    def test_expected_identity_rejects_changed_leaf_without_unlink(self):
        from tempfile import TemporaryDirectory
        import stat
        with TemporaryDirectory(prefix="file-protection-") as tmp:
            root = Path(tmp)
            first = SimpleNamespace(st_dev=1,st_ino=1,st_size=3,st_mtime_ns=10,st_ctime_ns=10,st_mode=stat.S_IFREG)
            replaced = SimpleNamespace(**vars(first))
            replaced.st_ino = 2
            folder = Mock()
            folder.stat.return_value = replaced
            folder.unlink.return_value = True

            @contextmanager
            def directory(_root, _parts):
                yield folder

            with patch("angemedia_gateway.helpers.storage_directory", directory):
                with self.assertRaises(HTTPException) as exc:
                    safe_unlink_under(str(root/"fixture.png"), root, raise_on_io_error=True,
                                      expected_identity=storage_file_identity(first))
                self.assertEqual(exc.exception.detail, {"code":"generated_file_changed"})
                folder.unlink.assert_not_called()
                folder.stat.return_value = first
                self.assertTrue(safe_unlink_under(str(root/"fixture.png"), root,
                    expected_identity=storage_file_identity(first)))
                folder.unlink.assert_called_once_with("fixture.png")

    def test_dynamic_bulk_routes_cannot_execute_old_implicit_scope(self):
        from angemedia_gateway.routes.storage import clear_history, delete_orphan_generated_files
        for op in (lambda: clear_history(False), lambda: clear_history(True), delete_orphan_generated_files):
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(op())
            self.assertEqual(exc.exception.status_code, 409)
            self.assertEqual(exc.exception.detail["code"], "bulk_file_cleanup_requires_preview")
