"""Public image dispatch and replay: real HTTP routes, fake upstream HTTP only."""
import base64
from contextlib import asynccontextmanager, ExitStack
import io
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
os.environ.setdefault('ADMIN_DEFAULT_PASSWORD','fixture-password')

from angemedia_gateway import config as C, media
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.server import app
from angemedia_gateway.repositories.gateway_keys import create_gateway_api_key
from angemedia_gateway.db.connection import db_transaction
from angemedia_gateway.repositories.jobs import delete_job_records


class PublicImageBoundaryTest(unittest.TestCase):
    def setUp(self):
        super().setUp()
        tmp = self.enterContext(TemporaryDirectory())
        d = Path(tmp)
        (d/'output').mkdir()
        (d/'uploads').mkdir()
        self.enterContext(patch.multiple(C, DB_FILE=d/'test.db', OUTPUT_DIR=d/'output',
            UPLOAD_DIR=d/'uploads', STATE_DIR=d, SILICONFLOW_API_KEY='fixture-image-key',
            MODELSCOPE_API_KEY='fixture-ms-key', GATEWAY_API_KEY='fixture-gateway-key',
            POLL_INTERVAL=0, PUBLIC_BASE_URL='http://testserver'))
        init_db()
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.calls = []
        output = io.BytesIO()
        Image.new('RGB', (2,2), 'blue').save(output,format='PNG')
        self.png = output.getvalue()

    def fake_http(self, first):
        @asynccontextmanager
        async def provider_client(**kwargs):
            provider = kwargs['provider_id']
            def transport(request):
                self.calls.append((provider, request.method))
                if provider == 'siliconflow':
                    if isinstance(first, Exception):
                        raise first
                    return first
                if request.method == 'POST':
                    return httpx.Response(200,json={'task_id':'fixture-task'})
                return httpx.Response(200,json={'task_status':'SUCCEED','output_images':['https://output.invalid/second.png']})
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                yield client
        stack=ExitStack()
        for module in ('siliconflow','modelscope'):
            stack.enter_context(patch('angemedia_gateway.providers.image.'+module+'.provider_client',provider_client))
        return stack

    def image(self, *, prompt='blue square', key=None, model=None, auth='fixture-gateway-key'):
        headers={'Authorization':'Bearer '+auth}
        if key is not None:
            headers['Idempotency-Key']=key
        return self.client.post('/v1/images/generations',headers=headers,
            json={'prompt':prompt,'response_format':'b64_json',**({'model':model} if model else {})})

    def test_unknown_or_delivered_image_failure_cannot_dispatch_second_provider(self):
        good=httpx.Response(200,json={'images':[{'url':'https://output.invalid/first.png'}]})
        cases=[(httpx.ReadTimeout('fixture after send'),'image_submit_ambiguous'),
               (httpx.Response(503),'image_submit_ambiguous'),
               (httpx.Response(429,json={'task_id':'contradictory-receipt'}),'image_submit_ambiguous'),
               (httpx.Response(200,content=b'bad JSON'),'image_provider_result_unresolved'),
               (good,'image_delivery_failed')]
        async def retrieval_failure(*a,**k):
            raise OSError('fixture')
        for i,(fixture,code) in enumerate(cases):
            with self.subTest(code=code):
                self.calls.clear()
                with self.fake_http(fixture),patch.object(media,'fetch_public_remote_media',retrieval_failure):
                    response=self.image(prompt='sample '+str(i))
                self.assertEqual(response.status_code,502,response.text)
                self.assertEqual(response.json()['detail']['code'],code)
                self.assertFalse(response.json()['detail']['retryable'])
                self.assertEqual(self.calls,[('siliconflow','POST')])

    def test_explicit_rejection_retains_default_fallback(self):
        async def retrieve(*a,**k):
            return self.png,'image/png','https://output.invalid/second.png'
        with self.fake_http(httpx.Response(429,json={'error':'fixture-rejected'})),patch.object(media,'fetch_public_remote_media',retrieve):
            result=self.image()
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.calls,[('siliconflow','POST'),('modelscope','POST'),('modelscope','GET')])

    def test_replay_scope_and_cleanup_preserve_original_intent(self):
        reply=httpx.Response(200,json={'images':[{'url':'https://output.invalid/first.png'}]})
        async def retrieve(*a,**k):
            return self.png,'image/png','https://output.invalid/first.png'
        with self.fake_http(reply),patch.object(media,'fetch_public_remote_media',retrieve):
            first=self.image(key='key-one',model='kolors')
            repeated=self.image(key='key-one',model='kolors')
            mismatch=self.image(key='key-one',model='kolors',prompt='new intent')
            other=self.image(key='key-one',model='kolors',auth=create_gateway_api_key(name='fixture')['key'])
            self.assertEqual(first.status_code,200,first.text)
            self.assertEqual(repeated.json(),first.json())
            self.assertEqual(base64.b64decode(first.json()['data'][0]['b64_json']),self.png)
            self.assertEqual(mismatch.status_code,409)
            self.assertEqual(other.status_code,200,other.text)
            self.assertNotEqual(first.json()['job_id'],other.json()['job_id'])
            with db_transaction(immediate=True) as conn:
                delete_job_records(conn,[first.json()['job_id']])
            self.assertEqual(self.image(key='key-one',model='kolors').status_code,410)
        self.assertEqual(self.calls,[('siliconflow','POST')]*2)
