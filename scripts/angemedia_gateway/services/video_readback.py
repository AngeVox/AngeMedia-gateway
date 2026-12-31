"""Present history and the legacy receipt list with the same delivery contract as GET."""
from __future__ import annotations

from contextlib import closing
from ..db.connection import db_connect
from ..media import is_generated_local_url
from ..video_delivery import COMPLETED_PROVIDER_STATUSES, delivered_status, remote_output_url
from .generation_assets import generated_asset_url
from .image_availability import collect_image_history_refs, apply_image_history_availability

# Page first. Only resolve assets by their local owner, never by prompt or remote ID alone.
_HISTORY = """
WITH page AS (SELECT * FROM generations ORDER BY created_at DESC,id DESC LIMIT ?)
SELECT h.*,j.provider_status AS _provider_status,j.status AS _job_status,
       a.url_path AS _owned_url
FROM page h LEFT JOIN jobs j ON j.id=h.job_id
LEFT JOIN video_tasks t ON t.task_id=h.task_id AND t.ambiguous=0
LEFT JOIN assets a ON a.id=(
    SELECT s.id FROM assets s WHERE h.media_type='video' AND s.media_type='video'
      AND (s.job_id=h.job_id OR (h.job_id IS NULL AND s.job_id IS NULL AND s.id=t.owner_asset_id))
      AND (s.url_path=h.result_url OR h.local_path IS NOT NULL AND h.local_path!=''
           AND substr(replace(h.local_path,char(92),'/'),-(length(s.relative_path)+1))='/'||s.relative_path)
    ORDER BY s.created_at DESC,s.id DESC LIMIT 1)
ORDER BY h.created_at DESC,h.id DESC
"""
_TASKS = """
WITH page AS (SELECT * FROM video_tasks ORDER BY created_at DESC,task_id DESC LIMIT ?)
SELECT t.*,t.status AS _provider_status,j.status AS _job_status,a.url_path AS _owned_url
FROM page t LEFT JOIN jobs j ON j.id=t.owner_job_id
LEFT JOIN assets a ON a.id=t.owner_asset_id AND t.ambiguous=0 AND t.owner_job_id IS NOT NULL
 AND a.media_type='video' AND (a.job_id=t.owner_job_id OR (j.id IS NULL AND a.job_id IS NULL))
ORDER BY t.created_at DESC,t.task_id DESC
"""


def list_delivery_rows(*, history: bool, limit: int):
    with closing(db_connect()) as connection:
        rows = [dict(r) for r in connection.execute(_HISTORY if history else _TASKS, (max(1,min(200,limit)),))]
        refs = collect_image_history_refs(rows, connection) if history else ()
    apply_image_history_availability(refs)
    output = []
    for item in rows:
        upstream = item.pop('_provider_status') or item['status']
        job_status = item.pop('_job_status') or 'record_unavailable'
        owned = item.pop('_owned_url')
        if not history or item['media_type'] == 'video':
            item['provider_status'] = upstream
            url_field = 'result_url' if history else 'video_url'
            if upstream in COMPLETED_PROVIDER_STATUSES or item['status'] in COMPLETED_PROVIDER_STATUSES:
                url = generated_asset_url({'media_type': 'video', 'url_path': owned}) if owned else None
                old = item.get(url_field) or ''
                # Historical direct API deliberately can return a remote-only URL.
                if history and not url and job_status == 'succeeded' and not item.get('local_path') and not is_generated_local_url(old):
                    url = remote_output_url(old)
                item[url_field] = url or ''
                item['status'] = delivered_status(upstream, delivered=bool(url), job_status=job_status)
        output.append(item)
    return output
