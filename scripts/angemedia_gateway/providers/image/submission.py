"""Local observation of the billable image submission; no provider payload retention."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx

from ..errors import ProviderError


@dataclass
class SubmissionObservation:
    state: str = 'not_observed'
    # Observations of the billable POST only (not poll/download HTTP statuses).
    http_status: int | None = None
    transport: str | None = None

    def begin(self):
        if self.state != 'not_observed':
            # No second billable POST in a single adapter attempt, even on timeout.
            raise RuntimeError('image adapter attempted a second submission')
        self.state = 'unknown'

    def response(self, response, *, success):
        status = response.status_code
        if type(status) is int and 100 <= status <= 599:
            self.http_status = status
        if success:
            self.state = 'accepted'
        elif response.status_code in {400, 401, 403, 422, 429} and not _possible_receipt(response):
            self.state = 'rejected'

    def transport_failure(self, exc):
        for cls, label in ((httpx.ConnectTimeout, 'connect_timeout'), (httpx.PoolTimeout, 'pool_timeout'),
                           (httpx.ReadTimeout, 'read_timeout'), (httpx.WriteTimeout, 'write_timeout'),
                           (httpx.ConnectError, 'connect_error'), (httpx.ReadError, 'read_error'),
                           (httpx.WriteError, 'write_error'), (httpx.RemoteProtocolError, 'remote_protocol')):
            if isinstance(exc, cls):
                self.transport = label
                break
        else:
            self.transport = 'other'
        # These occur before the request is sent. Read/write failures are ambiguous.
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
            self.state = 'rejected'

    def proves_rejection(self, exc):
        if self.state == 'rejected':
            return not getattr(exc, 'request_committed', False)
        if self.state != 'not_observed' or not isinstance(exc, ProviderError) or exc.request_committed:
            return False
        # Explicit, typed local rejection or provider 4xx before any receipt.
        # Never infer non-acceptance from an untyped exception or a string.
        return exc.error_category in {'validation', 'auth', 'rate_limit', 'local_budget', 'queue_full'} and (
            exc.status_code in {400, 401, 403, 422, 429} or exc.error_category in {'local_budget', 'queue_full'}
        )


def _possible_receipt(response):
    # A contradictory response with any task/result identity must not be retried.
    if len(response.content) > 65536:
        return True
    try:
        value = response.json()
    except ValueError:
        return False
    def contains(v):
        return (isinstance(v, dict) and any(
            (k.lower() in {'task_id', 'taskid', 'job_id', 'jobid', 'request_id', 'images', 'image_url', 'output_images', 'data', 'result'}
             and bool(x)) or contains(x) for k, x in v.items()
        )) or (isinstance(v, list) and any(contains(x) for x in v))
    try:
        return contains(value)
    except (RecursionError, ValueError):
        return True


_ACTIVE = ContextVar('image_submission_observation', default=None)


@contextmanager
def observe_image_submission():
    observation = SubmissionObservation()
    token = _ACTIVE.set(observation)
    try:
        yield observation
    finally:
        _ACTIVE.reset(token)


def image_submission_for_request(method, operation):
    if method.upper() == 'POST' and operation in {'generate', 'edit', 'submit'}:
        return _ACTIVE.get()
    return None


def is_definitely_not_submitted(exc):
    observation = _ACTIVE.get()
    return observation is not None and observation.proves_rejection(exc)
