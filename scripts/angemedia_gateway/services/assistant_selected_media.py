"""Check a model-authored draft against immutable user choice or prior reviewed route."""
from __future__ import annotations

from ..assistant_action_contract import ActionError
from .assistant_action_preparation import ActionPreparer


def reviewed_routes(review):
    return tuple((r['provider'], r['model']) for r in review['routes'])


class BoundProposalPreparer(ActionPreparer):
    def __init__(self, path, *, kind, routes, digest=None):
        super().__init__(path)
        self.kind, self.routes, self.digest = kind, routes, digest

    def check_review(self, review, digest=None):
        if (not review or review['kind'] != self.kind or reviewed_routes(review) != self.routes
                or self.digest is not None and digest != self.digest):
            raise ActionError('model_selection_required')

    def _prepare_snapshot(self, kind, request, catalog_digest):
        candidate = super()._prepare_snapshot(kind, request, catalog_digest)
        self.check_review(candidate.body()['review'], catalog_digest)
        return candidate
