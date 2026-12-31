"""目录内的型号与推荐策略，不猜测未知型号所属渠道。"""
from __future__ import annotations

from .providers.base import RouteTarget
from .providers.catalog.snapshot import get_catalog
from .providers.catalog.schema import ModelCatalogEntry, ProviderCatalog


class InvalidModelSelector(ValueError):
    """请求的模型标识无法唯一解析到指定媒体与渠道。"""


def _selectors(model: ModelCatalogEntry) -> set[str]:
    return {value.lower() for value in (model.id, model.provider_model, *model.aliases)}


def recommendation_catalog(media_type: str) -> tuple[ModelCatalogEntry, ...]:
    """Choices for new suggestions, not a statement of live account permissions."""
    return tuple(
        model for model in get_catalog().models
        if model.media_type == media_type and model.selectable and model.status in {"release", "experimental"}
        and not (model.policy and model.policy.lifecycle in {"retired", "legacy_unverified"})
    )


def _resolve_catalog_model(raw: str, choices: tuple[ModelCatalogEntry, ...]) -> ModelCatalogEntry | None:
    provider, sep, model_name = raw.strip().lower().partition("::")
    selector = model_name if sep else provider
    matches = [model for model in choices if selector in _selectors(model)
               and (not sep or model.provider == provider)]
    return matches[0] if len(matches) == 1 else None


def resolve_recommendation(raw: str, media_type: str) -> ModelCatalogEntry | None:
    """Accept a unique, exact current catalog selector, never partial matches or prose."""
    return _resolve_catalog_model(raw, recommendation_catalog(media_type))


def resolve_catalog_selection(raw: str, media_type: str) -> ModelCatalogEntry | None:
    """Resolve an explicit selection, including documented legacy choices."""
    return _resolve_catalog_model(raw, tuple(m for m in get_catalog().models
                                            if m.media_type == media_type and m.selectable))


def catalog_image_aliases(catalog: ProviderCatalog | None = None) -> dict[str, RouteTarget]:
    """只导出唯一的图片选择项；跨渠道重名项必须显式指定渠道。"""
    candidates: dict[str, set[tuple[str, str]]] = {}
    for model in (catalog if catalog is not None else get_catalog()).models:
        if model.media_type != "image":
            continue
        for selector in _selectors(model):
            candidates.setdefault(selector, set()).add((model.provider, model.provider_model))
    return {
        selector: RouteTarget(*next(iter(targets)))
        for selector, targets in candidates.items()
        if len(targets) == 1
    }


def catalog_default_image_chain() -> list[RouteTarget]:
    """沿用目录中明确配置的默认顺序，不自动纳入新增型号。"""
    return [RouteTarget(model.provider, model.provider_model) for model in get_catalog().default_image_chain()]


def resolve_image_target(selector: str, aliases: dict[str, RouteTarget], *, catalog: ProviderCatalog | None = None) -> RouteTarget:
    """支持目录ID、别名、上游ID和provider::model形式的显式渠道范围。"""
    raw = selector.strip()
    if not raw or len(raw) > 512 or any(ord(char) < 32 for char in raw):
        raise InvalidModelSelector("模型标识为空或格式无效")
    provider, separator, model_name = raw.partition("::")
    if not separator:
        target = aliases.get(raw.lower())
        if target is not None:
            return target
        raise InvalidModelSelector("无法唯一识别图片模型；请使用目录ID、模型别名或 provider::上游模型ID")

    provider = provider.strip().lower()
    model_name = model_name.strip()
    catalog = catalog if catalog is not None else get_catalog()
    entry = catalog.providers_by_id.get(provider)
    if entry is None or "image" not in entry.media_types or not model_name or "::" in model_name:
        raise InvalidModelSelector("图片渠道范围无效；请使用 provider::上游模型ID")
    # A scoped literal upstream ID is more specific than a legacy/default alias.
    # Keep unscoped aliases (including runtime overrides) unchanged.
    exact = {model.provider_model for model in catalog.models
             if model.provider == provider and model.media_type == "image"
             and model.provider_model.lower() == model_name.lower()}
    if len(exact) == 1:
        return RouteTarget(provider, next(iter(exact)))
    if len(exact) > 1:
        raise InvalidModelSelector("所选图片模型名称存在歧义")
    candidate = aliases.get(model_name.lower())
    if candidate is not None and candidate.provider == provider:
        return candidate
    matches = [model for model in catalog.models if model_name.lower() in _selectors(model)]
    scoped = {(model.provider, model.provider_model) for model in matches if model.provider == provider and model.media_type == "image"}
    if len(scoped) == 1:
        return RouteTarget(*next(iter(scoped)))
    if matches:
        raise InvalidModelSelector("所选模型不属于指定图片渠道")
    # 目录外型号只允许在调用者明确指定渠道时透传，不推断能力或自动启用。
    return RouteTarget(provider, model_name)
