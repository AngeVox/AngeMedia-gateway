"""Studio draft constraints with an actual loopback compatibility endpoint."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from pathlib import Path

import test_assistant_plan_api as fixture


class CreativeConstraintTest(unittest.TestCase):
    def setUp(self):
        self.api = fixture.AssistantPlanApiTest()
        self.api.setUp()
        self.addCleanup(self.api.tearDown)
        self.requests = []
        self.answer = {}
        parent = self

        class Reply(BaseHTTPRequestHandler):
            def do_POST(self):
                parent.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                assert self.path == "/v1/chat/completions"
                result = {"choices": [{"message": {"content": json.dumps(parent.answer, ensure_ascii=False)}}]}
                body = json.dumps(result, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Reply)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        settings = {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture",
                    "ANGE_LLM_MODEL": "local-fake", "ANGE_LLM_BASE_URL": f"http://127.0.0.1:{self.server.server_port}/v1"}
        config = patch.dict(os.environ, settings)
        config.start()
        self.addCleanup(config.stop)
        self.api.login_admin()

    def reply(self, endpoint, payload):
        response = self.api.client.post("/v1/assistant/" + endpoint, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.api.table_count("jobs"), 0)
        return response.json()

    def test_literal_quote_boundary_and_exclusion_mismatch_do_not_become_applied_english(self):
        prompt = '标题“暮 色”，不要人物；不要水印'
        # Complete original quote is present only in the final good draft. A single
        # extra character or changed spacing is not the quoted title.
        for candidate in ('Poster titled “暮 色集”, 不要人物；不要水印',
                          'Poster titled “暮色”, 不要人物；不要水印',
                          'Poster titled “暮 色集”, render “暮 色” as an example; 不要人物；不要水印',
                          'Poster titled “暮 色” with a portrait and a watermark'):
            with self.subTest(candidate=candidate):
                self.answer = {"prompt": candidate, "model_prompt_en": candidate, "user_display_prompt_zh": prompt}
                for endpoint in ("plan", "prompt-copilot"):
                    body = self.reply(endpoint, {"prompt": prompt, "media_type": "image", "language": "zh"})
                    draft = body["prompt"] if endpoint == "plan" else body
                    self.assertFalse(body["can_apply"])
                    self.assertFalse(body["assistant_status"]["llm_used"])
                    self.assertEqual(draft["model_prompt_en"], prompt)
                    self.assertEqual(draft["user_display_prompt"], prompt)
                    self.assertTrue(body["warnings"])

        for candidate in ('Poster titled “暮 色”; 不要人物；不要水印',
                          'Poster titled “暮 色”; no people; no watermark'):
            self.answer = {"prompt": candidate, "model_prompt_en": candidate}
            for endpoint in ("plan", "prompt-copilot"):
                body = self.reply(endpoint, {"prompt": prompt, "media_type": "image"})
                draft = body["prompt"] if endpoint == "plan" else body
                self.assertTrue(body["can_apply"])
                self.assertTrue(draft["model_prompt_en"].startswith(candidate))
                self.assertIn("不要人物", draft["model_prompt_en"])
                self.assertIn("不要水印", draft["model_prompt_en"])
                self.assertTrue(body["warnings"])

        # A same-language positive contradiction is not repaired by an appended
        # instruction even if the model also emits a negative clause.
        self.answer = {"prompt": "A poster showing dancers; no watermark",
                       "model_prompt_en": "A poster showing dancers; no watermark"}
        for endpoint in ("plan", "prompt-copilot"):
            body = self.reply(endpoint, {"prompt": "A poster; no dancers; no watermark", "media_type": "image"})
            self.assertFalse(body["can_apply"])

    def test_explicit_negative_is_not_rewritten_or_truncated_and_reaches_model(self):
        negative = "people, no brand logo, " + "low resolution; " * 40 + "final exact restriction"
        self.assertGreater(len(negative), 300)
        brief = "Minimalist poster with silver foil"
        self.answer = {"prompt": brief, "model_prompt_en": brief, "negative_prompt": "noise"}
        for endpoint in ("plan", "prompt-copilot"):
            body = self.reply(endpoint, {"prompt": brief, "negative_prompt": negative, "media_type": "image"})
            draft = body["prompt"] if endpoint == "plan" else body
            self.assertTrue(body["can_apply"])
            self.assertEqual(draft["negative_prompt"], negative)
            self.assertEqual(json.loads(self.requests[-1]["messages"][-1]["content"])["negative_prompt"], negative)
        with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": "false"}):
            body = self.reply("prompt-copilot", {"prompt": brief, "negative_prompt": negative})
            self.assertEqual(body["negative_prompt"], negative)

    def test_revision_lost_old_constraints_preserves_original_and_correct_application_field(self):
        original = 'Blue poster with a copper stamp; title “北渡”; no people; no watermarks'
        edit = "Only replace the background with red; keep everything else unchanged"
        self.answer = {"prompt": "Red poster with a laughing girl", "media_type": "image"}
        result = self.reply("plan", {"message": edit, "context": {"current_prompt": original, "selected_model": "siliconflow::kolors"}})
        self.assertFalse(result["can_apply"])
        self.assertEqual(result["route"]["model"], "siliconflow::kolors")
        self.assertEqual(result["prompt"]["model_prompt_en"], original)
        self.assertEqual(result["prompt"]["user_display_prompt"], original)
        self.assertEqual(result["actions"], [])
        self.assertEqual(json.loads(self.requests[-1]["messages"][-1]["content"])["current_prompt"], original)
        with sqlite3.connect(self.api._db_path) as db:
            persisted = json.loads(db.execute("SELECT plan_json FROM assistant_plans WHERE id=?", (result["plan_id"],)).fetchone()[0])
        self.assertEqual(persisted["prompt"], original)
        self.assertFalse(persisted["can_apply"])

        replacement = original.replace("Blue poster", "Red poster")
        self.answer = {"prompt": replacement, "media_type": "image"}
        result = self.reply("plan", {"message": edit, "context": {"current_prompt": original}})
        self.assertTrue(result["can_apply"])
        self.assertEqual(result["prompt"]["model_prompt_en"], replacement)
        self.assertTrue(result["warnings"])  # not a general semantic-equivalence guarantee

    def test_explicit_title_revision_is_a_literal_edit_not_an_unconstrained_rewrite(self):
        original = '海报标题“北  渡”，保留边缘手绘纹理。\n不要人物；不要水印。'
        edit = '把标题“北  渡”改成“北 渡夜航”，其他保持不变。'
        self.answer = {"prompt": "unrelated model response"}
        requests_before = len(self.requests)
        result = self.reply("plan", {"message": edit, "media_type": "image", "context": {"current_prompt": original}})
        self.assertTrue(result["can_apply"])
        self.assertEqual(result["prompt"]["model_prompt_en"], original.replace("北  渡", "北 渡夜航"))
        self.assertEqual(result["prompt"]["user_display_prompt"], result["prompt"]["model_prompt_en"])
        self.assertEqual(len(self.requests), requests_before)

    def test_long_original_is_never_cut_at_4000_and_overlong_candidate_is_blocked(self):
        original = "保留纸质纹理。" * 750 + '末尾标题“夜航”，不要文字之外的装饰。'
        self.assertGreater(len(original), 4000)
        self.answer = {"prompt": original[:4000]}
        for enabled in ("true", "false"):
            with patch.dict(os.environ, {"ANGE_ASSISTANT_ENABLED": enabled}):
                requests_before = len(self.requests)
                result = self.reply("plan", {"message": "只改背景", "context": {"current_prompt": original}, "media_type": "image"})
                self.assertFalse(result["can_apply"])
                self.assertEqual(result["prompt"]["model_prompt_en"], original)
                self.assertEqual(len(self.requests), requests_before)
                self.assertTrue(result["warnings"])
        self.answer = {"prompt": "Detail " * 6000 + 'tail', "model_prompt_en": "Detail " * 6000 + 'tail'}
        for endpoint in ("plan", "prompt-copilot"):
            result = self.reply(endpoint, {"prompt": "An indigo cover", "media_type": "image"})
            self.assertFalse(result["can_apply"])
            draft = result["prompt"] if endpoint == "plan" else result
            self.assertEqual(draft["model_prompt_en"], "An indigo cover")
