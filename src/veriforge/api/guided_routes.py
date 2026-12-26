"""Paired Guided routes, deliberately excluding generic creation, execution and replay."""
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from veriforge.core import fifo_execution as fifo, guided, guided_store as db, service
from veriforge.rtl import oracle
from veriforge.rtl.runner import ROOT, digest
from . import execution_routes


def router(sessions, access, root):
    api = APIRouter()
    # Retain FIFO inspection and the existing evidence lifecycle only. New generic writes
    # must never become Guided actions simply because the FIFO router grew.
    writes = {
        "/api/campaigns/{campaign_id}/cancel", "/api/attempts/{attempt_id}/exports",
        "/api/exports/{export_id}/cancel", "/api/exports/{export_id}/verify",
    }
    for route in execution_routes.router(sessions, access, root).routes:
        if route.methods == {"GET"} or route.path in writes:
            api.routes.append(route)

    def permitted(request):
        if not access.current() or not access.authenticated(request):
            raise HTTPException(401, "Pair this tab again.")
        if not fifo.active(access.launch):
            raise HTTPException(403, "History is read-only.")

    def ready():
        caps, reason = access.capabilities()
        if caps["simulation"] != "ready":
            raise HTTPException(503, reason)

    def change(request, action, key):
        permitted(request)
        try:
            with sessions.begin() as session:
                db.fence(session)
                permitted(request)
                result = guided.change(session, access.launch, action, key, request.state.payload,
                                       execution_routes._key(request), root=root, ready=ready)
                session.flush()
                if action != "preview":
                    result = guided.read(session, result, root=root)[0]
                permitted(request)
                return result
        except IntegrityError:
            raise service.Conflict("Action conflicts with a saved operation.") from None

    def stable(session):
        # Read-only repeatable snapshot across calls, selected proposal, attempt and evidence.
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))

    @api.get("/api/guided/sources")
    def sources():
        source = (ROOT / "targets/fifo/fifo.sv").read_bytes()
        checker = Path(oracle.__file__).read_bytes()
        return {"source": source.decode(), "checker": checker.decode(),
                "source_sha256": digest(source), "checker_sha256": digest(checker)}

    @api.get("/api/guided/investigations")
    def investigations():
        with sessions() as session:
            stable(session)
            ids = session.scalars(select(db.investigations.c.id).order_by(
                db.investigations.c.created_at.desc(), db.investigations.c.id.desc()))
            return {**db.status(session), "items": [guided.read(session, key, root=root)[0] for key in ids]}

    @api.post("/api/guided/investigations", status_code=201)
    def create(request: Request):
        return change(request, "create", None)

    @api.get("/api/guided/investigations/{key}")
    def detail(key: str):
        with sessions() as session:
            stable(session)
            return guided.read(session, key, root=root)[0]

    @api.get("/api/guided/investigations/{key}/report")
    def report(key: str):
        with sessions() as session:
            stable(session)
            _, raw = guided.read(session, key, root=root)
            if not raw:
                raise service.Conflict("Complete, checked evidence is required for a report.")
            return execution_routes._binary(raw, f"guided-{key}.json", "application/json")

    @api.post("/api/guided/investigations/{key}/{action}")
    def apply(key: str, action: str, request: Request):
        if action not in ("preview", "calls", "revisions", "run", "cancel", "feedback", "replay"):
            raise service.NotFound(action)
        return change(request, action, key)

    return api
