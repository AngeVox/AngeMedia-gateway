"""The local display overlay cannot widen the bundled adapter or address space."""
import copy
import json
from pathlib import Path
import sys
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from angemedia_gateway.providers.catalog.content_guard import MAX_OVERLAY_BYTES, apply_display_overlay
from angemedia_gateway.providers.catalog.errors import CatalogValidationError
from angemedia_gateway.providers.catalog.loader import CATALOG_DIR


class DisplayOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.providers = (CATALOG_DIR / "providers.yaml").read_bytes()
        cls.models = (CATALOG_DIR / "models.yaml").read_bytes()

    def apply(self, data, *, bundle=None):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        return apply_display_overlay(raw, bundled_providers=self.providers if bundle is None else bundle,
                                     bundled_models=self.models)

    def test_only_requested_label_changes_other_fields_and_model_order_are_identical(self):
        data = {"schema_version": 1, "models": {"kolors": "图像 A-2.5", "openai-flare": "Flare 2.5"}, "providers": {"siliconflow": "图像渠道"}}
        result = self.apply(data)
        for group, orig, updated in zip(("providers", "models"), (self.providers, self.models), result):
            expected = copy.deepcopy(yaml.safe_load(orig))
            for row in expected[group]:
                if row["id"] in data[group]:
                    row["display_name"] = data[group][row["id"]]
            self.assertEqual(yaml.safe_load(updated), expected)
        self.assertEqual(result, self.apply(dict(reversed(list(data.items())))))
        self.assertEqual(self.apply({"schema_version": 1, "models": {}}), (self.providers, self.models))

    def test_fields_that_affect_execution_are_not_update_fields(self):
        for key in ("base_url", "api_key", "adapter_id", "provider_model", "credential_keys", "default_chain_order",
                    "provider_field", "capabilities", "extra_allowlist", "operations", "notes", "policy", "sources",
                    "status", "aliases", "selectable", "size", "download_url"):
            with self.subTest(key=key):
                with self.assertRaises(CatalogValidationError):
                    self.apply({"schema_version": 1, "models": {}, key: "not allowed"})
                with self.assertRaises(CatalogValidationError):
                    self.apply({"schema_version": 1, "models": {"kolors": {key: "not allowed"}}})
        for group, key in (("providers","custom:test"), ("models","unknown"), ("models","KOLORS")):
            with self.subTest(key=key), self.assertRaises(CatalogValidationError):
                self.apply({"schema_version": 1, group: {key: "label"}})

    def test_bounded_strict_json_and_plain_labels(self):
        bad = [b'{"schema_version":1,"models":{},"models":{}}', b'{"schema_version":1,"models":{"x":"a","x":"b"}}',
               b'schema_version: 1', b'[]', b'\xff', b' '*(MAX_OVERLAY_BYTES+1), b'[[[['*900,
               {"schema_version": True, "models": {}}, {"schema_version": 2, "models": {}},
               {"schema_version": 1}, {"schema_version": 1,"models": []},
               {"schema_version": 1, "models": {str(i): "a" for i in range(257)}}]
        bad += [{"schema_version": 1, "models": {"kolors": s}} for s in
                ("", "  ", ".", "A"*129, "line\nbreak", "name\x00", "A\u202eB", "<span>Name</span>", " label", 1)]
        for i, item in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(CatalogValidationError):
                self.apply(item)

    def test_explicit_duplicate_in_trusted_source_rejected_but_bundled_yaml_merges_work(self):
        duplicate = b"providers:\n- id: a\n  display_name: First\n  display_name: Second\n"
        with self.assertRaises(CatalogValidationError):
            self.apply({"schema_version": 1, "providers": {"a": "Third"}}, bundle=duplicate)
        # Changing a label on an anchored row may not accidentally rename its merged variants.
        m = yaml.safe_load(self.apply({"schema_version": 1, "models":{"openai-flare":"Display Only"}})[1])
        rows = {x["id"]: x["display_name"] for x in m["models"]}
        self.assertEqual(rows["openai-flare"], "Display Only")
        self.assertNotEqual(rows["openai-26-sunburst"], "Display Only")
