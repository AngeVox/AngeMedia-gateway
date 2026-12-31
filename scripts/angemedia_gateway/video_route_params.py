"""Project a selected video model's declared options, without submitting a task."""
from typing import Any

from .providers.catalog.schema import ModelCatalogEntry
from .video_models import AgnesVideoProfile


def video_route_mode(input_mode: str, profile: AgnesVideoProfile | None, *, explicit_roles: bool = False) -> str:
    if input_mode == "t2v":
        return "text"
    if not profile or input_mode == "first_last_frame" or (explicit_roles and input_mode in {"first_frame", "last_frame"}):
        return "keyframe"
    return "reference"


def video_image_limit(entry: ModelCatalogEntry, profile: AgnesVideoProfile | None, mode: str) -> int | None:
    if not profile:
        return entry.ref_input_spec.max_total
    return 2 if mode == "keyframe" else profile.max_images


def video_route_params(entry: ModelCatalogEntry, *, size: str | None, mode: str,
                       advice: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
    values: dict[str, Any] = {}
    unsupported_size = False
    for name, spec in entry.param_specs.items():
        if not spec.enum_values:
            continue
        proposed = (advice or {}).get(name)
        if name == "mode":
            proposed = mode
        elif name == "size" and size:
            proposed = size
        match = next((item for item in spec.enum_values
                      if str(item).casefold() == str(proposed or "").strip().casefold()), None)
        if name == "size" and size and match is None:
            unsupported_size = True
        else:
            values[name] = match if match is not None else spec.default
    return values, unsupported_size
