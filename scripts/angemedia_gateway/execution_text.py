"""Validate executable creative text. Display redaction is not a write transformation."""
import re

from .job_sanitizer import sanitize_job_value

_COMMAND = re.compile(r'^/imagine(?=\s)', re.I)
_LOCAL = re.compile(r'(?i)(?:^|[\s"\'(<])(?:file://|(?:~|\.{1,2})/|/(?!/)[^\s"\'<>/:]+/|[A-Z]:[\\/]|\\\\)')
_SECRET_ASSIGN = re.compile(r'(?i)\b(?:api[_ -]?key|password|access[_ -]?token|authorization|client[_ -]?secret)\s*[:=]\s*\S+')
_MARKER = re.compile(r'\[REDACTED[^\]]*\]|\[TRUNCATED\]|\*\*\*REDACTED\*\*\*|<redacted-data-url>', re.I)

class UnsafeExecutionText(ValueError):
    def __init__(self):
        super().__init__('创作输入包含不能安全执行或保存的定位地址、凭据或脱敏标记；请修改后重新提交。')

def validate_creative_text(value):
    if not isinstance(value,str):
        if value is None:return
        raise UnsafeExecutionText()
    # Recognize one explicit command, not arbitrary slash-prefixed text/paths.
    checked = _COMMAND.sub('imagine', value, count=1)
    if (_MARKER.search(value) or _LOCAL.search(checked) or _SECRET_ASSIGN.search(checked)
            or sanitize_job_value(checked) != checked
            or any(ord(c) < 32 and c not in '\n\r\t' for c in checked)):
        raise UnsafeExecutionText()

def validate_image_text_fields(request):
    for field in ('prompt','negative_prompt'):
        if field in request:
            validate_creative_text(request[field])

def ensure_legacy_payload_safe(value):
    # Raw text that was destroyed by old metadata redaction cannot be restored.
    if isinstance(value,str):
        if _MARKER.search(value):
            raise UnsafeExecutionText()
    elif isinstance(value,list):
        for item in value:ensure_legacy_payload_safe(item)
    elif isinstance(value,dict):
        for item in value.values():ensure_legacy_payload_safe(item)

def validate_configured_input(value, *, conn=None):
    # Match the same configured values as the assistant's action preflight,
    # without copying any credential into job data, logging or exception text.
    from .services.assistant_business_secrets import configured_secrets,redact_values
    if redact_values(value,configured_secrets(conn=conn))!=value:
        raise UnsafeExecutionText()
