"""The assistant's locally configured catalog choices, not assertions of upstream access."""
from __future__ import annotations

from ..model_routes import InvalidModelSelector, recommendation_catalog, resolve_image_target
from ..providers.catalog.snapshot import get_catalog
from ..providers.catalog.validation import CatalogFieldValidationError, CatalogOperationValidationError, image_operation_for_request
from ..providers.runtime_config import resolve_live_provider_runtime_config
from ..repositories.settings import builtin_provider_enabled
from ..routing import image_aliases
from ..schemas import ImageRequest
from .provider_runtime_config import ProviderRuntimeConfigService


def available_image_models():
    """Re-use the public recommendation catalog; a billing policy never hides a draft."""
    catalog = get_catalog()
    configured = {}
    for model in recommendation_catalog("image"):
        if model.provider not in configured:
            provider = catalog.providers_by_id[model.provider]
            configured[model.provider] = (provider.status != "reserved" and
                builtin_provider_enabled(provider.id) and
                (not provider.requires_key or bool(resolve_live_provider_runtime_config(provider.id).api_key)))
        if configured[model.provider]:
            yield model


def implicit_image_model(models=None):
    """Assist only where public defaults do not cover a single configured channel."""
    if models is None:
        models = tuple(available_image_models())
    if not models or any(m.default_chain_order is not None for m in models):
        return None  # preserve the existing default-chain contract
    providers = {m.provider for m in models}
    if len(providers) != 1:
        return None  # no arbitrary choice between distinct providers
    if len(models) == 1:
        return models[0]
    provider = next(iter(providers))
    # A configured default must match this same known, selectable catalog route.
    default = (resolve_live_provider_runtime_config(provider).default_model_override or
               ProviderRuntimeConfigService.default_model(provider, get_catalog()))
    if not default:
        return None
    catalog = get_catalog()
    try:
        target = resolve_image_target(default, image_aliases(catalog), catalog=catalog)
    except InvalidModelSelector:
        return None
    matches = [m for m in models if (m.provider, m.provider_model) == (target.provider, target.model)]
    return matches[0] if len(matches) == 1 else None


_UNSET = object()


def describe_available_image_models(selected=None, *, candidates=None, implicit=_UNSET) -> str:
    """Expose canonical IDs and declared public fields, never endpoints/keys or raw extras."""
    candidates = tuple(available_image_models()) if candidates is None else tuple(candidates)
    if selected is not None:
        locally_available = any(m.id == selected.id for m in candidates)
        models = (selected,)
        lead = ("Selected catalog model (locally configured; upstream access not verified): " if locally_available
                else "Selected model is not among locally configured recommendations; preserve selection and explain restrictions: ")
    else:
        models = candidates
        if not models:
            return (" No locally configured recommended built-in image models. Do not invent a model or switch "
                    "to a custom provider without the user's choice. If the user chooses a custom channel, use channel_safe_summary to check its configuration.")
        auto = implicit_image_model(models) if implicit is _UNSET else implicit
        lead = "Locally configured catalog image candidates (account access not verified): "
        if auto is not None:
            lead += f"Default for an unspecified choice: {auto.id}. "
    entries = []
    public = ImageRequest.model_fields.keys()
    for model in models:
        operations = []
        for name, spec in model.operations.items():
            if not spec.supported:
                continue
            refs = {role for ref in spec.refs for role in ref.roles}
            fields = sorted((spec.params.keys() | refs) & public)
            operations.append(f"{name}({','.join(fields)})")
        entries.append(f"{model.id}: {'; '.join(operations) or 'no declared operation fields'}")
    return (" " + lead + " | ".join(entries) + ". Use the exact catalog ID as request.model. "
            "For a general picture send only prompt, model and necessary declared fields. "
            "Do not add optional fields by habit. If the user names a model, preserve that choice, "
            "not the default. Keep explicit user constraints; ask when unsupported. "
            "Use catalog_model_capabilities for exact bounds and reference options. Do not infer permission or price.")


def normalized_image_route(fields, *, fallback_model_id=None):
    """Resolve a retry's public identity and operation through the existing router."""
    if not isinstance(fields, dict):
        return None
    catalog = get_catalog()
    if fields.get("model") is None:
        model = catalog.models_by_id.get(fallback_model_id)
    else:
        selector = fields.get("model")
        if not isinstance(selector, str) or selector.startswith("custom:"):
            return None
        try:
            target = resolve_image_target(selector, image_aliases(catalog), catalog=catalog)
        except InvalidModelSelector:
            return None
        matches = [entry for entry in catalog.models if entry.media_type == "image"
                   and (entry.provider, entry.provider_model) == (target.provider, target.model)]
        model = matches[0] if len(matches) == 1 else None
    if model is None or model.media_type != "image":
        return None
    if fields.get("operation") == "decompose":
        return model.id, "decompose"
    try:
        return model.id, image_operation_for_request(fields, model)
    except CatalogFieldValidationError as exc:
        return model.id, exc.detail["operation"]
    except CatalogOperationValidationError:
        return None

def contextual_image_catalog(name, payload):
    """Keep the static knowledge catalog independent of local database availability."""
    data, summary = payload
    if name == "catalog_model_capabilities" and data.get("media_type") == "image":
        available = any(model.id == data.get("model_id") for model in available_image_models())
        data = {**data, "locally_configured_recommendation": available}
    elif name == "local_knowledge_base" and isinstance(data.get("catalog_overview"), dict):
        overview = data["catalog_overview"]
        available = {model.id for model in available_image_models()}
        ids = [m["model_id"] for m in overview["models"] if m["model_id"] in available]
        data = {**data, "catalog_overview": {**overview, "locally_configured_image_models": ids}}
    return data, summary
