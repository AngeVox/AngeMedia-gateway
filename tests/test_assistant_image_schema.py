"""Model-visible schema is derived from operation contracts without modifying runtime parsing."""
from dataclasses import replace
import json
import unittest

from langchain_core.utils.function_calling import convert_to_openai_tool

from angemedia_gateway.providers.catalog.snapshot import get_catalog
from angemedia_gateway.services.assistant_action_tools import action_tools
from angemedia_gateway.services.assistant_image_schema import capability_image_proposal_args


def _wire(models, *, implicit=None, custom_channels=()):
    schema = capability_image_proposal_args(models, implicit=implicit, custom_channels=custom_channels)
    tool = next(t for t in action_tools(image_schema=schema) if t.name == "propose_image")
    return tool, convert_to_openai_tool(tool)["function"]["parameters"]


def _model_branches(value, model):
    if isinstance(value, dict):
        properties = value.get("properties", {})
        selector = properties.get("model", {})
        if model in selector.get("enum", []) or selector.get("const") == model:
            yield value
        for item in value.values():
            yield from _model_branches(item, model)
    elif isinstance(value, list):
        for item in value:
            yield from _model_branches(item, model)


class AssistantImageSchemaTest(unittest.TestCase):
    def models(self, *ids):
        catalog = get_catalog()
        return [catalog.models_by_id[name] for name in ids]

    def test_only_catalog_fields_are_advertised_but_runtime_preserves_old_invalid_arguments(self):
        models = self.models("agnes-2-5", "agnes-2-1", "agnes-2-0")
        for choices in (models[:1], models):
            tool, wire = _wire(choices, implicit=models[0])
            payload = json.dumps(wire)
            for field in ("negative_prompt", "output_format", "watermark", "provider_model", "max_images", "runtime"):
                self.assertNotIn(f'"{field}"', payload)
            for field in ("prompt", "n", "model", "size", "aspect_ratio"):
                self.assertIn(f'"{field}"', payload)
            # Schema filtering only affects model-facing hints. The handler
            # cannot lose a hidden field and accidentally approve a changed task.
            old = {"prompt": "窗边帆船", "model": "agnes-2-5", "negative_prompt": "无人",
                   "provider_model": "different", "output_format": "png", "watermark": False}
            self.assertEqual(tool.args_schema.model_validate({"request": old}).request.model_dump(exclude_unset=True), old)

    def test_multi_model_branches_do_not_advertise_other_models_fields(self):
        models = self.models("agnes-2-5", "openai-26-flare", "seedream-5-5", "kolors")
        _, wire = _wire(models)
        agnes = list(_model_branches(wire, "agnes-2-5"))
        self.assertTrue(agnes)
        for branch in agnes:
            self.assertNotIn("negative_prompt", branch["properties"])
            self.assertNotIn("output_format", branch["properties"])
            self.assertIn("model", branch["required"])
        openai = list(_model_branches(wire, "openai-26-flare"))
        self.assertTrue(any("markup" in shape["properties"] and shape.get("allOf") for shape in openai))
        formats = [format for shape in openai for format in shape["properties"].get("output_format", {}).get("enum", [])]
        self.assertIn("gif", formats)
        self.assertIn("svg", formats)
        layers = list(_model_branches(wire, "seedream-5-5"))
        self.assertTrue(any("max_images" in shape["properties"] for shape in layers))
        kolors = list(_model_branches(wire, "kolors"))
        self.assertTrue(any("negative_prompt" in shape["properties"] for shape in kolors))

    def test_custom_branch_preserves_upstream_mapping_and_respects_local_declaration(self):
        models = self.models("agnes-2-5")
        custom = [{"id": "text", "has_default": True, "capabilities": {}},
                  {"id": "edit", "has_default": False, "capabilities": {"image_edit": True, "supports_mask": True}}]
        tool, wire = _wire(models, implicit=models[0], custom_channels=custom)
        for shape in _model_branches(wire, "agnes-2-5"):
            self.assertNotIn("provider_model", shape["properties"])
        text = list(_model_branches(wire, "custom:text"))
        self.assertEqual(len(text), 1)
        self.assertIn("provider_model", text[0]["properties"])
        self.assertNotIn("image", text[0]["properties"])
        self.assertNotIn("output_format", text[0]["properties"])
        edit = list(_model_branches(wire, "custom:edit"))
        self.assertEqual(len(edit), 2)
        self.assertTrue(any("mask" in shape["properties"] for shape in edit))
        self.assertTrue(all("provider_model" in shape["required"] for shape in edit))
        raw = {"prompt": "山谷", "model": "custom:text", "provider_model": "explicit"}
        self.assertEqual(tool.args_schema.model_validate({"request": raw}).request.model_dump(exclude_unset=True), raw)

    def test_schema_recomputes_changed_catalog_operation_without_cross_turn_cache(self):
        original = self.models("agnes-2-5")[0]
        _, before = _wire([original], implicit=original)
        # Two independent snapshots may expose different fields. Neither class
        # may reuse the previous operation projection by model ID alone.
        changed = replace(original, operations={
            name: replace(operation, params={field: spec for field, spec in operation.params.items() if field != "size"})
            for name, operation in original.operations.items()})
        _, after = _wire([changed], implicit=changed)
        _, restored = _wire([original], implicit=original)
        self.assertNotIn('"size"', json.dumps(after))
        self.assertEqual(restored, before)
        self.assertIn('"size"', json.dumps(before))
