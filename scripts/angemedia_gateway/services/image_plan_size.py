"""Image draft canvas suggestions derived from the selected operation's catalog."""
from __future__ import annotations

import re

from ..model_routes import resolve_catalog_selection
from ..providers.catalog.validation import (
    CatalogOperationValidationError, image_operation_for_request, validate_operation_params,
)
from .prompt_constraints import QUOTES
from .plan_selection import matches_requested_references


def image_operation(req, model):
    context = req.reference_context
    if context:
        operation = {"text_to_image": "generate", "image_edit": "edit", "image_to_image": "auto"}[context.operation]
        fields = {role: ["placeholder"] * count for role, count in context.roles.items() if count}
    else:
        operation, fields = "auto", {"reference_images": ["placeholder"] * min(len(req.images or []), 32)}
    return image_operation_for_request({"operation": operation, **fields}, model)


def image_size_options(model, req):
    operation = model.operations.get(image_operation(req, model))
    spec = operation.params.get("size") if operation and operation.supported else None
    return spec


def _canvas(text):
    outside = QUOTES.sub(" ", text or "")
    # Canvas descriptions, not "portrait of" (a subject). Multiple different
    # orientations/ratios are ambiguous; don't silently select one of them.
    portrait = bool(re.search(r"竖版|竖屏|纵向(?:海报|画幅|构图)|\b(?:vertical|portrait[- ]oriented)[ -](?:poster|banner|canvas|image|format|wallpaper)|\bportrait (?:format|poster|canvas|banner)\b", outside, re.I))
    landscape = bool(re.search(r"横版|横屏|横幅|横向(?:海报|画幅|构图)|\b(?:horizontal|landscape[- ]oriented)[ -](?:poster|banner|canvas|image|format|wallpaper)|\blandscape (?:format|poster|canvas|banner)\b", outside, re.I))
    square = bool(re.search(r"正方形(?:画幅|海报|构图)|方形(?:画幅|海报)|\bsquare (?:canvas|poster|format|image)\b", outside, re.I))
    kinds = {key for key, found in (("portrait", portrait), ("landscape", landscape), ("square", square)) if found}
    # Explicit small-integer aspect ratios, not arbitrary times/numbers
    # in prose. Require a ratio keyword or a ratio followed by a canvas noun.
    # Tie post-delimiter whitespace to the delimiter. Otherwise, without
    # a delimiter, adjacent whitespace quantifiers repeatedly split one run.
    ratios = {tuple(map(int, pair)) for pair in re.findall(
        r"(?:比例|画幅|宽高比|aspect ratio|ratio)\s*(?:[:：]\s*)?([1-9]\d?)[:：]([1-9]\d?)(?!\d)", outside, re.I)}
    ratios.update(tuple(map(int, pair)) for pair in re.findall(
        r"(?<!\d)([1-9]\d?)[:：]([1-9]\d?)\s*(?:横版|竖版|海报|画幅|poster|banner|canvas|aspect ratio)", outside, re.I))
    if len(kinds) > 1 or len(ratios) > 1:
        return "ambiguous", None
    orientation = next(iter(kinds), None)
    ratio = next(iter(ratios), None)
    if ratio:
        inferred = "portrait" if ratio[0] < ratio[1] else "landscape" if ratio[0] > ratio[1] else "square"
        if orientation and orientation != inferred:
            return "ambiguous", None
        orientation = inferred
    return orientation, ratio


def _dimensions(size):
    match = re.fullmatch(r"([1-9]\d{1,3})x([1-9]\d{1,3})", size or "")
    return tuple(map(int, match.groups())) if match else None


def _fits(size, orientation, ratio):
    if not orientation:
        return True
    if orientation == "ambiguous":
        return False
    dims = _dimensions(size)
    if not dims:
        return False
    width, height = dims
    if ratio and width * ratio[1] != height * ratio[0]:
        return False
    return {"portrait": width < height, "landscape": width > height, "square": width == height}[orientation]


def image_plan_size(req, route, proposed=None):
    """Return size + warnings. Never promise a dimension without catalog evidence."""
    original = (req.context or {}).get("current_prompt")
    orientation, ratio = _canvas(req.prompt)
    if not orientation:
        orientation, ratio = _canvas(original if isinstance(original, str) else "")
    zh = req.language == "zh" or req.language == "auto" and bool(re.search(r"[\u4e00-\u9fff]", req.prompt))
    def warn():
        return ("暂无与当前画幅和所选操作都匹配的尺寸建议；请在生成表单核对尺寸，原设置不变。"
                if zh else "No size recommendation matches both the requested canvas and the selected operation. Check size in the generation form; existing settings stay unchanged.")
    model = resolve_catalog_selection(route["model"], "image") if route.get("model") else None
    if not model or not matches_requested_references(req, model):
        return None, [warn()] if orientation or proposed or req.size else []
    try:
        spec = image_size_options(model, req)
    except CatalogOperationValidationError:
        spec = None
    if spec is None:
        return None, [warn()] if orientation or proposed or req.size else []

    def valid(value):
        if not isinstance(value, str) or not value or not _fits(value, orientation, ratio):
            return False
        try:
            validate_operation_params({"prompt": "placeholder", "size": value},
                                      model, image_operation(req, model))
            return True
        except CatalogOperationValidationError:
            return False

    # A form's explicit value is not a suggestion to overwrite.
    if req.size:
        return (req.size, []) if valid(req.size) else (None, [warn()])
    if valid(proposed):
        return proposed, []
    # Choose from declared presets; a freeform default is only a candidate
    # after passing the same operation validator. No provider-name branching.
    preference = {"portrait": "960x1280", "landscape": "1536x1024", "square": "1024x1024"}.get(orientation, "1024x1024")
    presets = [preset.value for preset in spec.presets]
    candidates = ([spec.default] if spec.default else []) + presets
    if spec.mode == "freeform":
        candidates.insert(0, preference)
    target = next((value for value in candidates if valid(value)), None)
    return (target, []) if target else (None, [warn()])
