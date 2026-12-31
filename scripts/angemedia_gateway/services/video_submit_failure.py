"""视频提交失败的语义判断，与任务持久化及调度分离。"""
from __future__ import annotations

from dataclasses import dataclass

from ..job_sanitizer import sanitize_error_text
from ..providers.errors import ProviderAuthError, ProviderError, ProviderQueueFull, ProviderTimeout, ProviderValidationError


@dataclass(frozen=True)
class VideoSubmitFailure:
    """只包含可公开诊断；提交失败不在这里授权自动重提。"""

    error_code: str
    error_category: str
    human_hint: str


def classify_video_submit_failure(error: Exception) -> VideoSubmitFailure:
    """区分明确拒绝与未确认的提交。"""
    if isinstance(error, ProviderQueueFull):
        return VideoSubmitFailure(
            "video_submit_queue_full", error.error_category, "渠道队列已满，本次未受理。请稍后再试。",
        )
    status = error.status_code if isinstance(error, ProviderError) else None
    # A receipt from an error response takes precedence over status classification.
    if isinstance(error, ProviderError) and error.request_committed:
        return VideoSubmitFailure(
            "video_submit_ambiguous", "ambiguous_submit",
            "渠道返回了任务回执，但未确认可查询的任务标识。请先核对渠道任务和扣费记录，系统不会自动重提。",
        )
    if status == 403:
        return VideoSubmitFailure(
            "video_submit_rejected", "auth_failed",
            "视频服务商拒绝了访问权限。请核对型号授权、账号状态、订阅与渠道访问策略后再提交。",
        )
    if isinstance(error, ProviderAuthError) or status == 401:
        return VideoSubmitFailure(
            "video_submit_rejected", "auth_failed",
            "视频服务商拒绝了认证；请检查渠道 API Key、账号和配置后再提交。",
        )
    if status == 402:
        return VideoSubmitFailure(
            "video_submit_rejected", "provider_rate_limited",
            "视频服务商拒绝了本次请求，请检查账户余额、额度和订阅状态后再提交。",
        )
    if status == 429:
        return VideoSubmitFailure(
            "video_submit_rejected", "provider_rate_limited",
            "视频服务商限制了请求频率或额度。请核对限流和配额后再提交。",
        )
    if isinstance(error, ProviderError) and error.error_category == "model_unavailable":
        return VideoSubmitFailure(
            "video_submit_rejected", "model_unavailable",
            "视频服务商未找到此型号的可用入口；请核对模型名、渠道和账户权限。此结果不证明全平台退役。",
        )
    if isinstance(error, ProviderValidationError):
        return VideoSubmitFailure(
            "video_submit_rejected", "invalid_request",
            "视频服务商拒绝了请求参数；请核对所选模型、时长、清晰度和参考素材后再提交。",
        )

    # 保留旧适配器的安全错误文本判断；未知响应仍按不确定提交处理。
    safe_error = sanitize_error_text(str(error)).lower()
    if isinstance(error, ProviderTimeout) or "timeout" in safe_error:
        hint = (
            "视频提交超时，渠道未返回任务号。系统不会自动重提。请先到渠道平台核对任务和扣费记录。"
        )
    elif status == 404:
        hint = "渠道返回 404，可能是接口地址、模型名或资源不存在；尚未确认提交，请先核对渠道任务和扣费记录。系统不会自动重提。"
    else:
        hint = "渠道没有返回任务号。请先核对渠道上的任务和扣费记录，系统不会自动重提。"
    return VideoSubmitFailure("video_submit_ambiguous", "ambiguous_submit", hint)
