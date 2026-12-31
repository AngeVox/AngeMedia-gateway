"""Bounded retrieval from the published AngeMedia assistant knowledge pages."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from math import log1p
import re

from .. import config as C
from ..assistant_sanitizer import sanitize_assistant_text

KB_ROOT = C.PROJECT_ROOT / "docs" / "assistant" / "kb"
# Explicit public reading set. Skill prompts, architecture docs, arbitrary files
# and newly placed Markdown never become model context accidentally.
PUBLIC_KB_DOCUMENTS = (
    "angemedia_faq", "agnes_video_opaque_id", "asset_missing", "fnos_install_diagnostics",
    "job_stuck_queued", "job_timeout", "model_capability_mismatch", "modelscope_slow_poll",
    "provider_5xx", "provider_auth_401_403", "provider_rate_limit_429", "provider_submit_ambiguous",
    "redis_unavailable", "reference_image_invalid", "worker_offline",
    "poster_layout", "character_design", "shot_design", "image_editing",
)
_MAX_DOC_BYTES = 128 * 1024
_MAX_QUERY_CHARS = 500
_MAX_SNIPPET_CHARS = 900
_CJK = re.compile(r"[\u3400-\u9fff]+")
_ASCII = re.compile(r"[a-z0-9][a-z0-9._-]*")
_HEADINGS = re.compile(r"(?m)^#{1,3}\s+(.+?)\s*$")
_EN_STOP = frozenset("a an the of and or to in on for with is are was were me my your you i what which who where when how please can could do does about this that it s tell some any know if as be why but they them these those their there need should would have has its something".split())
_ZH_STOP = frozenset("什么 么样 怎么 如何 这个 那个 有没有 没有 是否 可以 一下 还有 我们 你们 你是 是什 么是 想问 问下 的啊 好像 一些 这些 那些".split())
# Bigrams are enough for compact Chinese help pages. Common conversational
# fragments do not count as evidence of a match.
_ZH_STOP = _ZH_STOP | frozenset({"有没", "能不", "能否", "是不", "不是", "下吧", "么办", "该怎", "为什", "么会", "会不", "不知", "知道", "一下", "的时", "时候", "用来", "来做", "请问", "想要", "我想"})
_IDENTITY_PHRASES = (
    "你是什么模型", "你是啥模型", "你用的什么模型", "你用什么模型", "底层模型", "助手模型", "小助手模型",
    "which model are you", "what model are you", "which model do you use", "what model do you use",
    "assistant model", "underlying model", "configured model alias", "what's your model", "what is your model",
)


def identity_query(message: str) -> bool:
    text = " ".join(str(message or "").lower().split())[:_MAX_QUERY_CHARS]
    return any(phrase in text for phrase in _IDENTITY_PHRASES)


def catalog_overview_query(message: str) -> bool:
    text = " ".join(str(message or "").lower().split())[:_MAX_QUERY_CHARS]
    phrases = (
        "哪些模型", "什么模型可选", "模型有哪些", "模型列表", "各个模型", "各款模型", "每个模型",
        "哪些型号", "可用型号", "可选型号", "可用模型", "什么型号可选", "哪款模型", "哪个模型适合",
        "该用哪个模型", "该选哪个模型", "型号推荐", "推荐模型",
        "which models", "what models", "model list", "each model", "available models",
        "which model should", "which model for", "what model should", "what model for",
        "recommend a model", "recommend an image model", "recommend a video model",
    )
    return not identity_query(text) and (
        any(phrase in text for phrase in phrases)
        or bool(re.search(r"\b(?:which|what) (?:image|video|media) models?\b"
                          r"|(?:哪些|哪款|哪种|什么)(?:图片|图像|视频)(?:生成)?(?:模型|型号)", text))
    )


def catalog_media_type(query: str) -> str | None:
    """Identify requested output, not a restriction derived from a reference."""
    text = query.lower()
    # In comparisons keep both; in “which video model can take an image?”
    # the explicit model family wins over incidental input media.
    if re.search(r"(?:图片|图像)(?:和|或|、|与)视频|视频(?:和|或|、|与)(?:图片|图像)|"
                 r"\b(?:image|video)s?\s+(?:and|or)\s+(?:video|image)s?\b", text):
        return None
    for image, video in [
        (r"(?:图片|图像)\s*(?:模型|型号)|\bimage models?\b", r"视频\s*(?:模型|型号)|\bvideo models?\b"),
        (r"文生图|图生图|\b(?:text|image)[ -]to[ -]image\b",
         r"文生视频|图生视频|\b(?:text|image)[ -]to[ -]video\b"),
        (r"图片|图像|海报|立绘|三视图|设定稿|蒙版|遮罩|\b(?:images?|posters?|turnarounds?|character sheets?|inpainting|masks?)\b",
         r"视频|短片|运镜|分镜|首帧|尾帧|\b(?:videos?|clips?|animate|keyframes?)\b"),
    ]:
        images, videos = bool(re.search(image, text)), bool(re.search(video, text))
        if images or videos:
            return "image" if not videos else "video" if not images else None
    return None


def _documents() -> list[tuple[str, str]]:
    docs = []
    try:
        root = KB_ROOT.resolve(strict=True)
    except OSError:
        return docs
    for doc_id in PUBLIC_KB_DOCUMENTS:
        path = root / f"{doc_id}.md"
        try:
            if path.is_symlink() or path.resolve() != path or not path.is_file():
                continue
            with path.open("rb") as handle:
                raw = handle.read(_MAX_DOC_BYTES + 1)
            if len(raw) <= _MAX_DOC_BYTES:
                docs.append((doc_id, raw.decode("utf-8")))
        except (OSError, UnicodeError):
            # A missing or damaged bundled page must not disable other results.
            continue
    return docs


def _terms(text: str) -> set[str]:
    lowered = text.lower()
    english = {word.strip("._-") for word in _ASCII.findall(lowered)}
    # Keep the whole model/error identifier plus constituent words, so a
    # question about "asset import" can find the public asset_import heading.
    english |= {part for word in english for part in re.split(r"[._-]+", word)}
    english = {word for word in english if len(word) >= 2 and word not in _EN_STOP}
    chinese = {run[i:i + 2] for run in _CJK.findall(lowered) for i in range(len(run) - 1)}
    return english | (chinese - _ZH_STOP)


def _sections(body: str):
    matches = list(_HEADINGS.finditer(body))
    if not matches:
        yield "", body
        return
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        text = body[match.end():end].strip()
        if text:
            yield match.group(1), text


def _language(text: str) -> str:
    return "zh" if _CJK.search(text) else "en"


@lru_cache(maxsize=32)
def _passages(body: str):
    """Cache only allowlisted public page text, never questions or model output."""
    passages = []
    for title, text in _sections(body):
        clean = sanitize_assistant_text(text, limit=_MAX_DOC_BYTES)
        if not clean:
            continue
        heading, terms = _terms(title), _terms(clean)
        passages.append((sanitize_assistant_text(title, limit=180), clean, heading, terms))
    return tuple(passages)


def search_assistant_knowledge(message: str, *, limit: int = 4) -> list[dict[str, str]]:
    query = str(message or "").strip()[:_MAX_QUERY_CHARS]
    query_terms = _terms(query)
    if len(query_terms) > 1:
        query_terms.discard("angemedia")
    if not query_terms:
        return []
    passages = [(doc_id, *passage) for doc_id, body in _documents() for passage in _passages(body)]
    # Common fragments like “模型” or “job” should not outrank “换装” or “keyframe”.
    # Weight evidence by the number of public sections containing it.
    counts = Counter(term for _, _, _, heading, words in passages for term in query_terms & (heading | words))
    weights = {term: log1p(len(passages) / count) for term, count in counts.items()}

    def weight(terms: set[str]) -> float:
        return sum(weights[term] for term in sorted(query_terms & terms))

    language = _language(query)
    hits = []
    for doc_id, title, clean, heading, words in passages:
        if not query_terms & heading and len(query_terms) > 1 and len(query_terms & words) < 2:
            continue
        score = 4 * weight(heading) + weight(words)
        if not score:
            continue
        same_language = _language(title or clean) == language
        if same_language:
            score *= 1.15
        # For a long section return the paragraph that actually matches, not
        # the introductory paragraph or a fragment from the wrong topic.
        snippet = clean
        if len(snippet) > _MAX_SNIPPET_CHARS:
            paragraphs = re.split(r"\n\s*\n", clean)
            snippet = max(paragraphs, key=lambda part: weight(_terms(part)))[:_MAX_SNIPPET_CHARS]
        hits.append((score, doc_id, title, snippet, same_language))
    hits.sort(key=lambda item: (-item[0], item[1], item[2]))
    minimum = hits[0][0] * 0.45 if hits else 0
    matches = [item for item in hits if item[0] >= minimum]
    # The published pages are bilingual. Don't fill a small result window with
    # both translations of the same code; retain other-language-only evidence.
    translated_sources = {item[1] for item in matches if item[4]}
    matches = [item for item in matches if item[4] or item[1] not in translated_sources]
    return [
        {"source": doc_id, "title": title, "summary": snippet}
        for _, doc_id, title, snippet, _ in matches[:max(1, min(int(limit), 4))]
    ]
