"""Bounded, seek-only access for local video-container verification."""
from time import monotonic

from .providers.errors import ProviderProtocolError


class InvalidVideoContainer(ProviderProtocolError):
    """The local file cannot substantiate a complete video delivery."""


def require(condition):
    if not condition:
        raise InvalidVideoContainer("Video container is incomplete or invalid")


class Probe:
    def __init__(self, stream):
        self.stream = stream
        self.end = stream.seek(0, 2)
        self.remaining = 1_000_000
        self.deadline = monotonic() + 4.0

    def charge(self, count=1):
        self.remaining -= count
        if self.remaining < 0 or monotonic() >= self.deadline:
            raise InvalidVideoContainer("Video container validation budget exceeded")

    def read(self, offset, count, limit):
        require(0 <= offset <= limit <= self.end and 0 <= count <= limit - offset)
        self.stream.seek(offset)
        data = self.stream.read(count)
        require(len(data) == count)
        return data

    def uint(self, offset, count, limit):
        return int.from_bytes(self.read(offset, count, limit), "big")
