"""Read-only evidence retrieval and four bounded public rehearsal actions."""
from __future__ import annotations

from contextlib import contextmanager
import re
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import Response
from sqlalchemy import text

from veriforge.core import fifo_runtime, service, vivado_store as store
from veriforge.vivado.authority import project


def _uuid(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError


def _validate(action, data):
    extras = {"approve": {"stage"}, "cancel": set(), "verify": set(), "decision": {"outcome", "reason"}}
    if action not in extras:
        raise service.NotFound(action)
    keys = {"workspace_id", "expected_version", "request_key", "attempt_id"} | extras[action]
    if (type(data) is not dict or set(data) != keys or type(data["expected_version"]) is not int
            or data["expected_version"] < 0 or type(data["workspace_id"]) is not str
            or not re.fullmatch("[a-f0-9]{32}", data["workspace_id"])):
        raise ValueError
    _uuid(data["request_key"])
    if data["attempt_id"] is not None:
        _uuid(data["attempt_id"])
    if action == "approve" and data["stage"] not in ("original", "candidate"):
        raise ValueError
    if action == "decision":
        reason = data["reason"]
        if (data["outcome"] not in ("accept", "reject", "inconclusive")
                or type(reason) is not str or not reason.strip() or len(reason) > 500
                or any(not c.isprintable() and c != "\n" for c in reason)):
            raise ValueError


def _respond(request, value, kind="application/json", name=None):
    raw = value if isinstance(value, bytes) else store.encoded(jsonable_encoder(value))
    digest = store.digest(raw)
    headers = {"ETag": f'"{digest}"', "X-Content-SHA256": digest}
    if name:
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    if request.method == "GET" and request.headers.get("if-none-match") == headers["ETag"]:
        return Response(status_code=304, headers=headers)
    return Response(raw, media_type=kind, headers=headers)


def router(sessions, access):
    api = APIRouter(prefix="/api/vivado")
    launch = access.launch
    base = "/studies/{study_id}"

    @contextmanager
    def read(study_id=None):
        with sessions.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            root = store.study(db, launch["source_workspace"])
            if study_id is not None and root["id"] != study_id:
                raise service.NotFound(study_id)
            yield db, root

    def ready():
        capabilities, _ = access.capabilities()
        return all(capabilities.get(k) == "ready" for k in ("queue", "simulation", "export"))

    @api.get("/readiness")
    def readiness(request: Request):
        with read() as (db, root):
            study = store.describe(db, root)
        return _respond(request, dict(
            workspace_id=launch["workspace_id"], writable=launch["compute"] and not launch["restored"],
            ready=ready(), studies=[study], project=project(), discovery=launch.get("discovery", {}),
            blocked=["No approved current Exercise3 source and requirements association.",
                     "The independent board, I/O, reset and functional requirements are missing.",
                     "Licensed execution is unavailable in rehearsal."]))

    @api.get("/studies")
    def studies(request: Request):
        with read() as (db, root):
            return _respond(request, [store.describe(db, root)])

    @api.get(base)
    def detail(request: Request, study_id: str):
        with read(study_id) as (db, root):
            return _respond(request, store.describe(db, root))

    @api.get(base + "/attempts/{attempt_id}")
    def attempt(request: Request, study_id: str, attempt_id: str):
        with read(study_id) as (db, root):
            return _respond(request, store.describe(db, root, attempt_id))

    @api.get(base + "/requests/{key}")
    def operation(request: Request, study_id: str, key: str):
        with read(study_id) as (db, _):
            matches = store.lookup(db, key)
            if not matches:
                raise service.NotFound(key)
            return _respond(request, {k: matches[0][k] for k in ("attempt_id", "version", "action")})

    @api.get(base + "/events")
    def events(request: Request, study_id: str, after: int = Query(0, ge=0, le=2147483647)):
        with read(study_id) as (db, _):
            return _respond(request, store.rows(db, """SELECT seq,at,action,attempt_id FROM vivado_events
                                                    WHERE seq>:after ORDER BY seq""", after=after))

    @api.get(base + "/report")
    def report(request: Request, study_id: str):
        with read(study_id) as (db, root):
            value = store.describe(db, root)["report"]
            if value is None:
                raise service.NotFound(study_id)
            return _respond(request, value, name=store.REPORT)

    @api.get(base + "/files/{file_id}")
    def file(request: Request, study_id: str, file_id: str):
        with read(study_id) as (db, _):
            meta, body = store.download(db, file_id)
            return _respond(request, body, "application/octet-stream", meta["name"])

    @api.get(base + "/exports/{export_id}")
    def export(request: Request, study_id: str, export_id: str):
        with read(study_id) as (db, _):
            meta, body = store.download(db, export_id, export=True)
            return _respond(request, body, "application/zip", meta["name"])

    @api.post(base + "/{action}")
    def submit(request: Request, study_id: str, action: str):
        data = request.state.payload
        _validate(action, data)
        keys = request.headers.getlist("idempotency-key")
        if keys and keys != [data["request_key"]]:
            raise ValueError

        def permitted():
            if (not launch["compute"] or launch["restored"] or not access.current()
                    or not access.authenticated(request)
                    or request.headers.getlist("x-csrf-token") != [access.proofs[2]]):
                raise HTTPException(403)
            if fifo_runtime.CONTROL.with_name("drain").exists():
                raise service.Conflict("Controller inspection underway.")

        with sessions.begin() as db:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
            permitted()
            ident = store.mutate(db, launch, study_id, action, data, ready)
            root = store.study(db, launch["source_workspace"])
            result = store.describe(db, root, ident)
            permitted()
        return _respond(request, result)

    return api
