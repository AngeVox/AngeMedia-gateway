from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from angemedia_gateway import config as C  # noqa: E402
from angemedia_gateway.providers.catalog.api import catalog_api_response  # noqa: E402
from angemedia_gateway.providers.catalog.loader import load_provider_catalog  # noqa: E402
from angemedia_gateway.providers.catalog.validation import (  # noqa: E402
    CatalogOperationValidationError,
    operation_provider_field_map,
    validate_operation_params,
    validate_operation_refs,
)
from angemedia_gateway.schemas import ImageRequest  # noqa: E402


CAPABILITIES_JS = ROOT / "app" / "www" / "assets" / "studio" / "lib" / "capabilities.js"
SIZE_CONTROLS_JS = ROOT / "app" / "www" / "assets" / "studio" / "features" / "generate-image" / "size-controls.js"


class CatalogCapabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = load_provider_catalog()
        cls.api_models = {
            item["id"]: item
            for item in catalog_api_response(cls.catalog)["models"]
        }

    def test_modelscope_default_chain_models_project_verified_size_controls(self) -> None:
        expected = {
            "qwen": ("freeform", ("1024x1024", "1328x1328", "1664x928", "928x1664", "1472x1104", "1104x1472", "1584x1056", "1056x1584")),
            "flux": ("freeform", ("1024x1024",)),
            "z-image": ("freeform", ("1024x1024", "1280x720", "720x1280")),
            "z-turbo": ("freeform", ("1024x1024",)),
        }
        for model_id, (mode, presets) in expected.items():
            with self.subTest(model=model_id):
                model = self.catalog.models_by_id[model_id]
                self.assertEqual(model.provider, "modelscope")
                self.assertEqual(model.media_type, "image")
                self.assertEqual(model.size.mode, mode)
                self.assertEqual(model.size.presets, presets)
                self.assertEqual(model.size_presets, presets)

                projected = self.api_models[model_id]
                self.assertEqual(projected["size"]["mode"], mode)
                self.assertEqual(projected["size"]["presets"], projected["size_presets"])
                self.assertEqual(projected["size_presets"], list(presets))

        z_image = self.catalog.models_by_id["z-image"]
        self.assertEqual(z_image.size.min_width, 64)
        self.assertEqual(z_image.size.max_width, 2048)
        self.assertEqual(z_image.size.min_height, 64)
        self.assertEqual(z_image.size.max_height, 2048)
        self.assertEqual(z_image.size.min_pixels, 512 * 512)
        self.assertEqual(z_image.size.max_pixels, 2048 * 2048)

    def test_release_image_models_have_verified_size_controls(self) -> None:
        unverified_size_models = [
            model.id
            for model in self.catalog.models
            if model.media_type == "image"
            and model.status == "release"
            and model.selectable
            and not model.size_presets
        ]
        self.assertEqual(unverified_size_models, [])

    def test_kolors_catalog_presets_match_runtime_adapter_allowlist(self) -> None:
        kolors = self.catalog.models_by_id["kolors"]
        self.assertEqual(kolors.provider, "siliconflow")
        self.assertEqual(set(kolors.size_presets), C.KOLORS_SIZES)
        self.assertEqual(kolors.size.mode, "preset")
        self.assertEqual(kolors.size.presets, kolors.size_presets)

    def test_kolors_text_to_image_operation_metadata_is_projected_safely(self) -> None:
        kolors = self.catalog.models_by_id["kolors"]
        operation = kolors.operations["text_to_image"]

        self.assertTrue(operation.supported)
        self.assertEqual(operation.refs, ())
        self.assertEqual(operation.params["prompt"].provider_field, "prompt")
        self.assertEqual(operation.params["size"].provider_field, "image_size")
        self.assertEqual(operation.params["negative_prompt"].provider_field, "negative_prompt")
        self.assertEqual(operation.params["seed"].provider_field, "seed")
        self.assertEqual(operation.params["seed"].min, 0)
        self.assertEqual(operation.params["seed"].max, 9999999999)
        self.assertEqual(operation.params["steps"].provider_field, "num_inference_steps")
        self.assertEqual(operation.params["steps"].min, 1)
        self.assertEqual(operation.params["steps"].max, 100)
        self.assertEqual(operation.params["steps"].default, 20)
        self.assertEqual(operation.params["guidance"].provider_field, "guidance_scale")
        self.assertEqual(operation.params["guidance"].min, 0)
        self.assertEqual(operation.params["guidance"].max, 20)
        self.assertEqual(operation.params["guidance"].default, 7.5)
        self.assertEqual(
            [preset.value for preset in operation.params["size"].presets],
            list(kolors.size_presets),
        )

        projected = self.api_models["kolors"]["operations"]["text_to_image"]
        self.assertEqual(projected["params"]["size"]["presets"][0], {"value": "1024x1024", "label": "1:1"})
        self.assertEqual(projected["params"]["steps"]["provider_field"], "num_inference_steps")
        self.assertEqual(projected["params"]["guidance"]["provider_field"], "guidance_scale")
        self.assertEqual(projected["refs"], [])
        rendered = str(projected).lower()
        for forbidden in ("api_key", "credential", "secret", "token"):
            self.assertNotIn(forbidden, rendered)

    def test_kolors_image_to_image_operation_declares_gateway_materialized_reference(self) -> None:
        kolors = self.catalog.models_by_id["kolors"]
        operation = kolors.operations["image_to_image"]

        self.assertTrue(kolors.capabilities["image_to_image"])
        self.assertTrue(operation.supported)
        self.assertEqual(
            [preset.value for preset in operation.params["size"].presets],
            list(kolors.size_presets),
        )
        self.assertEqual(len(operation.refs), 1)
        ref = operation.refs[0]
        self.assertEqual(ref.roles, ("input_image", "image", "reference_images"))
        self.assertEqual(ref.provider_field, "images")
        self.assertEqual(ref.formats, ("url", "data_url"))
        self.assertEqual(ref.provider_format, "data_url")
        self.assertTrue(ref.required)
        self.assertEqual(ref.max_total, 1)

        projected = self.api_models["kolors"]["operations"]["image_to_image"]
        self.assertEqual(projected["refs"][0]["roles"], ["input_image", "image", "reference_images"])
        self.assertEqual(projected["refs"][0]["provider_field"], "images")
        self.assertEqual(projected["refs"][0]["max_count"], 1)
        self.assertEqual(projected["refs"][0]["formats"], ["url", "data_url"])
        self.assertEqual(projected["refs"][0]["provider_format"], "data_url")
        self.assertTrue(projected["refs"][0]["required"])
        rendered = str(projected).lower()
        for forbidden in ("api_key", "credential", "secret", "token"):
            self.assertNotIn(forbidden, rendered)

    def test_siliconflow_qwen_edit_declares_three_reference_slots_without_size(self) -> None:
        model = self.catalog.models_by_id["siliconflow-qwen-edit-2509"]
        self.assertEqual(model.provider, "siliconflow")
        self.assertEqual(model.provider_model, "Qwen/Qwen-Image-Edit-2509")
        self.assertEqual(model.status, "experimental")
        self.assertEqual(model.size_presets, ())
        self.assertEqual(set(model.operations), {"image_edit"})
        operation = model.operations["image_edit"]
        self.assertNotIn("size", operation.params)
        self.assertEqual(set(operation.params), {"prompt", "negative_prompt", "seed", "steps"})
        ref = operation.refs[0]
        self.assertEqual(ref.provider_field, "images")
        self.assertEqual(ref.max_total, 3)
        self.assertEqual(ref.provider_format, "data_url")
        self.assertTrue(ref.required)

    def test_modelscope_operations_declare_only_supported_submit_fields(self) -> None:
        for model_id in ("qwen", "flux", "z-image", "z-turbo"):
            with self.subTest(model=model_id):
                operation = self.catalog.models_by_id[model_id].operations["text_to_image"]
                expected = {"prompt", "size", "seed", "steps"}
                if model_id in {"qwen", "z-image"}: expected.add("negative_prompt")
                self.assertEqual(set(operation.params), expected)
                self.assertEqual(operation.params["prompt"].provider_field, "prompt")
                self.assertEqual(operation.params["size"].provider_field, "size")
                self.assertEqual(operation.refs, ())
                self.assertEqual(set(self.api_models[model_id]["operations"]), {"text_to_image"})

    def test_modelscope_qwen_edit_declares_multi_reference_without_unverified_size(self) -> None:
        model = self.catalog.models_by_id["qwen-edit-2511"]
        self.assertEqual(model.provider, "modelscope")
        self.assertEqual(model.provider_model, "Qwen/Qwen-Image-Edit-2511")
        self.assertEqual(model.status, "experimental")
        self.assertTrue(model.selectable)
        self.assertEqual(model.size_presets, ())
        self.assertEqual(set(model.operations), {"image_edit"})
        operation = model.operations["image_edit"]
        self.assertEqual(set(operation.params), {"prompt", "seed", "steps", "negative_prompt"})
        self.assertEqual(operation.params["prompt"].provider_field, "prompt")
        self.assertEqual(len(operation.refs), 1)
        ref = operation.refs[0]
        self.assertEqual(ref.roles, ("image", "reference_images", "images"))
        self.assertEqual(ref.provider_field, "image_url")
        self.assertEqual(ref.formats, ("url", "data_url"))
        self.assertEqual(ref.provider_format, "data_url")
        self.assertEqual(ref.max_total, 10)
        self.assertTrue(ref.required)

    def test_pollinations_edit_model_is_explicit_and_reference_bounded(self) -> None:
        model = self.catalog.models_by_id["pollinations-edit"]
        self.assertEqual(model.provider, "pollinations")
        self.assertEqual(model.provider_model, "p-image-edit")
        self.assertEqual(model.status, "experimental")
        self.assertEqual(set(model.operations), {"image_edit"})
        operation = model.operations["image_edit"]
        self.assertEqual(operation.params["quality"].enum_values, ("standard", "hd", "low", "medium", "high"))
        ref = operation.refs[0]
        self.assertEqual(ref.provider_field, "image")
        self.assertEqual(ref.formats, ("url", "data_url"))
        self.assertEqual(ref.provider_format, "data_url")
        self.assertEqual(ref.max_total, 5)
        self.assertTrue(ref.required)

    def test_agnes_image_operations_match_documented_capabilities(self) -> None:
        expected_sizes = {
            "agnes-2-0": ("1024x768", "1024x1024", "768x1024", "1280x720", "2048x1536"),
            "agnes-2-1": (
                "1024x768", "1024x1024", "768x1024", "1280x720",
                "720x1280", "1536x1024", "1024x1536", "4096x4096",
            ),
        }
        expected_bounds = {
            "agnes-2-0": (512, 2048, 3_145_728),
            "agnes-2-1": (512, 4096, 16_777_216),
        }
        for model_id, presets in expected_sizes.items():
            with self.subTest(model=model_id):
                model = self.catalog.models_by_id[model_id]
                self.assertEqual(model.provider, "agnes_image")
                self.assertEqual(model.media_type, "image")
                self.assertEqual(model.size.mode, "freeform")
                self.assertEqual(model.size_presets, presets)
                minimum, maximum, max_pixels = expected_bounds[model_id]
                self.assertEqual((model.size.min_width, model.size.min_height), (minimum, minimum))
                self.assertEqual((model.size.max_width, model.size.max_height), (maximum, maximum))
                self.assertEqual(model.size.min_pixels, 512 * 512)
                self.assertEqual(model.size.max_pixels, max_pixels)
                self.assertEqual(set(model.operations), {"text_to_image", "image_to_image"})
                for operation_name in ("text_to_image", "image_to_image"):
                    operation = model.operations[operation_name]
                    self.assertTrue(operation.supported)
                    self.assertEqual(operation.params["prompt"].provider_field, "prompt")
                    self.assertEqual(operation.params["size"].provider_field, "size")
                    operation_presets = presets
                    if model_id == "agnes-2-1":
                        operation_presets = ("1K", "2K", "3K", "4K", *presets)
                    self.assertEqual(
                        tuple(preset.value for preset in operation.params["size"].presets),
                        operation_presets,
                    )
                    self.assertEqual(operation.params["size"].mode, "freeform")

                ref = model.operations["image_to_image"].refs[0]
                self.assertEqual(ref.provider_field, "image")
                self.assertEqual(ref.roles, ("image", "reference_images", "images"))
                self.assertEqual(ref.formats, ("url", "data_url"))
                self.assertEqual(ref.provider_format, "data_url")
                self.assertEqual(ref.max_total, 4)
                self.assertTrue(ref.required)

        agnes_20 = self.catalog.models_by_id["agnes-2-0"]
        agnes_21 = self.catalog.models_by_id["agnes-2-1"]
        self.assertIn("seed", agnes_20.operations["text_to_image"].params)
        self.assertIn("seed", agnes_20.operations["image_to_image"].params)
        self.assertNotIn("seed", agnes_21.operations["text_to_image"].params)
        self.assertNotIn("seed", agnes_21.operations["image_to_image"].params)

        projected_20 = self.api_models["agnes-2-0"]["operations"]
        projected_21 = self.api_models["agnes-2-1"]["operations"]
        self.assertIn("seed", projected_20["text_to_image"]["params"])
        self.assertNotIn("seed", projected_21["text_to_image"]["params"])
        self.assertEqual(projected_20["image_to_image"]["refs"][0]["provider_format"], "data_url")

        size_spec = agnes_21.operations["text_to_image"].params["size"]
        ratio_spec = agnes_21.operations["text_to_image"].params["aspect_ratio"]
        self.assertEqual([item.value for item in size_spec.presets[:4]], ["1K", "2K", "3K", "4K"])
        self.assertEqual(ratio_spec.provider_field, "ratio")
        self.assertTrue(ratio_spec.allow_with_size)
        validate_operation_params(
            ImageRequest(
                prompt="cat",
                model="agnes-image-2.1-flash",
                size="2K",
                aspect_ratio="16:9",
            ),
            agnes_21,
            "text_to_image",
        )
        with self.assertRaisesRegex(CatalogOperationValidationError, "supported size string"):
            validate_operation_params(
                ImageRequest(
                    prompt="cat",
                    model="agnes-image-2.1-flash",
                    size="5K",
                    aspect_ratio="16:9",
                ),
                agnes_21,
                "text_to_image",
            )

    def test_kolors_operation_validator_accepts_valid_and_rejects_out_of_range_params(self) -> None:
        kolors = self.catalog.models_by_id["kolors"]
        validate_operation_params(
            ImageRequest(
                prompt="cat",
                model="kolors",
                size="1024x1024",
                negative_prompt="blur",
                seed=123,
                steps=20,
                guidance=7.5,
            ),
            kolors,
            "text_to_image",
        )

        invalid_cases = [
            {"steps": 200},
            {"guidance": 999},
            {"seed": -1},
            {"size": "1536x1024"},
        ]
        for overrides in invalid_cases:
            with self.subTest(overrides=overrides):
                payload = {"prompt": "cat", "model": "kolors", "size": "1024x1024"}
                payload.update(overrides)
                with self.assertRaises(CatalogOperationValidationError):
                    validate_operation_params(ImageRequest(**payload), kolors, "text_to_image")

    def test_kolors_operation_provider_field_map_matches_siliconflow_payload(self) -> None:
        kolors = self.catalog.models_by_id["kolors"]
        self.assertEqual(
            operation_provider_field_map(kolors, "text_to_image"),
            {
                "prompt": "prompt",
                "size": "image_size",
                "negative_prompt": "negative_prompt",
                "seed": "seed",
                "steps": "num_inference_steps",
                "guidance": "guidance_scale",
            },
        )

    def test_mock_aspect_ratio_schema_projection_and_validation(self) -> None:
        mock = self.catalog.models_by_id["mock"]
        spec = mock.operations["text_to_image"].params["aspect_ratio"]
        self.assertEqual(spec.kind, "aspect_ratio")
        self.assertEqual(spec.mode, "preset")
        self.assertEqual(spec.provider_field, "output_aspect_ratio")
        self.assertEqual(spec.default, "1:1")
        self.assertFalse(spec.allow_with_size)
        self.assertEqual([preset.value for preset in spec.presets], ["1:1", "16:9", "9:16"])

        projected = self.api_models["mock"]["operations"]["text_to_image"]["params"]["aspect_ratio"]
        self.assertEqual(projected["provider_field"], "output_aspect_ratio")
        self.assertEqual(projected["default"], "1:1")
        self.assertFalse(projected["allow_with_size"])
        self.assertEqual(projected["presets"][1], {"value": "16:9", "label": "16:9"})
        self.assertEqual(
            operation_provider_field_map(mock, "text_to_image")["aspect_ratio"],
            "output_aspect_ratio",
        )

        validate_operation_params(
            ImageRequest(prompt="cat", model="mock", aspect_ratio="16:9"),
            mock,
            "text_to_image",
        )
        with self.assertRaisesRegex(CatalogOperationValidationError, "unsupported preset"):
            validate_operation_params(
                ImageRequest(prompt="cat", model="mock", aspect_ratio="4:3"),
                mock,
                "text_to_image",
            )
        with self.assertRaisesRegex(CatalogOperationValidationError, "cannot be used together"):
            validate_operation_params(
                ImageRequest(prompt="cat", model="mock", size="1024x1024", aspect_ratio="16:9"),
                mock,
                "text_to_image",
            )

        qwen = self.catalog.models_by_id["qwen"]
        with self.assertRaisesRegex(CatalogOperationValidationError, "aspect_ratio is not supported"):
            validate_operation_params(
                ImageRequest(prompt="cat", model="qwen", aspect_ratio="16:9"),
                qwen,
                "text_to_image",
            )

    def test_seedream_exposes_only_confirmed_t2i_freeform_capabilities(self) -> None:
        model = self.catalog.models_by_id["seedream-3"]
        self.assertEqual(model.provider, "bytedance")
        self.assertEqual(model.provider_model, "seedream-3-0-t2i-250415")
        self.assertEqual(model.media_type, "image")
        self.assertEqual(model.status, "experimental")
        self.assertEqual(set(model.operations), {"text_to_image"})
        operation = model.operations["text_to_image"]
        self.assertEqual(set(operation.params), {"prompt", "size", "seed"})
        self.assertEqual(operation.params["size"].mode, "freeform")
        self.assertEqual((model.size.min_width, model.size.max_width), (512, 2048))
        self.assertEqual((model.size.min_height, model.size.max_height), (512, 2048))
        self.assertEqual(operation.params["seed"].min, 0)
        self.assertEqual(operation.params["seed"].max, 2147483647)
        self.assertNotIn("aspect_ratio", operation.params)
        self.assertEqual(operation.refs, ())
        self.assertNotIn("image_to_image", model.operations)

        projected = self.api_models["seedream-3"]["operations"]["text_to_image"]
        self.assertEqual(projected["params"]["size"]["mode"], "freeform")
        self.assertNotIn("aspect_ratio", projected["params"])
        self.assertEqual(projected["refs"], [])

    def test_seedream_5_models_expose_verified_edit_size_and_output_controls(self) -> None:
        expected = {
            "seedream-5-pro": (10, 921600, 4624220, {"1K", "1.5K", "2K"}),
            "seedream-5-flash": (10, 921600, 4624220, {"1K", "1.5K", "2K"}),
            "seedream-5-lite": (14, 3686400, 16777216, {"2K", "3K", "4K"}),
        }
        for model_id, (max_refs, min_pixels, max_pixels, tiers) in expected.items():
            with self.subTest(model=model_id):
                model = self.catalog.models_by_id[model_id]
                self.assertEqual(model.provider, "bytedance")
                self.assertEqual(model.status, "release")
                self.assertEqual(set(model.operations), {"text_to_image", "image_edit"})
                self.assertEqual(model.size.min_pixels, min_pixels)
                self.assertEqual(model.size.max_pixels, max_pixels)
                self.assertEqual(model.size.max_aspect_ratio, 16)
                for operation_name in ("text_to_image", "image_edit"):
                    operation = model.operations[operation_name]
                    self.assertEqual(operation.params["output_format"].enum_values, ("png", "jpeg"))
                    self.assertEqual(operation.params["watermark"].kind, "bool")
                    named_tiers = {item.value for item in operation.params["size"].presets if item.value.endswith("K")}
                    self.assertEqual(named_tiers, tiers)
                ref = model.operations["image_edit"].refs[0]
                self.assertEqual(ref.provider_field, "image")
                self.assertEqual(ref.provider_format, "data_url")
                self.assertEqual(ref.formats, ("url", "data_url"))
                self.assertEqual(ref.max_total, max_refs)
                self.assertTrue(ref.required)

    def test_seedream_url_refs_accept_relay_capable_local_inputs_but_reject_private_urls(self) -> None:
        model = self.catalog.models_by_id["seedream-5-lite"]
        for reference in (
            "/uploads/reference.png",
            "data:image/png;base64,iVBORw0KGgo=",
            "https://example.test/reference.png",
        ):
            with self.subTest(reference=reference):
                validate_operation_refs(
                    ImageRequest(
                        prompt="edit",
                        model="seedream-5-lite",
                        operation="edit",
                        reference_images=[reference],
                    ),
                    model,
                    "image_edit",
                )

        for reference in (
            "http://127.0.0.1/private.png",
            "http://192.168.1.2/private.png",
            "file:///tmp/reference.png",
            "D:/reference.png",
        ):
            with self.subTest(reference=reference):
                with self.assertRaises(CatalogOperationValidationError):
                    validate_operation_refs(
                        ImageRequest(
                            prompt="edit",
                            model="seedream-5-lite",
                            operation="edit",
                            reference_images=[reference],
                        ),
                        model,
                        "image_edit",
                    )

    def test_modelscope_operation_validation_rejects_unverified_params_and_sizes(self) -> None:
        qwen = self.catalog.models_by_id["qwen"]
        validate_operation_params(
            ImageRequest(prompt="cat", model="qwen", size="1664x928"),
            qwen,
            "text_to_image",
        )
        for overrides in ({"size": "63x512"}, {"size": "1665x512"}, {"seed": 2147483648}, {"steps": 101}, {"guidance": 4.0}):
            with self.subTest(model="qwen", overrides=overrides):
                payload = {"prompt": "cat", "model": "qwen", "size": "1024x1024"}
                payload.update(overrides)
                with self.assertRaises(CatalogOperationValidationError):
                    validate_operation_params(ImageRequest(**payload), qwen, "text_to_image")

        z_image = self.catalog.models_by_id["z-image"]
        validate_operation_params(
            ImageRequest(prompt="cat", model="z-image", size="720x1280"),
            z_image,
            "text_to_image",
        )
        for size in ("63x1024", "2049x1024", "256x256"):
            with self.subTest(model="z-image", size=size):
                with self.assertRaises(CatalogOperationValidationError):
                    validate_operation_params(
                        ImageRequest(prompt="cat", model="z-image", size=size),
                        z_image,
                        "text_to_image",
                    )

    def test_generate_image_size_options_remain_catalog_driven_with_custom_override(self) -> None:
        capabilities_source = CAPABILITIES_JS.read_text(encoding="utf-8")
        size_controls_source = SIZE_CONTROLS_JS.read_text(encoding="utf-8")
        self.assertIn("imageSizeOptions(model)", size_controls_source)
        self.assertIn("model?.size_presets", capabilities_source)
        self.assertIn("{ value: 'custom', label: 'Custom' }", capabilities_source)
        self.assertIn("validateCustomSize", size_controls_source)

    def test_default_image_submit_contract_remains_model_and_size_based(self) -> None:
        qwen = self.api_models["qwen"]
        self.assertEqual(qwen["provider_id"], "modelscope")
        self.assertEqual(qwen["provider_model"], "Qwen/Qwen-Image-2512")
        self.assertEqual(qwen["size_presets"][0], "1024x1024")
        self.assertEqual(qwen["size"]["presets"], qwen["size_presets"])
        self.assertNotIn("provider", qwen)


if __name__ == "__main__":
    unittest.main()
