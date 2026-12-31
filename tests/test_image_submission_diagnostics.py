"""Real public and queued submission boundaries with an offline HTTP transport."""
from contextlib import asynccontextmanager, closing
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from assistant_run_support import RunFixture
from image_fixture_support import PNG
from angemedia_gateway import config as C, media
from angemedia_gateway.db.connection import db_connect
from angemedia_gateway.repositories.jobs import get_job
from angemedia_gateway.repositories.provider_runtime_config import update_provider_runtime_config
from angemedia_gateway.schemas import ImageRequest
from angemedia_gateway.services.image_job_admission import ImageJobAdmissionService
from angemedia_gateway.services.job_admission import JobAdmissionService
from angemedia_gateway.services.image_job_worker import ImageJobWorker
from angemedia_gateway.services.job_stage_registry import JobStageRegistry
from angemedia_gateway.services.worker_runtime import WorkerRuntime
from angemedia_gateway.services.job_control import regeneration_control
from angemedia_gateway.queue.messages import JobStageMessage
from angemedia_gateway.server import app

PRIVATE = 'not-for-diagnostics'
SIGNED = 'https://media.invalid/private/path?signature=' + PRIVATE


def cases():
    for status, receipt, state, kind, category, retry in [
        (400, False, 'rejected','validation','invalid_request',False),
        (422, False, 'rejected','validation','invalid_request',False),
        (400, True, 'unknown','validation','ambiguous_submit',False),
        (429, True, 'unknown','rate_limit','ambiguous_submit',False),
        (429, False, 'rejected','rate_limit','provider_rate_limited',True),
        (401, False, 'rejected','auth','auth_failed',False),
        (402, False, 'unknown','upstream','ambiguous_submit',False),
        (503, False, 'unknown','upstream','ambiguous_submit',False),
        (504, False, 'unknown','upstream','ambiguous_submit',False),
    ]:
        body = {'message': SIGNED}
        if receipt:
            body['data'] = PRIVATE
        yield str(status) + str(receipt), httpx.Response(status, json=body), {'state':state,'kind':kind,'http_status':status}, category,retry
    for name, cls, state, kind, category, retry in [
        ('read_timeout',httpx.ReadTimeout,'unknown','timeout','ambiguous_submit',False),
        ('write_timeout',httpx.WriteTimeout,'unknown','timeout','ambiguous_submit',False),
        ('connect_timeout',httpx.ConnectTimeout,'rejected','timeout','connection_timeout',True),
        ('pool_timeout',httpx.PoolTimeout,'rejected','timeout','connection_timeout',True),
        ('connect_error',httpx.ConnectError,'rejected','network','connection_failed',True),
    ]:
        yield name, cls(SIGNED), {'state':state,'kind':kind,'transport':name}, category,retry
    yield 'malformed', httpx.Response(200, json={'unknown':PRIVATE}), {'state':'accepted','kind':'protocol','http_status':200}, 'provider_response',False
    yield 'oversized', httpx.Response(400, content=b'x'*65537), {'state':'unknown','kind':'validation','http_status':400}, 'ambiguous_submit',False


class ImageSubmissionDiagnosticTest(RunFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.temp/'output').mkdir()
        (self.temp/'uploads').mkdir()
        self.enterContext(patch.multiple(C, OUTPUT_DIR=self.temp/'output', UPLOAD_DIR=self.temp/'uploads',
            STATE_DIR=self.temp, SILICONFLOW_API_KEY='synthetic-fixture-key', GATEWAY_API_KEY='test-gateway',
            PUBLIC_BASE_URL='http://testserver'))
        update_provider_runtime_config('siliconflow',enabled=True)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.calls = []
        @asynccontextmanager
        async def upstream(**kwargs):
            def reply(request):
                self.calls.append(request.method)
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return self.outcome
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                yield client
        self.enterContext(patch('angemedia_gateway.providers.image.siliconflow.provider_client',upstream))
        def remote():
            def reply(request):
                self.calls.append(request.method)
                return httpx.Response(200, content=self.media_response, headers={'content-type':'image/png'})
            return httpx.AsyncClient(transport=httpx.MockTransport(reply))
        self.enterContext(patch.object(media, '_remote_media_http_client',remote))

    def submit(self,mode,name):
        req = ImageRequest(prompt='A teacup in a library '+name,model='kolors',size='1024x1024',response_format='url')
        if mode == 'public':
            headers = {'Authorization':'Bearer test-gateway','Idempotency-Key':'test-'+name}
            endpoint = '/v1/images/generations'
            response = self.client.post(endpoint,headers=headers,json=req.model_dump(exclude_none=True))
            reply = response.json()
            replay = self.client.post(endpoint,headers=headers,json=req.model_dump(exclude_none=True))
            if response.status_code == 200:
                self.assertEqual(replay.json(),reply)
                return reply['job_id'],None
            self.assertEqual(response.status_code,502,reply)
            self.assertEqual(replay.status_code,410,replay.text)
            return replay.json()['detail']['job_id'],reply['detail']
        entry = JobAdmissionService().admit(**ImageJobAdmissionService().prepare(req).arguments()).dispatch
        message = JobStageMessage(job_id=entry['job_id'],stage='image_generate',attempt=1,dispatch_id=entry['id'],trace_id=entry['id']).to_dict()
        runtime = WorkerRuntime(registry=JobStageRegistry({'image_generate':ImageJobWorker().handle}),runtime_refresher=lambda:None)
        runtime.handle(message)
        runtime.handle(message)
        return entry['job_id'],None

    def check_failure(self,mode,name,outcome,facts,category,retry):
        self.calls.clear()
        self.outcome = outcome
        job_id, response = self.submit(mode,name)
        job = get_job(job_id)
        with closing(db_connect()) as conn:
            table,payload = ('job_events','payload_json') if mode=='public' else ('job_attempts','detail_json')
            rows = [json.loads(r[0]) for r in conn.execute(f'SELECT {payload} FROM {table} WHERE job_id=? AND {payload} IS NOT NULL',(job_id,))]
            self.assertEqual(conn.execute('SELECT count(*) FROM assets WHERE job_id=?',(job_id,)).fetchone()[0],0)
        if response is not None:
            self.assertEqual(response.get('submission'),facts)
            self.assertEqual((response['error_category'],response['retryable']), (category,retry))
        self.assertIn(facts,[v.get('submission') for v in rows])
        # The same bounded facts survive re-opening the actual authenticated detail page.
        path = '/v1/admin/jobs/' + job_id
        if name == '400False':
            self.assertIn(self.client.get(path).status_code, (401,403))
        detail = self.client.get(path, **self.studio_credentials('alice'))
        self.assertEqual(detail.status_code,200,detail.text)
        view = detail.json()['data']
        field, items = ('payload', view['events']) if mode=='public' else ('detail', view['attempts'])
        self.assertIn(facts,[(item.get(field) or {}).get('submission') for item in items])
        self.assertNotIn(PRIVATE, detail.text)
        self.assertEqual((job['status'],job['error_category'],bool(job['retryable'])),('failed',category,retry))
        self.assertIsNone(job['provider_status'])
        self.assertFalse(regeneration_control(job)['enabled'])
        self.assertEqual(self.calls.count('POST'),1)
        for sentinel in [PRIVATE,'media.invalid/private','synthetic-fixture-key']:
            self.assertNotIn(sentinel,str((response,job,rows)))

    def test_submission_boundaries(self):
        for mode in ('queued','public'):
            for name,outcome,facts,category,retry in cases():
                with self.subTest(mode=mode,case=name):
                    self.check_failure(mode,name,outcome,facts,category,retry)
            self.outcome = httpx.Response(200,json={'images':[{'url':'https://93.184.216.34/test.png'}]})
            self.media_response = b'invalid-png'
            with self.subTest(mode=mode,case='delivery'):
                self.check_failure(mode,'delivery',self.outcome,{'state':'accepted','kind':'other','http_status':200},'image_delivery',False)
            with self.subTest(mode=mode,case='control'):
                self.calls.clear()
                self.media_response = PNG
                job_id,_ = self.submit(mode,'valid-control')
                self.assertEqual(get_job(job_id)['status'],'succeeded')
                self.assertEqual(self.calls,['POST','GET'])
