"""Explicit paired case, decision and evidence routes. No signal or console grant endpoint."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import re
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from veriforge.core import (
    fifo_evidence, fifo_execution as fifo, fifo_runtime, recovery_evidence as evidence,
    recovery_store as store, service,
)
from veriforge.core.database import RunEvent
from veriforge.rtl.runner import encoded
from .execution_routes import _binary, _key, _project
from .local_workbench import _object, _read


def _observer(launch):
    try:
        obs = _object(_read(fifo_runtime.CONTROL.with_name("observer.json"), 65536))
        if (obs["workspace_id"] != launch["workspace_id"] or obs["generation"] != launch["generation"]
                or type(obs["ready"]) is not bool or type(obs["checked_at"]) not in (float, int)
                or not isinstance(obs["roles"], dict)
                or not (isinstance(obs["broker"], dict) or not launch["compute"] and obs["broker"] is None)):
            return None
        return {k: obs[k] for k in ("workspace_id", "generation", "ready", "checked_at", "reason", "roles",
                                    "disk_free_bytes", "memory_available_bytes", "broker", "versions")}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _admissible(obs, capability):
    def positive(n):
        return type(n) is int and n > 0

    def process(row):
        return (isinstance(row, dict) and positive(row.get("pid")) and type(row.get("ppid")) is int
                and row["ppid"] >= 0 and isinstance(row.get("name"), str) and bool(row["name"].strip()))

    roles = obs["roles"]
    broker = obs["broker"]
    if (not obs["ready"] or obs["reason"] or not 0 <= time.time() - obs["checked_at"] <= 30
            or not positive(obs["disk_free_bytes"]) or obs["disk_free_bytes"] < 8 * 1024**3
            or not positive(obs["memory_available_bytes"]) or obs["memory_available_bytes"] < 1024**3
            or not isinstance(obs["versions"], dict) or not obs["versions"]
            or set(roles) != {"db", "worker", "simulator", "api", "broker"} or not isinstance(broker, dict)):
        return False
    ids = set()
    for role in roles.values():
        if (not isinstance(role, dict) or role.get("status") != "running"
                or not isinstance(role.get("id"), str) or not re.fullmatch("[0-9a-f]{12}", role["id"])
                or type(role.get("cpu_percent")) not in (float, int) or not 0 <= role["cpu_percent"] <= 100000
                or not positive(role.get("memory_bytes")) or not isinstance(role.get("processes"), list)
                or not role["processes"] or not all(map(process, role["processes"]))):
            return False
        ids.add(role["id"])
    idle = dict(queued=0, started=0, failed=0, workers=1, finished=int(capability == "export"))
    return len(ids) == len(roles) and all(type(broker.get(k)) is int and broker[k] == n for k, n in idle.items())


def _ready(access, capability):
    obs = _observer(access.launch)
    if (not obs or not _admissible(obs, capability)
            or access.capabilities()[0][capability] != "ready"):
        raise HTTPException(503, "Check the execution roles, capacity and current launcher observation.")


def _events(session, case, after=0):
    events = store.journal(session, case)
    store.require([e.version for e in events] == list(range(1, case.version + 1)))
    return [dict(sequence=e.version, action=e.action, actor=e.actor,
                 generation=e.generation, created_at=e.created_at) for e in events if e.version > after]


def _detail(session, case, key, preview, root):
    if not key:
        return None
    attempt, row = fifo.attempt(session, key)
    view = service.campaign_view(session, row)
    admission = fifo.event(session, row, "fifo.admitted")
    published = bool(fifo.event(session, row, "fifo.published"))
    store.require(admission and admission["attempt_id"] == key and admission["workspace_id"] == case.workspace_id
                  and len(view["attempts"]) == 1 and not view["source_attempt_id"]
                  and view["plan"] == preview["plan"] and view["identity"] == preview["identity"]
                  and admission["inputs"] == fifo._inputs(fifo_evidence.preset(store.FIXTURE)))
    unavailable = False
    if case.mode == "drill" and key == case.original_id:
        store.require(not published and attempt.result is None and attempt.verdict is None and row.verdict is None)
    elif published or row.verdict in fifo.DESIGN:
        try:
            evidence.publication(session, case, root)
        except service.Conflict:
            unavailable = True
            view["attempts"][0]["result"] = None
            view["findings"] = []
    events = session.scalars(select(RunEvent).where(RunEvent.campaign_id == row.id).order_by(RunEvent.sequence))
    return {**preview, **view, "release_id": admission["release_id"], "comparison": None,
            "publication": published, "heartbeat_at": attempt.heartbeat_at, "evidence_unavailable": unavailable,
            "replay_ready": False, "replay_reason": "This case does not permit replay.",
            "events": [dict(sequence=e.sequence, kind=e.kind, created_at=e.created_at,
                            payload={k: e.payload[k] for k in ("attempt_id", "export_id") if k in e.payload})
                       for e in events]}


def _actions(case, launch, stamp, original, replacement):
    if not store.writable(launch):
        return []
    if case.state == "fresh":
        return ["submit"]
    if launch["generation"] != case.generation:
        return []
    selected = replacement or original
    if (case.state in {"held", *store.ACTIVE} and not case.export_id and selected
            and selected["execution_status"] in {"queued", "running"}):
        return ["cancel"]
    if case.expires_at and stamp < case.expires_at:
        if case.state == "authorized":
            return ["replacement"]
        if (case.state == "replacement" and not case.export_id and replacement["publication"]
                and not replacement["evidence_unavailable"]):
            return ["export"]
    return []


def _view(session, case, launch, root):
    preview = _project(session, store.FIXTURE)
    original = _detail(session, case, case.original_id, preview, root)
    replacement = _detail(session, case, case.replacement_id, preview, root)
    checkpoint = store.event(session, case, "checkpoint")
    quarantine = evidence.quarantine(session, case)
    report = None
    if case.state == "sealed":
        try:
            report = evidence.verified_report(session, case, root)
        except service.Conflict:
            # Keep historical facts visible without crediting damaged custody.
            (replacement or original)["evidence_unavailable"] = True
    stamp = store.epoch_now(session)
    return {
        "id": case.id, "workspace_id": launch["workspace_id"], "generation": launch["generation"],
        "mode": case.mode, "version": case.version, "state": case.state, "preview": preview,
        "original": original, "replacement": replacement, "export": evidence.exported(session, case),
        "actions": _actions(case, launch, stamp, original, replacement),
        "report_ready": report is not None, "report_sha256": sha256(encoded(report)).hexdigest() if report else None,
        "quarantine": quarantine, "events": _events(session, case), "epoch_now": stamp, "expires_at": case.expires_at,
        "comparison": report["comparison"] if report else None, "outcome": report["outcome"] if report else "inconclusive",
        "unpublished_count": len(checkpoint.payload["files"]) if checkpoint and not quarantine else 0,
    }


def _report_download(request, body, name):
    etag = '"' + sha256(body).hexdigest() + '"'
    if request.headers.get("if-match", etag) not in (etag, "*"):
        raise HTTPException(412, "Report digest changed.")
    if request.headers.get("if-none-match") in (etag, "*"):
        return Response(status_code=304, headers={"ETag": etag})
    response = _binary(body, name, "application/json")
    response.headers["ETag"] = etag
    return response


def router(sessions, access, root):
    api = APIRouter(prefix="/api")
    launch = access.launch

    @contextmanager
    def read(case_id=None):
        with sessions() as session:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            case = store.read_case(session, launch)
            if case_id is not None and case_id != case.id:
                raise service.NotFound(case_id)
            yield session, case

    @api.get("/recovery/readiness")
    def readiness():
        with read() as (_, case):
            observed = _observer(launch)
            if observed and observed["ready"] and case.state in ("fresh", "authorized", "replacement"):
                capability = "export" if case.state == "replacement" else "simulation"
                if not _admissible(observed, capability):
                    observed.update(ready=False, reason="Waiting for current idle roles, resources and queue evidence.")
            return {**{k: launch[k] for k in ("workspace_id", "generation", "mode", "restored", "compute",
                                                "versions", "capacity")},
                    "case_id": case.id, "checked_at": time.time(), "health": access.runtime.readiness(),
                    "observed": observed}

    @api.get("/recovery/cases/{case_id}")
    def selected(case_id: str):
        with read(case_id) as (session, case):
            return _view(session, case, launch, root)

    @api.get("/recovery/cases/{case_id}/events")
    def events(case_id: str, after: int = Query(0, ge=0)):
        with read(case_id) as (session, case):
            return {"items": _events(session, case, after)}

    @api.get("/recovery/cases/{case_id}/quarantine")
    def quarantine(case_id: str):
        with read(case_id) as (session, case):
            inventory = evidence.quarantine(session, case)
            if not inventory:
                raise service.NotFound(case_id)
            return inventory

    @api.get("/recovery/cases/{case_id}/report")
    def report(case_id: str, request: Request):
        with read(case_id) as (session, case):
            body = encoded(evidence.verified_report(session, case, root))
            return _report_download(request, body, f"recovery-{case.id}.json")

    def permitted(request):
        if not access.current() or not access.authenticated(request):
            raise HTTPException(401, "Pair this tab again.")
        if not store.writable(launch):
            raise HTTPException(403, "Open for history only.")
        if fifo_runtime.CONTROL.with_name("drain").exists():
            raise service.Conflict("Controller inspection underway.")

    @api.post("/recovery/cases/{case_id}/{action}")
    def decide(case_id: str, action: str, request: Request):
        if action not in {"submit", "cancel", "replacement", "export"}:
            raise service.NotFound(action)
        permitted(request)
        key, body = _key(request), request.state.payload
        if (not isinstance(body, dict) or set(body) != {"workspace_id", "generation", "version"}
                or type(body["version"]) is not int or body["version"] < 0
                or not all(isinstance(body[k], str) and store.HEX32.fullmatch(body[k])
                           for k in ("workspace_id", "generation"))):
            raise ValueError("Expected a bound case decision")
        try:
            with sessions.begin() as session:
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
                case = store.lock_case(session, launch)
                if case.id != case_id:
                    raise service.NotFound(case_id)
                permitted(request)
                result = store.apply_request(session, case, launch, action, key, body, root=root,
                                             ready=lambda capability: _ready(access, capability))
                permitted(request)
                return result
        except IntegrityError:
            raise service.Conflict("Decision already recorded.") from None

    def checked(session, case, attempt_id):
        if attempt_id != (case.original_id if case.mode == "control" else case.replacement_id):
            raise service.NotFound(attempt_id)
        if case.state == "sealed":
            evidence.verified_report(session, case, root)
        return evidence.publication(session, case, root)

    @api.get("/attempts/{attempt_id}/artifacts")
    def files(attempt_id: str):
        with read() as (session, case):
            study = checked(session, case, attempt_id)
            return {"attempt_id": attempt_id, "items": [
                {**ref.model_dump(mode="json"), "downloadable": ref.path in fifo_evidence.DOWNLOADS}
                for ref in study.result.artifacts]}

    @api.get("/attempts/{attempt_id}/artifacts/{artifact_id}/download")
    def download(attempt_id: str, artifact_id: str):
        with read() as (session, case):
            data, ref = checked(session, case, attempt_id).download(artifact_id)
            return _binary(data, ref.path, "application/octet-stream")

    @api.get("/attempts/{attempt_id}/samples.csv")
    def samples(attempt_id: str):
        with read() as (session, case):
            data = fifo_evidence.sample_csv(checked(session, case, attempt_id))
            return _binary(data, f"fifo-{attempt_id}.csv", "text/csv")

    @api.get("/exports/{export_id}/download")
    def archive(export_id: str):
        with read() as (session, case):
            if export_id != case.export_id:
                raise service.NotFound(export_id)
            checked(session, case, case.replacement_id)
            data = evidence.bundle(session, case, root)
            return _binary(data, f"veriforge-{export_id}.zip", "application/zip")

    @api.post("/exports/{export_id}/verify")
    def verify(export_id: str, request: Request):
        with read() as (session, case):
            if export_id != case.export_id:
                raise service.NotFound(export_id)
            checked(session, case, case.replacement_id)
            evidence.bundle(session, case, root)
            return fifo_evidence.verify_zip(request.state.payload, selected=fifo.export(session, export_id))

    return api
