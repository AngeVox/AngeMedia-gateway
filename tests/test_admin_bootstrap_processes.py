"""Cold administrator initialization shares one SQLite writer across processes."""
from __future__ import annotations

from contextlib import closing
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import angemedia_gateway.config as C
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.repositories.admin_auth import ensure_default_admin_user, verify_admin_login


def _bootstrap(path, username, password, barrier):
    C.DB_FILE = Path(path)
    os.environ.update(ADMIN_USERNAME=username, ADMIN_DEFAULT_PASSWORD=password)
    init_db()
    # Real schema bootstrap, then align first admin reads across processes.
    barrier.wait(20)
    ensure_default_admin_user()


class AdminBootstrapProcessesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='admin-bootstrap-')
        self.addCleanup(self.directory.cleanup)
        original = C.DB_FILE
        self.addCleanup(setattr, C, 'DB_FILE', original)
        C.DB_FILE = Path(self.directory.name) / 'fresh.db'

    def rows(self):
        with closing(sqlite3.connect(C.DB_FILE)) as conn:
            return conn.execute('SELECT username,password_hash,created_at,updated_at FROM admin_users').fetchall()

    def race(self, accounts):
        ctx = multiprocessing.get_context('spawn')
        barrier = ctx.Barrier(len(accounts))
        children = [ctx.Process(target=_bootstrap, args=(str(C.DB_FILE), user, password, barrier))
                    for user, password in accounts]
        try:
            for child in children:
                child.start()
            for child in children:
                child.join(30)
            self.assertEqual([child.exitcode for child in children], [0] * len(children))
        finally:
            for child in children:
                if child.pid is not None and child.is_alive():
                    child.terminate()
                    child.join(5)

    def test_same_admin_concurrent_first_boot_does_not_crash(self):
        self.race([('admin', 'fixture-first-password')] * 4)
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(verify_admin_login('admin', 'fixture-first-password'))

    def test_concurrent_different_defaults_create_one_admin_and_never_replace_credentials(self):
        accounts = {'first-admin': 'fixture-first-password', 'other-admin': 'fixture-other-password'}
        self.race(list(accounts.items()))
        original = self.rows()
        self.assertEqual(len(original), 1)
        username = original[0][0]
        self.assertTrue(verify_admin_login(username, accounts[username]))
        for user, password in ((username, 'fixture-changed-password'), ('new-admin', 'fixture-new-password'), (username, '')):
            with patch.dict(os.environ, {'ADMIN_USERNAME': user, 'ADMIN_DEFAULT_PASSWORD': password}):
                ensure_default_admin_user()
        self.assertEqual(self.rows(), original)
        self.assertFalse(verify_admin_login(username, 'fixture-changed-password'))
        self.assertFalse(verify_admin_login('new-admin', 'fixture-new-password'))

    def test_missing_password_first_boot_fails_without_creating_an_admin(self):
        init_db()
        with patch.dict(os.environ, {'ADMIN_USERNAME': 'admin', 'ADMIN_DEFAULT_PASSWORD': ''}):
            with self.assertRaisesRegex(RuntimeError, 'ADMIN_DEFAULT_PASSWORD is not set'):
                ensure_default_admin_user()
        self.assertEqual(self.rows(), [])
        with patch.dict(os.environ, {'ADMIN_USERNAME': 'admin', 'ADMIN_DEFAULT_PASSWORD': 'fixture-initial-password'}):
            ensure_default_admin_user()
        self.assertTrue(verify_admin_login('admin', 'fixture-initial-password'))


if __name__ == '__main__':
    unittest.main()
