"""A reviewed proposal, its confirmation and the worker must share a catalog contract."""
from contextlib import closing
from uuid import uuid4
import sqlite3
import unittest

from assistant_action_worker_support import ActionWorkerFixture
from angemedia_gateway.db.connection import db_connect
from angemedia_gateway.media_execution_scope import MediaExecutionRejected
from angemedia_gateway.providers.catalog.snapshot import activate_local_snapshot, current_snapshot, get_snapshot
from angemedia_gateway.repositories.assistant_action_execution import load_grant


class ActionCatalogPinTest(ActionWorkerFixture, unittest.TestCase):
    def switch_labels(self):
        old = current_snapshot()
        new = activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Kolors B"}}',
                                      expected_digest=old.digest, expected_generation=old.generation)
        return old.digest, new.digest

    def test_confirmation_after_switch_uses_reviewed_version_and_rechecks_grant(self):
        first = self.propose()
        revise = self.propose()
        a, b = self.switch_labels()
        newer = self.service.revise_patch(revise["id"], revise["version"], uuid4().hex,
                                          {"prompt": "new prompt"}, access=self.alice)["action"]
        self.assert_code("action_version_conflict", self.confirm, revise)
        first_job = self.job(first)
        new_job = self.job(newer)
        self.assertEqual((first_job["catalog_digest"], new_job["catalog_digest"]), (a, b))
        self.assertFalse(self.confirm(first)["created"])
        observed = []
        runtime = self.image_runtime(generate=lambda req, target: observed.append((target.model, get_snapshot().digest)))
        for job in (first_job, new_job):
            self.assertEqual(runtime.handle(self.message(job['id']))['status'], 'succeeded')
        self.assertEqual(observed, [('Kwai-Kolors/Kolors', a), ('Kwai-Kolors/Kolors', b)])
        self.assertEqual(self.counts(), (2, 2, 2))

    def test_persisted_grant_rejects_replacement_with_another_real_digest(self):
        job = self.job(self.propose())
        _, b = self.switch_labels()
        with closing(db_connect()) as conn:
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'job_catalog_pin_immutable'):
                conn.execute('UPDATE jobs SET catalog_digest=? WHERE id=?', (b, job['id']))
            # Independently check that authorization covers the pin; do not disable DB guards.
            with self.assertRaisesRegex(MediaExecutionRejected, 'action_execution_payload_changed'):
                load_grant(conn, {**job, 'catalog_digest': b})
        self.assertEqual(self.calls, [])
