"""Paired FIFO routes. Never mount planner, repair, import or general-purpose job APIs here."""
from __future__ import annotations

from hashlib import sha256
import re

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from veriforge.core import artifacts, fifo_evidence as evidence, fifo_execution as fifo, fifo_runtime, service
from veriforge.core.database import (
    Attempt, AttemptExperiment, Campaign, Contract, EvidenceExport, Finding, Project, ReplayLink, RunEvent,
)


def _key(request):
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not re.fullmatch("[A-Za-z0-9_.-]{1,128}", keys[0]):
        raise HTTPException(422, "Provide a single request key.")
    return keys[0]


def _preview(request):
    data = request.state.payload
    if (set(data) not in ({"project_id", "plan"}, {"project_id", "plan", "adapter_id"})
            or data.get("adapter_id", fifo.FIFO_ADAPTER) != fifo.FIFO_ADAPTER
            or data["project_id"] not in fifo.PROJECTS or not isinstance(data["plan"], dict)
            or data["plan"].get("fixture_id") != data["project_id"]):
        raise ValueError("Unsupported project or fixture")
    return evidence.preview(data["plan"])


def _project(session, key):
    project = session.get(Project, key)
    if (not project or key not in fifo.PROJECTS or project.owner != "local"
            or project.kind != "rtl_fixture" or project.contract_id != "fifo-v1"):
        raise service.NotFound(key)
    result = evidence.preview(evidence.preset(key))
    if (project.data["source_file_hash"] != result["source_file_hash"]
            or project.data["variant"] != result["variant"]):
        raise service.Conflict("Installed source differs from the reviewed catalog.")
    return {**result, "id": key, "adapter_id": fifo.FIFO_ADAPTER, "contract_id": "fifo-v1",
            "name": "Correct" if key == "fifo_correct" else "Reset defect"}


def _detail(session, row, root, access):
    view = service.campaign_view(session, row)
    preview = evidence.preview(view["plan"])
    saved = fifo.event(session, row, "fifo.admitted") or fifo.event(session, row, "fifo.draft")
    if not saved or saved["inputs"]["identity"] != view["identity"] or len(view["attempts"]) > 1:
        raise service.Conflict("No matching FIFO study receipt.")
    receipt = fifo.event(session, row, "fifo.published")
    unavailable = bool(row.verdict in fifo.DESIGN and not receipt)
    reason = "Replay requires a completed, independently checked design."
    if receipt:
        try:
            study, receipt = fifo.published(session, view["attempts"][0]["id"], root=root)
        except service.Conflict:
            unavailable = True
            reason = "The saved verdict remains in history. Evidence is missing or changed."
        else:
            if study.compatible(access.release):
                caps, message = access.capabilities()
                reason = None if caps["simulation"] == "ready" else message
            else:
                reason = "Installed simulator changed. Review the previous release or create a new run."
    return {**preview, **view, **saved["inputs"], "release_id": saved["release_id"],
            "evidence_unavailable": unavailable,
            "comparison": receipt["comparison"] if receipt else None,
            "replay_ready": reason is None, "replay_reason": reason}


def _binary(data, name, mime):
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "X-Content-SHA256": sha256(data).hexdigest(),
    })


def router(sessions, access, root):
    api = APIRouter(prefix="/api")

    def permitted(request, capability=None):
        if not access.current() or not access.authenticated(request):
            raise HTTPException(401, "Pair this tab again.")
        if not fifo.active(access.launch):
            raise HTTPException(403, "This workspace is open for history only.")
        if capability:
            caps, reason = access.capabilities()
            if caps[capability] != "ready":
                raise HTTPException(503, reason)

    def mutate(request, change):
        key = _key(request)
        # On a lost acknowledgment or unique-key race read the original intent.
        # No simulator, queue or filesystem mutation occurs on this request path.
        for retry in range(2):
            try:
                with sessions.begin() as session:
                    if session.get_bind().dialect.name == "postgresql":
                        session.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
                        if fifo_runtime.CONTROL.with_name("drain").exists():
                            raise service.Conflict("The launcher is checking for active work.")
                    permitted(request)
                    response = change(session, key)
                    session.flush()
                    permitted(request)
                    return response
            except IntegrityError:
                if retry:
                    raise service.Conflict("Request conflicts with a saved investigation.") from None

    @api.get("/projects")
    def projects():
        with sessions() as session:
            return {"items": [_project(session, key) for key in fifo.PROJECTS]}

    @api.get("/projects/{project_id}")
    def project(project_id: str):
        with sessions() as session:
            return _project(session, project_id)

    @api.get("/contracts/{contract_id}")
    def contract(contract_id: str):
        with sessions() as session:
            row = session.get(Contract, contract_id)
            if not row or row.id != "fifo-v1":
                raise service.NotFound(contract_id)
            return row.data

    @api.post("/campaigns/preview")
    def preview(request: Request):
        return _preview(request)

    @api.post("/campaigns", status_code=201)
    def save(request: Request):
        preview = _preview(request)
        plan = preview["plan"]

        def write(session, key):
            row = service.create_campaign(session, plan["fixture_id"], plan, key)
            if row.identity != preview["identity"]:
                raise service.Conflict("Installed inputs differ from the catalog.")
            fifo.draft(session, row)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/campaigns")
    def history(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        scope = (Campaign.owner == "local", Campaign.adapter_id == fifo.FIFO_ADAPTER,
                 Campaign.contract_id == "fifo-v1", Campaign.project_id.in_(fifo.PROJECTS),
                 Campaign.completion_policy == "single")
        with sessions() as session:
            # A page never loads the attempt result, trace, contract or artifact bodies.
            rows = session.execute(select(
                Campaign.id, Campaign.project_id, Campaign.execution_status, Campaign.verdict,
                Campaign.created_at, Campaign.updated_at, ReplayLink.source_attempt_id,
                Attempt.id.label("attempt_id"), AttemptExperiment.experiment_id,
            ).select_from(Campaign).outerjoin(Attempt, Attempt.campaign_id == Campaign.id)
                .outerjoin(AttemptExperiment, AttemptExperiment.attempt_id == Attempt.id)
                .outerjoin(ReplayLink, ReplayLink.campaign_id == Campaign.id)
                .where(*scope).order_by(Campaign.created_at.desc(), Campaign.id.desc())
                .offset(offset).limit(limit)).mappings()
            items = []
            for row in rows:
                data = dict(row)
                key, record = data.pop("attempt_id"), data.pop("experiment_id")
                data["attempts"] = [] if key is None else [{
                    "id": key, "experiment_record_id": record,
                    "execution_status": row.execution_status, "verdict": row.verdict,
                }]
                items.append(data)
            total = session.scalar(select(func.count(Campaign.id)).where(*scope))
            return {"items": items, "total": total}

    @api.get("/campaigns/{campaign_id}")
    def detail(campaign_id: str):
        with sessions() as session:
            return _detail(session, fifo.campaign(session, campaign_id), root, access)

    @api.get("/attempts/{attempt_id}")
    def selected(attempt_id: str):
        with sessions() as session:
            _, row = fifo.attempt(session, attempt_id)
            return _detail(session, row, root, access)

    @api.post("/campaigns/{campaign_id}/start")
    def start(campaign_id: str, request: Request):
        def write(session, key):
            row = service.lock(session, campaign_id)
            fifo.campaign(session, campaign_id)
            if row.execution_status == "draft":
                permitted(request, "simulation")
                row = service.start(session, campaign_id)
                fifo.admit(session, row, access.launch, root=root)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.post("/campaigns/{campaign_id}/cancel")
    def cancel(campaign_id: str, request: Request):
        def write(session, key):
            fifo.campaign(session, campaign_id)
            row = service.cancel(session, campaign_id)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/campaigns/{campaign_id}/events")
    def events(campaign_id: str, after: int = Query(0, ge=0)):
        with sessions() as session:
            fifo.campaign(session, campaign_id)
            rows = session.scalars(select(RunEvent).where(
                RunEvent.campaign_id == campaign_id, RunEvent.sequence > after,
            ).order_by(RunEvent.sequence).limit(200))
            return {"campaign_id": campaign_id, "items": [
                {"kind": r.kind, "sequence": r.sequence, "created_at": r.created_at, "payload": r.payload}
                for r in rows]}

    @api.get("/findings/{finding_id}")
    def finding(finding_id: str):
        with sessions() as session:
            row = session.get(Finding, finding_id)
            if not row or fifo.attempt(session, row.attempt_id)[1].id != row.campaign_id:
                raise service.NotFound(finding_id)
            return {**row.data, "id": row.id, "campaign_id": row.campaign_id, "attempt_id": row.attempt_id}

    @api.post("/attempts/{attempt_id}/replay", status_code=202)
    def replay(attempt_id: str, request: Request):
        def write(session, key):
            fifo.attempt(session, attempt_id)
            prior = session.scalar(select(ReplayLink).where(
                ReplayLink.owner == "local", ReplayLink.request_key == key))
            if prior:
                if prior.source_attempt_id != attempt_id:
                    raise service.Conflict("Replay key already belongs to a different attempt.")
                return _detail(session, fifo.campaign(session, prior.campaign_id), root, access)
            permitted(request, "simulation")
            fifo.checked(session, attempt_id, root=root, release=access.release)
            row = artifacts.replay_campaign(session, attempt_id, key, root=root)
            if not fifo.event(session, row, "fifo.admitted"):
                fifo.admit(session, row, access.launch, root=root)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/attempts/{first_id}/compare/{second_id}")
    def compare(first_id: str, second_id: str):
        with sessions() as session:
            first, _ = fifo.published(session, first_id, root=root)
            second = first if first_id == second_id else fifo.published(session, second_id, root=root)[0]
            return evidence.compare_snapshots(first, second)

    @api.get("/attempts/{attempt_id}/artifacts")
    def files(attempt_id: str):
        with sessions() as session:
            study, _ = fifo.published(session, attempt_id, root=root)
            return {"attempt_id": attempt_id, "items": [
                {**ref.model_dump(mode="json"), "downloadable": ref.path in evidence.DOWNLOADS}
                for ref in study.result.artifacts]}

    @api.get("/attempts/{attempt_id}/artifacts/{artifact_id}/download")
    def download(attempt_id: str, artifact_id: str):
        with sessions() as session:
            study, _ = fifo.published(session, attempt_id, root=root)
            raw, ref = study.download(artifact_id)
            return _binary(raw, ref.path, "application/octet-stream")

    @api.get("/attempts/{attempt_id}/samples.csv")
    def samples(attempt_id: str):
        with sessions() as session:
            study, _ = fifo.published(session, attempt_id, root=root)
            data = evidence.sample_csv(study)
            return _binary(data, f"fifo-{attempt_id}.csv", "text/csv")

    @api.get("/attempts/{attempt_id}/exports")
    def exports(attempt_id: str):
        with sessions() as session:
            _, row = fifo.attempt(session, attempt_id)
            # Export jobs have no creation timestamp. The committed admission
            # sequence orders requests even before a worker has claimed them.
            sequence = select(RunEvent.sequence).where(
                RunEvent.campaign_id == row.id, RunEvent.kind == "fifo.export.requested",
                RunEvent.payload["export_id"].as_string() == EvidenceExport.id,
            ).scalar_subquery()
            rows = session.scalars(select(EvidenceExport).where(
                EvidenceExport.owner == "local", EvidenceExport.attempt_id == attempt_id,
            ).order_by(sequence.desc().nullslast(), EvidenceExport.id.desc()))
            return {"attempt_id": attempt_id, "items": [artifacts.export_view(row) for row in rows]}

    @api.post("/attempts/{attempt_id}/exports", status_code=202)
    def prepare(attempt_id: str, request: Request):
        def write(session, key):
            fifo.attempt(session, attempt_id)
            prior = session.scalar(select(EvidenceExport).where(
                EvidenceExport.owner == "local", EvidenceExport.request_key == key))
            if prior:
                if prior.attempt_id != attempt_id:
                    raise service.Conflict("Export key already belongs to a different attempt.")
                return artifacts.export_view(prior)
            permitted(request, "export")
            job = artifacts.request_export(session, attempt_id, key)
            fifo.admit_export(session, job, access.launch, root=root)
            return artifacts.export_view(job)
        return mutate(request, write)

    @api.get("/exports/{export_id}")
    def status(export_id: str):
        with sessions() as session:
            return artifacts.export_view(fifo.export(session, export_id))

    @api.post("/exports/{export_id}/cancel")
    def stop_export(export_id: str, request: Request):
        def write(session, key):
            fifo.export(session, export_id)
            return artifacts.export_view(artifacts.cancel_export(session, export_id))
        return mutate(request, write)

    @api.get("/exports/{export_id}/download")
    def bundle(export_id: str):
        with sessions() as session:
            job = fifo.export(session, export_id)
            data = artifacts.export_download(session, export_id, root=root)
            if evidence.verify_zip(data, selected=job)["status"] != "matches_selected_export":
                raise service.Conflict("Export failed verification.")
            return _binary(data, f"veriforge-{job.id}.zip", "application/zip")

    @api.post("/exports/{export_id}/verify")
    def verify(export_id: str, request: Request):
        with sessions() as session:
            job = fifo.export(session, export_id)
            if job.status != "completed":
                raise service.Conflict("Select a completed export.")
            return evidence.verify_zip(request.state.payload, selected=job)

    return api
