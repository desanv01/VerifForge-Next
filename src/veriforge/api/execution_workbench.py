"""Loopback-only FIFO Workbench. This process never imports the development API."""
from __future__ import annotations

import html
import re
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from veriforge.core import artifacts, fifo_execution as fifo, fifo_runtime, service
from veriforge.core.database import make_engine, session_factory
from .execution_routes import router
from .local_workbench import _HEADERS, _failure, _object, _read

_MIME = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
         ".woff2": "font/woff2", ".png": "image/png"}


def _web(root, launch, release, profile="fifo"):
    root = Path(root)
    meta = {"profile": profile, "workspace": launch["workspace_id"],
            "generation": launch["generation"], "release": release}
    tags = "".join(f'<meta name="veriforge-{k}" content="{html.escape(v)}">' for k, v in meta.items())
    index = _read(root / "index.html", 1 << 20)
    if index.count(b"<head>") != 1 or (root / "assets").is_symlink():
        raise RuntimeError("Invalid Workbench build")
    page = (index.replace(b"<head>", b"<head>" + tags.encode()), "text/html")
    web = {"/": page, "/index.html": page}
    for asset in (root / "assets").iterdir():
        if asset.suffix in _MIME and re.fullmatch(r"[A-Za-z0-9_.-]+", asset.name):
            web["/assets/" + asset.name] = (_read(asset, 8 << 20), _MIME[asset.suffix])
    return web


async def _body(request):
    """Bound the wire bytes before decoding. Never accept a multipart file or a path."""
    path = request.url.path
    verify = bool(re.fullmatch(r"/api/exports/[a-f0-9-]{36}/verify", path))
    limit = artifacts.LIMITS.max_bytes if verify else 65536
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > limit:
            raise ValueError("Too large")
        buf.extend(chunk)
    content_type = request.headers.get("content-type", "").split(";")[0].strip()
    if verify and content_type == "application/zip":
        return bytes(buf)
    if not verify and not buf:
        return {}
    if not verify and content_type == "application/json":
        return _object(buf)
    raise ValueError("Unsupported media type")


class Access:
    """One launch, one active pairing. Credential rotation invalidates older in-flight requests."""

    profile, runtime, execution = "fifo", fifo_runtime, fifo
    label = "FIFO studies"

    def accepts_body(self, path):
        return path in {"/api/campaigns", "/api/campaigns/preview"}

    def __init__(self, engine, web_root):
        self.engine = engine
        self.launch = s = self.runtime.current().copy()
        self.host = f"127.0.0.1:{s['port']}"
        self.cookie = f"vf_{self.profile}_{s['port']}"
        self.release = self.execution.release_id()
        self.web = _web(web_root, s, self.release, self.profile)
        self.deadline = time.monotonic() + s["expires_at"] - time.time()
        self.proofs = self.closed = None
        self.failures = 0

    def current(self):
        if not self.closed:
            try:
                if time.time() >= self.launch["expires_at"] or time.monotonic() >= self.deadline:
                    self.closed = "expired"
                elif self.runtime.current() != self.launch or self.execution.release_id() != self.release:
                    self.closed = "withdrawn"
            except (RuntimeError, ValueError, OSError):
                self.closed = "withdrawn"
        if self.closed:
            self.proofs = None
        return not self.closed

    def authenticated(self, request):
        proofs = self.proofs
        token = request.cookies.get(self.cookie, "")
        tabs = request.headers.getlist("x-vf-tab")
        return bool(proofs and token.isascii() and secrets.compare_digest(token, proofs[0])
                    and len(tabs) == 1 and tabs[0].isascii() and secrets.compare_digest(tabs[0], proofs[1]))

    def capabilities(self):
        caps = dict(data="ready", queue="disabled", simulation="disabled", export="disabled")
        if not self.execution.active(self.launch):
            return caps, f"Open {self.label} with execution enabled to run or export."
        try:
            ready = self.runtime.readiness()
        except Exception:
            ready = {}
        for key, probe in (("queue", "queue"), ("simulation", "simulator"), ("export", "export")):
            ok = ready.get(probe) and ready.get("worker") and ready.get("queue")
            caps[key] = "ready" if ok else "unavailable"
        missing = [key for key in ("queue", "worker", "simulator", "export") if not ready.get(key)]
        reason = "Check " + ", ".join(missing) + " in the execution launcher." if missing else None
        return caps, reason

    def status(self, paired, *, pairing=False):
        info = {k: self.launch[k] for k in ("workspace_id", "display_name", "generation", "expires_at")}
        state = self.closed or ("ready" if paired else "locked" if self.failures >= 5 else "unpaired")
        info.update(state=state, paired=paired, checked_at=int(time.time()), release_id=self.release)
        if paired:
            info["csrf_token"] = self.proofs[2]
            if pairing:
                info["tab_proof"] = self.proofs[1]
            info["capabilities"], info["reason"] = self.capabilities()
        return JSONResponse(info)

    def pair(self, data):
        if self.failures >= 5:
            return _failure(429, "Pairing locked. Reopen the execution workspace.")
        code = data.get("code")
        if set(data) != {"code"} or not isinstance(code, str) or not re.fullmatch("[0-9]{8}", code):
            return _failure(400)
        if not secrets.compare_digest(code, self.launch["pairing_code"]):
            self.failures += 1
            return _failure(429 if self.failures >= 5 else 401, "Pairing code refused")
        self.proofs = tuple(secrets.token_urlsafe(32) for _ in range(3))
        response = self.status(True, pairing=True)
        response.set_cookie(self.cookie, self.proofs[0], httponly=True, samesite="strict", path="/api",
                            max_age=max(0, self.launch["expires_at"] - int(time.time())))
        return response

    def probe(self):
        with self.engine.connect() as db:
            db.execute(text("SELECT 1"))

    async def dispatch(self, request, call_next):
        try:
            response = await self._dispatch(request, call_next)
        except Exception:
            # Never include driver exception text, local paths or request bodies.
            response = _failure(503, "Execution workspace unavailable. Check the launcher.")
        response.headers.update(_HEADERS)
        return response

    async def _dispatch(self, request: Request, call_next):
        method, path, headers = request.method, request.scope["path"], request.headers
        write = method == "POST"
        if (headers.getlist("host") != [self.host] or request.scope["scheme"] != "http"
                or (write or "origin" in headers) and headers.getlist("origin") != ["http://" + self.host]
                or headers.get("sec-fetch-site") not in (None, "same-origin", "none")):
            return _failure(403)
        if method == "GET" and path in self.web:
            data, kind = self.web[path]
            return Response(data, media_type=kind)
        if not path.startswith("/api/") or method not in {"GET", "POST"}:
            return _failure(404)
        status = method == "GET" and path == "/api/runtime/status"
        pair = write and path == "/api/runtime/pair"
        if not self.current():
            return self.status(False) if status else _failure(401)
        if not (pair or status or self.authenticated(request)):
            return _failure(401)
        if write:
            if not pair and headers.getlist("x-csrf-token") != [self.proofs[2]]:
                return _failure(403)
            try:
                payload = await _body(request)
            except (ValueError, RecursionError):
                return _failure(400, "Invalid or oversized input")
            if not pair and not self.accepts_body(path):
                if isinstance(payload, dict) and payload:
                    return _failure(400)
            request.state.payload = payload
        if status or pair:
            await run_in_threadpool(self.probe)
            if not self.current():
                return self.status(False) if status else _failure(401)
            response = self.pair(payload) if pair else self.status(self.authenticated(request))
            return response if self.current() else _failure(401)
        if not self.current() or not self.authenticated(request):
            return _failure(401)
        response = await call_next(request)
        return response if self.current() and self.authenticated(request) else _failure(401)


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else make_engine()
    access = Access(engine, web_root)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.middleware("http")(access.dispatch)
    app.include_router(router(session_factory(engine), access, artifact_root))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Check the FIFO fixture, operation values, reset and cycle limits.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This selection is unavailable in FIFO studies.")

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, str(error))

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
