"""Derive model-facing image proposal schemas without changing admission or parsing."""
from __future__ import annotations

from copy import deepcopy
import json

from pydantic import ConfigDict, create_model
from pydantic.json_schema import SkipJsonSchema

from ..layered_images import LayeredImageRequest
from ..providers.custom_capabilities import CUSTOM_IMAGE_EDIT_OPTIONS, CUSTOM_IMAGE_GENERATE_OPTIONS, normalize_custom_image_capabilities
from ..schemas import ImageRequest
from .assistant_business_specs import StrictArgs
from .layer_image_admission import LAYER_PLAN

_OPERATION_VALUES = {
    "text_to_image": ("auto", "generate"),
    "image_to_image": ("auto",),
    "image_edit": ("auto", "edit"),
}


def _public_fields(operation):
    """Only declared operation parameters and public gateway reference roles."""
    refs = {role for ref in operation.refs for role in (*ref.roles, ref.provider_field) if role}
    return (operation.params.keys() | refs) & ImageRequest.model_fields.keys()


def _field_schema(base, spec):
    # The published catalog already defines enum/preset values. Do not guess
    # output formats or dimensions from a provider name.
    if spec.kind == "enum" and spec.enum_values:
        return {"enum": list(spec.enum_values)}
    if spec.presets and (spec.kind == "aspect_ratio" or spec.kind == "size" and spec.mode == "preset"):
        return {"type": "string", "enum": [p.value for p in spec.presets]}
    return deepcopy(base)


def _catalog_branches(properties, models, implicit):
    """Group identical operation shapes; one model/operation cannot advertise another's fields."""
    groups = {}
    for entry in models:
        for name, operation in entry.operations.items():
            if not operation.supported or name not in _OPERATION_VALUES:
                continue
            fields = _public_fields(operation) | {"prompt", "n", "operation"}
            visible = {field: _field_schema(properties[field], operation.params[field])
                       if field in operation.params else deepcopy(properties[field]) for field in sorted(fields)}
            visible["operation"] = {"type": "string", "enum": list(_OPERATION_VALUES[name]),
                                    "description": f"Gateway request operation for {name}"}
            required = {"prompt"} | {field for field, param in operation.params.items()
                                     if param.required and field in visible}
            # Omission is only advertised for an existing bound/default choice,
            # never as an arbitrary choice between unrelated models.
            optional_model = implicit is not None and entry.id == implicit.id
            if not optional_model:
                required.add("model")
            shape = {"type": "object", "properties": visible, "required": sorted(required),
                     "additionalProperties": False}
            required_refs = [{field for field in (*ref.roles, ref.provider_field) if field in visible}
                             for ref in operation.refs if ref.required]
            for ref in required_refs:
                if len(ref) == 1:
                    shape["required"].append(next(iter(ref)))
                elif ref:
                    shape.setdefault("allOf", []).append({"anyOf": [{"required": [field]} for field in sorted(ref)]})
            shape["required"] = sorted(set(shape["required"]))
            key = json.dumps(shape, ensure_ascii=False, sort_keys=True)
            group, ids = groups.setdefault(key, (shape, []))
            ids.append(entry.id)
    branches = []
    for shape, ids in groups.values():
        shape["properties"]["model"] = {"type": "string", "enum": sorted(set(ids)),
            "description": "Canonical catalog ID / 目录型号；only omit for a bound or default choice."}
        branches.append(shape)
    return branches


def _custom_branches(properties, channels):
    """Existing adapter fields, with opt-in references, not a fake catalog capability."""
    result = []
    for channel in channels:
        capabilities = normalize_custom_image_capabilities(channel.get("capabilities"))
        for edit in (False, True) if capabilities["image_edit"] else (False,):
            options = CUSTOM_IMAGE_EDIT_OPTIONS if edit else CUSTOM_IMAGE_GENERATE_OPTIONS
            fields = {"prompt", "model", "provider_model", "size", "n", "operation"} | (set(options) - {"user"})
            if edit:
                fields.update(("image", "reference_images"))
                if capabilities["supports_mask"]:
                    fields.add("mask")
            visible = {k: deepcopy(properties[k]) for k in sorted(fields)}
            visible["model"] = {"type": "string", "enum": [f"custom:{channel['id']}"],
                                "description": "Explicit custom channel / 仅用于明确选择的自定义渠道"}
            visible["operation"] = {"type": "string", "enum": ["auto", "edit" if edit else "generate"]}
            required = ["model", "prompt"]
            if not channel.get("has_default"):
                required.append("provider_model")
            shape = {"type": "object", "properties": visible, "required": required, "additionalProperties": False}
            if edit:
                shape["allOf"] = [{"anyOf": [{"required": ["image"]}, {"required": ["reference_images"]}]}]
            result.append(shape)
    return result


def capability_image_proposal_args(models, *, implicit=None, custom_channels=()):
    """Only the advertised schema changes. Old/invalid payloads reach the same validator."""
    models = tuple(models)
    allow_layer = any((m.provider, m.provider_model) in LAYER_PLAN.routes for m in models)
    custom_channels = tuple(custom_channels)

    def expose(schema):
        properties = schema["properties"]
        branches = _catalog_branches(properties, models, implicit)
        branches.extend(_custom_branches(properties, custom_channels))
        if not branches:
            # No invented candidate. A legacy caller still reaches normal
            # admission and gets the existing fixed unavailable/invalid error.
            branches.append({"type": "object", "properties": {"prompt": deepcopy(properties["prompt"])},
                             "required": ["prompt"], "additionalProperties": False,
                             "description": "No configured recommendation; explain unavailable configuration before proposing."})
        schema.clear()
        schema.update(branches[0] if len(branches) == 1 else {"anyOf": branches})

    class PublicImageRequest(ImageRequest):
        model_config = ConfigDict(json_schema_extra=expose)

    # Layer-specific runtime validation remains part of the union even when the
    # current candidates do not expose a layer request to the model.
    layer = LayeredImageRequest if allow_layer else SkipJsonSchema[LayeredImageRequest]
    return create_model("CapabilityImageProposalArgs", __base__=StrictArgs,
                        request=(layer | PublicImageRequest, ...))
