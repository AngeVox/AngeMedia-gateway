"""Studio planning metadata is recommendation-only; upstream requests use a mock transport."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx

import test_assistant_plan_api as plan_tests
from angemedia_gateway.services.assistant_knowledge_base import search_assistant_knowledge


class PlanReferenceContextTest(unittest.TestCase):
    tearDown = plan_tests.AssistantPlanApiTest.tearDown
    gateway_headers = plan_tests.AssistantPlanApiTest.gateway_headers
    table_count = plan_tests.AssistantPlanApiTest.table_count
    def setUp(self):
        plan_tests.AssistantPlanApiTest.setUp(self)
        self.headers = self.gateway_headers()

    def post_plan(self, operation, roles, *, selected=None, hint=None, mode=None, language="en"):
        media_type = "video" if operation.endswith("_video") else "image"
        reference_context = {"operation": operation, "roles": roles}
        if mode is not None:
            reference_context["mode"] = mode
        request = {"message": "Keep the original composition", "media_type": media_type,
                   "language": language, "reference_context": reference_context,
                   "context": {"selected_model": selected}}
        seen = []

        def reply(req):
            self.assertEqual(req.url.host, "127.0.0.1")
            payload = json.loads(req.content)["messages"][-1]["content"]
            seen.append(json.loads(payload))
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
                {"media_type": media_type, "prompt": "Keep the original composition", "model": hint})}}]})

        with patch.dict("os.environ", {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture",
                                      "ANGE_LLM_BASE_URL": "http://127.0.0.1:1/v1", "ANGE_LLM_MODEL": "fixture"}), \
             patch("angemedia_gateway.assistant.outbound_client",
                   side_effect=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply))):
            response = self.client.post("/v1/assistant/plan", headers=self.headers, json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["reference_context"], reference_context)
        self.assertEqual(seen[0]["selected_model"], selected)
        self.assertEqual(self.table_count("jobs"), 0)
        return response.json(), {entry["id"] for entry in seen[0]["model_options"]}

    def test_image_form_states_filter_model_candidates_and_keep_the_selected_model(self):
        cases = [
            ("text_to_image", {}, "qwen", "qwen", "qwen", True),
            ("image_edit", {}, "qwen-edit-2511", "qwen", None, False),
            ("image_edit", {"image": 1}, "qwen-edit-2511", "qwen", None, False),
            ("image_edit", {"image": 1, "reference_images": 2}, "qwen", "qwen-edit-2511", "qwen-edit-2511", False),
            ("image_to_image", {"image": 1}, None, "kolors", "kolors", False),
            ("image_to_image", {"reference_images": 2}, "kolors", "kolors", None, False),
            ("image_edit", {"image": 1, "mask": 1}, "qwen-edit-2511", "qwen-edit-2511", None, False),
        ]
        for operation, roles, selected, hint, expected, qwen in cases:
            with self.subTest(operation=operation, roles=roles, hint=hint):
                result, options = self.post_plan(operation, roles, selected=selected, hint=hint)
                route = result["route"]
                self.assertEqual(route["model"], selected or expected)
                self.assertEqual((route["recommendation"] or {}).get("model"), expected)
                self.assertEqual("qwen" in options, qwen)
                if not roles and operation == "image_edit":
                    self.assertFalse(options)
                if selected and selected not in options:
                    self.assertTrue(any("no switch" in warning for warning in result["warnings"]))

    def test_video_modes_role_and_combined_limits(self):
        cases = [
            ("text_to_video", {}, "text", "agnes-video-2-5-flash", "agnes-video-2-5-flash", True),
            ("image_to_video", {"first_frame": 1}, "keyframe", "agnes-video-2-5-flash", "agnes-video-2-5-flash", True),
            ("image_to_video", {"first_frame": 1, "last_frame": 1}, "keyframe", "agnes-video-2-5-flash", "agnes-video-2-5-flash", True),
            ("image_to_video", {"last_frame": 1}, "keyframe", None, "pollinations-wan-2-2-fast", True),
            ("image_to_video", {"last_frame": 1}, "keyframe", "agnes-video-2-5-flash", "agnes-video-2-5-flash", True),
            ("image_to_video", {"images": 5, "audios": 3}, "reference", "agnes-video-2-5-flash", "agnes-video-2-5-flash", True),
            ("image_to_video", {"images": 6}, "reference", "agnes-video-2-5-flash", "agnes-video-2-5", False),
            ("image_to_video", {"images": 5, "videos": 1}, "reference", "agnes-video-2-5-flash", "agnes-video-2-5", False),
            ("image_to_video", {"first_frame": 1, "images": 1}, "keyframe", "agnes-video-2-5-flash", "agnes-video-2-5", False),
        ]
        for operation, roles, mode, selected, hint, flash in cases:
            with self.subTest(roles=roles, mode=mode):
                result, options = self.post_plan(operation, roles, selected=selected, hint=hint, mode=mode)
                route = result["route"]
                self.assertEqual("agnes-video-2-5-flash" in options, flash)
                if roles == {"last_frame": 1}:
                    self.assertNotIn("pollinations-wan-2-2-fast", options)
                if selected:
                    self.assertEqual(route["provider"], "agnes_video")
                    if selected in options:
                        self.assertEqual(result["suggested_params"]["mode"], mode)
                    self.assertEqual(route["model"], "agnes-video-2.5-flash")
                    if not flash:
                        self.assertTrue(any("no switch" in warning for warning in result["warnings"]))
                else:
                    self.assertIsNone(route["model"])
                expected = hint if hint in options else None
                self.assertEqual((route["recommendation"] or {}).get("model"), expected)

    def test_legacy_url_is_never_forwarded_to_model(self):
        input_path = "/uploads/fixture-private-source.png"
        seen = []
        def reply(req):
            seen.append(json.loads(req.content)["messages"][-1]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"prompt":"Keep the original composition","model":"qwen"}'}}]})
        with patch.dict("os.environ", {"ANGE_ASSISTANT_ENABLED": "true", "ANGE_LLM_API_KEY": "fixture",
                                      "ANGE_LLM_BASE_URL": "http://127.0.0.1:1/v1", "ANGE_LLM_MODEL": "fixture"}), patch(
             "angemedia_gateway.assistant.outbound_client",
             side_effect=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply))):
            response = self.client.post("/v1/assistant/plan", headers=self.headers, json={
                "message": "Keep original composition", "media_type": "image", "images": [input_path]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(seen), 1)
        self.assertNotIn(input_path, seen[0])
        self.assertNotIn(input_path, response.text)
        self.assertEqual(json.loads(seen[0])["reference_count"], 1)
        self.assertIsNone(response.json()["route"]["recommendation"])
        self.assertEqual(self.table_count("jobs"), 0)

    def test_metadata_rejects_non_counts_and_extra_media_fields_before_model_call(self):
        cases = [
            {"operation": "image_edit", "roles": {"image": "http://127.0.0.1/PRIVATE.png"}},
            {"operation": "image_edit", "roles": {"image": True}},
            {"operation": "image_edit", "roles": {"image": -1}},
            {"operation": "image_edit", "roles": {"image": 33}},
            {"operation": "image_edit", "roles": {}, "path": "C:/private.png"},
            {"operation": "image_edit", "roles": {"images": 1}},
        ]
        with patch("angemedia_gateway.assistant.outbound_client") as outbound:
            for context in cases:
                with self.subTest(context=context):
                    response = self.client.post("/v1/assistant/plan", headers=self.headers, json={
                        "message": "Use this reference", "media_type": "image", "reference_context": context})
                    self.assertEqual(response.status_code, 422, response.text)
            outbound.assert_not_called()
        self.assertEqual(self.table_count("assistant_plans"), 0)

    def test_reference_photo_troubleshooting(self):
        hits = search_assistant_knowledge("Why is my reference photo ignored?")
        self.assertEqual(hits[0]["source"], "reference_image_invalid")
