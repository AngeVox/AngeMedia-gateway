"""Short-lived file evidence for direct and historical video collection."""
from contextlib import ExitStack, contextmanager

from .. import config as C
from ..video_container import InvalidVideoContainer
from .video_file_proof import prepare_video_file


@contextmanager
def prepared_result_file(job_id, local_path, *, lookup_assets):
    """Prefer the new result; otherwise look up this job's existing local work.

    A failed eligibility check is a pending delivery, never a reason to
    fall back to arbitrary bytes or retry the original provider submission.
    The caller must still match the persisted asset and receipt at commit.
    """
    with ExitStack() as stack:
        if not local_path:
            rows = lookup_assets(job_id=job_id, media_type="video", limit=1)
            if rows:
                local_path = C.OUTPUT_DIR / rows[0]["relative_path"]
        proof = None
        if local_path:
            try:
                proof = stack.enter_context(prepare_video_file(local_path, job_id=job_id))
            except (OSError, InvalidVideoContainer):
                pass
        yield proof
