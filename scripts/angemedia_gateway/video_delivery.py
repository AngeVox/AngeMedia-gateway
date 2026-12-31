"""Decide whether an upstream video receipt includes a deliverable output."""
from __future__ import annotations

from typing import Literal

from .providers.errors import ProviderProtocolError
from .security import validate_provider_reference_url

COMPLETED_PROVIDER_STATUSES = frozenset({"completed", "succeeded", "success", "done"})
FAILED_PROVIDER_STATUSES = frozenset({"failed", "error", "cancelled", "canceled"})


class VideoDeliveryPending(ProviderProtocolError):
    """Waiting synchronously ended, but the accepted task remains queryable."""

    def __init__(self, provider_status: str, *, download: bool = False) -> None:
        self.provider_status = provider_status
        self.code = 'video_download_pending' if download else 'video_result_not_ready'
        super().__init__(self.code)
        self.request_committed = True


def remote_output_url(value: object) -> str | None:
    """Validate the upstream link without DNS. Downloaders still enforce network policy."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if "#" in value or "\\" in value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    try:
        return validate_provider_reference_url(value)
    except ValueError:
        return None


def delivered_status(provider_status: str, *, delivered: bool, job_status: str = "") -> str:
    """Do not expose a provider completion flag as a successful delivery."""
    if delivered:
        return "completed"
    if provider_status.lower() in COMPLETED_PROVIDER_STATUSES:
        if job_status in {"failed", "canceled"}:
            return job_status
        return "running" if job_status not in {"succeeded", "record_unavailable"} else "unavailable"
    return provider_status


def check_poll_receipt(received: object, expected: str) -> None:
    if received is not None and received != expected:
        raise ProviderProtocolError("video poll receipt mismatch")


def video_result_state(status: str, video_url: object) -> Literal["completed", "output_pending", "failed", "pending"]:
    """A completed upstream status and a usable remote output are separate facts."""
    status = status.lower()
    if status in COMPLETED_PROVIDER_STATUSES:
        return "completed" if remote_output_url(video_url) else "output_pending"
    return "failed" if status in FAILED_PROVIDER_STATUSES else "pending"
