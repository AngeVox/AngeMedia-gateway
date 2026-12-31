"""User-facing draft regressions, via the existing local HTTP LLM fixture."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import test_prompt_constraints as fixture


class CreativeFidelityTest(unittest.TestCase):
    def setUp(self):
        self.harness = fixture.CreativeConstraintTest()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    def plan(self, message, original, answer):
        self.harness.answer = {"media_type": "image", "prompt": answer}
        return self.harness.reply("plan", {
            "message": message, "language": "zh", "media_type": "image",
            "context": {"current_prompt": original},
        })

    def test_replacement_preserves_other_lettering_and_does_not_resurrect_old_title(self):
        original = 'Vertical poster. Top title “暮色”. Bottom imprint “长风社”. Pale gray paper.'
        edit = '底部的“长风社”不动，把标题“暮色”改成“晚航”，字再大一点。'
        candidate = 'Vertical pale gray poster. Large top title “晚航”. Bottom imprint “长风社”.'
        correct = self.plan(edit, original, candidate)
        self.assertTrue(correct["can_apply"], correct)
        self.assertEqual(correct["prompt"]["model_prompt_en"], candidate)
        wrong = self.plan(edit, original, candidate + ' A second title “暮色”.')
        self.assertFalse(wrong["can_apply"], wrong)

    def test_removal_is_not_mistaken_for_a_required_display_string(self):
        original = 'Poster. Headline “北岸”. Subtitle “游园”. A green paper ground.'
        edit = '去掉副标题“游园”，主标题“北岸”不动。'
        candidate = 'Poster on green paper with only the headline “北岸”.'
        self.assertTrue(self.plan(edit, original, candidate)["can_apply"])
        self.assertFalse(self.plan(edit, original, candidate + ' Subtitle “游园”.')["can_apply"])

    def test_removal_with_whitespace_preserves_literal_roles_and_requires_valid_prefix(self):
        original = 'Poster. Headline “北岸”. Subtitle “游园”.'
        candidate = 'Poster. Headline “北岸”.'
        # Spacing and punctuation may separate the action from the quotation.
        for edit in ('请\t只去掉\u3000副标题\t“游园”，保留“北岸”。',
                     'Remove\u00a0the subtitle “游园”; keep “北岸”.'):
            with self.subTest(edit=edit):
                self.assertTrue(self.plan(edit, original, candidate)["can_apply"])
                self.assertFalse(self.plan(edit, original, candidate + ' Subtitle “游园”.')["can_apply"])

        # A malformed or negated removal is not permission to retire quoted copy.
        for edit in ('不要去掉副标题“游园”。', '去掉' + '\t' * 1500 + '保留“游园”。'):
            with self.subTest(edit=edit[:40]):
                result = self.plan(edit, original, candidate)
                self.assertFalse(result["can_apply"])
                self.assertEqual(result["prompt"]["model_prompt_en"], original)

    def test_long_nonmatching_removal_suffix_and_clause_boundaries(self):
        from angemedia_gateway.services.prompt_constraints import _is_remove_prefix
        for prefix in ('去掉', 'Remove\n', '请只删除“旧标题”。\nRemove'):
            with self.subTest(prefix=prefix):
                long_space = '\t' * 32000
                self.assertFalse(_is_remove_prefix(prefix + long_space + 'keep'))
                self.assertTrue(_is_remove_prefix(prefix + long_space + 'title'))
        # Newline doubles as a boundary; other Unicode whitespace is not one.
        self.assertTrue(_is_remove_prefix('earlier unrelated text\n请\u3000去掉\t副标题'))
        self.assertFalse(_is_remove_prefix('earlier unrelated text\u3000请去掉副标题'))
        self.assertTrue(_is_remove_prefix('DO NOT\tDISPLAY\u00a0the caption', entire=True))
        self.assertFalse(_is_remove_prefix('DO\tNOT DISPLAY the caption', entire=True))

    def test_local_draft_does_not_change_action_scope_or_add_generic_negative(self):
        for brief, media_type in (("Jump cuts between rooms", "video"),
                                  ("Print a paper watermark", "image"),
                                  ("只画猫", "image"),
                                  ("猫→窗台", "image")):
            with self.subTest(brief=brief), patch.dict("os.environ", {"ANGE_ASSISTANT_ENABLED": "false"}):
                result = self.harness.reply("prompt-copilot", {"prompt": brief, "media_type": media_type})
                self.assertEqual(result["model_prompt_en"], brief)
                self.assertIsNone(result["negative_prompt"])
                self.assertTrue(result["can_apply"])

    def test_model_receives_style_strength_and_reference_roles_not_media_contents(self):
        self.harness.answer = {"model_prompt_en": "Change only the floor to woven blue fabric."}
        req = {"prompt": "Change only the floor", "style": "woven textile",
               "strength": "light", "media_type": "image",
               "reference_context": {"operation": "image_edit", "roles": {"image": 1, "mask": 1}}}
        result = self.harness.reply("prompt-copilot", req)
        body = json.loads(self.harness.requests[-1]["messages"][-1]["content"])
        self.assertEqual(body["style"], req["style"])
        self.assertEqual(body["strength"], req["strength"])
        self.assertEqual(body["reference_context"], req["reference_context"])
        self.assertNotIn("images", body)
        self.assertTrue(result["can_apply"])

    def test_local_span_revision_does_not_replace_unmentioned_content(self):
        original = 'A packshot with a copper label, plain glass bottle.\nThe floor is stone; shadows fall right.'
        self.harness.answer = {
            "media_type": "image", "prompt": "A bottle on a new floor.",
            "edits": [{"from": "stone", "to": "dark blue wood"}],
        }
        req = {"message": "只换桌面为深蓝木纹", "media_type": "image",
               "context": {"current_prompt": original}}
        result = self.harness.reply("plan", req)
        self.assertTrue(result["can_apply"], result)
        self.assertEqual(result["prompt"]["model_prompt_en"], original.replace("stone", "dark blue wood"))
        self.harness.answer["edits"] += [{"from": "missing location", "to": "unrelated"}]
        rejected = self.harness.reply("plan", req)
        self.assertFalse(rejected["can_apply"], rejected)
        self.assertEqual(rejected["prompt"]["model_prompt_en"], original)
        self.assertEqual(rejected["actions"], [])

    def test_reference_metadata_cannot_carry_urls_or_unverified_chosen_model(self):
        self.harness.answer = {"model_prompt_en": "Only the subject motion changes.", "model_hint": "qwen"}
        req = {"prompt": "Move slightly", "media_type": "video", "selected_model": "unverified-custom",
               "reference_context": {"operation": "image_to_video", "mode": "keyframe", "roles": {"first_frame": 1, "last_frame": 1}}}
        result = self.harness.reply("prompt-copilot", req)
        body = json.loads(self.harness.requests[-1]["messages"][-1]["content"])
        self.assertEqual(body["reference_context"], req["reference_context"])
        self.assertIsNone(body["selected_model"])
        self.assertIsNone(result["route"]["model"])
        req["reference_context"]["urls"] = ["https://secret.invalid/private"]
        count = len(self.harness.requests)
        response = self.harness.api.client.post("/v1/assistant/prompt-copilot", json=req)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(len(self.harness.requests), count)

    def test_portrait_revision_does_not_suggest_square(self):
        result = self.plan("标题左移；其他照旧",
                           "竖版浅灰纸海报，标题“月光”。",
                           'Vertical pale gray poster with title “月光” on the left.')
        self.assertTrue(result["can_apply"])
        self.assertNotEqual(result["suggested_params"]["size"], "1024x1024")
        value = result["suggested_params"]["size"]
        if value:
            width, height = map(int, value.split("x"))
            self.assertLess(width, height)
        else:
            self.assertTrue(result["warnings"])


if __name__ == "__main__":
    unittest.main()
