"""Fail-closed generation vs delivery classification shared by direct and queued images."""
from ..error_diagnostics import classify_provider_error
from ..providers.errors import BackendUnavailable, ProviderValidationError, ProviderError


# User guidance is not submission permission. Durable recovery codes remain unchanged.
_REJECTIONS = {
    'validation': ('invalid_request', '渠道拒绝了这些参数。请核对所选模型、尺寸和参考图，不要原样重试。'),
    'auth': ('auth_failed', '渠道拒绝了认证或授权。请检查密钥及模型访问权限。'),
    'rate_limit': ('provider_rate_limited', '渠道暂未受理。请检查服务商限速和额度。'),
    'local_budget': ('local_budget', '已达到本地提交预算，请检查网关设置。'),
    'queue_full': ('queue_full', '渠道队列已满，本次未被受理。'),
    'network': ('connection_failed', '连接未建立。请检查到渠道的网络及代理设置。'),
    'timeout': ('connection_timeout', '连接或等待连接池超时，请检查到渠道的网络和连接设置。'),
    'other': ('upstream_rejected', '本次请求未被受理，请检查渠道设置。'),
}


def submission_facts(observation, exc):
    """Allowlist primitives only. Never copy an exception, response body or URL."""
    state, status, transport = observation.state, observation.http_status, observation.transport
    kind = getattr(exc, 'error_category', None)
    if transport:
        kind = 'timeout' if transport.endswith('_timeout') else 'network'
    elif status in (400, 422):
        kind = 'validation'
    elif status in (401, 403):
        kind = 'auth'
    elif status == 429:
        kind = 'rate_limit'
    elif status is not None and status >= 400:
        kind = 'upstream'
    elif kind not in {*_REJECTIONS, 'upstream', 'protocol'}:
        kind = 'other'
    return {'state': state, 'kind': kind, **({'http_status': status} if status is not None else {}),
            **({'transport': transport} if transport else {})}


def rejection_diagnostic(observation, exc):
    facts = submission_facts(observation, exc)
    category, hint = _REJECTIONS.get(facts['kind'], _REJECTIONS['other'])
    # Older in-process adapters report these two semantic refusals through the
    # local validation message. Never use text for HTTP/transport/acceptance.
    if facts['state'] == 'not_observed' and isinstance(exc, ProviderValidationError):
        legacy = classify_provider_error(str(exc))
        if legacy['error_category'] in {'model_unavailable', 'content_filtered'}:
            category, hint = legacy['error_category'], legacy['human_hint']
    return {'error_category': category, 'gateway_stage': 'provider_submit',
            'human_hint': hint, 'retryable': bool(getattr(exc, 'retryable', False))
            and category in {'provider_rate_limited', 'connection_timeout', 'connection_failed'},
            'submission': facts}



_DETAILS = {
    'ambiguous': ('image_submit_ambiguous', 'ambiguous_submit', 'provider_submit',
                  '本次提交结果未知，请核对原渠道任务；不要再次生成。'),
    'accepted': ('image_provider_result_unresolved', 'provider_response', 'provider_response',
                 '渠道已返回提交响应，原结果尚不可确认；请核对原任务，不要再次生成。'),
    'delivery': ('image_delivery_failed', 'image_delivery', 'provider_delivery',
                 '原生成结果已返回，但交付失败；请核对或取回原结果，不要重新生成。'),
}


class ImageProvidersFailed(RuntimeError):
    def __init__(self, errors: list[str], diagnostic=None, target=None) -> None:
        super().__init__("all image providers failed")
        self.errors = errors
        self.image_diagnostic = diagnostic
        self.last_target = target


class ImageDispatchFailure(BackendUnavailable):
    def __init__(self, phase, *, provider=None, model=None, submission=None):
        self.code, category, stage, hint = _DETAILS[phase]
        super().__init__(hint, error_category=category, retryable=False)
        self.request_committed = True
        self.diagnostic = {'error_category': category, 'gateway_stage': stage,
                           'retryable': False, 'human_hint': hint, **({'submission': submission} if submission else {})}
        self.job_id = None
        self.provider = provider
        self.model = model


def image_failure_diagnostic(exc):
    if isinstance(exc, ImageDispatchFailure):
        return exc.diagnostic
    if isinstance(exc, (ProviderError, ImageProvidersFailed)):
        return getattr(exc, 'image_diagnostic', None)
    return None
