"""Per-request catalog pin and explicit, nonblocking prefetch for current-catalog APIs."""
from ..providers.catalog.snapshot import catalog_scope, get_snapshot


class RequestCatalogScope:
    """Body validation, handler and worker-thread dependencies share a lazy holder."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        with catalog_scope():
            return await self.app(scope, receive, send)


def prefetch_catalog():
    """A sync FastAPI dependency: resolve/parse off the event loop, after access checks."""
    get_snapshot()
