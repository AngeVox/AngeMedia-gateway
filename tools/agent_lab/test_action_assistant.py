"""生产原生工具闭环：模型只能提案，人类HTTP确认后进入真实worker与资产流水线。"""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from assistant_action_worker_support import ActionWorkerFixture
from engine_lab import Fixture
from fastapi import FastAPI
import httpx
from angemedia_gateway.db.connection import db_connect
from angemedia_gateway.repositories.assets import list_assets
from angemedia_gateway.repositories.settings import set_config_many, upsert_custom_provider
from angemedia_gateway.repositories.provider_runtime_config import update_provider_runtime_config
from angemedia_gateway.providers.catalog.snapshot import current_snapshot, activate_local_snapshot
from unittest.mock import patch
from angemedia_gateway import config as C
from angemedia_gateway.routes import assistant_runs, assistant_actions
from angemedia_gateway.services.assistant_lifecycle import assistant_lifespan
from angemedia_gateway.services.assistant_action_tools import action_tools

BASE = '/v1/admin/assistant'


class ActionAssistantTest(ActionWorkerFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = Fixture(); self.mode = 'image'; self.fixture.reply = self.reply
        set_config_many({'ANGE_LLM_MODEL': 'protocol-fixture', 'ANGE_LLM_API_KEY': 'action-model-credential',
                         'ANGE_LLM_BASE_URL': f'http://127.0.0.1:{self.fixture.server.server_port}/v1/actions'})
        self.app = FastAPI(lifespan=assistant_lifespan)
        self.app.include_router(assistant_runs.router); self.app.include_router(assistant_actions.router)
        self.lifecycle = assistant_lifespan(self.app); await self.lifecycle.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                        **self.studio_credentials("alice"))

    async def asyncTearDown(self):
        await self.client.aclose(); await self.lifecycle.__aexit__(None, None, None)
        await asyncio.to_thread(self.fixture.close)

    def reply(self, scenario, messages):
        tools = [message for message in messages if message['role'] == 'tool']
        def call(name, args, call_id):
            return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': call_id, 'type': 'function',
                'function': {'name': name, 'arguments': json.dumps(args)}}]}, 'tool_calls'
        if not tools:
            if self.mode == 'anonymous': return call('propose_image', {'request': {'prompt': '蓝色山谷', 'model': 'custom:anonymous-native'}}, 'native-anonymous')
            if self.mode == 'default': return call('propose_image', {'request': {'prompt': '蓝色山谷'}}, 'native-default')
            if self.mode in {'revise', 'revise-model'}: return call('media_action_list', {}, 'list-current-proposals')
            if self.mode == 'forged': return call('confirm_action', {'confirmed': True}, 'forged-confirmation')
            if self.mode == 'video': return call('propose_video', {'request': {'prompt': '山谷推进', 'model': 'agnes-video-v2.5', 'seconds': '6'}}, 'native-video')
            return call('propose_image', {'request': {'prompt': '蓝色山谷', 'model': 'kolors'}}, 'native-image')
        if self.mode in {'revise', 'revise-model'} and len(tools) == 1:
            result = json.loads(tools[-1]['content'])
            proposal = result['data']['items'][0]
            return call('revise_media_proposal', {'action_id': proposal['id'], 'version': proposal['version'],
                'changes': {'model': 'openai-flare'} if self.mode == 'revise-model' else {'size': '1024x2048'}}, 'native-revise')
        return {'role': 'assistant', 'content': '提案已准备，请核对卡片。尚未生成媒体。'}, 'stop'

    async def submit(self, key=None, *, selection=None, language=None, message='帮我生成蓝色山谷，之后可以修改构图'):
        selection_input = {} if selection is None else {'model_selection': selection}
        response = await self.client.post(f'{BASE}/conversations/{self.session}/runs', json={
            'request_key': key or uuid4().hex, 'message': message, **({'language': language} if language else {}), **selection_input})
        self.assertIn(response.status_code, (200, 202), response.text)
        run_id = response.json()['run']['id']
        async def wait():
            while True:
                run = (await self.client.get(f'{BASE}/runs/{run_id}')).json()['run']
                if run['status'] not in {'queued', 'running', 'paused'}: return run
                await asyncio.sleep(0.01)
        return await asyncio.wait_for(wait(), 15)

    async def test_damaged_catalog_does_not_disable_unbound_chat_or_allow_proposals(self):
        from angemedia_gateway.providers.catalog.snapshot import select_existing_snapshot

        original = current_snapshot(path=self.repo.db_path)
        damaged = activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Kolors alternate"}}',
                                          expected_digest=original.digest, expected_generation=original.generation,
                                          path=self.repo.db_path)
        with closing(db_connect()) as conn:
            # Simulate disk damage in this test's disposable SQLite file, not an update API.
            conn.execute("DROP TRIGGER catalog_snapshot_immutable")
            conn.execute("UPDATE catalog_snapshots SET models=? WHERE digest=?", (b'damaged', damaged.digest))
        self.fixture.reply = lambda *_: ({"role": "assistant", "content": "Hello!"}, "stop")
        chat = await self.submit(message="Hello!")
        self.assertEqual((chat['status'], chat['answer']), ('succeeded', 'Hello!'))
        description = next(t['function']['description'] for t in self.fixture.requests[-1]['body']['tools']
                           if t['function']['name'] == 'propose_image')
        self.assertIn("model catalog is unavailable", description)

        self.fixture.reply = self.reply  # An attempted creation still must fail closed.
        rejected = await self.submit()
        self.assertEqual(rejected['output']['business_observation']['proposal_revision_count'], 0)
        self.assertEqual(rejected['output']['business_observation']['proposal_write_outcome'], 'rejected_without_commit')
        self.assertEqual(self.counts(), (0, 0, 0))
        explicit = await self.client.post(f'{BASE}/conversations/{self.session}/runs', json={
            'request_key': uuid4().hex, 'message': 'Create an image',
            'model_selection': {'catalog_id': 'kolors', 'catalog_digest': damaged.digest}})
        self.assertEqual(explicit.status_code, 409, explicit.text)
        self.assertEqual(explicit.json()['detail']['code'], 'model_selection_catalog_changed')
        self.assertEqual((await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()['total'], 0)

        select_existing_snapshot(original.digest, expected_digest=damaged.digest,
                                 expected_generation=damaged.generation, path=self.repo.db_path)
        restored = await self.submit()
        self.assertEqual(restored['output']['business_observation']['proposal_revision_count'], 1)
        self.assertEqual(self.counts(), (0, 0, 0))

    async def test_native_proposal_revision_human_confirmation_and_worker_asset(self):
        key = uuid4().hex; run = await self.submit(key)
        self.assertEqual(run['status'], 'succeeded', run); self.assertEqual(self.counts(), (0, 0, 0))
        system = self.fixture.requests[0]['body']['messages'][0]['content']
        self.assertIn('not an execution log', system)
        self.assertIn('Distinguish your answer finishing from the media task finishing', system)
        original_calls = len(self.fixture.requests)
        await self.submit(key); self.assertEqual(len(self.fixture.requests), original_calls)
        self.mode = 'revise'; revised = await self.submit()
        self.assertEqual(revised['status'], 'succeeded', revised)
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(page['total'], 1); action = page['items'][0]
        self.assertEqual(action['version'], 2); self.assertEqual(action['review']['request']['size'], '1024x2048')
        self.assertEqual(self.counts(), (0, 0, 0))
        response = await self.client.post(f'{BASE}/actions/{action["id"]}/confirm', headers={'X-AngeMedia-Action-CSRF': page['csrf_token']},
            json={'version': 2, 'binding_digest': action['binding_digest'], 'acknowledgements': action['review']['required_acknowledgements']})
        self.assertEqual(response.status_code, 202, response.text); job_id = response.json()['action']['job']['id']
        runtime = self.image_runtime()
        completed = await asyncio.to_thread(runtime.handle, self.message(job_id))
        self.assertEqual(completed['status'], 'succeeded')
        self.assertEqual(len(list_assets(job_id=job_id)), 1); self.assertEqual(self.counts(), (1, 1, 1))
        schemas = json.dumps(self.fixture.requests[0]['body']['tools'])
        for field in ('"runtime"', '"username"', '"csrf_token"', '"confirm_action"'): self.assertNotIn(field, schemas)
        with closing(db_connect()) as conn:
            self.assertNotIn(page['csrf_token'], repr(conn.execute('SELECT payload_json FROM assistant_run_events').fetchall()))

    async def test_model_prose_and_committed_proposal_receipts_are_independent(self):
        from angemedia_gateway.routes import assistant_conversations
        self.app.include_router(assistant_conversations.router)
        claim = '已生成并保存到作品库。已清理任务。'
        self.fixture.reply = lambda *_: ({'role': 'assistant', 'content': claim}, 'stop')
        run = await self.submit()
        empty = run['output']['business_observation']
        self.assertEqual(run['answer'], claim)
        self.assertEqual((run['status'], self.counts()), ('succeeded', (0, 0, 0)))
        self.assertEqual((empty['answer_is_receipt'], empty['cleanup'], empty['proposal_revision_count']),
                         (False, 'not_available', 0))
        self.fixture.reply = self.reply
        first = await self.submit()
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        action = page['items'][0]
        receipt = first['output']['business_observation']
        self.assertEqual(receipt['proposal_revisions'], [{'action_id': action['id'], 'version': 1}])
        self.mode = 'revise'
        revised = await self.submit()
        self.assertEqual(revised['output']['business_observation']['proposal_revisions'],
                         [{'action_id': action['id'], 'version': 2}])
        history = (await self.client.get(f'{BASE}/conversations/{self.session}')).json()['messages']
        published = {m['id']: m for m in history if m['role'] == 'assistant'}
        for item in (run, first, revised):
            self.assertEqual(published[item['assistant_message_id']]['business_observation'],
                             item['output']['business_observation'])
        self.assertEqual(self.counts(), (0, 0, 0))

    async def test_bound_image_retry_stops_at_repeated_field_and_allows_real_correction(self):
        # Model protocol fixture, real Studio admission/run/action API. No provider generation.
        choice = {'catalog_id': 'kolors', 'catalog_digest': current_snapshot(path=self.repo.db_path).digest}
        for correct in (False, True):
            before = len(self.fixture.requests)
            def reply(_, messages):
                attempts = [m for m in messages if m['role'] == 'tool']
                if attempts and (len(attempts) >= 2 or json.loads(attempts[-1]['content']).get('status') == 'done'):
                    return {'role': 'assistant', 'content': '请查看方案卡片。'}, 'stop'
                request = {'prompt': '一幅蓝色山谷海报', 'model': 'kolors'}
                if not attempts or not correct:
                    request['provider_model'] = 'Kwai-Kolors/Kolors'
                if attempts:
                    request['size'] = '1024x1024'  # An unrelated tweak cannot fix a routing conflict.
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': f'choice-{len(attempts)}', 'type': 'function', 'function': {
                        'name': 'propose_image', 'arguments': json.dumps({'request': request})}}]}, 'tool_calls'
            self.fixture.reply = reply
            with self.subTest(correct=correct):
                run = await self.submit(selection=choice)
                self.assertEqual(run['status'], 'succeeded', run)
                actual = self.fixture.requests[before:]
                self.assertEqual(len(actual), 3 if correct else 2)
                errors = [json.loads(m['content'])['code'] for m in actual[1]['body']['messages'] if m['role']=='tool']
                self.assertEqual(errors, ['invalid_builtin_image_use_model_only'])
                self.assertEqual(run['tool_calls'], 2 if correct else 1)
                self.assertEqual(run['output']['business_observation']['proposal_revision_count'], int(correct))
                if not correct:
                    self.assertIn('停止', run['answer'])
                page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
                self.assertEqual(page['total'], int(correct))
                self.assertEqual(self.counts(), (0, 0, 0))

    async def test_auto_image_field_rejection_uses_resolved_route_and_allows_correction(self):
        # Real run + proposal endpoints, only a synthetic provider credential and model protocol.
        from angemedia_gateway.assistant_action_contract import IMAGE_OPERATION_FIELD_ERROR
        for provider in current_snapshot(path=self.repo.db_path).catalog.providers_by_id:
            update_provider_runtime_config(provider, enabled=provider == 'agnes_image')
        update_provider_runtime_config('agnes_image', api_key='fixture-agnes-route-wire')
        for correct in (False, True):
            start = len(self.fixture.requests)
            received = []
            def reply(_, messages):
                tools = [m for m in messages if m['role'] == 'tool']
                if tools:
                    received.append(json.loads(tools[-1]['content']))
                    if received[-1].get('status') == 'done' or len(tools) >= 4:
                        return {'role': 'assistant', 'content': '这轮已结束。'}, 'stop'
                req = {'prompt': 'A sailboat with no lettering, variation ' + str(len(tools)),
                       'model': 'agnes-2-5' if tools else 'agnes-image-2.5-flash', 'size': '1024x768'}
                if not tools or not correct:
                    req['output_format'] = 'png'
                return {'role': 'assistant', 'content': None, 'tool_calls': [{
                    'id': f'format-{len(tools)}', 'type': 'function', 'function': {
                        'name': 'propose_image', 'arguments': json.dumps({'request': req})}}]}, 'tool_calls'
            self.fixture.reply = reply
            with self.subTest(correct=correct):
                run = await self.submit(language='en', message='Create a postcard with a sailboat and no lettering.')
                self.assertEqual(run['status'], 'succeeded', run)
                self.assertEqual(received[0]['code'], IMAGE_OPERATION_FIELD_ERROR)
                self.assertEqual(received[0]['detail'], {'model_id':'agnes-2-5','operation':'text_to_image',
                    'field':'output_format','reason':'unsupported'})
                attempts = len(self.fixture.requests) - start
                self.assertEqual(attempts, 3 if correct else 2)
                self.assertEqual(run['tool_calls'], 2 if correct else 1)
                self.assertEqual(run['output']['business_observation']['proposal_revision_count'], int(correct))
                if not correct:
                    self.assertIn("Choose a model", run['answer'])
                self.assertEqual(self.counts(), (0,0,0))

    async def test_retry_message_uses_turn_language_and_preserves_existing_card(self):
        # A committed draft in the same run is not undone by later rejected settings.
        for language, message in (("en", "蓝色山谷"), (None, "A blue valley")):
            with self.subTest(language=language):
                def reply(_, messages):
                    seen = sum(m['role'] == 'tool' for m in messages)
                    req = {'prompt': 'A blue valley', 'model': 'kolors'}
                    if seen:
                        req['n'] = 0
                    return {'role': 'assistant', 'content': None, 'tool_calls': [{
                        'id': f'lang-{seen}', 'type': 'function', 'function': {
                            'name': 'propose_image', 'arguments': json.dumps({'request': req})}}]}, 'tool_calls'
                self.fixture.reply = reply
                run = await self.submit(language=language, message=message)
                self.assertEqual(run['status'], 'succeeded', run)
                self.assertIn("This attempt didn't save a new proposal", run['answer'])
                obs = run['output']['business_observation']
                self.assertEqual((run['tool_calls'], obs['proposal_revision_count'], self.counts()), (2, 1, (0, 0, 0)))
                self.assertEqual(obs['proposal_write_outcome'], 'rejected_after_commit')

    async def test_bad_proposal_arguments_and_later_valid_revision_are_not_one_failure(self):
        recover = False
        def reply(_scenario, messages):
            results = [m for m in messages if m['role'] == 'tool']
            if not results or (recover and len(results) == 1):
                args = {'request': {'prompt': '蓝色山谷', 'model': 'kolors'}}
                if not results:
                    args['request']['n'] = 0
                return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'try-' + str(len(results)), 'type': 'function',
                        'function': {'name': 'propose_image', 'arguments': json.dumps(args)}}]}, 'tool_calls'
            return {'role': 'assistant', 'content': '方案已经准备好了。'}, 'stop'
        self.fixture.reply = reply
        first = await self.submit()
        self.assertEqual(first['output']['business_observation']['proposal_write_outcome'], 'rejected_without_commit')
        recover = True
        corrected = await self.submit()
        receipt = corrected['output']['business_observation']
        self.assertEqual(receipt['proposal_revision_count'], 1)
        self.assertNotIn('proposal_write_outcome', receipt)
        self.assertEqual(self.counts(), (0, 0, 0))

    async def test_revision_tool_reports_registered_image_without_revealing_locator(self):
        from PIL import Image
        filename = 'original-private-plate.png'
        Image.new('RGB', (32, 32), 'blue').save(self.uploads / filename)
        from angemedia_gateway.services.assistant_action_service import AssistantActionService
        update_provider_runtime_config('openai_image', enabled=True, api_key='fixture-edit-key')
        original = self.propose(service=AssistantActionService(db_path=self.repo.db_path), request={'prompt': '蓝色山谷', 'model': 'openai-flare',
                                'operation': 'edit', 'image': '/uploads/' + filename})
        self.mode = 'revise'
        run = await self.submit()
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        revised = page['items'][0]
        self.assertEqual((page['total'], revised['id'], revised['version'], self.counts()),
                         (1, original['id'], 2, (0, 0, 0)))
        self.assertEqual(len(revised['review']['references']), 1)
        tool_messages = [m for m in self.fixture.requests[-1]['body']['messages'] if m['role'] == 'tool']
        self.assertEqual(len(tool_messages), 2)
        summaries = [json.loads(tool_messages[0]['content'])['data']['items'][0],
                     json.loads(tool_messages[1]['content'])['data']['action']]
        for card, version in zip(summaries, (1, 2)):
            self.assertEqual(card['version'], version)
            self.assertEqual(card.get('reference_summary'), {'scope': 'reviewed_revision',
                             'unique_count': 1, 'by_field': {'image': 1}})
        self.assertNotIn(filename, str(tool_messages))
        self.assertNotIn(revised['review']['references'][0]['sha256'], str(tool_messages))

    async def test_modern_video_native_tool_does_not_insert_legacy_defaults(self):
        self.mode = 'video'; run = await self.submit(); self.assertEqual(run['status'], 'succeeded', run)
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(page['total'], 1, page); self.assertEqual(page['items'][0]['review']['request']['seconds'], '6')
        self.assertNotIn('frame_rate', page['items'][0]['review']['request'])
        self.assertEqual(self.counts(), (0, 0, 0))
        action = page['items'][0]
        response = await self.client.post(f'{BASE}/actions/{action["id"]}/confirm',
            headers={'X-AngeMedia-Action-CSRF': page['csrf_token']}, json={'version': action['version'],
            'binding_digest': action['binding_digest'], 'acknowledgements': action['review']['required_acknowledgements']})
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()['action']['job']['id']; runtime = self.video_runtime()
        for expected in ('scheduled', 'scheduled', 'succeeded'):
            result = await asyncio.to_thread(runtime.handle, self.message(job_id))
            self.assertEqual(result['status'], expected, result)
        self.assertEqual(self.poll_models, ['agnes-video-v2.5', 'agnes-video-v2.5'])
        self.assertEqual(len(list_assets(job_id=job_id)), 1)

    async def test_catalog_proposal_recovers_from_redundant_upstream_model(self):
        from angemedia_gateway.assistant_action_contract import BUILTIN_IMAGE_MODEL_ONLY

        selected = {'catalog_id': 'agnes-2-5', 'catalog_digest': current_snapshot(path=self.repo.db_path).digest}
        upstream = 'agnes-image-2.5-flash'
        observed = []

        def reply(_scenario, messages):
            results = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
            # A normal creative request needs only the prompt when the UI already
            # supplied a choice. A stale client can correct itself unambiguously.
            if not results or (len(results) == 1 and results[0].get('code') == BUILTIN_IMAGE_MODEL_ONLY):
                args = {'prompt': '蓝色山谷'}
                if not results:
                    args.update(model=selected['catalog_id'], provider_model=upstream)
                observed.append(results)
                return {'role': 'assistant', 'content': None, 'tool_calls': [{'type': 'function',
                        'id': 'catalog-' + str(len(results)), 'function': {'name': 'propose_image',
                        'arguments': json.dumps({'request': args})}}]}, 'tool_calls'
            return {'role': 'assistant', 'content': '请核对提案。'}, 'stop'

        self.fixture.reply = reply
        run = await self.submit(selection=selected)
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(observed, [[], [{'status': 'error', 'tool': 'propose_image', 'code': BUILTIN_IMAGE_MODEL_ONLY}]])
        self.assertEqual((run['status'], page['total'], self.counts()), ('succeeded', 1, (0, 0, 0)))
        card = page['items'][0]
        self.assertEqual((card['version'], card['catalog_digest']), (1, selected['catalog_digest']))
        self.assertEqual([(r['provider'], r['model']) for r in card['review']['routes']], [('agnes_image', upstream)])

    async def test_structured_model_selection_rejects_wrong_route_and_replays_exact_input(self):
        snapshot = current_snapshot(path=self.repo.db_path)
        def choice(name, digest=snapshot.digest):
            return {'catalog_id': name, 'catalog_digest': digest}
        rejected = await self.submit(selection=choice('openai-flare'))  # Model claims ready despite the wrong route.
        self.assertIn('提案已准备', rejected['answer'])
        self.assertEqual(rejected['output']['business_observation'].get('proposal_write_outcome'), 'rejected_without_commit')
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(page['total'], 0)
        key = uuid4().hex
        run = await self.submit(key, selection=choice('kolors'))
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(page['total'], 1)
        a = page['items'][0]
        self.assertNotIn('proposal_write_outcome', run['output']['business_observation'])
        self.assertEqual(a['catalog_digest'], snapshot.digest)
        self.assertEqual(a['review']['routes'][0]['model'], 'Kwai-Kolors/Kolors')
        b = activate_local_snapshot(b'{"schema_version":1,"models":{"kolors":"Selected label B"}}',
            expected_digest=snapshot.digest, expected_generation=snapshot.generation, path=self.repo.db_path)
        count = len(self.fixture.requests)
        self.assertEqual((await self.submit(key, selection=choice('kolors')))['id'], run['id'])
        endpoint=f'{BASE}/conversations/{self.session}/runs'
        payload={'message': '帮我生成蓝色山谷，之后可以修改构图', 'model_selection': choice('kolors')}
        stale=await self.client.post(endpoint,json={**payload,'request_key':uuid4().hex})
        self.assertEqual(stale.status_code,409); self.assertEqual(stale.json()['detail']['code'],'model_selection_catalog_changed')
        changed=await self.client.post(endpoint,json={**payload,'request_key':key,'model_selection':choice('openai-flare',b.digest)})
        self.assertEqual(changed.status_code,409); self.assertEqual(changed.json()['detail']['code'],'request_conflict')
        self.assertEqual(len(self.fixture.requests),count); self.assertEqual(self.counts(),(0,0,0))

    async def test_model_revision_preserves_route_without_new_structured_selection(self):
        await self.submit()
        page=(await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        original=page['items'][0]
        self.mode='revise-model'
        await self.submit()
        page=(await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual(page['items'][0]['version'],1)
        self.assertEqual(page['items'][0]['review']['routes'],original['review']['routes'])
        snapshot=current_snapshot(path=self.repo.db_path)
        await self.submit(selection={'catalog_id':'openai-flare','catalog_digest':snapshot.digest})
        page=(await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        revised=page['items'][0]
        self.assertEqual(revised['id'],original['id']); self.assertEqual(revised['version'],2)
        self.assertEqual(revised['review']['routes'][0]['model'],'gpt-image-2.5-flare')
        self.assertEqual(self.counts(),(0,0,0))

    def test_schema_has_four_actions_but_no_model_confirmation_tool(self):
        tools = action_tools()
        self.assertEqual(len(tools), 4)
        for tool in tools: self.assertNotIn('runtime', tool.tool_call_schema.model_fields)
        self.assertTrue(next(tool for tool in tools if tool.name == 'media_action_list').metadata['read_only'])
        self.assertFalse(next(tool for tool in tools if tool.name == 'propose_image').metadata['read_only'])

        from langchain_core.utils.function_calling import convert_to_openai_tool
        for catalog in (False, True):
            image = next(t for t in action_tools(builtin_image=catalog) if t.name == 'propose_image')
            wire = convert_to_openai_tool(image)['function']['parameters']
            self.assertNotIn('"runtime"', json.dumps(wire))
            self.assertEqual('"provider_model"' in json.dumps(wire), not catalog)

    async def test_native_anonymous_proposal_keeps_human_csrf_cost_and_worker_boundary(self):
        upsert_custom_provider({'id':'anonymous-native','base_url':'https://anonymous.invalid/v1','default_model':'native-image','enabled':True})
        self.mode='anonymous';key=uuid4().hex
        run=await self.submit(key);self.assertEqual(run['status'],'succeeded',run)
        original_calls=len(self.fixture.requests)
        await self.submit(key);self.assertEqual(len(self.fixture.requests),original_calls)
        page=(await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json();action=page['items'][0]
        self.assertTrue(action['review']['allowed']);self.assertEqual(self.counts(),(0,0,0))
        body={'version':action['version'],'binding_digest':action['binding_digest'],
              'acknowledgements':action['review']['required_acknowledgements']}
        denied=await self.client.post(f'{BASE}/actions/{action["id"]}/confirm',json=body)
        self.assertNotIn(denied.status_code,(200,202));self.assertEqual(self.counts(),(0,0,0))
        headers={'X-AngeMedia-Action-CSRF':page['csrf_token']}
        denied=await self.client.post(f'{BASE}/actions/{action["id"]}/confirm',headers=headers,json={**body,'acknowledgements':[]})
        self.assertNotIn(denied.status_code,(200,202));self.assertEqual(self.counts(),(0,0,0))
        accepted=await self.client.post(f'{BASE}/actions/{action["id"]}/confirm',headers=headers,json=body)
        self.assertEqual(accepted.status_code,202,accepted.text);job_id=accepted.json()['action']['job']['id']
        async def anonymous(request,provider):
            self.assertFalse(provider.get('api_key'));self.assertEqual(request.provider_model,'native-image')
            return self.image_result()
        runtime=self.image_runtime(custom_generate=anonymous);message=self.message(job_id)
        self.assertEqual((await asyncio.to_thread(runtime.handle,message))['status'],'succeeded')
        self.assertEqual((await asyncio.to_thread(runtime.handle,message))['status'],'duplicate')
        self.assertEqual(len(list_assets(job_id=job_id)),1)

    async def test_automatic_catalog_choice_when_public_default_chain_has_no_local_provider(self):
        from angemedia_gateway.providers.catalog.snapshot import get_catalog
        from angemedia_gateway.services.assistant_image_options import available_image_models, implicit_image_model, describe_available_image_models
        for provider in get_catalog().providers:
            if "image" in provider.media_types and provider.status != "reserved":
                update_provider_runtime_config(provider.id, enabled=provider.id == "agnes_image",
                                               api_key="fixture-agn-auto-key" if provider.id == "agnes_image" else "")
        models = tuple(available_image_models())
        self.assertEqual({model.provider for model in models}, {"agnes_image"})
        self.assertEqual(implicit_image_model(models).id, "agnes-2-5")
        description = describe_available_image_models()
        self.assertIn("agnes-2-5", description)
        self.assertNotIn("kolors", description)
        self.assertNotIn("output_format", description)
        self.assertNotIn("fixture-agn-auto-key", description)
        # A nonexpert asks for a card without providing any routing fields.
        self.mode = "default"
        run = await self.submit()
        page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
        self.assertEqual((run["status"], page["total"], self.counts()), ("succeeded", 1, (0, 0, 0)))
        self.assertEqual(page["items"][0]["review"]["routes"][0]["model"], "agnes-image-2.5-flash")

    async def test_automatic_and_explicit_image_wire_guide_ordinary_requests_without_hidden_fields(self):
        from angemedia_gateway.providers.catalog.snapshot import get_catalog
        for provider in get_catalog().providers:
            if "image" in provider.media_types and provider.status != "reserved":
                update_provider_runtime_config(provider.id, enabled=provider.id == "agnes_image",
                                               api_key="wire-fixture-key" if provider.id == "agnes_image" else "")
        set_config_many({"ANGE_ASSISTANT_ALLOW_PAID": "false"})
        choice = {"catalog_id": "agnes-2-5", "catalog_digest": current_snapshot(path=self.repo.db_path).digest}
        cases = (
            (None, "画一张咖啡馆开业海报，留白且不要文字。", "咖啡馆开业海报，留白，无文字", "2K", "3:4"),
            (choice, "画一张帆船明信片，不要字。", "海边白帆船明信片，不含字样", "1024x768", "4:3"),
        )
        for selection, message, prompt, size, ratio in cases:
            with self.subTest(message=message):
                def reply(_, messages):
                    tool_data = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
                    if tool_data:
                        return {"role": "assistant", "content": "已保存方案草稿，当前不能提交。"}, "stop"
                    wire = next(item["function"]["parameters"] for item in self.fixture.requests[-1]["body"]["tools"]
                                if item["function"]["name"] == "propose_image")
                    visible = json.dumps(wire)
                    request = {"prompt": prompt, "model": "agnes-2-5", "size": size, "aspect_ratio": ratio, "n": 1}
                    # A model following its actual advertised schema won't invent
                    # any of these optional controls. On the old schema this mock
                    # repeats the real user's observed bad parameter combinations.
                    for key, value in (("negative_prompt", "文字"), ("output_format", "png"), ("watermark", False)):
                        if f'"{key}"' in visible:
                            request[key] = value
                    return {"role": "assistant", "content": None, "tool_calls": [{"id": uuid4().hex, "type": "function",
                             "function": {"name": "propose_image", "arguments": json.dumps({"request": request})}}]}, "tool_calls"
                self.fixture.reply = reply
                run = await self.submit(selection=selection, message=message)
                self.assertEqual(run["output"]["business_observation"]["proposal_revision_count"], 1)
                self.assertEqual(run["tool_calls"], 1)
                page = (await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json()
                card = next(item["review"] for item in page["items"] if item["review"]["request"]["prompt"] == prompt)
                self.assertEqual(card["routes"][0]["model"], "agnes-image-2.5-flash")
                self.assertFalse(card["allowed"])
                self.assertNotIn("negative_prompt", card["request"])
                self.assertEqual(self.counts(), (0, 0, 0))

    async def test_native_default_proposal_omits_missing_key_fallback_before_confirmation(self):
        update_provider_runtime_config('modelscope',enabled=True,api_key='fixture-native-modelscope')
        update_provider_runtime_config('siliconflow',enabled=True,api_key='')
        self.mode='default'
        with patch.object(C,'SILICONFLOW_API_KEY',''):
            run=await self.submit();self.assertEqual(run['status'],'succeeded',run)
        page=(await self.client.get(f'{BASE}/conversations/{self.session}/actions')).json();action=page['items'][0]
        self.assertTrue(action['review']['allowed']);self.assertTrue(all(r['provider']=='modelscope' for r in action['review']['routes']))
        self.assertEqual(self.counts(),(0,0,0))


if __name__ == '__main__': unittest.main()
