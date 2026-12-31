"""Public synchronous image requests must not hold the API loop or dispatch twice."""
import asyncio
import base64
import json
from contextlib import asynccontextmanager, contextmanager
import sqlite3
import threading
import unittest
from unittest.mock import patch

import httpx
import test_public_image_boundary as boundary
from angemedia_gateway.repositories.settings import upsert_custom_provider
from angemedia_gateway.services import image_generation, public_image_submission


class SyncImageAdmissionConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.fixture = boundary.PublicImageBoundaryTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.calls = []
        self.sent_models = []
        uri = 'https://fixture.invalid/result.png'
        b64 = base64.b64encode(self.fixture.png).decode()
        upsert_custom_provider(dict(id='fixture', base_url='https://fixture.invalid/v1', default_model='custom-model'))

        @asynccontextmanager
        async def fake_client(*, provider_id, **kwargs):
            def handle(request):
                self.calls.append(provider_id)
                if provider_id == 'siliconflow':
                    return httpx.Response(200, json={'images': [{'url': uri}]})
                self.sent_models.append(json.loads(request.content)['model'])
                return httpx.Response(200, json={'data': [{'b64_json': b64}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                yield client

        async def retrieve(*args, **kwargs):
            return self.fixture.png, 'image/png', uri

        for module in ('image.siliconflow', 'custom'):
            self.enterContext(patch('angemedia_gateway.providers.' + module + '.provider_client', fake_client))
        self.enterContext(patch.object(boundary.media, 'fetch_public_remote_media', retrieve))

    @staticmethod
    def client():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=boundary.app), base_url='http://testserver')

    @staticmethod
    async def submit(client, model, key, prompt):
        headers = {'Authorization': 'Bearer fixture-gateway-key'}
        if key is not None:
            headers['Idempotency-Key'] = key
        return await client.post('/v1/images/generations', headers=headers,
                                 json={'model': model, 'prompt': prompt, 'response_format': 'b64_json'})

    def test_health_served_while_another_writer_holds_admission(self):
        for model in ('kolors', 'custom:fixture'):
            for keyed in (False, True):
                with self.subTest(model=model, keyed=keyed):
                    self.calls.clear()
                    key = model if keyed else None
                    asyncio.run(self._observe_acceptance(model, key))
                    self.assertEqual(len(self.calls), 1)

    async def _observe_acceptance(self, model, key):
        # Keyed: let the permanent reservation commit first. Only then take the lock.
        # Unkeyed: take it before submitting. In both cases observe an actual attempt
        # to enter the admission transaction before sending health on the same loop.
        conn = sqlite3.connect(boundary.C.DB_FILE, check_same_thread=False)
        attempted, release, watchdog = threading.Event(), threading.Event(), threading.Event()
        complete = threading.Event()
        reserve, transaction = public_image_submission._reserve, image_generation.db_transaction

        def release_lock():
            if not release.wait(2):
                watchdog.set()  # prevents a broken implementation from deadlocking the test
            conn.rollback()
            complete.set()

        writer = threading.Thread(target=release_lock)

        def lock():
            conn.execute('BEGIN IMMEDIATE')
            writer.start()

        def after_reserve(*args):
            reserved = reserve(*args)
            lock()
            return reserved

        @contextmanager
        def observe(*args, **kwargs):
            attempted.set()
            with transaction(*args, **kwargs) as c:
                yield c

        prompt = f'blue square {model} {key}'
        async with self.client() as client:
            with patch.object(public_image_submission, '_reserve', after_reserve), \
                    patch.object(image_generation, 'db_transaction', observe):
                if key is None:
                    lock()
                try:
                    task = asyncio.create_task(self.submit(client, model, key, prompt))
                    self.assertTrue(await asyncio.to_thread(attempted.wait, 4))
                    health = await client.get('/health')
                    held_when_served = not complete.is_set() and not watchdog.is_set()
                    self.assertEqual(health.status_code, 200)
                finally:
                    release.set()
                    if writer.ident is not None:
                        await asyncio.to_thread(writer.join)
                    conn.close()
                response = await task
            self.assertEqual(response.status_code, 200, response.text)
            if key is not None:
                replay = await self.submit(client, model, key, prompt)
                self.assertEqual(replay.json(), response.json())
            self.assertTrue(held_when_served, 'health waited until the competing writer released its lock')


    def test_cancellation_waits_for_owned_work(self):
        # Block actual insertion or history write inside the service's transaction;
        # a cancelled request must not release its OS lock before that write finishes.
        from angemedia_gateway.services import media_service, sync_image_recovery
        for stage, model in [('create_job', 'custom:fixture'), ('record_generation', 'kolors')]:
            with self.subTest(stage=stage):
                entered, release = threading.Event(), threading.Event()
                original = getattr(media_service, stage)
                self.calls.clear()

                def gate(*args, **kwargs):
                    entered.set()
                    if not release.wait(4):
                        raise TimeoutError('blocked on API loop')
                    return original(*args, **kwargs)

                async def scenario():
                    async with self.client() as client:
                        task = asyncio.create_task(self.submit(client, model, stage, 'image for '+stage))
                        try:
                            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                            task.cancel()
                            await asyncio.sleep(0)
                            task.cancel()  # a repeated cancellation cannot release the owner early
                            await asyncio.sleep(0)
                            self.assertFalse(task.done())
                            paths = list((boundary.C.DB_FILE.parent/'.sync-image-owners').glob('*.lock'))
                            self.assertEqual(len(paths), 1)
                            with sync_image_recovery._try_lock(paths[0].stem) as acquired:
                                self.assertFalse(acquired)
                        finally:
                            release.set()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                        replay = await self.submit(client, model, stage, 'image for '+stage)
                        self.assertEqual(replay.status_code, 410, replay.text)

                with patch.object(media_service, stage, gate):
                    asyncio.run(scenario())
                with boundary.db_transaction() as conn:
                    job = conn.execute('SELECT status FROM jobs WHERE prompt=?', ('image for '+stage,)).fetchone()
                if stage == 'create_job':
                    self.assertEqual((job['status'], self.calls), ('canceled', []))
                else:
                    self.assertEqual((job['status'], self.calls), ('succeeded', ['siliconflow']))

    def test_failure_persistence_does_not_block_and_ambiguous_is_not_resubmitted(self):
        # Take the lock at actual provider POST: it can now only affect failure settlement.
        for key, outcome in [(None, 'unknown'), ('rejected', 'rejected')]:
            with self.subTest(outcome=outcome):
                self.calls.clear()
                conn = sqlite3.connect(boundary.C.DB_FILE, check_same_thread=False)
                released, attempted, timed_out = threading.Event(), threading.Event(), threading.Event()

                def open_lock():
                    conn.execute('BEGIN IMMEDIATE')
                    def unlock():
                        if not released.wait(2):
                            timed_out.set()
                        conn.rollback()
                    writer = threading.Thread(target=unlock)
                    writer.start()
                    return writer

                writer = None
                @asynccontextmanager
                async def provider_client(**kwargs):
                    def upstream(request):
                        nonlocal writer
                        self.calls.append(request.method)
                        writer = open_lock()
                        if outcome == 'unknown':
                            raise httpx.ReadTimeout('connection lost after dispatch')
                        return httpx.Response(403, json={'error': 'not permitted'})
                    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
                        yield client

                async def scenario():
                    async with self.client() as client:
                        task = asyncio.create_task(self.submit(client, 'custom:fixture', key, outcome))
                        try:
                            self.assertTrue(await asyncio.to_thread(attempted.wait, 4))
                            health = await client.get('/health')
                            self.assertEqual(health.status_code, 200)
                            self.assertFalse(timed_out.is_set(), 'health waited for the failure transaction')
                        finally:
                            released.set()
                            if writer is not None:
                                await asyncio.to_thread(writer.join)
                            conn.close()
                        failed = await task
                        self.assertEqual(failed.status_code, 502, failed.text)
                        if outcome == 'unknown':
                            self.assertEqual(failed.json()['detail']['code'], 'image_submit_ambiguous')
                        replay = await self.submit(client, 'custom:fixture', key, outcome)
                        self.assertEqual(replay.status_code, 410 if key else 409, replay.text)

                original = image_generation._mark_image_failure
                def observe(*args, **kwargs):
                    attempted.set()
                    return original(*args, **kwargs)
                with patch('angemedia_gateway.providers.custom.provider_client', provider_client), \
                        patch.object(image_generation, '_mark_image_failure', observe):
                    asyncio.run(scenario())
                with boundary.db_transaction() as db:
                    jobs = db.execute('SELECT status FROM jobs WHERE prompt=?', (outcome,)).fetchall()
                self.assertEqual([row['status'] for row in jobs], ['failed'])
                self.assertEqual(self.calls, ['POST'])


    def test_live_custom_config_read_does_not_block_the_loop(self):
        from angemedia_gateway.services import media_service
        entered, release = threading.Event(), threading.Event()
        fetch = media_service.get_custom_provider

        def slow_read(provider_id, *, include_secret):
            if include_secret:
                entered.set()
                if not release.wait(2):
                    raise TimeoutError('live lookup blocked health')
            return fetch(provider_id, include_secret=include_secret)

        async def run():
            async with self.client() as client:
                task = asyncio.create_task(self.submit(client, 'custom:fixture', None, 'live config'))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                    self.assertEqual((await client.get('/health')).status_code, 200)
                finally:
                    release.set()
                response = await task
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.calls, ['fixture'])

        with patch.object(media_service, 'get_custom_provider', slow_read):
            asyncio.run(run())

    def test_admission_rolls_back_if_running_transition_fails(self):
        with boundary.db_transaction(immediate=True) as db:
            db.execute("""CREATE TRIGGER fail_running BEFORE UPDATE OF status ON jobs
                WHEN NEW.status='running' BEGIN SELECT RAISE(ABORT,'test rollback'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            asyncio.run(self._single_submit())
        with boundary.db_transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)
        self.assertFalse(self.calls)

    async def _single_submit(self):
        async with self.client() as client:
            return await self.submit(client, 'kolors', None, 'transaction rollback')


    def test_custom_default_changed_after_acceptance_cannot_change_the_submission(self):
        from angemedia_gateway.services import media_service
        lookup = media_service.get_custom_provider
        def edit_before_dispatch(provider_id, *, include_secret):
            if include_secret:
                upsert_custom_provider(dict(id=provider_id, base_url='https://fixture.invalid/v1',
                                            default_model='different-model'))
            return lookup(provider_id, include_secret=include_secret)

        async def run():
            async with self.client() as client:
                def submit(body):
                    return client.post('/v1/images/generations', json=body,
                                       headers={'Authorization':'Bearer fixture-gateway-key'})
                body = dict(model='custom:fixture', prompt='paint a tree', response_format='b64_json')
                drifted = await submit(body)
                self.assertEqual(drifted.status_code, 400, drifted.text)
                self.assertFalse(self.calls)
                with boundary.db_transaction() as db:
                    row = db.execute("SELECT error_code,retryable,gateway_stage FROM jobs WHERE status='failed'").fetchone()
                self.assertEqual(tuple(row), ('invalid_image_request', 0, 'validation'))
                explicit = await submit({**body, 'provider_model':'chosen-model'})
                self.assertEqual(explicit.status_code, 200, explicit.text)
                self.assertEqual(explicit.json()['model'], 'chosen-model')
                self.assertEqual(self.sent_models, ['chosen-model'])

        with patch.object(media_service, 'get_custom_provider', edit_before_dispatch):
            asyncio.run(run())

    def test_queued_default_change_also_records_a_local_non_retryable_failure(self):
        from angemedia_gateway.queue.messages import JobStageMessage
        from angemedia_gateway.schemas import ImageRequest
        from angemedia_gateway.services.image_job_admission import ImageJobAdmissionService
        from angemedia_gateway.services.image_job_worker import ImageJobWorker

        accepted = ImageJobAdmissionService().submit(ImageRequest(model="custom:fixture", prompt="queued drift"))
        upsert_custom_provider(dict(id='fixture', base_url='https://fixture.invalid/v1', default_model='different'))
        dispatch_id = accepted.dispatch['id']
        message = JobStageMessage(job_id=accepted.job['id'], stage='image_generate', attempt=1,
                                  dispatch_id=dispatch_id, trace_id=dispatch_id)
        ImageJobWorker().handle(message, accepted.job)
        with boundary.db_transaction() as db:
            row = db.execute('SELECT status,error_code,retryable,gateway_stage FROM jobs WHERE id=?',
                             (accepted.job['id'],)).fetchone()
        self.assertEqual(tuple(row), ('failed', 'invalid_image_request', 0, 'validation'))
        self.assertFalse(self.calls)
