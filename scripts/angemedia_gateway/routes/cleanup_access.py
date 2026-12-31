"""Studio cleanup HTTP authorization, separate from all model-facing interfaces."""
import asyncio
import sqlite3

from fastapi import HTTPException, Request, Response

from .. import config as C
from ..assistant_run_access import RunAuthenticationExpired
from ..services.assistant_action_csrf import action_csrf_token, require_action_csrf
from ..services.cleanup_authorization import issue_preview, confirm_preview, revoke_preview
from ..services.cleanup_scope import CleanupError


async def _call(function, *args):
    try:
        return await asyncio.to_thread(function, *args)
    except RunAuthenticationExpired:
        raise HTTPException(401, detail={"code": "authentication_expired"}) from None
    except CleanupError as exc:
        code = str(exc)
        messages = {
            "cleanup_preview_unavailable": "Cleanup preview expired, changed or already used. Request a new preview.",
            "cleanup_scope_changed": "The selected records or their relationships changed. Review a new preview.",
            "cleanup_active_conversation": "A selected conversation has active work. Review a new preview.",
            "cleanup_confirmation_required": "The preview confirmation phrase is required.",
            "cleanup_empty_selection": "There are no eligible records to clean.",
            "cleanup_scope_too_large": "Cleanup scope is too large. Refresh with a smaller batch or narrower selection.",
        }
        raise HTTPException(409, detail={"code": code, "message": messages.get(code, "Request a new cleanup preview.")}) from None
    except sqlite3.OperationalError as exc:
        if (getattr(exc, "sqlite_errorcode", -1) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise HTTPException(503, detail={"code": "cleanup_busy", "message": "Database is busy. Refresh and retry."}) from None
        raise


async def preview_response(access, kind, payload, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    # Existing authenticated Studio context is required by AdminSessionAccess.
    # Preview is nondestructive, but don't accept a cross-site preview either.
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, detail={"code": "action_csrf_invalid"})
    csrf = await _call(action_csrf_token, C.DB_FILE, access)
    data = await _call(issue_preview, access, kind, payload)
    return {"data": data, "csrf_token": csrf}


async def confirm_response(access, kind, payload, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    csrf = await _call(action_csrf_token, C.DB_FILE, access)
    require_action_csrf(request, csrf)
    result = await _call(confirm_preview, access, kind, payload)
    return {"ok": True, "data": result if kind == "jobs" else {"deleted": result}}


async def cancel_response(access, kind, payload, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    csrf = await _call(action_csrf_token, C.DB_FILE, access)
    require_action_csrf(request, csrf)
    await _call(revoke_preview, access, kind, payload)
    return {"ok": True}
