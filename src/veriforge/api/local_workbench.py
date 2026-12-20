"""Single-process, recorded-only Workbench for the Windows controller's installed reader."""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from . import local_status_startup as startup
from .workbench_preferences import MAX_BYTES, ViewStore
from veriforge.core.recorded_fifo import FIFO_SHA256, load_fifo

_READER = "postgresql+psycopg://vf_reader@/veriforge?host=/socket"
_CASE_IDS = ("bad", "candidate", "bad-replay", "candidate-replay")
_EVIDENCE = ("project_id", "investigation_id", "version_id", "version_sha256",
             "replay_id", "parent_id", "artifact_count")
_CAPABILITIES = {
    "queue": "disabled", "simulation": "disabled", "planner": "disabled",
    "repair": "disabled", "export": "disabled", "deepseek_flash": "not_checked",
    "vivado": "not_checked", "kicad": "not_checked",
}
_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; "
                               "object-src 'none'; form-action 'none'",
}


def _require(ok):
    if not ok:
        raise ValueError("Invalid local Workbench installation or control")


def _read(path, limit):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= limit)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit)
    return raw


def _object(raw):
    def unique(items):
        result = dict(items)
        _require(len(result) == len(items))
        return result

    data = json.loads(raw, object_pairs_hook=unique)
    _require(isinstance(data, dict))
    return data


def _installation(root):
    """Only serve verified dist files. Never expose a generic filesystem mount."""
    pins = _object(_read(root / "pins.json", 1 << 20))
    _require(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", pins["head"]))
    files = pins["files"]
    source = root / "src/veriforge"
    _require(Path(__file__) == source / "api/local_workbench.py")
    sources = set(source.rglob("*.py"))
    _require(sources == {root / key for key in files if key.startswith("src/veriforge/") and key.endswith(".py")})
    for path in sources:
        _require(startup.store.hash_local_status_source(path) == files[path.relative_to(root).as_posix()])
    web = {}
    types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css",
             ".svg": "image/svg+xml", ".woff2": "font/woff2", ".png": "image/png"}
    for name, digest in files.items():
        if not name.startswith("web/"):
            continue
        _require(re.fullmatch(r"web/(?:index\.html|assets/[A-Za-z0-9_.-]+)", name))
        path = root / name
        raw = _read(path, 8 << 20)
        _require(sha256(raw).hexdigest() == digest)
        web[name[3:]] = raw, types[path.suffix]
    _require(web["/index.html"][0].count(b"<head>") == 1)
    return pins, web


def _probe(engine, baseline):
    # Read only identities and existence on routine polls. The launch census verifies every body.
    with engine.connect() as db:
        row = db.execute(text("""
            SELECT current_user, current_database(), current_setting('transaction_read_only'),
                   (SELECT rolcanlogin FROM pg_roles WHERE rolname = 'vf_writer'),
                   (SELECT version_num FROM alembic_version),
                   (SELECT id FROM projects), (SELECT id FROM investigations),
                   (SELECT id FROM investigation_versions),
                   (SELECT content_hash FROM investigation_versions),
                   (SELECT count(*) FROM investigation_artifacts)
        """)).one()
    return tuple(row) == ("vf_reader", "veriforge", "on", False, baseline["schema_version"],
                          baseline.get("project_id"), baseline.get("investigation_id"), baseline.get("version_id"),
                          baseline.get("version_sha256"), baseline["artifact_count"])


def _failure(status, detail="Request unavailable"):
    return JSONResponse({"detail": detail}, status_code=status)


async def _payload(request, limit=2048):
    _require(request.headers.get("content-type", "").split(";")[0].strip() == "application/json")
    data = bytearray()
    async for chunk in request.stream():
        _require(len(data) + len(chunk) <= limit)
        data.extend(chunk)
    return _object(data)


class _RecordedProfile:
    """One launch, one active browser credential. All state transitions run on one event loop."""

    def __init__(self, control, prefs, release, web, probe, *, packet_root=None, rows=None):
        self.control, self.prefs, self.probe = control, prefs, probe
        self.raw = _read(control / "session.json", 4096)
        self.session = s = _object(self.raw)
        self.manifest = _read(control / "baseline.json", 65536)
        self.baseline = _object(self.manifest)
        self.empty = self.baseline.get("empty") is True
        expected = {"workspace_id", "display_name", "generation", "pairing_code", "port", "expires_at"}
        _require(set(s) == expected or (set(s) == expected | {"fifo_sha256"}
                 and not self.empty and packet_root and s["fifo_sha256"] == FIFO_SHA256))
        for key in ("workspace_id", "generation"):
            _require(re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", s[key]))
        _require(0 < len(s["display_name"]) <= 128 and s["display_name"].isprintable())
        _require(type(s["port"]) is int and 1 <= s["port"] <= 65535)
        _require(re.fullmatch("[0-9]{8}", s["pairing_code"]))
        _require(type(s["expires_at"]) is int and time.time() < s["expires_at"] <= time.time() + 28800)
        self.deadline = time.monotonic() + (s["expires_at"] - time.time())
        self.host = f"127.0.0.1:{s['port']}"
        self.cookie = f"vf_reader_{s['port']}"
        self.release = release
        self.web = web.copy()
        meta = {"profile": "recorded", "workspace": s["workspace_id"],
                "generation": s["generation"], "release": release}
        tags = "".join(f'<meta name="veriforge-{k}" content="{v}">' for k, v in meta.items())
        index, kind = web["/index.html"]
        self.web["/"] = self.web["/index.html"] = index.replace(b"<head>", b"<head>" + tags.encode()), kind
        self.credential = self.tab_proof = self.csrf = self.closed = None
        self.failures = 0
        self.packet_root = packet_root
        self.fifo = self._recording()
        status = None if self.empty else {k: self.baseline[k] for k in _EVIDENCE}
        fifo = None if self.fifo is None else {k: self.fifo.trace[k] for k in
                ("project_id", "record_key", "stimulus_sha256", "stimulus_bytes")}
        # Stable across reader generations, distinct across physical restores and enrollments.
        identity = [s["workspace_id"], self.baseline, fifo]
        key = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.catalog = dict(workspace_id=s["workspace_id"], generation=s["generation"],
                            catalog_sha256=key, status=status, fifo=fifo)
        self.views = ViewStore(prefs, self.catalog, rows if rows is not None else {})

    def _recording(self):
        if self.packet_root is None:
            return None
        key = self.session.get("fifo_sha256")
        names = set() if self.empty else {"LOCAL-REVIEW.json", "LOCAL-ARTIFACTS.frame"}
        if key:
            names.add("fifo")
        _require({path.name for path in self.packet_root.iterdir()} == names)
        # A bind mount may be read-only to the reader but mutable from the host.
        # Check the actual current files as well as the initial in-memory lease.
        if not self.empty:
            for name, pin in (("LOCAL-REVIEW.json", "review_sha256"),
                              ("LOCAL-ARTIFACTS.frame", "frame_sha256")):
                raw = _read(self.packet_root / name, 1 << 20)
                _require(sha256(raw).hexdigest() == self.baseline[pin])
        if key:
            return load_fifo(self.packet_root / "fifo", key)
        return None

    def _available(self):
        try:
            # Recheck the pinned packet before issuing access and on every protected
            # request. Serve only the same verified bytes, never a user-selected path.
            _require(self._recording() == self.fifo)
        except (ValueError, OSError, RuntimeError):
            return "withdrawn"
        return "ready" if self.probe(self.baseline) else "unavailable"

    def _revoked(self):
        if not self.closed:
            if time.time() >= self.session["expires_at"] or time.monotonic() >= self.deadline:
                self.closed = "expired"
            try:
                if (_read(self.control / "session.json", 4096) != self.raw
                        or _read(self.control / "baseline.json", 65536) != self.manifest):
                    self.closed = "withdrawn"
            except (ValueError, OSError):
                self.closed = "withdrawn"
        if self.closed:
            self.credential = self.tab_proof = self.csrf = None
        return self.closed

    def _authenticated(self, request):
        # Loopback cookies are shared across ports. Require the independent origin-bound
        # proof from pairing, even to disclose selection metadata or the CSRF token.
        token = request.cookies.get(self.cookie, "")
        proofs = request.headers.getlist("x-vf-tab")
        return bool(self.credential and token.isascii() and secrets.compare_digest(token, self.credential)
                    and len(proofs) == 1 and proofs[0].isascii()
                    and secrets.compare_digest(proofs[0], self.tab_proof))

    def _status(self, paired, unavailable=False, *, pairing_response=False):
        info = {k: self.session[k] for k in ("workspace_id", "display_name", "generation", "expires_at")}
        state = self.closed or ("unavailable" if unavailable else "ready" if paired
                                else "locked" if self.failures >= 5 else "unpaired")
        info.update(paired=paired, state=state, checked_at=int(time.time()),
                    release_id=self.release, capabilities=_CAPABILITIES)
        if paired:
            info.update(csrf_token=self.csrf, empty=self.empty)
            if pairing_response:
                info["tab_proof"] = self.tab_proof
            if not self.empty:
                info["evidence"] = {k: self.baseline[k] for k in _EVIDENCE}
        return JSONResponse(info, status_code=503 if state == "unavailable" else 200)

    def _pair(self, payload):
        if self.failures >= 5:
            return _failure(429, "Pairing locked. Restart the reader from the controller.")
        code = payload.get("code")
        _require(set(payload) == {"code"} and isinstance(code, str) and re.fullmatch("[0-9]{8}", code))
        if not secrets.compare_digest(code, self.session["pairing_code"]):
            self.failures += 1
            if self.failures >= 5:
                return _failure(429, "Pairing locked. Restart the reader from the controller.")
            return _failure(401, "Pairing code refused")
        self.credential = secrets.token_urlsafe(32)
        self.tab_proof = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        response = self._status(True, pairing_response=True)
        response.set_cookie(self.cookie, self.credential, httponly=True, samesite="strict", path="/api",
                            max_age=max(0, self.session["expires_at"] - int(time.time())))
        return response

    def _selection(self, payload):
        path = self.prefs / "selection.json"
        if self.empty:
            return _failure(409) if payload is not None else JSONResponse({"selection": None})
        saved = {k: self.baseline[k] for k in ("project_id", "investigation_id", "version_id")}
        binding = {"workspace_id": self.session["workspace_id"], "version_sha256": self.baseline["version_sha256"]}
        if payload is None:
            if not path.exists() and not path.is_symlink():
                return JSONResponse({"selection": None})
            try:
                row = _object(_read(path, 2048))
                case = row.get("case_id")
                if case in _CASE_IDS and row == {**binding, **saved, "case_id": case}:
                    return JSONResponse({"selection": {**saved, "case_id": case}})
            except (OSError, ValueError, RecursionError):
                pass  # A stale preference cannot authorize another version or block startup.
            return JSONResponse({"selection": None, "stale": True})
        case = payload.get("case_id")
        if case not in _CASE_IDS or payload != {**saved, "case_id": case}:
            return _failure(409, "Selection no longer matches this workspace")
        out = tempfile.NamedTemporaryFile(dir=self.prefs, delete=False)
        temp = Path(out.name)
        try:
            with out:
                out.write(json.dumps({**binding, **payload}).encode())
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return JSONResponse({"selection": payload})

    def _read_path(self, path):
        if path in ("/api/health", "/api/projects"):
            return True
        if self.empty:
            return False
        b = self.baseline
        project = f"/api/projects/{b['project_id']}"
        investigation = f"/api/investigations/{b['investigation_id']}"
        version = f"{investigation}/versions/{b['version_id']}"
        return (path in (project, project + "/investigations", investigation, investigation + "/versions",
                         version, version + "/projection", version + "/artifacts")
                or re.fullmatch(re.escape(version) + r"/artifacts/[0-9a-f-]{36}/download", path))

    async def dispatch(self, request: Request, call_next):
        try:
            response = await self._dispatch(request, call_next)
        except Exception:
            response = _failure(503, "Reader unavailable. Check the local controller.")
        response.headers.update(_HEADERS)
        return response

    async def _dispatch(self, request, call_next):
        h = request.headers
        method, path = request.method, request.scope["path"]
        write = method in ("POST", "PUT")
        if (h.getlist("host") != [self.host] or request.scope["scheme"] != "http"
                or (write or "origin" in h) and h.getlist("origin") != ["http://" + self.host]
                or h.get("sec-fetch-site") not in (None, "same-origin", "none")):
            return _failure(403)
        if method == "GET" and path in self.web:
            body, kind = self.web[path]
            return Response(body, media_type=kind)
        status = method == "GET" and path == "/api/runtime/status"
        pair = method == "POST" and path == "/api/runtime/pair"
        preference = method in ("GET", "PUT") and path == "/api/runtime/selection"
        workbench = method in ("GET", "PUT") and path == "/api/runtime/workbench"
        catalog = method == "GET" and path == "/api/runtime/catalog"
        fifo_path = f"/api/recorded/fifo/{FIFO_SHA256}/"
        fifo = method == "GET" and path in (fifo_path + "trace", fifo_path + "stimulus")
        if (catalog or fifo or workbench) and request.scope["query_string"]:
            return _failure(404)
        if not (status or pair or preference or workbench or catalog or fifo
                or method == "GET" and self._read_path(path)):
            return _failure(404)
        if self._revoked():
            return self._status(False) if status else _failure(401)
        if not (status or pair or self._authenticated(request)):
            return _failure(401)
        if (preference or workbench) and write and h.getlist("x-csrf-token") != [self.csrf]:
            return _failure(403)
        try:
            payload = await _payload(request, MAX_BYTES if workbench else 2048) if write else None
        except (ValueError, RecursionError):
            return _failure(400)
        try:
            available = await run_in_threadpool(self._available)
        except Exception:
            available = "unavailable"
        if available == "withdrawn":
            self.closed = "withdrawn"
        if self._revoked():
            return self._status(False) if status else _failure(401)
        if available != "ready":
            return self._status(False, unavailable=True) if status else _failure(503)
        if status:
            return self._status(self._authenticated(request))
        if pair:
            try:
                return self._pair(payload)
            except ValueError:
                return _failure(400)
        if not self._authenticated(request):
            return _failure(401)
        if catalog:
            return JSONResponse(self.catalog)
        if fifo:
            if self.fifo is None:
                return _failure(404)
            if path.endswith("/trace"):
                return JSONResponse(self.fifo.trace)
            return Response(self.fifo.stimulus, media_type="application/json", headers={
                "Content-Disposition": 'attachment; filename="stimulus.json"',
                "X-Content-SHA256": self.fifo.trace["stimulus_sha256"],
            })
        if workbench:
            try:
                result = self.views.write(payload) if write else self.views.read()
            except ValueError:
                return _failure(409, "Reopen the workspace and check the saved view.")
            return _failure(401) if self._revoked() else JSONResponse(result)
        if preference:
            if write and self.views.path.exists():
                return _failure(409, "Save the full Workbench view instead.")
            return self._selection(payload)
        response = await call_next(request)
        if self._revoked() or not self._authenticated(request):
            return _failure(401)
        if response.status_code not in (200, 304):
            return _failure(response.status_code if 400 <= response.status_code < 500 else 503)
        return response


def create_local_workbench():
    """Only the controller's fixed Unix peer and immutable installation can enter this profile."""
    urls = {os.environ[k] for k in ("VERIFORGE_DATABASE_URL", "DATABASE_URL") if k in os.environ}
    _require(urls == {_READER})
    os.environ["DATABASE_URL"] = os.environ["VERIFORGE_DATABASE_URL"] = _READER
    root = Path("/app")
    _require(os.getuid() == 1 and 70 in os.getgroups())
    _require(all(os.statvfs(path).f_flag & os.ST_RDONLY for path in (root, "/control", "/socket", "/packet")))
    pins, web = _installation(root)
    from veriforge.core import daily_workspace as workspace
    from .app import create_app

    engine = workspace.workspace_engine("vf_reader")

    def probe(baseline):
        return (baseline.get("empty") is True or startup.store.local_status_review_available()) and _probe(engine, baseline)

    try:
        rows = {}
        profile = _RecordedProfile(Path("/control"), Path("/prefs"), pins["head"], web, probe,
                                   packet_root=Path("/packet"), rows=rows)
        app = create_app(engine, initialize_catalog=False)
        app.middleware("http")(profile.dispatch)
        if profile.empty:
            observed = workspace.inspect_empty(engine)
        else:
            packet = workspace.load_packet()
            observed = workspace.inspect_workspace(engine, packet)
            # The exact cohort and immutable association metadata were checked above.
            with engine.connect() as conn:
                for row_id, name, attempt, length in conn.execute(text("""
                    SELECT id, artifact_id, native_attempt_id, size_bytes
                    FROM investigation_artifacts WHERE version_id = :version
                """), {"version": observed["version_id"]}):
                    case = name.split(".")[1] if attempt else None
                    _require(case is None or case in _CASE_IDS)
                    rows[row_id] = (case, length)
            _require(len(rows) == observed["artifact_count"])
            sources = tuple((name, pins["files"]["src/veriforge/" + name]) for name in startup._FILES)
            binding = startup.LocalStatusStartupBinding(
                root / "src/veriforge", sources, packet.review, workspace.REVIEW_SHA256)
            startup.attach_local_status(app, binding=binding)
        _require(profile.baseline == observed and not profile._revoked())
    except Exception:
        engine.dispose()
        raise

    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifetime(current):
        try:
            async with original(current) as state:
                yield state
        finally:
            profile.closed = "withdrawn"
            engine.dispose()

    app.router.lifespan_context = lifetime
    return app


if __name__ == "__main__":
    import uvicorn

    try:
        uvicorn.run(create_local_workbench(), host="0.0.0.0", port=8000, proxy_headers=False,
                    access_log=False, log_level="critical", ws="none", lifespan="on")
    except Exception:
        raise SystemExit("Recorded reader refused startup. Verify installation, workspace and access.") from None
