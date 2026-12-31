"""Deterministic prompt enhancement for local, authenticated helper calls."""
from __future__ import annotations

import re
from typing import Any

from ..routing import infer_media_type
from ..schemas import EnhanceRequest
from ..security import redact_secret_text
from .prompt_constraints import CreativeConstraints, MAX_MODEL_INPUT, QUOTES, clean_draft

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
DATA_URL_RE = re.compile(r"data:[A-Za-z0-9.+/-]+;base64,[A-Za-z0-9+/=_-]+", re.I)
LOCAL_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s,;，。]+")
REQUEST_HASH_RE = re.compile(r"\brequest_hash\b\s*[:=]\s*[A-Za-z0-9_.:-]+", re.I)
AUTH_RE = re.compile(r"\bAuthorization\s*:\s*Bearer\s+[A-Za-z0-9_.-]+", re.I)
PROVIDER_RAW_RE = re.compile(r"\bprovider[_ -]?raw[_ -]?body\b", re.I)

ZH_TO_EN_PHRASES: tuple[tuple[str, str], ...] = (
    ("赛博朋克城市夜景", "a cyberpunk city at night"),
    ("赛博朋克", "cyberpunk"),
    ("城市夜景", "city nightscape"),
    ("夜景", "night scene"),
    ("雨天", "rainy weather"),
    ("雨后", "after rain"),
    ("霓虹招牌", "neon signs"),
    ("霓虹", "neon lights"),
    ("电影感", "cinematic mood"),
    ("街头", "street scene"),
    ("产品照片", "product photo"),
    ("陶瓷杯", "ceramic mug"),
    ("一只橘猫", "an orange cat"),
    ("橘猫", "orange cat"),
    ("一只猫", "a cat"),
    ("可爱的猫", "a cute cat"),
    ("猫", "cat"),
    ("小猫咪", "kitten"),
    ("小猫", "kitten"),
    ("毛茸茸", "fluffy"),
    ("奶黄色", "cream-yellow"),
    ("米白色羊毛毯", "off-white wool blanket"),
    ("羊毛毯", "wool blanket"),
    ("蜷缩", "curled up"),
    ("琥珀色", "amber"),
    ("圆眼睛", "round eyes"),
    ("从沙发跳到窗台", "jumping from the sofa to the windowsill"),
    ("坐在窗台上", "sitting on the windowsill"),
    ("窗台", "windowsill"),
    ("窗边", "by the window"),
    ("窗口", "window"),
    ("窗", "window"),
    ("沙发", "sofa"),
    ("热茶", "a cup of hot tea"),
    ("下午阳光", "warm afternoon sunlight"),
    ("午后阳光", "warm afternoon sunlight"),
    ("阳光", "sunlight"),
    ("晒太阳", "basking in sunlight"),
    ("柔软", "soft"),
    ("木质地板", "wooden floor"),
    ("绿植", "green plants"),
    ("低角度", "low-angle camera"),
    ("浅景深", "shallow depth of field"),
    ("房间", "room"),
    ("温暖安静", "warm and quiet mood"),
    ("温暖", "warm mood"),
    ("安静", "quiet mood"),
)


def _sanitize_text(value: str) -> str:
    text = AUTH_RE.sub("[redacted auth]", str(value or ""))
    text = redact_secret_text(text)
    text = REQUEST_HASH_RE.sub("[redacted hash]", text)
    text = PROVIDER_RAW_RE.sub("[redacted provider body]", text)
    text = DATA_URL_RE.sub("[redacted data url]", text)
    text = LOCAL_PATH_RE.sub("[redacted local path]", text)
    return " ".join(text.split())


def english_directions(text: str) -> bool:
    outside = QUOTES.sub(" ", text)
    return bool(re.search(r"[A-Za-z]", outside)) and not CJK_RE.search(outside)


def _source_language(prompt: str) -> str:
    return "zh" if CJK_RE.search(prompt) and not english_directions(prompt) else "en"


def _display_language(req: EnhanceRequest, source_language: str) -> str:
    if req.language in {"zh", "en"}:
        return req.language
    return "zh" if source_language == "zh" else "en"


_GLOSSARY = dict(ZH_TO_EN_PHRASES)
# Command prefixes are not visual content; strip only known complete request
# forms. Bare “只” (only) and meaningful punctuation are never discarded.
_REQUEST_PREFIX = re.compile(r"^(?:帮我)?(?:生成|做|画)(?:一张|一段)?\s*")


def _local_gloss(original: str) -> str | None:
    # The glossary isn't a translator. Only convert a complete known phrase,
    # not a concatenation of nouns or partially understood clauses.
    source = _REQUEST_PREFIX.sub("", original).strip()
    if source in _GLOSSARY:
        return _GLOSSARY[source]
    # In an explicit drawing request, “画只猫” uses the classifier; it
    # is not equivalent to the scope instruction “只画猫”.
    if source.startswith("只") and source != original and "一" + source in _GLOSSARY:
        return _GLOSSARY["一" + source]
    # Independent comma-separated descriptions can be translated as whole
    # phrases if every clause is recognized. Don't remove arbitrary connectors,
    # punctuation, order, or unknown relations to assemble a noun list.
    clauses = re.split(r"[,，]", source)
    if len(clauses) > 1 and all(part.strip() in _GLOSSARY for part in clauses):
        return ", ".join(_GLOSSARY[part.strip()] for part in clauses)
    return None


def enhance_prompt(req: EnhanceRequest) -> dict[str, Any]:
    original = clean_draft(req.prompt, limit=MAX_MODEL_INPUT)
    source_language = _source_language(original)
    display_language = _display_language(req, source_language)
    media_type = ("video" if req.reference_context.operation.endswith("_video") else "image") if req.reference_context else infer_media_type(original, req.media_type)
    constraints = CreativeConstraints.prepare(req.prompt, negative=req.negative_prompt, language=display_language)
    translation = _local_gloss(original) if source_language == "zh" else None
    # Keep the full brief when a language model is unavailable. A conservative
    # fallback may be unchanged; it must not invent a camera move or a style.
    candidate = translation or original
    if constraints.has_literals:
        candidate = original
    safe_style = clean_draft(req.style, limit=200)
    if safe_style and not constraints.blocked:
        candidate += "\nRequested style: " + safe_style
    candidate, can_apply, codes = constraints.resolve(candidate, use_model=False)
    warnings = [constraints.notice(code) for code in codes]
    if can_apply and source_language == "zh" and not translation:
        warnings.append("未完整翻译，保留原文供核对；小助手可用时可继续润色。"
                        if display_language == "zh" else
                        "The full brief is retained because local translation is incomplete. Use a configured assistant to revise it.")
    if can_apply and constraints.has_literals:
        warnings.append(constraints.notice("review"))
    mode = "translate" if translation and candidate != original else "no_change" if candidate == original else "polish"
    # Retain the established local display field names even when the work
    # prompt has to stay in the source language.
    user_display_prompt_zh = original if source_language == "zh" and not safe_style else candidate
    user_display_prompt = user_display_prompt_zh if display_language == "zh" else candidate
    notes_zh = ["已保留原稿，未自动添加场景、运镜或负面限制。"] if mode == "no_change" else []
    notes = notes_zh if display_language == "zh" else ["Kept the original; no scene, camera move or negative terms were invented."] if mode == "no_change" else []
    return {
        "can_apply": can_apply,
        "mode": mode,
        "changed": can_apply and candidate != original,
        "user_display_prompt": user_display_prompt,
        "user_display_prompt_zh": user_display_prompt_zh,
        "model_prompt_en": candidate,
        "negative_prompt": constraints.negative_value(None),
        "notes": notes,
        "notes_zh": notes_zh,
        "warnings": warnings,
        "input_summary": {
            "media_type": media_type,
            "source_language": source_language,
            "display_language": display_language,
            "target_language": req.target_language,
            "strength": req.strength,
        },
    }
