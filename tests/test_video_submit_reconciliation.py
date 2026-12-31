"""Recovery invariants at the dispatcher/SQLite boundary; no provider calls during reconciliation."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import Mock, patch

import test_video_job_queue as video


class SubmitRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.h = video.VideoJobQueueTest()
        self.h.setUp()
        self.addCleanup(self.h.tearDown)

    def parked(self, *, lose_receipt=False):
        """A real worker claimed this outbox entry; delivery was already published."""
        from angemedia_gateway.services.video_execution import VideoSubmitResult
        from angemedia_gateway.services.job_dispatcher import JobDispatcher
        from angemedia_gateway.repositories.jobs import get_job
        adm = self.h.submit(model='agnes-video-2.5-flash')
        backend = Mock()
        backend.publish.return_value = 'isolated-message'
        dispatcher = JobDispatcher(queue_backend=backend, batch_size=3, lease_seconds=30,
                                   max_attempts=1, retry_base_seconds=.1)
        self.assertEqual(dispatcher.dispatch_once().published, 1)
        fake = video._FakeVideoExecutor(submit=VideoSubmitResult('receipt/a:17', 'queued', 1,
                                          datetime.now(timezone.utc).isoformat()))
        worker = self.h.worker(fake)
        with patch('angemedia_gateway.services.video_stage_transition.enqueue_video_stage',
                   side_effect=RuntimeError('outbox unavailable')):
            if lose_receipt:
                # Process loss before either receipt write; durable claim remains.
                with patch.object(worker, '_record_submitted_recovery', side_effect=RuntimeError('offline')):
                    with self.assertRaises(RuntimeError):
                        self.h.runtime(worker).handle(self.h.message(adm.dispatch).to_dict())
            else:
                with self.assertRaises(RuntimeError):
                    self.h.runtime(worker).handle(self.h.message(adm.dispatch).to_dict())
        self.assertEqual(fake.submit_calls, 1)
        return dispatcher, backend, get_job(adm.job['id']), fake, adm

    def test_old_marker_with_existing_poll_rearms_one_dispatch_and_no_submit(self):
        from angemedia_gateway.db.connection import db_transaction
        from angemedia_gateway.queue.contracts import QueueDispatchEnvelope
        from angemedia_gateway.queue.settings import WORKER_TASK_NAME
        from angemedia_gateway.repositories.job_dispatches import create_job_dispatch, list_job_dispatches
        from angemedia_gateway.repositories.jobs import get_job
        d, backend, job, fake, adm = self.parked()
        with db_transaction(immediate=True) as conn:
            # v2 had no submit lease. An already persisted matching poll must not duplicate.
            conn.execute("UPDATE jobs SET claim_expires_at=NULL WHERE id=?", (job['id'],))
            old = create_job_dispatch(job_id=job['id'], topic=WORKER_TASK_NAME, conn=conn,
                        payload=QueueDispatchEnvelope(job['id'], 'video', 'video_poll', 1, 2).as_dict())
        self.assertEqual(d.dispatch_once().published, 1)
        followup = backend.publish.call_args.kwargs['message']
        self.assertEqual((followup.stage, followup.attempt, followup.dispatch_id), ('video_poll', 2, old['id']))
        self.assertEqual(get_job(job['id'])['stage'], 'video_poll')
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual(len(list_job_dispatches(job['id'])), 2)
        self.assertEqual(self.h.runtime(self.h.worker(fake)).handle(self.h.message(adm.dispatch).to_dict())['status'], 'duplicate')
        self.assertEqual(fake.submit_calls, 1)

    def test_changed_receipt_is_not_polled_or_resubmitted(self):
        from angemedia_gateway.db.connection import db_transaction
        from angemedia_gateway.repositories.jobs import get_job
        d, backend, job, fake, _ = self.parked()
        with db_transaction(immediate=True) as conn:
            conn.execute("UPDATE jobs SET external_task_id='other' WHERE id=?", (job['id'],))
        self.assertEqual(d.dispatch_once().claimed, 0)
        job = get_job(job['id'])
        self.assertEqual((job['status'],job['error_code'],job['retryable']), ('failed','video_submit_ambiguous',0))
        self.assertEqual((backend.publish.call_count, fake.submit_calls, fake.poll_calls), (1,1,0))

    def test_active_unacknowledged_submit_not_touched_expired_submit_is_unresolved(self):
        from angemedia_gateway.repositories.jobs import get_job
        from angemedia_gateway.repositories.job_attempts import list_job_attempts
        d, backend, job, fake, adm = self.parked(lose_receipt=True)
        self.assertIsNone(job['external_task_id'])
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual(get_job(job['id'])['version'],job['version'])
        after = datetime.fromisoformat(job['claim_expires_at']) + timedelta(seconds=1)
        d.now_func = lambda: after
        self.assertEqual(d.dispatch_once().claimed, 0)
        job = get_job(job['id'])
        self.assertEqual((job['status'],job['error_code'],job['retryable']), ('failed','video_submit_ambiguous',0))
        self.assertEqual(list_job_attempts(job['id'])[0]['status'], 'failed')
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual(backend.publish.call_count, 1)
        self.assertEqual(self.h.runtime(self.h.worker(fake)).handle(self.h.message(adm.dispatch).to_dict())['status'], 'duplicate')
        self.assertEqual(fake.submit_calls, 1)

    def test_local_claim_exhaustion_records_failure_and_keeps_attempt_zero(self):
        from angemedia_gateway.services.job_dispatcher import JobDispatcher
        from angemedia_gateway.services.worker_claim import WorkerClaimBusy
        from angemedia_gateway.repositories.jobs import get_job
        from angemedia_gateway.repositories.job_attempts import list_job_attempts
        from angemedia_gateway.repositories.job_dispatches import list_job_dispatches
        from angemedia_gateway.services.job_control import recovery_state
        job = self.h.submit().job
        backend = Mock()
        backend.publish.side_effect = WorkerClaimBusy("database busy before claim")
        d = JobDispatcher(queue_backend=backend,batch_size=1,lease_seconds=10,max_attempts=1,
                          retry_base_seconds=.1)
        self.assertEqual(d.dispatch_once().failed, 1)
        self.assertEqual(d.dispatch_once().claimed, 0)
        j = get_job(job['id'])
        self.assertEqual((j['status'], j['error_code'], j['attempt_count']),
                         ('failed','local_dispatch_exhausted_before_claim',0))
        self.assertEqual(recovery_state(j),'submission_rejected')
        self.assertEqual(list_job_attempts(j['id']),[])
        self.assertEqual([x['status'] for x in list_job_dispatches(j['id'])], ['failed'])

    def test_conflicting_successor_does_not_adopt_unrelated_stage_or_block_queue(self):
        from angemedia_gateway.db.connection import db_transaction
        from angemedia_gateway.queue.contracts import QueueDispatchEnvelope
        from angemedia_gateway.queue.settings import WORKER_TASK_NAME
        from angemedia_gateway.repositories.job_dispatches import create_job_dispatch
        from angemedia_gateway.repositories.jobs import get_job
        d, backend, job, fake, _ = self.parked()
        with db_transaction(immediate=True) as conn:
            create_job_dispatch(job_id=job['id'], topic=WORKER_TASK_NAME, conn=conn,
                        payload=QueueDispatchEnvelope(job['id'], 'video', 'asset_import', 1, 2).as_dict())
        unrelated = self.h.submit(prompt='another unrelated job')
        self.assertEqual(d.dispatch_once().published, 1)
        self.assertEqual(backend.publish.call_args.kwargs['message'].job_id, unrelated.job['id'])
        self.assertEqual(get_job(job['id'])['error_code'], 'video_submit_ambiguous')
        self.assertEqual(fake.submit_calls, 1)

    def test_migrated_attempt_without_lease_is_only_reconciled_after_grace(self):
        from angemedia_gateway.db.connection import db_transaction
        from angemedia_gateway.repositories.jobs import get_job
        d, backend, job, fake, adm = self.parked(lose_receipt=True)
        with db_transaction(immediate=True) as conn:
            conn.execute('UPDATE jobs SET claim_expires_at=NULL WHERE id=?', (job['id'],))
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual(get_job(job['id'])['status'], 'running')
        d.now_func = lambda: datetime.now(timezone.utc) + timedelta(days=1)
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual(get_job(job['id'])['error_code'], 'video_submit_ambiguous')
        self.assertEqual(fake.submit_calls, 1)

    def test_pre_publish_event_exhausted_does_not_leave_queued_without_attempt(self):
        from angemedia_gateway.services.job_dispatcher import JobDispatcher
        from angemedia_gateway.repositories.jobs import get_job
        from angemedia_gateway.repositories.job_events import append_job_event as append
        import sqlite3
        j = self.h.submit().job
        backend = Mock()
        d = JobDispatcher(queue_backend=backend,batch_size=1,lease_seconds=10,max_attempts=1,
                          retry_base_seconds=.1)
        def fail_claim_log(jid, name, *args, **kwargs):
            if name == 'dispatch_claimed':
                raise sqlite3.OperationalError('write busy')
            return append(jid, name, *args, **kwargs)
        with patch('angemedia_gateway.services.job_dispatcher.append_job_event',side_effect=fail_claim_log):
            self.assertEqual(d.dispatch_once().failed, 1)
        backend.publish.assert_not_called()
        self.assertEqual((get_job(j['id'])['error_code'], get_job(j['id'])['attempt_count']),
                         ('local_dispatch_exhausted_before_claim',0))

    def test_expired_poll_owner_reconciled_only_with_its_receipt_and_dispatch(self):
        from angemedia_gateway.repositories.jobs import get_job
        d, backend, job, fake, adm = self.parked()
        self.assertEqual(d.dispatch_once().published, 1)
        msg = backend.publish.call_args.kwargs['message']
        worker = self.h.worker(fake)
        claimed, state = worker._claim(msg, get_job(job['id']))
        self.assertIsNone(state)
        self.assertEqual(worker._claim(msg, claimed)[1], 'inflight')
        self.assertEqual(d.dispatch_once().claimed, 0)
        d.now_func=lambda: datetime.fromisoformat(claimed['claim_expires_at'])+timedelta(seconds=1)
        self.assertEqual(d.dispatch_once().published, 1)
        next_msg=backend.publish.call_args.kwargs['message']
        self.assertEqual((next_msg.stage,next_msg.attempt),('video_poll',msg.attempt+1))
        self.assertEqual(d.dispatch_once().claimed, 0)
        self.assertEqual((fake.submit_calls, fake.poll_calls),(1,0))
