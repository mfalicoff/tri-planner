"""Where data arrives from outside: ``POST /api/health`` for Health Auto Export (`health_import.py`) and the MacroFactor
or CSV upload in Settings (`macrofactor.py`). Each keeps what came, then runs the rules that change the plan on it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.datastructures import UploadFile

from ..replanning.notices import watching
from ..replanning.service import adapt_after_sync, recent_leg_sets, replan_leg_sets
from ..sources import health_import, macrofactor
from ..storage.store import Store


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "").strip()
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.headers.get("x-api-key", "").strip() or header or None


def install_health(app: FastAPI, store: Store, today: Callable[[], date]) -> None:
    """Create the tables, open ``/api/health`` to its own token, and add the endpoint."""
    health_import.ensure_tables(store)
    app.state.auth.open_prefixes.append(health_import.PATH)

    @app.post(health_import.PATH)
    async def receive(request: Request) -> JSONResponse:
        if not health_import.check_token(store, _bearer(request)):
            return JSONResponse(
                {"detail": "Send the token from Settings as Authorization: Bearer <token>."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > health_import.MAX_BODY_BYTES:
            return JSONResponse({"detail": "Too large. Send fewer days at a time."}, status_code=413)
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > health_import.MAX_BODY_BYTES:
                return JSONResponse({"detail": "Too large. Send fewer days at a time."}, status_code=413)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return JSONResponse({"detail": "Send Health Metrics as JSON."}, status_code=400)
        day = today()
        parsed = health_import.parse(payload, day)
        health_import.save_days(store, parsed.days, parsed.fields)
        health_import.delete_after(store, health_import.SOURCE, day)
        now = request.app.state.jobs.now()
        with watching(store, day, now, "sync"):
            adapt_after_sync(store, day, now)
        return JSONResponse({"days": len(parsed.days), "skipped": parsed.skipped})


async def _read_upload(upload: UploadFile) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while chunk := await upload.read(1024 * 1024):
        size += len(chunk)
        if size > macrofactor.MAX_UPLOAD_BYTES:
            raise macrofactor.ImportRejected("The file is too large (over 50 MB).")
        chunks.append(chunk)
    return b"".join(chunks)


def install_macrofactor(app: FastAPI, store: Store, today: Callable[[], date]) -> None:
    """Create the tables and add the upload, ``POST /settings/macrofactor/import``."""
    macrofactor.ensure_tables(store)

    def back(query: str) -> RedirectResponse:
        return RedirectResponse(f"/settings/connections/macrofactor?{query}", status_code=303)

    @app.post(macrofactor.PATH)
    async def upload(request: Request) -> RedirectResponse:
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > macrofactor.MAX_UPLOAD_BYTES + 64 * 1024:
            return back("macrofactor_error=" + quote("The file is too large (over 50 MB)."))
        legs = recent_leg_sets(store, today())
        form = await request.form()
        file = form.get("file")
        try:
            if not isinstance(file, UploadFile):
                raise macrofactor.ImportRejected("Choose a file to upload.")
            export = macrofactor.read_file(await _read_upload(file))
            macrofactor.save(store, export, store.settings().zone(), today=today())
        except macrofactor.ImportRejected as e:
            return back("macrofactor_error=" + quote(str(e)[:200]))
        adapt_after_sync(store, today(), request.app.state.jobs.now())
        replan_leg_sets(store, legs, today(), request.app.state.jobs.now())
        return back("macrofactor=imported")
