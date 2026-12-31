"""Assistant plan API contract tests."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("ADMIN_USERNAME", "admin")
os.environ.setdefault("ADMIN_DEFAULT_PASSWORD", "admin123456")
os.environ.setdefault("PUBLIC_BASE_URL", "http://testserver")

from studio_test_client import TestClient  # noqa: E402

import angemedia_gateway.config as C  # noqa: E402
from angemedia_gateway.server import app  # noqa: E402
from angemedia_gateway.state import create_gateway_api_key, ensure_default_admin_user, init_db  # noqa: E402


class ImageCanvasParsingTest(unittest.TestCase):
    def test_ratio_keyword_spacing_and_orientation(self):
        from angemedia_gateway.services.image_plan_size import _canvas
        cases = [
            ("比例 3:4", ("portrait", (3, 4))),
            ("宽高比：\t16：9", ("landscape", (16, 9))),
            ("画幅1:1", ("square", (1, 1))),
            ("ASPECT RATIO\u3000：\t3:4", ("portrait", (3, 4))),
            ("ratio\u00a0\t1:1", ("square", (1, 1))),
            ("竖版 ratio: 16:9", ("ambiguous", None)),
            ("比例 3:4，ratio 16:9", ("ambiguous", None)),
            ("“比例：3:4”", (None, None)),
            ("比例： ：3:4", (None, None)),
            ("ratio 12:345", (None, None)),
            ("3:4 poster", ("portrait", (3, 4))),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(_canvas(text), expected)

    def test_long_whitespace_without_delimiter_and_valid_ratio(self):
        from time import process_time
        from angemedia_gateway.services.image_plan_size import _canvas

        # A context prompt can be much longer than the 4000-character message.
        # Leave a large margin for CI contention using CPU time, not wall time.
        whitespace = "\t" * 16384
        start = process_time()
        self.assertEqual(_canvas("比例" + whitespace + "!"), (None, None))
        self.assertLess(process_time() - start, 1.0)
        self.assertEqual(_canvas("ratio" + whitespace + "： 16:9"), ("landscape", (16, 9)))


class AssistantPlanApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.mkdtemp(prefix="assistant-plan-api-")
        self._db_path = Path(self._tmp_dir) / "test.db"
        self._orig_db = C.DB_FILE
        self._orig_gateway_key = C.GATEWAY_API_KEY
        C.DB_FILE = self._db_path
        C.GATEWAY_API_KEY = ""
        init_db()
        ensure_default_admin_user()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        C.DB_FILE = self._orig_db
        C.GATEWAY_API_KEY = self._orig_gateway_key
        shutil.rmtree(self._tmp_dir, ignore_errors=True)

    def login_admin(self) -> None:
        response = self.client.post("/v1/admin/login", json={"username": "admin", "password": "admin123456"})
        self.assertEqual(response.status_code, 200, response.text)

    def gateway_headers(self) -> dict[str, str]:
        item = create_gateway_api_key(name="assistant-plan")
        return {"Authorization": f"Bearer {item['key']}"}

    def table_count(self, table: str) -> int:
        with sqlite3.connect(C.DB_FILE) as conn:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def assert_safe_response(self, text: str) -> None:
        forbidden = [
            "sk-LEAKED-SECRET-MUST-NOT-APPEAR",
            "Bearer leak-token",
            "Authorization",
            "provider_raw_body",
            "request_hash",
            "C:\\Users\\admin\\secret.png",
            "data:image/png;base64",
            "password_hash",
            "raw LLM",
        ]
        for marker in forbidden:
            self.assertNotIn(marker, text)

    def test_unauthenticated_assistant_plan_rejected(self) -> None:
        response = self.client.post("/v1/assistant/plan", json={"message": "帮我画一只猫"})
        self.assertEqual(response.status_code, 401)

    def test_image_plan_preserves_explicit_canvas_ratio(self):
        headers = self.gateway_headers()
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "false"}):
            result = self.client.post("/v1/assistant/plan", headers=headers, json={
                "message": "一张猫咪海报，比例\t\u3000： 3:4", "language": "zh", "media_type": "image",
                "context": {"selected_model": "qwen"},
            })
        self.assertEqual(result.status_code, 200, result.text)
        body = result.json()
        self.assertEqual(body["route"]["model"], "qwen")
        size = body["suggested_params"]["size"]
        width, height = map(int, size.split("x"))
        self.assertEqual(width * 4, height * 3)
        self.assertEqual(self.table_count("jobs"), 0)

    def test_gateway_api_key_can_call_assistant_plan(self) -> None:
        response = self.client.post(
            "/v1/assistant/plan",
            json={"message": "帮我生成一张猫在窗边晒太阳的图", "media_type": "auto", "language": "zh"},
            headers=self.gateway_headers(),
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["media_type"], "image")
        self.assertEqual(body["route"]["target_page"], "generate-image")
        self.assertTrue(body["requires_user_confirmation"])
        self.assertEqual(body["mode"], "local_recommendation")
        self.assertEqual(body["assistant_status"]["planner"], "local_recommendation")
        self.assertFalse(body["assistant_status"]["llm_used"])
        self.assertIn("model_prompt_en", body["prompt"])
        self.assertIn("user_display_prompt_zh", body["prompt"])
        self.assertEqual(body["prompt"]["model_prompt_en"], "帮我生成一张猫在窗边晒太阳的图")
        self.assertTrue(body["warnings"])

    def test_llm_enabled_assistant_plan_uses_formal_llm_planner_shape(self) -> None:
        self.login_admin()
        os.environ["ANGE_ASSISTANT_ENABLED"] = "true"
        os.environ["ANGE_LLM_API_KEY"] = "sk-test-assistant-not-returned"
        llm_plan = {
            "media_type": "image",
            "model": "qwen",
            "prompt": "A cinematic orange cat sitting by a rainy window, detailed fur, soft warm light.",
            "size": "1024x1024",
            "negative_prompt": "watermark, low quality",
            "assistant_message": "我已整理成可执行的图片生成计划。",
            "prompt_changes": ["补充环境", "补充光影"],
            "work_steps": ["判断媒体类型", "选择模型", "等待用户确认"],
        }
        try:
            with patch("angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value=llm_plan)):
                response = self.client.post(
                    "/v1/assistant/plan",
                    json={"message": "帮我画一只雨天窗边的橘猫", "media_type": "image", "language": "zh"},
                )
        finally:
            os.environ.pop("ANGE_ASSISTANT_ENABLED", None)
            os.environ.pop("ANGE_LLM_API_KEY", None)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["media_type"], "image")
        self.assertEqual(body["mode"], "llm_recommendation")
        self.assertTrue(body["assistant_status"]["llm_used"])
        self.assertEqual(body["route"]["target_page"], "generate-image")
        self.assertEqual(body["prompt"]["model_prompt_en"], llm_plan["prompt"])
        self.assertEqual(body["prompt"]["negative_prompt"], "watermark, low quality")
        self.assertTrue(body["requires_user_confirmation"])
        self.assert_safe_response(response.text)

    def test_llm_chinese_prompt_retains_full_draft_when_local_translation_is_incomplete(self) -> None:
        self.login_admin()
        os.environ["ANGE_ASSISTANT_ENABLED"] = "true"
        os.environ["ANGE_LLM_API_KEY"] = "sk-test-assistant-not-returned"
        llm_plan = {
            "media_type": "image",
            "model": "qwen",
            "prompt": "一只毛茸茸的奶黄色小猫咪，蜷缩在米白色羊毛毯上，午后阳光，浅景深。",
            "size": "1024x1024",
            "assistant_message": "我已整理成可执行的图片生成计划。",
        }
        try:
            with patch("angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value=llm_plan)):
                response = self.client.post(
                    "/v1/assistant/plan",
                    json={"message": "生成一只小猫咪", "media_type": "image", "language": "zh"},
                )
        finally:
            os.environ.pop("ANGE_ASSISTANT_ENABLED", None)
            os.environ.pop("ANGE_LLM_API_KEY", None)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        model_prompt = body["prompt"]["model_prompt_en"]
        self.assertEqual(model_prompt, llm_plan["prompt"])
        self.assertEqual(body["prompt"]["user_display_prompt_zh"], llm_plan["prompt"])
        self.assertTrue(body["warnings"])
        self.assertTrue(body["can_apply"])

    def test_llm_failure_returns_explicit_config_error_fallback(self) -> None:
        from angemedia_gateway.providers.errors import BackendUnavailable

        self.login_admin()
        os.environ["ANGE_ASSISTANT_ENABLED"] = "true"
        os.environ["ANGE_LLM_API_KEY"] = "sk-test-assistant-not-returned"
        try:
            with patch(
                "angemedia_gateway.assistant.call_llm_for_plan",
                new=AsyncMock(side_effect=BackendUnavailable("upstream failed sk-secret")),
            ):
                response = self.client.post(
                    "/v1/assistant/plan",
                    json={"message": "帮我画一只猫", "media_type": "image", "language": "zh"},
                )
        finally:
            os.environ.pop("ANGE_ASSISTANT_ENABLED", None)
            os.environ.pop("ANGE_LLM_API_KEY", None)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["mode"], "local_recommendation")
        self.assertEqual(body["assistant_status"]["mode"], "config_error")
        self.assertFalse(body["assistant_status"]["llm_used"])
        self.assertNotIn("sk-secret", response.text)

    def test_admin_session_can_call_assistant_plan(self) -> None:
        self.login_admin()
        response = self.client.post("/v1/assistant/plan", json={"message": "帮我画一只猫", "language": "zh"})
        self.assertEqual(response.status_code, 200, response.text)

    def test_chinese_video_request_routes_to_generate_video(self) -> None:
        self.login_admin()
        response = self.client.post(
            "/v1/assistant/plan",
            json={"message": "帮我生成一段猫从沙发跳到窗台的视频", "media_type": "auto", "language": "zh"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["media_type"], "video")
        self.assertEqual(body["route"]["target_page"], "generate-video")
        self.assertIsNone(body["route"]["model"])
        self.assertIsNone(body["route"]["provider"])
        self.assertIsNone(body["suggested_params"]["size"])
        for gated in ("width", "height", "num_frames", "frame_rate"):
            self.assertNotIn(gated, body["suggested_params"])
        self.assertEqual(body["suggested_params"]["input_mode"], "t2v")
        self.assertIsNone(body["suggested_params"]["aspect_ratio"])
        for gated in ("seconds", "mode"):
            self.assertNotIn(gated, body["suggested_params"])
        self.assertEqual(body["prompt"]["model_prompt_en"], "帮我生成一段猫从沙发跳到窗台的视频")
        self.assertTrue(body["warnings"])
        self.assertIn("确认", " ".join(body["work_steps"]))

    def test_explicit_video_25_selection_remains_available(self) -> None:
        self.login_admin()
        response = self.client.post(
            "/v1/assistant/plan",
            json={
                "message": "生成一段叶子轻轻摆动的视频",
                "media_type": "video",
                "language": "zh",
                "context": {"selected_model": "agnes-video-2.5"},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["route"]["model"], "agnes-video-2.5")
        self.assertEqual(body["suggested_params"]["size"], "720P")
        self.assertEqual(body["suggested_params"]["seconds"], "5")
        self.assertEqual(body["suggested_params"]["mode"], "text")
        self.assertEqual(body["suggested_params"]["aspect_ratio"], "16:9")
        for legacy in ("width", "height", "num_frames", "frame_rate"):
            self.assertNotIn(legacy, body["suggested_params"])

    def test_structured_plan_preserves_catalog_selected_video_and_submits_only_on_explicit_request(self) -> None:
        import json
        from angemedia_gateway.repositories.provider_runtime_config import update_provider_runtime_config
        self.login_admin()
        headers = self.gateway_headers()
        update_provider_runtime_config("pollinations", enabled=True, api_key="fixture-pollinations-credential")
        update_provider_runtime_config("agnes_video", enabled=True, api_key="fixture-agnes-credential")
        uploads = Path(self._tmp_dir) / "uploads"
        uploads.mkdir()
        (uploads / "model-check.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")
        jobs_before = self.table_count("jobs")
        fixtures = (
            ("agnes-video-2-5-flash", "agnes-video-2.5-flash", "agnes_video", "720P",
             {"mode": "reference", "seconds": "5", "size": "720P", "images": ["https://example.org/cat.png"]}),
            ("agnes-video-v2.0", "agnes-video-v2.0", "agnes_video", "1152x768",
             {"width": 1152, "height": 768, "image": "/uploads/model-check.png"}),
            ("pollinations::wan-fast", "alibaba/wan-2.2-fast", "pollinations", "480p",
             {"mode": "keyframe", "seconds": "5", "size": "480p", "first_frame": "https://example.org/cat.png"}),
        )
        # True queue admission into this fixture database, with no broker/worker or provider calls.
        with patch.object(C, "UPLOAD_DIR", uploads):
            for selection, expected, provider, size, payload in fixtures:
                with self.subTest(model=selection):
                    request = {"message": "Animate a cat", "media_type": "video", "context": {"selected_model": selection},
                               "size": size, "images": payload.get("images") or [payload.get("image") or payload["first_frame"]]}
                    local = self.client.post("/v1/assistant/plan", json=request, headers=headers)
                    self.assertEqual(local.status_code, 200, local.text)
                    conflicting = {"model": "agnes-video-2.5", "media_type": "image", "prompt": "A cat in motion.",
                                   "size": "1080P", "mode": "text", "seconds": "12"}
                    with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture"}), patch(
                        "angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value=conflicting)
                    ):
                        formal = self.client.post("/v1/assistant/plan", json=request, headers=headers)
                    self.assertEqual(formal.status_code, 200, formal.text)
                    for body in (local.json(), formal.json()):
                        self.assertEqual(body["media_type"], "video")
                        self.assertEqual((body["route"]["model"], body["route"]["provider"]), (expected, provider))
                        self.assertEqual(body["suggested_params"]["size"], size)
                        self.assertTrue(body["requires_user_confirmation"])
                        if selection.startswith("pollinations"):
                            self.assertEqual(body["suggested_params"]["mode"], "keyframe")
                            self.assertEqual(body["suggested_params"]["seconds"], "5")
                            self.assertIsNone(body["suggested_params"]["aspect_ratio"])
                    self.assertEqual(self.table_count("jobs"), jobs_before)
                    selected = {"model": expected, **({"provider": provider} if provider == "pollinations" else {})}
                    generation = self.client.post("/v1/admin/jobs/videos",
                        json={**selected, "prompt": formal.json()["prompt"]["model_prompt_en"], **payload})
                    self.assertEqual(generation.status_code, 202, generation.text)
                    job = generation.json()
                    self.assertEqual((job["model"], job["provider"]), (expected, provider))
                    with sqlite3.connect(C.DB_FILE) as db:
                        raw = db.execute("SELECT input_json FROM jobs WHERE id=?", (job["job_id"],)).fetchone()[0]
                    stored = json.loads(raw)["request"]
                    self.assertEqual(stored["model"], expected)
                    for field, value in payload.items():
                        self.assertEqual(stored[field], value)
                    jobs_before += 1
                    self.assertEqual(self.table_count("jobs"), jobs_before)

    def test_structured_plan_invalid_or_legacy_advice_never_invents_new_model(self) -> None:
        headers = self.gateway_headers()
        fixtures = (("unknown", "agnes-video-2.5", None), (None, "agnes-video-v2.0", None),
                    (None, "some agnes-video-2.5-flash text", None), (None, "agnes-video-2.5-flash", "agnes-video-2.5-flash"))
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture"}):
            for selection, advice, expected in fixtures:
                with self.subTest(selection=selection, advice=advice), patch(
                    "angemedia_gateway.assistant.call_llm_for_plan",
                    new=AsyncMock(return_value={"media_type": "video", "model": advice, "prompt": "A cat in motion."})
                ):
                    response = self.client.post("/v1/assistant/plan", json={"message": "Animate a cat", "media_type": "video",
                        "context": {"selected_model": selection}}, headers=headers)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["route"]["model"], expected)

    def test_structured_plan_warns_incompatible_reference_count_and_preserves_input(self) -> None:
        import json
        headers = self.gateway_headers()
        images = [f"https://example.org/{i}.png" for i in range(9)]
        advice = {"media_type": "video", "model": "agnes-video-2.5", "prompt": "A cat in motion.",
                  "images": ["https://example.org/wrong.png"], "size": "1080P"}
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture"}), patch(
            "angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value=advice)
        ):
            response = self.client.post("/v1/assistant/plan", json={"message": "Animate a cat", "media_type": "video",
                "context": {"selected_model": "agnes-video-2.5-flash"}, "size": "1080P", "images": images}, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["route"]["model"], "agnes-video-2.5-flash")
        self.assertIsNone(body["suggested_params"]["size"])
        self.assertEqual(len(body["warnings"]), 2)
        with sqlite3.connect(C.DB_FILE) as conn:
            raw = conn.execute("SELECT plan_json FROM assistant_plans WHERE id=?", (body["plan_id"],)).fetchone()[0]
        self.assertEqual(json.loads(raw)["images"], images)

    def test_image_choice_is_authoritative_in_local_and_llm_plans(self) -> None:
        import json
        headers = self.gateway_headers()
        for enabled in ("false", "true"):
            advice = {"media_type": "video", "model": "qwen", "provider": "wrong_provider",
                      "recommendation": {"model": "invented"}, "reason": "wrong_provider",
                      "prompt": "A cat in a field."}
            with self.subTest(enabled=enabled), patch.dict(os.environ, {
                "ANGE_ASSISTANT_ENABLED": enabled, "ANGE_LLM_API_KEY": "fixture",
            }), patch("angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value=advice)):
                response = self.client.post("/v1/assistant/plan", headers=headers,
                    json={"message": "A poster about video", "media_type": "auto",
                          "context": {"selected_model": "siliconflow::kolors"}})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["media_type"], "image")
                route = body["route"]
                self.assertEqual((route["model"], route["provider"], route["selection_source"]),
                                 ("siliconflow::kolors", "siliconflow", "user"))
                self.assertEqual(route["recommendation"], {"model": "qwen", "provider": "modelscope"})
                self.assertNotIn("wrong_provider", response.text)
                with sqlite3.connect(C.DB_FILE) as db:
                    stored = json.loads(db.execute("SELECT plan_json FROM assistant_plans WHERE id=?",
                                                   (body["plan_id"],)).fetchone()[0])
                facts = stored.get("route", stored)
                self.assertEqual([facts[k] for k in ("model", "provider", "recommendation")],
                                 [route[k] for k in ("model", "provider", "recommendation")])
        self.assertEqual(self.table_count("jobs"), 0)

    def test_unknown_malformed_or_policy_blocked_image_selection_rejected_before_llm(self) -> None:
        headers = self.gateway_headers()
        for enabled in ("false", "true"):
            with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": enabled, "ANGE_LLM_API_KEY": "fixture",
                     "ANGE_ASSISTANT_ALLOW_PAID": "false", "ANGE_ASSISTANT_ALLOW_AGNES": "false"}), patch(
                     "angemedia_gateway.assistant.call_llm_for_plan", new_callable=AsyncMock) as planner:
                for invalid in ("missing-image-name", "modelscope::kolors", "custom:missing", "openai-image",
                                "agnes-2-5", "agnes-video-2.5", {"id": "kolors"}, "kolors\n"):
                    with self.subTest(enabled=enabled, selector=invalid):
                        r = self.client.post("/v1/assistant/plan", headers=headers,
                             json={"message": "A poster", "media_type": "image", "context": {"selected_model": invalid}})
                        self.assertEqual(r.status_code, 400, r.text)
                        self.assertEqual(r.json()["detail"]["code"], "invalid_model_selector")
                planner.assert_not_awaited()
        self.assertEqual(self.table_count("assistant_plans"), 0)
        self.assertEqual(self.table_count("jobs"), 0)

    def test_unselected_image_advice_is_checked_and_its_channel_derived(self) -> None:
        headers = self.gateway_headers()
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture",
                                    "ANGE_ASSISTANT_ALLOW_PAID": "false"}):
            for hint, expected in (("qwen-image", {"model": "qwen", "provider": "modelscope"}),
                                   ("wrong", None), ("openai-image", None), ({"id": "qwen"}, None)):
                with self.subTest(hint=hint), patch("angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(
                    return_value={"media_type": "image", "model": hint, "provider": "bogus", "prompt": "A cat."})):
                    r = self.client.post("/v1/assistant/plan", headers=headers,
                                         json={"media_type": "image", "message": "A cat."})
                    self.assertEqual(r.status_code, 200, r.text)
                    route = r.json()["route"]
                    self.assertEqual(route["recommendation"], expected)
                    self.assertEqual(route["model"], expected["model"] if expected else None)
                    self.assertEqual(route["provider"], expected["provider"] if expected else None)
                    self.assertEqual(route["selection_source"], "recommendation" if expected else "default_chain")
        self.assertEqual(self.table_count("jobs"), 0)

    def test_explicit_abstention_and_image_reference_mismatch_do_not_become_implicit_choices(self):
        headers = self.gateway_headers()
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture"}):
            for hint, references, selected, expected in (
                (None, [], None, None), ("qwen", ["/uploads/source.png"], None, None),
                ("qwen", ["/uploads/source.png"], "qwen", "qwen"),
                ("qwen-edit-2511", ["/uploads/source.png"], None, "qwen-edit-2511"),
            ):
                with self.subTest(hint=hint, selected=selected), patch(
                    "angemedia_gateway.assistant.call_llm_for_plan",
                    new=AsyncMock(return_value={"prompt": "An indigo poster.", "model": hint})
                ):
                    r = self.client.post("/v1/assistant/plan", headers=headers, json={
                        "message": "A poster", "media_type": "image", "images": references,
                        "context": {"selected_model": selected}, "language": "en"})
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertEqual(body["route"]["model"], expected)
                    if selected:
                        self.assertIsNone(body["route"]["recommendation"])
                        self.assertTrue(body["warnings"])
        self.assertEqual(self.table_count("jobs"), 0)

    def test_video_plan_cannot_publish_or_store_llm_completion_fields(self):
        import json
        headers = self.gateway_headers()
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture"}), patch(
            "angemedia_gateway.assistant.call_llm_for_plan", new=AsyncMock(return_value={"prompt": "A locked shot.",
             "status": "succeeded", "job_id": "fabricated", "wait_for_completion": True,
             "work_steps": ["fabricated completion"], "media_type": "video"})):
            response = self.client.post("/v1/assistant/plan", headers=headers, json={
                "message": "A locked shot", "media_type": "video", "language": "en"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertNotIn("fabricated", response.text)
        with sqlite3.connect(C.DB_FILE) as conn:
            stored = json.loads(conn.execute("SELECT plan_json FROM assistant_plans WHERE id=?",
                                            (body["plan_id"],)).fetchone()[0])
        self.assertFalse(stored["wait_for_completion"])
        self.assertTrue({"job_id", "status", "work_steps"}.isdisjoint(stored))
        self.assertTrue(body["requires_user_confirmation"])
        self.assertEqual(self.table_count("jobs"), 0)

    def test_english_ui_is_not_forced_to_chinese_display(self) -> None:
        self.login_admin()
        response = self.client.post(
            "/v1/assistant/plan",
            json={
                "message": "create a warm product photo of a ceramic mug by the window",
                "media_type": "image",
                "language": "en",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertIn("recommend", body["assistant_message"].lower())
        self.assertIn("ceramic mug", body["prompt"]["model_prompt_en"].lower())
        self.assertNotIn("我建议", body["assistant_message"])

    def test_chinese_visual_keywords_are_preserved_in_english_model_prompt(self) -> None:
        self.login_admin()
        response = self.client.post(
            "/v1/assistant/plan",
            json={"message": "帮我生成一张赛博朋克城市夜景，雨天，霓虹招牌，电影感", "media_type": "image", "language": "zh"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        model_prompt = response.json()["prompt"]["model_prompt_en"].lower()
        for phrase in ("cyberpunk", "city", "night", "rain", "neon", "cinematic"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, model_prompt)

    def test_assistant_plan_has_no_generation_side_effects_or_external_llm(self) -> None:
        self.login_admin()
        jobs_before = self.table_count("jobs")
        generations_before = self.table_count("generations")
        with (
            patch("angemedia_gateway.outbound_http.httpx.AsyncClient") as assistant_httpx,
            patch("angemedia_gateway.routes.media.media_service.create_image") as create_image,
            patch("angemedia_gateway.routes.media.media_service.create_video") as create_video,
        ):
            response = self.client.post("/v1/assistant/plan", json={"message": "帮我画只猫"})
        self.assertEqual(response.status_code, 200, response.text)
        assistant_httpx.assert_not_called()
        create_image.assert_not_called()
        create_video.assert_not_called()
        self.assertEqual(self.table_count("jobs"), jobs_before)
        self.assertEqual(self.table_count("generations"), generations_before)
        self.assertEqual(self.table_count("assistant_plans"), 1)

    def test_blank_and_too_long_message_rejected(self) -> None:
        self.login_admin()
        blank = self.client.post("/v1/assistant/plan", json={"message": "   "})
        self.assertIn(blank.status_code, {400, 422})
        too_long = self.client.post("/v1/assistant/plan", json={"message": "a" * 4001})
        self.assertEqual(too_long.status_code, 422)

    def test_secret_like_input_is_sanitized_in_response(self) -> None:
        self.login_admin()
        polluted = (
            "帮我画只猫 Authorization: Bearer leak-token-1234567890 "
            "sk-LEAKED-SECRET-MUST-NOT-APPEAR request_hash=abc123 "
            "provider_raw_body C:\\Users\\admin\\secret.png data:image/png;base64,AAAA"
        )
        response = self.client.post("/v1/assistant/plan", json={"message": polluted, "media_type": "image"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_safe_response(response.text)

    def test_assistant_generate_remains_404(self) -> None:
        self.login_admin()
        response = self.client.post("/v1/assistant/generate", json={"message": "test"})
        self.assertEqual(response.status_code, 404, response.text)

    def test_existing_prompt_enhance_remains_working(self) -> None:
        self.login_admin()
        response = self.client.post("/v1/prompt/enhance", json={"prompt": "帮我画只猫", "media_type": "image"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("model_prompt_en", response.json())


if __name__ == "__main__":
    unittest.main()
