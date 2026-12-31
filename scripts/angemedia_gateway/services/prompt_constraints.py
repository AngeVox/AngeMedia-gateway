
"""Loss-aware prompt drafting: literal constraints are checked, not semantic claims.

Only draft text is handled here. No submission, model selection or authority.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..assistant_sanitizer import sanitize_assistant_text

MAX_MODEL_INPUT = 4000
MAX_WORK_PROMPT = 32000
MAX_NEGATIVE = 1000

# Complete paired quotation contents, not substring presence in the model's prose.
# Do not pair apostrophes inside words (don't, people's) as artwork quotations.
QUOTES = re.compile(r'“([^”]+)”|「([^」]+)」|『([^』]+)』|"([^"]+)"|‘([^’]+)’|(?<!\w)\'([^\'\n]+)\'(?!\w)')
NEGATION = re.compile(
    r"不要|不得|禁止|避免|不加|不出现|不含|不允许|不使用|不可|去除|去掉|"
    r"\b(?:no|without|avoid|exclude|never|do not|don't|must not|omit|remove)\b", re.I)
CLAUSE_BOUNDARY = re.compile(r"[,，.。;；!！?？\n]")
# Narrow literal replacement grammar, not a general natural-language edit parser.
EDIT_PREFIX = re.compile(
    r"^\s*(?:(?:请\s*)?(?:把|将)?\s*(?:(?:海报)?(?:标题|文字|文案|台词|名称|引文)\s*)?|"
    r"(?:please\s+)?(?:replace|change)\s+(?:(?:the\s+)?(?:title|text|caption|wording|name)\s+)?)$", re.I)
EDIT_LINK = re.compile(r"^\s*(?:改成|改为|换成|换为|替换成|替换为|with|to)\s*$", re.I)
# Explicit, local literal roles. Match action words near a quotation, never
# infer from the model's output which user words it was allowed to retire.
# Match a compact *comparison copy*, not the artwork or original draft.
# Whitespace runs are compressed to one separator before matching; retain a
# newline if present since it is also a clause boundary, and distinguish one
# ordinary space for the literal phrase "do not". Every variable-length
# whitespace run is consumed exactly once, so the suffix search has bounded
# work at each possible boundary even on malformed long drafts.
REMOVE_SPACES = re.compile(r"\s+")
REMOVE_PREFIX = re.compile(r"(?:^|[，,；;。.!！?？\n])[ \t\n]?(?:请[ \t\n]?)?(?:只[ \t\n]?)?"
                           r"(?:去掉|删除|移除|取消|删掉|不再(?:显示|印|写|使用|保留)|不要(?:显示|印|写|保留)|"
                           r"remove|delete|omit|(?:do not|don't)[ \t\n](?:show|display|print|write|keep))[ \t\n]?"
                           r"(?:(?:海报)?(?:副?标题|文字|文案|标签|署名|名称|台词|引文)|"
                           r"(?:the[ \t\n])?(?:sub)?(?:title|caption|text|label|name|wording|imprint))?[ \t\n]?$", re.I)


def _is_remove_prefix(text: str, *, entire: bool = False) -> bool:
    def separator(match):
        spaces = match.group()
        return "\n" if "\n" in spaces else (" " if spaces == " " else "\t")

    compact = REMOVE_SPACES.sub(separator, text)
    return bool(REMOVE_PREFIX.fullmatch(compact) if entire else REMOVE_PREFIX.search(compact))


# Bound the action label to artwork copy for English and Chinese.
# A compound sentence may contain unrelated edits, so only pair adjacent quotes.
EDIT_TAIL = re.compile(r"^\s*(?:[，,;；]\s*(?:其[他它](?:全部|都)?(?:保持)?不变|"
                       r"keep everything else unchanged|leave everything else unchanged))?[。.!！]?\s*$", re.I)


def clean_draft(value: str | None, *, limit: int) -> str:
    """Use the usual credential redaction, without collapsing artwork spacing."""
    if not isinstance(value, str) or len(value) > limit:
        return ""
    cleaned = sanitize_assistant_text(value, limit=65537, preserve_whitespace=True)
    return cleaned if len(cleaned) <= limit else ""


def quoted_copy(text: str) -> list[str]:
    return [next(part for part in match.groups() if part is not None)
            for match in QUOTES.finditer(text)]


def keeps_quoted_copy(source: str, candidate: str) -> bool:
    return set(quoted_copy(source)).issubset(quoted_copy(candidate))


def _clauses(text: str):
    # Ignore punctuation inside quoted lettering when splitting the brief.
    start = 0
    stops = iter(QUOTES.finditer(text))
    quote = next(stops, None)
    for mark in CLAUSE_BOUNDARY.finditer(text):
        while quote is not None and quote.end() <= mark.start():
            quote = next(stops, None)
        if quote is not None and quote.start() <= mark.start() < quote.end():
            continue
        yield text[start:mark.start()].strip()
        start = mark.end()
    yield text[start:].strip()


def _exclusions(text: str) -> frozenset[str]:
    result = set()
    for clause in _clauses(text):
        # Do not interpret quoted examples or poster lettering as restrictions.
        outside = QUOTES.sub(lambda match: " " * len(match.group()), clause)
        marker = NEGATION.search(outside)
        if marker:
            result.add(clause[marker.start():])
    return frozenset(result)


def _positive_text(text):
    positive = []
    for clause in _clauses(text):
        outside = QUOTES.sub(lambda match: " " * len(match.group()), clause)
        marker = NEGATION.search(outside)
        positive.append(outside[:marker.start()] if marker else outside)
    return " ".join(positive).casefold()


def _literal_conflict(exclusions, candidate):
    # A conservative same-language check, not a synonym or translation engine.
    positive = _positive_text(candidate)
    for exclusion in exclusions:
        target = NEGATION.sub("", exclusion, count=1).strip().casefold()
        if not target:
            continue
        if re.search(r"[\u4e00-\u9fff]", target):
            if target in positive:
                return True
        elif re.search(r"(?<!\w)" + re.escape(target) + r"(?!\w)", positive):
            return True
    return False


def _literal_edit(original: str, request: str) -> str | None:
    """Recognize only an unambiguous, single quoted replacement with unique target."""
    matches = list(QUOTES.finditer(request))
    if not original or len(matches) != 2:
        return None
    old, new = matches
    if not (EDIT_PREFIX.fullmatch(request[:old.start()]) and
            EDIT_LINK.fullmatch(request[old.end():new.start()]) and
            EDIT_TAIL.fullmatch(request[new.end():])):
        return None
    old_copy, new_copy = quoted_copy(request)
    if old_copy == new_copy:
        return None
    targets = [m for m in QUOTES.finditer(original) if quoted_copy(m.group()) == [old_copy]]
    if len(targets) != 1:
        return None
    target = targets[0]
    # Keep original delimiters, all other spacing and wording.
    return original[:target.start()+1] + new_copy + original[target.end()-1:]


def _copy_roles(original: str, brief: str) -> tuple[set[str], set[str]]:
    """Ground quote changes in explicit user spans. Unknown roles stay required.

    This is not semantic parsing: it does not authorize general removals or
    waive any old exclusion. The candidate and the Chinese preview use the
    same contract. Never treat a mentioned retired title as required lettering.
    """
    previous = quoted_copy(original)
    mentions = list(QUOTES.finditer(brief))
    required = set(previous) | set(quoted_copy(brief))
    retired: set[str] = set()
    introduced: set[str] = set()
    if not previous:
        return required, retired
    used: set[int] = set()
    for i, (old, new) in enumerate(zip(mentions, mentions[1:])):
        old_copy, new_copy = quoted_copy(old.group())[0], quoted_copy(new.group())[0]
        if i in used or previous.count(old_copy) != 1 or old_copy == new_copy:
            continue
        if (EDIT_PREFIX.fullmatch(CLAUSE_BOUNDARY.split(brief[:old.start()])[-1]) and
                EDIT_LINK.fullmatch(brief[old.end():new.start()])):
            retired.add(old_copy)
            introduced.add(new_copy)
            used.update((i, i + 1))
    for i, mention in enumerate(mentions):
        copy = quoted_copy(mention.group())[0]
        if i not in used and previous.count(copy) == 1 and _is_remove_prefix(brief[:mention.start()]):
            # Avoid treating a question, negated removal or a compound modifier
            # between quotes as permission to remove artwork text.
            retired.add(copy)
    # If a value is also the explicit replacement elsewhere, resolving its
    # roles needs a human. Retain the copy requirement rather than deleting it.
    retired -= introduced
    return required - retired, retired


@dataclass(frozen=True)
class CreativeConstraints:
    brief: str
    original: str
    negative: str | None
    language: str
    blocked: bool = False

    @classmethod
    def prepare(cls, brief, original=None, negative=None, *, language):
        safe_brief = clean_draft(brief, limit=MAX_MODEL_INPUT)
        safe_original = clean_draft(original, limit=MAX_WORK_PROMPT)
        safe_negative = clean_draft(negative, limit=MAX_NEGATIVE) if negative is not None else None
        blocked = (not safe_brief or
                   (original is not None and (not isinstance(original, str) or
                    (bool(original.strip()) and not safe_original))) or
                   (isinstance(original, str) and len(original) > MAX_MODEL_INPUT) or
                   (negative is not None and negative.strip() and not safe_negative))
        if safe_original == safe_brief:
            safe_original = ""
        return cls(safe_brief, safe_original, safe_negative, language, bool(blocked))

    @property
    def source(self):
        # Never substitute a truncated source for an oversized original.
        return self.original or ("" if self.blocked else self.brief)

    @property
    def literal_edit(self):
        return _literal_edit(self.original, self.brief) if not self.blocked else None

    @property
    def constraints(self):
        return (self.brief, self.original)

    @property
    def has_literals(self):
        return any(quoted_copy(s) or _exclusions(s) for s in self.constraints)

    @property
    def required_copy(self):
        return _copy_roles(self.original, self.brief)[0]

    @property
    def retired_copy(self):
        return _copy_roles(self.original, self.brief)[1]

    def matches_copy(self, candidate: str) -> bool:
        # Retired lettering may not reappear as another title. Retiring a
        # substring of a new/remaining title does not make that title invalid.
        required = self.required_copy
        observed = {quoted_copy(match.group())[0] for match in QUOTES.finditer(candidate)
                    if not (quoted_copy(match.group())[0] in self.retired_copy
                            and _is_remove_prefix(candidate[:match.start()]))}
        if (required or self.retired_copy) and required != observed:
            return False
        if self.retired_copy:
            outside = QUOTES.sub(" ", candidate)
            for copy in self.retired_copy:
                if re.search(r"[\u4e00-\u9fff]", copy):
                    if copy in outside:
                        return False
                elif re.search(r"(?<!\w)" + re.escape(copy) + r"(?!\w)", outside, re.I):
                    return False
        return True

    @property
    def exclusions(self):
        # A recognized request to remove old artwork copy is an edit
        # instruction, not a new literal phrase to repeat in the output.
        # Only skip that exact bounded clause; unrelated prohibitions remain.
        brief_exclusions = _exclusions(self.brief)
        retired = self.retired_copy
        def copy_removal(clause):
            match = QUOTES.search(clause)
            return (match and quoted_copy(match.group())[0] in retired
                    and _is_remove_prefix(clause[:match.start()], entire=True)
                    and not clause[match.end():].strip())
        return _exclusions(self.original) | frozenset(c for c in brief_exclusions if not copy_removal(c))

    def missing(self, candidate):
        # Do not present a translated but unverified exclusion as a checked one.
        return not self.matches_copy(candidate) or not self.exclusions.issubset(_exclusions(candidate))

    def negative_value(self, suggestion):
        # Presence, even an explicit empty negative field, is authoritative.
        return self.negative if self.negative is not None else clean_draft(suggestion, limit=MAX_NEGATIVE) or None

    def notice(self, code):
        messages = {
            "budget": ("稿件超过助手能完整处理的范围，或脱敏后不完整；原表单不变。请先缩短或分段编辑。",
                       "This draft is outside the assistant's complete-input budget or could not be safely retained. Keep the original form and edit a smaller section."),
            "missing": ("建议未能完整保留引用文字或排除条件，已退回原稿。请在原表单继续编辑。",
                        "The suggestion did not preserve verifiable quoted wording or exclusions. Your original is kept for manual editing."),
            "edit": ("无法可靠合并原稿与这次修改；保留原稿，请在表单中修改后核对。",
                     "The existing draft and this edit could not be merged reliably. Keep the original and make the change in the form."),
            "retained": ("无法逐字核对改写的排除条件，已将原条件独立保留并设为优先要求。",
                         "Rewritten exclusions could not be verified literally. The original exclusions remain as separate, overriding requirements."),
            "review": ("请对照原稿核对其余画面内容和限制；这不是语义保真的证明。",
                       "Compare the rest of the image directions and constraints with the original. Literal checks are not proof of semantic equivalence."),
            "replacement": ("已按指定引文局部替换，其余原稿保持不变。请核对画面。",
                            "The explicitly quoted wording was replaced; the rest of the original draft is unchanged. Review the result."),
        }
        return messages[code][0 if self.language == "zh" else 1]

    def patch_original(self, edits) -> str | None:
        """Apply all exact, unique, nonoverlapping changes or none.

        Unlike a full translated rewrite, text outside these spans is left
        byte-for-byte unchanged. The chosen spans still need user review.
        """
        if self.blocked or not self.original or not isinstance(edits, list) or not 1 <= len(edits) <= 16:
            return None
        replacements = []
        for item in edits:
            if not isinstance(item, dict) or set(item) != {"from", "to"}:
                return None
            old, new = item["from"], item["to"]
            if not isinstance(old, str) or not isinstance(new, str):
                return None
            if not old.strip() or old == self.original or old == new:
                return None
            if clean_draft(old, limit=MAX_MODEL_INPUT) != old or (new and clean_draft(new, limit=MAX_MODEL_INPUT) != new):
                return None
            first = self.original.find(old)
            if first < 0 or self.original.find(old, first + 1) >= 0:
                return None
            replacements.append((first, first + len(old), new))
        replacements.sort(key=lambda item: item[0])
        parts, cursor = [], 0
        for start, end, new in replacements:
            if start < cursor:
                return None
            parts.extend((self.original[cursor:start], new))
            cursor = end
        result = "".join(parts) + self.original[cursor:]
        return result if len(result) <= MAX_WORK_PROMPT else None

    def resolve(self, candidate, *, use_model: bool, output_limit=MAX_WORK_PROMPT):
        """Return (applied text / recovered source, can_apply, warning codes)."""
        if self.blocked:
            return self.source, False, ["budget"]
        edited = self.literal_edit
        if edited is not None:
            if len(edited) <= output_limit:
                return edited, True, ["replacement"]
            return self.source, False, ["budget"]
        safe = clean_draft(candidate, limit=output_limit)
        if not safe:
            return self.source, False, ["budget"]
        if self.original and not use_model:
            return self.source, False, ["edit"]
        if not self.matches_copy(safe):
            return self.source, False, ["missing"]
        if _literal_conflict(self.exclusions, safe):
            return self.source, False, ["missing"]
        missing = self.exclusions - _exclusions(safe)
        if missing:
            # A model may translate an exclusion. We cannot certify equivalence
            # but can retain the user constraint as its own authoritative clause.
            # A candidate with no corresponding kind of exclusion is not a usable
            # rewrite; do not rescue arbitrary affirmative drafts.
            if not use_model or not _exclusions(safe):
                return self.source, False, ["missing"]
            safe += "\n\nOriginal exclusions (take precedence over rewritten directions):\n" + "\n".join(sorted(missing))
            if len(safe) > output_limit:
                return self.source, False, ["budget"]
            return safe, True, ["retained", "review"]
        if self.original or (use_model and self.has_literals):
            return safe, True, ["review"]
        return safe, True, []

def for_plan(req):
    language = req.language if req.language in {"zh", "en"} else ("zh" if re.search(r"[\u4e00-\u9fff]", req.prompt) else "en")
    return CreativeConstraints.prepare(req.prompt, (req.context or {}).get("current_prompt"),
                                       getattr(req, "negative_prompt", None), language=language)
