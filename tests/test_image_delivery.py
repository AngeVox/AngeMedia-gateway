"""Image delivery must publish and register the actual result for one job."""
from __future__ import annotations

import base64
import io
from pathlib import Path
import tempfile
import os
import unittest
from contextlib import closing
from unittest.mock import patch

import httpx
from PIL import Image
from studio_test_client import TestClient
from angemedia_gateway import config as C, media
from angemedia_gateway.db.connection import db_connect
from angemedia_gateway.db.schema import init_db
from angemedia_gateway.runtime import PROVIDERS
from angemedia_gateway.queue.local_backend import LocalQueueBackend
from angemedia_gateway.queue.settings import QueueSettings
from angemedia_gateway.repositories.jobs import get_job
from angemedia_gateway.repositories.admin_auth import ensure_default_admin_user
from angemedia_gateway.services.job_dispatcher import JobDispatcher
from angemedia_gateway.server import app


def png(color):
    buffer = io.BytesIO()
    with Image.new("RGB",(4,4),color) as image:
        image.save(buffer,format="PNG")
    return buffer.getvalue()


class ImageDeliveryHttpTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        root = Path(self.root.name)
        paths = dict(DB_FILE=root/'gateway.db', OUTPUT_DIR=root/'out', UPLOAD_DIR=root/'uploads',
                     STATE_DIR=root/'state', PUBLIC_BASE_URL='http://testserver')
        for key in ("OUTPUT_DIR","UPLOAD_DIR","STATE_DIR"):
            paths[key].mkdir()
        config = patch.multiple(C, **paths)
        config.start()
        self.addCleanup(config.stop)
        init_db()
        with patch.dict(os.environ, {"ADMIN_USERNAME": "admin", "ADMIN_DEFAULT_PASSWORD": "offline-fixture-pass"}):
            ensure_default_admin_user()
        self.client = TestClient(app,raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        token = self.client.post('/v1/admin/login',json={'username':'admin','password':'offline-fixture-pass'})
        self.assertEqual(token.status_code,200)
        self.counter = 0

    def dispatch(self):
        settings=QueueSettings(enabled=True,backend='local',worker_concurrency=1)
        return JobDispatcher(queue_backend=LocalQueueBackend(settings=settings),batch_size=4,
            lease_seconds=30,max_attempts=2,retry_base_seconds=.1).dispatch_once()

    def generate(self, prompt, upstream_bytes, *, b64=False):
        url='https://offline.invalid/current.png'
        class Provider:
            async def generate(inner, req, target):
                self.counter+=1
                return {'data':[{'b64_json':base64.b64encode(upstream_bytes).decode()}] if b64 else [{'url':url}]}
        async def mock_get(*args,**kwargs):
            return httpx.Response(200,headers={'content-type':'image/png','content-length':str(len(upstream_bytes))},
                                  request=httpx.Request("GET",url),content=upstream_bytes),url
        with patch.dict(PROVIDERS,{'siliconflow':Provider()}),patch.object(media,'_send_public_get',mock_get):
            r=self.client.post('/v1/admin/jobs/images',json={'prompt':prompt,'model':'kolors'})
            self.assertEqual(r.status_code,202)
            self.dispatch()
            job=r.json()['job_id']
        with closing(db_connect()) as c:
            assets=[dict(r) for r in c.execute("SELECT * FROM assets WHERE job_id=?",(job,))]
        return get_job(job),assets

    def test_same_url_mutates_and_same_bytes_repeat_without_ownership_loss(self):
        red,blue=png('red'),png('blue')
        first, a = self.generate('first red',red)
        second,b = self.generate('second blue',blue)
        third,c = self.generate('third blue same bytes',blue,b64=True)
        self.assertEqual([job['status'] for job in (first,second,third)],['succeeded']*3)
        self.assertEqual([len(rows) for rows in (a,b,c)],[1,1,1])
        paths=[rows[0]['url_path'] for rows in (a,b,c)]
        self.assertEqual(len(set(paths)),3)
        for path,expected in zip(paths,(red,blue,blue)):
            response=self.client.get('/v1/admin/media/generated/'+path.rsplit('/',1)[-1])
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.content,expected)
        self.assertEqual(self.counter,3)

    def test_truncated_matching_length_does_not_succeed_or_register_in_both_formats(self):
        good=png('green')
        for bad in (good[:20], good[:-1]):
            for b64 in (False,True):
                job,assets=self.generate(f'broken {len(bad)} {b64}',bad,b64=b64)
                self.assertEqual(job['status'],'failed')
                self.assertEqual(assets,[])
                with closing(db_connect()) as conn:
                    self.assertFalse(conn.execute("SELECT 1 FROM generations WHERE job_id=? AND status='completed'",(job['id'],)).fetchone())

    def test_prepublication_content_proof_and_owner_guard(self):
        # Direct helper uses a separate output path; new scoped image is hidden until DB registration.
        from angemedia_gateway.services.image_delivery import image_storage_scope, prepare_image_delivery
        owned='e'*32
        with image_storage_scope(owned):
            item={'data':[{'b64_json':base64.b64encode(png('red')).decode()}]}
            import asyncio
            result=asyncio.run(media.localize_image_result(item,'siliconflow','fixture',force=True))
        path=result['data'][0]['local_path']
        self.assertEqual(self.client.get('/v1/admin/media/generated/'+Path(path).name).status_code,404)
        with self.assertRaises(RuntimeError):
            with prepare_image_delivery(result,job_id='d'*32,require_local=True):
                self.fail('wrong owner was allowed')
        with prepare_image_delivery(result,job_id=owned,require_local=True) as proof:
            self.assertEqual(proof.job_id,owned)
            self.assertGreater(proof.size,0)

    def test_scoped_and_private_paths_cannot_be_read_through_aliases_or_references(self):
        from fastapi.testclient import TestClient as GatewayClient
        from angemedia_gateway.services.image_delivery import image_storage_scope, prepare_image_delivery
        from angemedia_gateway.reference_images import local_asset_to_data_url
        from angemedia_gateway.media_url_policy import generated_url_local_path
        import asyncio
        with image_storage_scope('a'*32):
            hidden = asyncio.run(media.localize_image_result(
                {'data':[{'b64_json':base64.b64encode(png('red')).decode()}]},'siliconflow','fixture',force=True))
        name = Path(hidden['data'][0]['local_path']).name
        private = C.OUTPUT_DIR/'.tmp'
        private.mkdir(exist_ok=True)
        (private/'staged.png').write_bytes(png('red'))
        (private/'staged.part').write_bytes(png('red'))
        (C.OUTPUT_DIR/'pending.copying').write_bytes(png('red'))
        (C.OUTPUT_DIR/'samefs_fixture.test').write_bytes(b'private probe')
        legacy = C.OUTPUT_DIR/'Legacy.PNG'
        legacy.write_bytes(png('blue'))
        variants = (name, name.upper(), '%49'+name.upper()[1:], name+'.',
                    '.tmp/staged.png', '.TMP/staged.png', '%2etmp/staged.png',
                    '.tmp/staged.part', 'pending.copying', 'PENDING.COPYING', 'samefs_fixture.test')
        if os.name == 'nt':
            import ctypes
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(C.OUTPUT_DIR / name), buffer, len(buffer))
            if 0 < length < len(buffer) and Path(buffer.value).name != name:
                variants += (Path(buffer.value).name,)
        for filename in (name.upper(), '.tmp/staged.png'):
            with self.assertRaises(RuntimeError):
                with prepare_image_delivery({'data':[{'local_path':str(C.OUTPUT_DIR / filename)}]},
                                            job_id='b'*32,require_local=True):
                    self.fail("private alias was registerable")
        with patch.object(C,'GATEWAY_API_KEY','fixture-image-visibility-key'):
            gateway = GatewayClient(app,raise_server_exceptions=False)
            auth = {"Authorization":"Bearer fixture-image-visibility-key"}
            for path in variants:
                with self.subTest(path=path):
                    external = "/generated/"+path
                    self.assertIn(gateway.get(external,headers=auth).status_code,(400,404))
                    self.assertIn(gateway.head(external,headers=auth).status_code,(400,404))
                    self.assertIn(self.client.get('/v1/admin/media/generated/'+path).status_code,(400,404))
                    self.assertIsNone(local_asset_to_data_url(external))
                    self.assertEqual(generated_url_local_path(external),"")
            self.assertEqual(gateway.get('/generated/Legacy.PNG',headers=auth).content,png('blue'))
            self.assertEqual(gateway.head('/generated/Legacy.PNG',headers=auth).status_code,200)
            self.assertEqual(gateway.get('/generated/Legacy.PNG',headers=auth|{'Range':'bytes=0-7'}).status_code,206)
            self.assertIsNotNone(local_asset_to_data_url('/generated/Legacy.PNG'))
            if os.name == 'nt':
                self.assertEqual(gateway.get('/generated/legacy.png',headers=auth).content,png('blue'))
            job,assets=self.generate('registered blue',png('blue'))
            visible = assets[0]['url_path']
            self.assertEqual(job['status'],'succeeded')
            self.assertEqual(gateway.get(visible,headers=auth).content,png('blue'))
            self.assertEqual(gateway.head(visible,headers=auth).status_code,200)
            self.assertEqual(gateway.get(visible,headers=auth|{'Range':'bytes=0-7'}).status_code,206)
            self.assertIsNotNone(local_asset_to_data_url(visible))
            gateway.close()

    def test_partial_and_empty_result_do_not_succeed(self):
        class Provider:
            async def generate(inner, req, target):
                image = {'b64_json':base64.b64encode(png('red')).decode()}
                return {'data':[] if req.prompt == 'empty' else [image, {}]}
        with patch.dict(PROVIDERS,{'siliconflow':Provider()}):
            for prompt in ('empty','partial'):
                response = self.client.post('/v1/admin/jobs/images',json={'prompt':prompt,'model':'kolors'})
                job_id = response.json()['job_id']
                self.dispatch()
                self.assertEqual(get_job(job_id)['status'], 'failed')
                with closing(db_connect()) as conn:
                    self.assertFalse(conn.execute('SELECT 1 FROM assets WHERE job_id=?',(job_id,)).fetchone())

    def test_proof_rejects_mutation_and_registered_readback_checks_bytes(self):
        from angemedia_gateway.services.image_delivery import prepare_image_delivery
        job,assets=self.generate('readback',png('red'))
        self.assertEqual(job['status'],'succeeded')
        asset=assets[0]
        path=C.OUTPUT_DIR / asset["relative_path"]
        result={"data":[{"url":asset["url_path"],"local_path":str(path)}]}
        with prepare_image_delivery(result,job_id=job['id'],require_local=True) as proof:
            # Same inode, same length; a path-exists assertion is not a proof.
            with path.open('r+b') as stream:
                stream.seek(-1, 2); stream.write(b"\x00")
                stream.flush()
            with self.assertRaises(RuntimeError):
                proof.require_current(path,job_id=job['id'])
        read=self.client.get('/v1/admin/media/generated/'+path.name)
        self.assertEqual(read.status_code,404)
        from angemedia_gateway.reference_images import local_asset_to_data_url
        self.assertIsNone(local_asset_to_data_url('/generated/'+path.name))

    def test_retention_keeps_owned_gallery_and_b64_api_needs_no_local_asset(self):
        from angemedia_gateway.repositories.jobs import cleanup_jobs
        job,assets=self.generate('retained',png('red'))
        path=assets[0]['relative_path']
        cleanup_jobs(job_ids=[job['id']])
        self.assertEqual(self.client.get('/v1/admin/media/generated/'+path).status_code,200)
        class Provider:
            async def generate(inner, req, target):
                return {'data':[{'b64_json':base64.b64encode(png('blue')).decode()}]}
        with patch.dict(PROVIDERS,{'siliconflow':Provider()}):
            result=self.client.post('/v1/images/generations',json={'prompt':'b64 only','model':'kolors','response_format':'b64_json'})
        self.assertEqual(result.status_code,200)
        self.assertEqual(base64.b64decode(result.json()['data'][0]['b64_json']), png('blue'))
        with closing(db_connect()) as conn:
            self.assertFalse(conn.execute('SELECT 1 FROM assets WHERE job_id=?',(result.json()['job_id'],)).fetchone())

    def test_decode_budget_blocks_overlarge_canvas_before_load(self):
        from angemedia_gateway.image_validation import validate_image_bytes
        with patch('angemedia_gateway.image_validation.MAX_IMAGE_PIXELS',3):
            with self.assertRaises(RuntimeError):
                validate_image_bytes(png('red'),max_bytes=1000)
        animated = io.BytesIO()
        with Image.new("RGB",(2,2),"red") as a, Image.new("RGB",(2,2),"blue") as b:
            a.save(animated,format="GIF",save_all=True,append_images=[b],duration=100,loop=0)
        self.assertEqual(validate_image_bytes(animated.getvalue(),max_bytes=1000),".gif")
        with patch('angemedia_gateway.image_validation.MAX_IMAGE_FRAMES',1):
            with self.assertRaises(RuntimeError):
                validate_image_bytes(animated.getvalue(),max_bytes=1000)


if __name__=="__main__":
    unittest.main()
