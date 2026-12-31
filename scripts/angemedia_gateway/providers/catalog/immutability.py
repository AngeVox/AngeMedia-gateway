"""Own the object graph exposed by a cached catalog revision, not just its root."""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass, replace
from types import MappingProxyType


def freeze(value):
    if is_dataclass(value):
        return replace(value, **{f.name: freeze(getattr(value, f.name)) for f in fields(value)})
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(freeze, value))
    return value


def to_plain(value):
    """Detach a JSON projection from the immutable cache, including nested defaults."""
    if is_dataclass(value):
        return {f.name: to_plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {k: to_plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [to_plain(v) for v in value]
    return value
