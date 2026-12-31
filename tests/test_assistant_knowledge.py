"""Published, bilingual knowledge and catalog projections, without network calls."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_run_support import RunFixture
from angemedia_gateway.assistant_execution import RunExecution
from angemedia_gateway.assistant_sanitizer import runtime_payload
from angemedia_gateway.providers.catalog.api import model_api_response
from angemedia_gateway.providers.catalog.loader import load_provider_catalog
from angemedia_gateway.repositories.settings import set_config_many
from angemedia_gateway.services.assistant_business_executor import execute_business_tool
from angemedia_gateway.services.assistant_chat_service import _format_answer, _format_tool_answer
from angemedia_gateway.services.assistant_knowledge_base import search_assistant_knowledge
from angemedia_gateway.services.assistant_tool_planner import plan_assistant_tools, select_chat_skill
from angemedia_gateway.services.assistant_tools import _catalog_model_capabilities, project_assistant_tool_result


class KnowledgeRetrievalTest(unittest.TestCase):
    def test_natural_chinese_and_english_questions_find_the_relevant_public_section(self):
        cases = [
            ("这个应用是谁开发的啊", "angemedia_faq", "安歌"),
            ("你是什么模型？", "angemedia_faq", "配置的模型名称"),
            ("知识库里面都记录了些什么呢？", "angemedia_faq", "公开常见问题"),
            ("skill文件夹里面的markdown记录了东西", "angemedia_faq", "独立 Agent Skill"),
            ("有哪些模型，每个模型擅长做什么", "angemedia_faq", "图生图"),
            ("为什么生成超时会不会重复扣费", "job_timeout", "服务商"),
            ("Who created AngeMedia?", "angemedia_faq", "AngeVox"),
            ("What model are you using?", "angemedia_faq", "request alias"),
            ("What is in the knowledge base and Skill?", "angemedia_faq", "arbitrary files"),
            ("ModelScope slow poll", "modelscope_slow_poll", "same task"),
        ]
        for question, source, term in cases:
            with self.subTest(question=question):
                hits = search_assistant_knowledge(question, limit=1)
                self.assertTrue(hits)
                self.assertEqual(hits[0]["source"], source)
                self.assertIn(term, hits[0]["summary"])
                self.assertTrue(hits[0]["title"])

    def test_creative_workflows_return_the_matching_passage_not_incidental_diagnostics(self):
        cases = [
            ("活动海报要留白放标题和日期", "poster_layout", "文字区"),
            ("同一个角色换衣服就变脸怎么办？", "character_design", "保持"),
            ("How do I animate a still photo?", "shot_design", "first frame"),
            ("Replace the background but keep the product label", "image_editing", "original subject"),
            ("啥是蒙版，跟原图有什么区别？", "image_editing", "蒙版指示范围"),
        ]
        for query, source, excerpt in cases:
            with self.subTest(query=query):
                hit = search_assistant_knowledge(query, limit=1)[0]
                self.assertEqual(hit["source"], source)
                self.assertIn(excerpt, hit["summary"])
        self.assertEqual(search_assistant_knowledge("微积分学不会怎么办？"), [])

    def test_no_result_is_not_a_capability_claim(self):
        for question in ("天气怎么样", "What is tomorrow's weather in Tokyo?"):
            with self.subTest(question=question):
                self.assertEqual(search_assistant_knowledge(question), [])
        self.assertIn("不代表", _format_answer("天气怎么样", [], "zh"))
        self.assertIn("does not establish", _format_answer("weather", [], "en"))

    def test_only_explicit_public_pages_are_read_and_results_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "angemedia_faq.md").write_text("# FAQ\n\n## Public knowledge\n\npublic sentence", encoding="utf-8")
            (root / "private_log.md").write_text("# Private\n\nprivate unique password", encoding="utf-8")
            (root / "provider_5xx.md").write_bytes(b"huge unique secret" + b"x" * (130 * 1024))
            (root / "job_timeout.md").write_bytes(b"\xff\xff")
            with patch("angemedia_gateway.services.assistant_knowledge_base.KB_ROOT", root):
                self.assertIn("public sentence", search_assistant_knowledge("public knowledge")[0]["summary"])
                self.assertEqual(search_assistant_knowledge("private unique password"), [])
                self.assertEqual(search_assistant_knowledge("huge unique secret"), [])
        hits = search_assistant_knowledge("模型", limit=999)
        self.assertLessEqual(len(hits), 4)
        self.assertTrue(all(len(item["summary"]) <= 900 for item in hits))

    def test_chinese_poster_recommends_a_catalog_choice_not_account_access(self):
        for question in ("中文海报", "给新品做一张带中文标题的海报，该用哪个模型？", "Which model for a Chinese poster?"):
            with self.subTest(question=question):
                top = search_assistant_knowledge(question, limit=1)[0]
                self.assertIn("qwen", top["summary"].lower())
                self.assertEqual(top["source"], "model_capability_mismatch")

    def test_identity_fallback_only_uses_public_kb_tool(self):
        question = "你是什么模型？"
        skill = select_chat_skill(question)
        self.assertEqual(skill.id, "angemedia_faq")
        self.assertEqual(plan_assistant_tools(question, skill), [("local_knowledge_base", {"query": question, "limit": 4})])
        result = {"tool": "local_knowledge_base", "data": {"assistant_identity": {"configured_model_alias": "fixture-alias"}}}
        answer = _format_tool_answer(question, search_assistant_knowledge(question), "zh", [result])
        self.assertIn("fixture-alias", answer)
        self.assertIn("不是对上游实际底层模型的验证", answer)


class CatalogKnowledgeTest(unittest.TestCase):
    def test_model_recommendations_use_the_current_catalog_and_respect_explicit_media(self):
        from angemedia_gateway.services.assistant_tools import _local_knowledge_base
        models = load_provider_catalog().models
        for query, media_type in [
            ("哪款模型适合做商品海报？", "image"),
            ("Which video models can animate a reference image?", "video"),
            ("图片和视频模型有哪些？", None),
        ]:
            with self.subTest(query=query):
                data, _ = _local_knowledge_base({"query": query})
                overview = data["catalog_overview"]
                expected = {m.id for m in models if m.selectable and (media_type is None or m.media_type == media_type)}
                self.assertEqual(overview["selectable_in_catalog"], len(expected))
                returned = {m["model_id"] for m in overview["models"]}
                self.assertTrue(returned)
                self.assertTrue(returned <= expected)
                if not overview["truncated"]:
                    self.assertEqual(returned, expected)
                self.assertFalse(overview["generation_verified"])
                self.assertFalse(overview["account_access_verified"])

    def test_uses_canonical_policy_and_video_contract_for_agnes_versions(self):
        models = load_provider_catalog().models
        for model in [item for item in models if item.provider == "agnes_video"]:
            with self.subTest(model=model.id):
                data, _ = _catalog_model_capabilities({"model": model.id})
                expected = model_api_response(model)
                self.assertEqual(data["video_contract"], expected["video_contract"])
                self.assertEqual(data["policy"], expected["policy"])
                self.assertFalse(data["account_access_verified"])
                self.assertFalse(data["generation_verified"])
                for operation, spec in expected["operations"].items():
                    self.assertEqual(data["operations"][operation]["supported"], spec["supported"])
                    self.assertEqual([r["max_total"] for r in data["operations"][operation]["refs"]],
                                     [r["max_total"] for r in spec["refs"]])
        legacy, _ = _catalog_model_capabilities({"model": "agnes-video-v2.0"})
        self.assertEqual(legacy["policy"]["reviewed_lifecycle"], "legacy_unverified")
        self.assertIsNone(legacy["video_contract"])
        self.assertNotEqual(legacy["policy"]["lifecycle"], "retired")

    def test_local_fallback_explains_model_review_and_catalog_limits(self):
        legacy = project_assistant_tool_result("catalog_model_capabilities",
            _catalog_model_capabilities({"model": "agnes-video-v2.0"}))
        answer = _format_tool_answer("旧视频模型", [], "zh", [legacy])
        self.assertIn("当前是否可用未验证", answer)
        self.assertIn("不代表当前账号已获得权限", answer)
        flash = project_assistant_tool_result("catalog_model_capabilities",
            _catalog_model_capabilities({"model": "agnes-video-2.5-flash"}))
        profile = flash["data"]["video_contract"]
        answer = _format_tool_answer("视频模型", [], "zh", [flash])
        self.assertIn(f"总计不超过 {profile['max_total']} 项", answer)
        self.assertIn(" / ".join(profile["sizes"]), answer)

    def test_every_model_summary_fits_the_engine_budget(self):
        for model in load_provider_catalog().models:
            with self.subTest(model=model.id):
                data = project_assistant_tool_result("catalog_model_capabilities",
                    _catalog_model_capabilities({"model": model.id}))
                rendered = runtime_payload(data)
                self.assertLess(len(rendered), 8000)


class NativeKnowledgeTest(RunFixture, unittest.IsolatedAsyncioTestCase):
    async def test_identity_alias_is_configured_name_only_and_private_config_is_omitted(self):
        set_config_many({"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_MODEL": "fixture-request-alias",
                         "ANGE_LLM_API_KEY": "fixture-not-for-output",
                         "ANGE_LLM_BASE_URL": "http://127.0.0.1:1/v1"})
        run = self.repo.admit(self.session, uuid4().hex, {"message": "你是什么模型？"}).run
        context = RunExecution(self.repo.claim(run["id"]), {"message": "你是什么模型？"}, run["deadline_ms"], self.repo)
        identity = await execute_business_tool(context, "local_knowledge_base", {"query": "你是什么模型？"})
        data = identity["data"]
        self.assertEqual(data["assistant_identity"]["configured_model_alias"], "fixture-request-alias")
        self.assertFalse(data["assistant_identity"]["identity_verified"])
        self.assertNotIn("fixture-not-for-output", json.dumps(identity))
        self.assertNotIn("127.0.0.1", json.dumps(identity))
        general = await execute_business_tool(context, "local_knowledge_base", {"query": "谁开发了这个应用"})
        self.assertNotIn("assistant_identity", general["data"])
        self.assertIn("安歌", general["data"]["hits"][0]["summary"])
        overview = await execute_business_tool(context, "local_knowledge_base", {"query": "知识库有没有模型列表和每个模型擅长做什么的介绍"})
        catalog = overview["data"]["catalog_overview"]
        self.assertFalse(catalog["account_access_verified"])
        self.assertFalse(catalog["generation_verified"])
        self.assertIn("agnes-video-v2-0", {item["model_id"] for item in catalog["models"]})
        self.assertLess(len(runtime_payload(overview)), 8000)
        self.assertEqual(catalog["selectable_in_catalog"], sum(m.selectable for m in load_provider_catalog().models))
        image_only = await execute_business_tool(context, "local_knowledge_base", {"query": "图片有哪些模型"})
        self.assertTrue(all(item["media_type"] == "image" for item in image_only["data"]["catalog_overview"]["models"]))
        no_result = await execute_business_tool(context, "local_knowledge_base", {"query": "天气怎么样"})
        self.assertEqual(no_result["data"]["count"], 0)
        self.assertIn("does not establish", no_result["summary"])


if __name__ == "__main__":
    unittest.main()
