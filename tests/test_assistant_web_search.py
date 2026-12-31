"""Offline contracts: explicit web search, safe snippets and durable no-retry behavior."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs
from uuid import uuid4

import httpx

from assistant_run_support import RunFixture
from fastapi import FastAPI
from angemedia_gateway.db.connection import db_connect
from angemedia_gateway.routes import assistant_runs
from angemedia_gateway.assistant_execution import RunResult
from angemedia_gateway.assistant_execution import RunExecution
from angemedia_gateway.repositories.settings import set_config_many, set_config
from angemedia_gateway.services.assistant_business_executor import execute_business_tool
from angemedia_gateway.services.assistant_business_runner import BusinessAssistantRunner
from angemedia_gateway.services.assistant_run_service import AssistantRunService
from angemedia_gateway.services.assistant_run_supervisor import AssistantRunSupervisor
from angemedia_gateway.services import assistant_web_search_execution as web_execution
from angemedia_gateway.services.assistant_web_search import (
    MAX_BODY_BYTES, PublicSearchQueryError, WebSearchConfig, observation, search_config, search_public_web, validate_public_query,
)


PRIVATE_ASSIGNMENTS = (
    "排查登录，密码：ExampleOnly123",
    "查询任务ID：DEMO-123456 的进度",
    "密 碼　＝　ExampleOnly123",
    '设置项 "口令"：ExampleOnly123',
    "密钥 : ExampleOnly123",
    "任務　編號：DEMO-123456",
    "作业 ID＝DEMO-123456",
    "工單編號：DEMO-123456",
    "API key = ExampleOnly123",
    "パスワード：ExampleOnly123",
    "비밀번호: ExampleOnly123",
    "contraseña: ExampleOnly123",
)
NATURAL_ASSIGNMENTS = (
    "我的密码为 ExampleOnly123",
    "账号密码是ExampleOnly123",
    "任务ID是 DEMO-123456 的进度",
    "任務 ID 為　DEMO-123456",
    "口令 等于 ExampleOnly123",
    "my password is ExampleOnly123",
    "task id is DEMO-123456",
    '我的密码是 "fixture only words"',
    "密码为：ExampleOnly123",
    "密码为：\u1680ExampleOnly123",
    "my password equals fixtureonly",
    "我的密码是 ?ExampleOnly123",
    "密码：如何重置？ExampleOnly123",
)
PRIVATE_ASSIGNMENTS += NATURAL_ASSIGNMENTS
PUBLIC_QUESTIONS = ("怎样重置密码", "任务 ID 是什么", "如何用 API 密钥安全认证？", "パスワードをリセットする方法",
                    "비밀번호 변경 방법", "Cómo restablecer contraseña", "密码：如何重置？",
                    "密码：如何安全保存？", "密码是如何重置的？", "用户忘记密码怎么办？",
                    "任务 ID 是什么？", "密码是什么格式？", "密码是？", "What is a task ID?", "task ID is what?")


class Body(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def response(payload):
    return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Body(json.dumps(payload).encode()))


class SearchTransportTest(unittest.IsolatedAsyncioTestCase):
    def test_disabled_and_only_operator_configured_services(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(search_config())
        with patch.dict(os.environ, {"ANGE_WEB_SEARCH_BACKEND": "searxng", "ANGE_WEB_SEARCH_SEARXNG_URL": "http://searxng:8080"}, clear=True):
            self.assertEqual(search_config().endpoint, "http://searxng:8080/search")
        for url in ("https://name:password@example.com", "https://example.com/foo", "https://example.com?token=x", "file:///etc/passwd"):
            with patch.dict(os.environ, {"ANGE_WEB_SEARCH_BACKEND": "searxng", "ANGE_WEB_SEARCH_SEARXNG_URL": url}, clear=True):
                self.assertIsNone(search_config())
        with patch.dict(os.environ, {"ANGE_WEB_SEARCH_BACKEND": "brave"}, clear=True):
            self.assertIsNone(search_config())

    def test_public_query_rejects_private_input(self):
        self.assertEqual(validate_public_query("最新的 Python 图像处理库"), "最新的 Python 图像处理库")
        for query in ("api_key=private", "Bearer dummy", "https://server.local", "192.168.1.2 failure",
                      "job_id: sample", "log at ::1", "sample\nlog line", "admin@example.com",
                      "F:\\private\\file.txt", "a"*301, "0b7f7eaf-8120-4dfa-b77e-01379f09628f"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_public_query(query)

    async def test_multilingual_public_query_boundary_counts_http_calls(self):
        config = WebSearchConfig("searxng", "http://searxng:8080/search")
        calls = []
        def request(req):
            calls.append(parse_qs(req.content.decode())["q"][0])
            return response({"results": []})
        transport = httpx.MockTransport(request)
        for topic in ("设备192.168.1.2配置", "联系alice@example.org吧", "邮箱安歌@公司.中国。", "连接fd00::1失败", "地址：fd00::1",
                      "（localhost）测试", "主机printer.internal无响应", "路径：/home/demo",
                      "密钥api_key=demo", "日志中Bearer dummy", "地址：１９２．１６８．１．２"):
            with self.subTest(topic=topic):
                self.assertEqual((await search_public_web(config, topic, transport=transport))["status"], "query_blocked")
        self.assertEqual(calls, [])
        query = "Agnes 2.5 Flash 能画中文海报吗？"
        self.assertEqual((await search_public_web(config, query, transport=transport))["status"], "no_results")
        self.assertEqual(calls, [query])

    async def test_explicit_private_assignments_never_reach_either_search_transport(self):
        calls = []
        async def request(req):
            query = json.loads(req.content)["q"] if req.url.host == "api.search.brave.com" else parse_qs(req.content.decode())["q"][0]
            calls.append(query)
            return response({"web": {"results": []}} if req.url.host == "api.search.brave.com" else {"results": []})

        for config in (WebSearchConfig("searxng", "http://fixture.invalid/search"),
                       WebSearchConfig("brave", "https://api.search.brave.com/res/v1/web/search", "fixture-key")):
            with self.subTest(backend=config.backend):
                for query in PRIVATE_ASSIGNMENTS:
                    with self.subTest(query=query):
                        self.assertEqual((await search_public_web(config, query, transport=httpx.MockTransport(request)))["status"], "query_blocked")
                        with self.assertRaises(PublicSearchQueryError):
                            validate_public_query(query)
                self.assertEqual(calls, [])
                for query in PUBLIC_QUESTIONS:
                    self.assertEqual((await search_public_web(config, query, transport=httpx.MockTransport(request)))["status"], "no_results")
                self.assertEqual(calls, list(PUBLIC_QUESTIONS))
                calls.clear()

    async def test_searxng_returns_only_safe_snippets_and_never_fetches_links(self):
        seen = []
        async def request(req):
            seen.append(str(req.url))
            self.assertEqual(req.method, "POST")
            self.assertEqual(parse_qs(req.content.decode())["q"], ["Python image formats"])
            self.assertNotIn("authorization", req.headers)
            self.assertNotIn("x-subscription-token", req.headers)
            return response({"results": [
                {"url": "https://docs.python.org/3/", "title": "<b>Docs</b>", "content": "Public &amp; text"},
                {"url": "https://docs.python.org/3/", "title": "duplicate"},
                {"url": "http://127.0.0.1/private", "title": "private"},
                {"url": "https://example.com/?secret=do-not-return", "title": "signed"},
                {"url": "https://foo.local", "title": "local"},
                {"url": "https://user:pass@example.com/", "title": "credentials"},
                {"url": "javascript:alert(1)", "title": "unsupported"},
            ]})
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://unused-proxy:1"}):
            result = await search_public_web(WebSearchConfig("searxng", "http://searxng:8080/search"),
                "Python image formats", transport=httpx.MockTransport(request))
        self.assertEqual(seen, ["http://searxng:8080/search"])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["sources"], [{"title": "Docs", "url": "https://docs.python.org/3/", "snippet": "Public & text"}])
        self.assertFalse(result["full_pages_verified"])
        self.assertIsNotNone(result["fetched_at"])

    async def test_brave_uses_only_its_dedicated_secret_and_body(self):
        async def request(req):
            self.assertEqual(req.url.host, "api.search.brave.com")
            self.assertEqual(req.headers["X-Subscription-Token"], "test-only-key")
            self.assertNotIn("authorization", req.headers)
            self.assertEqual(json.loads(req.content)["q"], "public question")
            return response({"web": {"results": [{"url": "https://docs.python.org/3/", "title": "Docs", "description": "description"}]}})
        config = WebSearchConfig("brave", "https://api.search.brave.com/res/v1/web/search", "test-only-key")
        result = await search_public_web(config, "public question", transport=httpx.MockTransport(request))
        self.assertEqual(result["sources"][0]["snippet"], "description")
        self.assertNotIn("test-only-key", repr(config))
        self.assertEqual((await search_public_web(config, "test-only-key", transport=httpx.MockTransport(request)))["status"], "query_blocked")

    async def test_redirect_rate_limit_invalid_content_and_oversize_are_not_retried(self):
        config = WebSearchConfig("searxng", "http://searxng:8080/search")
        responses = [
            (httpx.Response(302, headers={"Location": "http://127.0.0.1/"}), "unavailable"),
            (httpx.Response(429), "rate_limited"),
            (httpx.Response(200, headers={"Content-Type": "text/html"}, stream=Body(b"<html>")), "invalid_response"),
            (httpx.Response(200, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"}, stream=Body(b"x")), "invalid_response"),
            (httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Body(b"x"*MAX_BODY_BYTES, b"y")), "invalid_response"),
        ]
        for reply, expected in responses:
            calls = []
            async def request(req):
                calls.append(str(req.url))
                return reply
            self.assertEqual((await search_public_web(config, "public question", transport=httpx.MockTransport(request)))["status"], expected)
            self.assertEqual(calls, [config.endpoint])

    async def test_total_timeout(self):
        async def slow(req):
            await asyncio.sleep(1)
        with patch("angemedia_gateway.services.assistant_web_search.SEARCH_TIMEOUT", 0.01):
            result = await search_public_web(WebSearchConfig("searxng", "http://searxng:8080/search"),
                "public question", transport=httpx.MockTransport(slow))
        self.assertEqual(result["status"], "timeout")


class SearchExecutionTest(RunFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        set_config_many({"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_MODEL": "fixture", "ANGE_LLM_BASE_URL": "http://127.0.0.1:1/v1"})
        self.mock_config = WebSearchConfig("searxng", "http://searxng:8080/search")
        self.mock_result = observation("ok", sources=[{"title": "Docs", "url": "https://docs.python.org/3/", "snippet": "Public"}], fetched_at="2026-12-27T00:00:00+00:00")

    def context(self, query=None):
        payload = {"message": "private context deliberately not sent"}
        if query is not None:
            payload["web_search_query"] = query
        run = self.repo.admit(self.session, uuid4().hex, payload).run
        return RunExecution(self.repo.claim(run["id"]), payload, run["deadline_ms"], self.repo)

    async def test_only_search_turn_exposes_native_empty_args_tool_and_no_local_tools(self):
        ctx = self.context("public question")
        engine = BusinessAssistantRunner(self.temp / "checkpoint.db")._engine(ctx)
        self.assertEqual(set(engine.tools), {"web_search"})
        denied = await execute_business_tool(ctx, "recent_logs", {})
        self.assertEqual(denied["code"], "unknown_tool")
        with patch("angemedia_gateway.services.assistant_web_search_execution.search_public_web", new_callable=AsyncMock) as mock:
            bad = await execute_business_tool(ctx, "web_search", {"query": "model-selected text"})
            self.assertEqual(bad["code"], "invalid_tool_arguments")
            mock.assert_not_awaited()

    async def test_no_search_consent_blocks_network_and_tool_exposure(self):
        ctx = self.context()
        engine = BusinessAssistantRunner(self.temp / "checkpoint.db")._engine(ctx)
        self.assertNotIn("web_search", engine.tools)
        with patch("angemedia_gateway.services.assistant_web_search_execution.search_public_web", new_callable=AsyncMock) as mock:
            result = await execute_business_tool(ctx, "web_search", {})
            self.assertEqual(result["data"]["status"], "query_blocked")
            mock.assert_not_awaited()

    async def test_retry_recovery_and_parallel_calls_do_not_search_twice(self):
        ctx = self.context("public question")
        with patch("angemedia_gateway.services.assistant_web_search_execution.search_config", return_value=self.mock_config), \
             patch("angemedia_gateway.services.assistant_web_search_execution.search_public_web", new=AsyncMock(return_value=self.mock_result)) as mock:
            results = await asyncio.gather(execute_business_tool(ctx, "web_search", {}), execute_business_tool(ctx, "web_search", {}))
            self.assertTrue(any(r["data"]["status"] == "ok" for r in results))
            result = await execute_business_tool(ctx, "web_search", {})
            self.assertEqual(result["data"], self.mock_result)
            mock.assert_awaited_once_with(self.mock_config, "public question")
            self.assertEqual(await ctx.web_search_observation(), self.mock_result)

    async def test_crash_after_reservation_cannot_reissue(self):
        ctx = self.context("public question")
        self.assertTrue(await ctx.reserve_web_search("public question"))
        self.repo.pause(ctx.lease)
        ctx = RunExecution(self.repo.claim(ctx.lease.run_id), ctx.input, ctx.deadline_ms, self.repo)
        with patch("angemedia_gateway.services.assistant_web_search_execution.search_config", return_value=self.mock_config), \
             patch("angemedia_gateway.services.assistant_web_search_execution.search_public_web", new_callable=AsyncMock) as mock:
            result = await execute_business_tool(ctx, "web_search", {})
            self.assertEqual(result["data"]["status"], "already_reserved")
            # Even if no final prose is written, the API must not claim a reserved
            # search did not occur (nor claim it was actually sent).
            self.repo.cancel(ctx.lease.run_id, access=self.access["alice"])
            saved = self.repo.snapshot(ctx.lease.run_id, access=self.access["alice"])["run"]
            self.assertEqual(saved["output"]["web_search"], observation("already_reserved"))
            mock.assert_not_awaited()

    async def test_private_admission_returns_fixed_422_before_any_run_is_created(self):
        async def no_external_runner(context):
            return RunResult(answer="offline fixture")
        service = AssistantRunService(self.repo, runner=no_external_runner)
        app = FastAPI()
        app.state.assistant_run_service = service
        app.include_router(assistant_runs.router)
        await service.start()
        try:
            async with httpx.AsyncClient(base_url="http://fixture.invalid", transport=httpx.ASGITransport(app=app),
                                         trust_env=False, **self.studio_credentials("alice")) as client:
                url = f"/v1/admin/assistant/conversations/{self.session}/runs"
                for query in PRIVATE_ASSIGNMENTS:
                    with self.subTest(query=query, boundary="shared"):
                        with self.assertRaises(PublicSearchQueryError):
                            web_execution.validate_query_for_admission(self.repo.db_path, query)
                    with self.subTest(query=query, boundary="http"):
                        result = await client.post(url, json={"request_key": uuid4().hex, "message": query, "web_search_query": query})
                        self.assertEqual(result.status_code, 422)
                        self.assertEqual(result.json(), {"detail": {"code": "invalid_public_search_query"}})
                with closing(db_connect()) as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM assistant_runs").fetchone()[0], 0)
                for question in ("怎样重置密码", "密码：如何重置？", "任务 ID 是什么"):
                    with self.subTest(question=question):
                        result = await client.post(url, json={"request_key": uuid4().hex, "message": question,
                                                             "web_search_query": question})
                        self.assertEqual(result.status_code, 202, result.text)
        finally:
            await service.aclose()

    async def test_legacy_admitted_private_query_is_blocked_on_tool_recovery(self):
        calls = []
        async def request(req):
            calls.append(parse_qs(req.content.decode())["q"][0])
            return response({"results": []})
        async def local(config, query):
            return await search_public_web(config, query, transport=httpx.MockTransport(request))

        for query in (*PRIVATE_ASSIGNMENTS[:2], *NATURAL_ASSIGNMENTS[:3]):
            with self.subTest(query=query):
                ctx = self.context(query)  # Emulate a run admitted by an older server.
                self.repo.pause(ctx.lease)
                ctx = RunExecution(self.repo.claim(ctx.lease.run_id), ctx.input, ctx.deadline_ms, self.repo)
                try:
                    with patch.object(web_execution, "search_config", return_value=self.mock_config), patch.object(web_execution, "search_public_web", new=local):
                        result = await execute_business_tool(ctx, "web_search", {})
                        self.assertEqual(result["data"]["status"], "query_blocked")
                        self.assertEqual(calls, [])
                        self.assertEqual((await execute_business_tool(ctx, "recent_logs", {}))["code"], "unknown_tool")
                finally:
                    self.repo.cancel(ctx.lease.run_id, access=self.access["alice"])

    async def test_recovered_private_search_scope_never_downgrades_to_local_or_model_tools(self):
        # Exercise the actual supervisor reload of the persisted input, with the
        # engine-construction boundary mocked so no external client can exist.
        set_config("SILICONFLOW_API_KEY", "fixture opaque value")
        for query in (PRIVATE_ASSIGNMENTS[0], NATURAL_ASSIGNMENTS[0], "fixture opaque value"):
            with self.subTest(query=query):
                ctx = self.context(query)
                self.repo.pause(ctx.lease)
                runner = BusinessAssistantRunner(self.temp / "checkpoint.db")
                supervisor = AssistantRunSupervisor(self.repo, runner)
                try:
                    with patch.object(runner, "_engine", side_effect=AssertionError("must not construct an engine")) as engine:
                        await supervisor.execute(ctx.lease.run_id)
                        engine.assert_not_called()
                    actual = self.repo.snapshot(ctx.lease.run_id, access=self.access["alice"])["run"]
                    self.assertEqual(actual["status"], "failed")
                    self.assertEqual(actual["output"]["error_code"], "invalid_public_search_query")
                    self.assertEqual((actual["model_calls"], actual["tool_calls"]), (0, 0))
                finally:
                    await supervisor.aclose()

    async def test_configured_secret_and_context_forgery_block_search(self):
        ctx = self.context("public question")
        set_config("SILICONFLOW_API_KEY", "public question")
        with patch("angemedia_gateway.services.assistant_web_search_execution.search_config", return_value=self.mock_config), \
             patch("angemedia_gateway.services.assistant_web_search_execution.search_public_web", new_callable=AsyncMock) as mock:
            result = await execute_business_tool(ctx, "web_search", {})
            self.assertEqual(result["data"]["status"], "query_blocked")
            self.assertEqual((await ctx.web_search_observation())["status"], "query_blocked")
            ctx.input["web_search_query"] = "forged changed query"
            result = await execute_business_tool(ctx, "web_search", {})
            self.assertEqual(result["data"]["status"], "query_blocked")
            mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
