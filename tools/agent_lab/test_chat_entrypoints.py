"""同一生产SDK内核驱动旧JSON/SSE、无ID任务检索及自然创作跟进。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from assistant_run_support import RunFixture
from engine_lab import Fixture
from fastapi import FastAPI
import httpx
from angemedia_gateway.repositories.jobs import create_job, update_job_status
from angemedia_gateway.repositories.assets import save_asset
from angemedia_gateway.repositories.settings import set_config_many
from angemedia_gateway.routes import assistant_compat, assistant_conversations, assistant_runs
from angemedia_gateway.services.assistant_lifecycle import assistant_lifespan


class ChatEntrypointsTest(RunFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = Fixture()
        self.job = create_job(kind='image', stage='image_generate', prompt='private creative preference', model='fixture')
        update_job_status(self.job['id'], status='failed', error_code='provider_timeout')
        self.asset = uuid4().hex
        save_asset(id=self.asset, filename='random.png', storage_area='output', relative_path='random.png',
                   url_path='/generated/random.png', media_type='image', source='generated', job_id=self.job['id'])
        set_config_many({'ANGE_ASSISTANT_ENABLED': 'true', 'ANGE_LLM_MODEL': 'protocol-fixture',
                        'ANGE_LLM_BASE_URL': f'http://127.0.0.1:{self.fixture.server.server_port}/v1/chat-entry'})
        self.mode = 'jobs'; self.observed = []; self.fixture.reply = self.reply
        self.app = FastAPI(lifespan=assistant_lifespan)
        for router in (assistant_compat.router, assistant_conversations.router, assistant_runs.router): self.app.include_router(router)
        self.lifecycle = assistant_lifespan(self.app); await self.lifecycle.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
                                       **self.studio_credentials("alice"))

    async def asyncTearDown(self):
        await self.client.aclose(); await self.lifecycle.__aexit__(None, None, None)
        await asyncio.to_thread(self.fixture.close)

    def reply(self, scenario, messages):
        self.observed.append(messages)
        if self.mode == 'creative': return {'role': 'assistant', 'content': '保留蓝色山间云雾，改成竖幅。'}, 'stop'
        tools = [message for message in messages if message['role'] == 'tool']
        def call(name, args):
            return {'role': 'assistant', 'content': None, 'tool_calls': [{'id': name, 'type': 'function',
                'function': {'name': name, 'arguments': json.dumps(args)}}]}, 'tool_calls'
        if self.mode == 'window':
            if not tools:
                return call('job_search', {'status': 'failed', 'time_field': 'completed_at', 'last_hours': 24, 'limit': 1})
            page = json.loads(tools[-1]['content'])['data']
            return {'role': 'assistant', 'content': f"结束时间已知的失败任务共 {page['matched_total']} 条，本页 {page['count']} 条。"}, 'stop'
        if not tools: return call('job_search', {'status': 'failed', 'limit': 1})
        last = json.loads(tools[-1]['content'])
        if len(tools) == 1: return call('job_safe_summary', {'job_id': last['data']['items'][0]['id']})
        if len(tools) == 2: return call('asset_search', {'job_id': last['data']['job_id']})
        return {'role': 'assistant', 'content': '关联作品：' + last['data']['items'][0]['id']}, 'stop'

    async def test_no_id_query_reaches_real_search_details_assets_and_terminal_replay_is_free(self):
        payload = {'message': '帮我找最近失败的任务，然后查关联作品', 'request_key': uuid4().hex, 'language': 'zh'}
        result = await self.client.post('/v1/assistant/chat', json=payload)
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json(); self.assertEqual(body['status'], 'succeeded', body)
        self.assertIn(self.asset, body['answer'])
        self.assertEqual((body['run']['model_calls'], body['run']['tool_calls']), (4, 3))
        self.assertEqual(json.loads(self.observed[0][-1]['content']), {'question': payload['message'], 'language': 'zh'})
        count = len(self.fixture.requests)
        replay = await self.client.post('/v1/assistant/chat/stream', json=payload)
        self.assertIn(self.asset, replay.text); self.assertIn('job_search', replay.text)
        self.assertEqual(len(self.fixture.requests), count)

    async def test_legacy_chat_replay_keeps_rejected_proposal_facts_separate_from_model_json(self):
        from contextlib import closing
        from angemedia_gateway.db.connection import db_connect
        from angemedia_gateway.repositories.provider_runtime_config import update_provider_runtime_config

        update_provider_runtime_config('agnes_image', enabled=True, api_key='fixture-local-image-key')
        model_text = '{"status":"success","message":"我会继续生成。"}'
        self.fixture.reply = lambda _, messages: (
            ({'role': 'assistant', 'content': model_text}, 'stop')
            if any(m['role'] == 'tool' for m in messages) else
            ({'role': 'assistant', 'content': None, 'tool_calls': [{
                'id': 'image-proposal', 'type': 'function', 'function': {
                    'name': 'propose_image', 'arguments': json.dumps({'request': {
                        'model': 'agnes-2-5', 'prompt': '风景明信片', 'output_format': 'png'}})}}]}, 'tool_calls')
        )

        def counts():
            with closing(db_connect()) as conn:
                return tuple(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                             for table in ('assistant_actions', 'jobs', 'job_dispatches', 'assets'))

        baseline = counts()
        payload = {'message': '帮我生成一张风景明信片。', 'request_key': uuid4().hex}
        response = await self.client.post('/v1/assistant/chat', json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        receipt = body['run']['output']['business_observation']
        self.assertEqual(body['status'], 'succeeded')  # Completed answer, not a successful draft.
        self.assertEqual(body['answer'], model_text)
        self.assertEqual(receipt['proposal_write_outcome'], 'rejected_without_commit')
        self.assertEqual(receipt['proposal_revision_count'], 0)
        self.assertFalse(receipt['answer_is_receipt'])
        self.assertEqual(body['message']['business_observation'], receipt)

        calls = len(self.fixture.requests)
        stream = await self.client.post('/v1/assistant/chat/stream', json=payload)
        self.assertEqual(stream.status_code, 200, stream.text)
        done = [json.loads(line[6:]) for frame in stream.text.split('\n\n')
                if frame.startswith('event: done\n') for line in frame.splitlines()
                if line.startswith('data: ')]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]['run']['id'], body['run']['id'])
        self.assertEqual(done[0]['message']['business_observation'], receipt)
        self.assertEqual(len(self.fixture.requests), calls)

        history = (await self.client.get(
            f"/v1/admin/assistant/conversations/{body['session_id']}")).json()['messages']
        published = next(m for m in history if m['id'] == body['message']['id'])
        self.assertEqual((published['content'],published['business_observation']), (model_text,receipt))
        self.assertEqual(counts(), baseline)

    async def test_chat_can_answer_failure_window_from_filtered_total_not_first_page(self):
        from datetime import datetime, timezone
        from angemedia_gateway.db.connection import db_transaction
        self.mode = 'window'
        now = datetime.now(timezone.utc).isoformat()
        # A legacy failure with unknown end time must not be guessed from its creation/update.
        with db_transaction() as conn:
            conn.execute('UPDATE jobs SET completed_at=NULL WHERE id=?', (self.job['id'],))
        for _ in range(2):
            create_job(kind='video', status='failed', completed_at=now)
        response = await self.client.post('/v1/assistant/chat', json={'message': '过去 24 小时有多少任务失败？'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('共 2 条，本页 1 条', response.json()['answer'])
        self.assertEqual(response.json()['run']['tool_calls'], 1)

    async def test_natural_creative_followups_keep_current_question_once_and_safe_history(self):
        self.mode = 'creative'
        first = await self.client.post('/v1/assistant/chat', json={'message': '蓝色山间云雾，保留自然光。'})
        self.assertEqual(first.status_code, 200, first.text)
        sid = first.json()['session_id']
        for path, question in [('/v1/assistant/chat', '换个比例'), ('/v1/assistant/chat/stream', '再自然一点')]:
            result = await self.client.post(path, json={'message': question, 'session_id': sid})
            self.assertEqual(result.status_code, 200, result.text)
            latest = self.observed[-1]
            self.assertEqual(latest[-1]['content'], question)
            self.assertIn('蓝色山间云雾', repr(latest[:-1]))
            self.assertNotIn(question, repr(latest[:-1]))
            self.assertNotIn('refused', result.text)
