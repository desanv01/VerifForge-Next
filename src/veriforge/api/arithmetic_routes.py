"""Only the paired arithmetic profile. All plans and repair cases are server-derived."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from veriforge.core import arithmetic_evidence as evidence, arithmetic_execution as live
from veriforge.core import arithmetic_profile as profile, arithmetic_repair as repair, arithmetic_runtime
from veriforge.core import artifacts, repair_jobs, service
from veriforge.core.database import (
    Attempt, AttemptExperiment, Campaign, Contract, EvidenceExport, Finding, Project, ReplayLink, RunEvent,
)
from veriforge.core.repair_models import RepairCase, RepairJob

from .execution_routes import _binary, _key


def _preview(request):
    data = request.state.payload
    if set(data) != {"project_id"} or data["project_id"] not in live.PROJECTS:
        raise ValueError("Unsupported arithmetic project.")
    return profile.preview(profile.preset(data["project_id"]))


def _project(session, key):
    project = session.get(Project, key)
    if (not project or key not in live.PROJECTS or project.owner != "local"
            or project.kind != "rtl_fixture" or project.contract_id != live.CONTRACT):
        raise service.NotFound(key)
    result = profile.preview(profile.preset(key))
    if (project.data["source_file_hash"] != result["source_file_hash"]
            or project.data["variant"] != result["variant"]):
        raise service.Conflict("Installed source differs from the reviewed catalog.")
    return {**result, "id": key, "adapter_id": live.ADAPTER, "contract_id": live.CONTRACT,
            "name": "Correct" if key == profile.CANDIDATE else "Truncated product"}


def _detail(session, row, root, access):
    view = service.campaign_view(session, row)
    preview = profile.preview(view["plan"])
    case = live.reserved(session, row)
    job = repair.owned(session, case.job_id) if case else None
    saved = live.event(session, row, "arithmetic.admitted") or live.event(session, row, "arithmetic.draft")
    harness = ("driver_hash", "runner_hash", "job_hash")
    if saved:
        preview.update({key: saved["inputs"][key] for key in harness})
    if (not saved and not case or saved and saved["inputs"]["identity"] != view["identity"]
            or len(view["attempts"]) > 1):
        raise service.Conflict("No matching arithmetic study receipt.")
    unavailable = False
    comparison = observed = None
    repair_ready = False
    reason = "Replay requires a completed, independently checked design."
    if row.verdict in live.DESIGN:
        try:
            study, receipt = live.published(session, view["attempts"][0]["id"], root=root)
        except service.Conflict:
            unavailable = True
            reason = "The saved verdict remains in history. Evidence is missing or changed."
        else:
            preview.update({key: study.facts["environment"][key] for key in harness})
            observed = study.outcome["trace"]["observed"]
            comparison = receipt["comparison"]
            if study.compatible(access.release):
                caps, message = access.capabilities()
                reason = None if caps["simulation"] == "ready" else message
                if not case and not view["source_attempt_id"] and reason is None:
                    try:
                        evidence.require_original(study)
                        repair_ready = True
                    except ValueError:
                        pass
            else:
                reason = "Installed simulator changed. Review the previous release or create a new run."
    return {**preview, **view, "release_id": saved["release_id"] if saved else access.release,
            "job_id": case.job_id if case else None, "ordinal": case.ordinal if case else None,
            "original_attempt_id": job.original_attempt_id if job else None,
            "evidence_unavailable": unavailable, "comparison": comparison, "observed": observed,
            "repair_ready": repair_ready, "replay_ready": reason is None, "replay_reason": reason}


def router(sessions, access, root):
    api = APIRouter(prefix="/api")

    def permitted(request, capability=None):
        if not access.current() or not access.authenticated(request):
            raise HTTPException(401, "Pair this tab again.")
        if not live.active(access.launch):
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
                        if arithmetic_runtime.CONTROL.with_name("drain").exists():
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
            return {"items": [_project(session, key) for key in live.PROJECTS]}

    @api.get("/projects/{project_id}")
    def project(project_id: str):
        with sessions() as session:
            return _project(session, project_id)

    @api.get("/contracts/{contract_id}")
    def contract(contract_id: str):
        with sessions() as session:
            row = session.get(Contract, contract_id)
            if not row or row.id != live.CONTRACT:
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
            row = service.create_campaign(session, plan["fixture_id"], plan, key, adapter_id=live.ADAPTER)
            if row.identity != preview["identity"]:
                raise service.Conflict("Installed inputs differ from the catalog.")
            live.draft(session, row)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/campaigns")
    def history(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        scope = (Campaign.owner == "local", Campaign.adapter_id == live.ADAPTER,
                 Campaign.contract_id == live.CONTRACT, Campaign.project_id.in_(live.PROJECTS),
                 Campaign.completion_policy == "single",
                 ~select(RepairCase.id).where(RepairCase.campaign_id == Campaign.id).exists())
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
                data["jobs"] = []
                if key:
                    summary = select(RepairJob.id, RepairJob.status, RepairJob.reason, RepairJob.report_hash).where(
                        RepairJob.original_attempt_id == key, RepairJob.owner == "local",
                        RepairJob.kind == "candidate", RepairJob.candidate_fixture_id == profile.CANDIDATE)
                    data["jobs"] = [{"job_id": job.id, "execution_status": job.status,
                                     "reason": job.reason, "report_ready": bool(job.report_hash)}
                                    for job in session.execute(summary.order_by(RepairJob.created_at.desc()))]
                items.append(data)
            total = session.scalar(select(func.count(Campaign.id)).where(*scope))
            return {"items": items, "total": total}

    @api.get("/campaigns/{campaign_id}")
    def detail(campaign_id: str):
        with sessions() as session:
            return _detail(session, live.campaign(session, campaign_id), root, access)

    @api.get("/attempts/{attempt_id}")
    def selected(attempt_id: str):
        with sessions() as session:
            _, row = live.attempt(session, attempt_id)
            return _detail(session, row, root, access)

    @api.post("/campaigns/{campaign_id}/start")
    def start(campaign_id: str, request: Request):
        def write(session, key):
            row = service.lock(session, campaign_id)
            live.independent(session, campaign_id)
            if row.execution_status == "draft":
                permitted(request, "simulation")
                row = service.start(session, campaign_id)
                live.admit(session, row, access.launch, root=root)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.post("/campaigns/{campaign_id}/cancel")
    def cancel(campaign_id: str, request: Request):
        def write(session, key):
            live.independent(session, campaign_id)
            row = service.cancel(session, campaign_id)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/campaigns/{campaign_id}/events")
    def events(campaign_id: str, after: int = Query(0, ge=0)):
        with sessions() as session:
            live.campaign(session, campaign_id)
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
            if not row or live.attempt(session, row.attempt_id)[1].id != row.campaign_id:
                raise service.NotFound(finding_id)
            return {**row.data, "id": row.id, "campaign_id": row.campaign_id, "attempt_id": row.attempt_id}

    @api.post("/attempts/{attempt_id}/replay", status_code=202)
    def replay(attempt_id: str, request: Request):
        def write(session, key):
            live.attempt(session, attempt_id)
            prior = session.scalar(select(ReplayLink).where(
                ReplayLink.owner == "local", ReplayLink.request_key == key))
            if prior:
                if prior.source_attempt_id != attempt_id:
                    raise service.Conflict("Replay key already belongs to a different attempt.")
                return _detail(session, live.campaign(session, prior.campaign_id), root, access)
            permitted(request, "simulation")
            live.checked(session, attempt_id, root=root, release=access.release)
            row = artifacts.replay_campaign(session, attempt_id, key, root=root)
            if not live.event(session, row, "arithmetic.admitted"):
                live.admit(session, row, access.launch, root=root)
            return _detail(session, row, root, access)
        return mutate(request, write)

    @api.get("/attempts/{first_id}/compare/{second_id}")
    def compare(first_id: str, second_id: str):
        with sessions() as session:
            first, _ = live.published(session, first_id, root=root)
            second = first if first_id == second_id else live.published(session, second_id, root=root)[0]
            return evidence.compare_snapshots(first, second)

    @api.get("/attempts/{attempt_id}/artifacts")
    def files(attempt_id: str):
        with sessions() as session:
            study, _ = live.published(session, attempt_id, root=root)
            return {"attempt_id": attempt_id, "items": [
                {**ref.model_dump(mode="json"), "downloadable": ref.path in evidence.DOWNLOADS}
                for ref in study.result.artifacts]}

    @api.get("/attempts/{attempt_id}/artifacts/{artifact_id}/download")
    def download(attempt_id: str, artifact_id: str):
        with sessions() as session:
            study, _ = live.published(session, attempt_id, root=root)
            raw, ref = study.download(artifact_id)
            return _binary(raw, ref.path, "application/octet-stream")

    @api.get("/attempts/{attempt_id}/samples.csv")
    def samples(attempt_id: str):
        with sessions() as session:
            study, _ = live.published(session, attempt_id, root=root)
            data = evidence.sample_csv(study)
            return _binary(data, f"arithmetic-{attempt_id}.csv", "text/csv")

    @api.get("/attempts/{attempt_id}/exports")
    def exports(attempt_id: str):
        with sessions() as session:
            _, row = live.attempt(session, attempt_id)
            # Export jobs have no creation timestamp. The committed admission
            # sequence orders requests even before a worker has claimed them.
            sequence = select(RunEvent.sequence).where(
                RunEvent.campaign_id == row.id, RunEvent.kind == "arithmetic.export.requested",
                RunEvent.payload["export_id"].as_string() == EvidenceExport.id,
            ).scalar_subquery()
            rows = session.scalars(select(EvidenceExport).where(
                EvidenceExport.owner == "local", EvidenceExport.attempt_id == attempt_id,
            ).order_by(sequence.desc().nullslast(), EvidenceExport.id.desc()))
            return {"attempt_id": attempt_id, "items": [artifacts.export_view(row) for row in rows]}

    @api.post("/attempts/{attempt_id}/exports", status_code=202)
    def prepare(attempt_id: str, request: Request):
        def write(session, key):
            live.attempt(session, attempt_id)
            prior = session.scalar(select(EvidenceExport).where(
                EvidenceExport.owner == "local", EvidenceExport.request_key == key))
            if prior:
                if prior.attempt_id != attempt_id:
                    raise service.Conflict("Export key already belongs to a different attempt.")
                return artifacts.export_view(prior)
            permitted(request, "export")
            job = artifacts.request_export(session, attempt_id, key)
            live.admit_export(session, job, access.launch, root=root)
            return artifacts.export_view(job)
        return mutate(request, write)

    @api.get("/exports/{export_id}")
    def status(export_id: str):
        with sessions() as session:
            return artifacts.export_view(live.export(session, export_id))

    @api.post("/exports/{export_id}/cancel")
    def stop_export(export_id: str, request: Request):
        def write(session, key):
            live.export(session, export_id)
            return artifacts.export_view(artifacts.cancel_export(session, export_id))
        return mutate(request, write)

    @api.get("/exports/{export_id}/download")
    def bundle(export_id: str):
        with sessions() as session:
            job = live.export(session, export_id)
            data = artifacts.export_download(session, export_id, root=root)
            if evidence.verify_zip(data, selected=job)["status"] != "matches_selected_export":
                raise service.Conflict("Export failed verification.")
            return _binary(data, f"veriforge-{job.id}.zip", "application/zip")

    @api.post("/exports/{export_id}/verify")
    def verify(export_id: str, request: Request):
        with sessions() as session:
            job = live.export(session, export_id)
            if job.status != "completed":
                raise service.Conflict("Select a completed export.")
            result = evidence.verify_zip(request.state.payload, selected=job)
            if result["status"] == "matches_selected_export":
                _, row = live.attempt(session, job.attempt_id)
                admission = session.scalars(select(RunEvent.payload).where(
                    RunEvent.campaign_id == row.id, RunEvent.kind == "arithmetic.export.requested",
                    RunEvent.payload["export_id"].as_string() == job.id)).one_or_none()
                ids = result["manifest"]["lineage"]
                if (not admission or admission["attempt_id"] != job.attempt_id
                        or admission["workspace_id"] != ids["workspace_id"]
                        or admission["publication_sha256"] != service.digest(
                            live.event(session, row, "arithmetic.published"))):
                    raise service.Conflict("The saved export origin changed.")
                result["origin_workspace_id"] = admission["workspace_id"]
            return result

    binding = arithmetic_runtime.binding(root)

    @api.get("/attempts/{attempt_id}/repairs")
    def by_original(attempt_id: str):
        with sessions() as session:
            live.attempt(session, attempt_id)
            keys = session.scalars(select(RepairJob.id).where(
                RepairJob.owner == "local", RepairJob.original_attempt_id == attempt_id,
                RepairJob.kind == "candidate", RepairJob.candidate_fixture_id == profile.CANDIDATE,
            ).order_by(RepairJob.created_at.desc(), RepairJob.id.desc()))
            return {"items": [repair.status(session, key) for key in keys]}

    @api.get("/attempts/{attempt_id}/repairs/preview")
    def review(attempt_id: str):
        with sessions() as session:
            return repair.preview(session, attempt_id, binding)

    @api.post("/attempts/{attempt_id}/repairs", status_code=202)
    def authorize(attempt_id: str, request: Request):
        confirmations = request.headers.getlist("x-vf-confirmation")
        if request.state.payload != repair.REQUEST or len(confirmations) != 1:
            raise HTTPException(422, "Confirm the reviewed six-case configuration.")

        def write(session, key):
            permitted(request, "simulation")
            job = repair.admit(session, attempt_id, key, confirmations[0], binding)
            return repair.status(session, job.id)
        return mutate(request, write)

    @api.get("/repairs/{job_id}")
    def repair_status(job_id: str):
        with sessions() as session:
            return repair.status(session, job_id)

    @api.post("/repairs/{job_id}/cancel")
    def cancel_repair(job_id: str, request: Request):
        def write(session, key):
            repair.owned(session, job_id)
            repair_jobs.cancel(session, job_id)
            return repair.status(session, job_id)
        return mutate(request, write)

    @api.get("/repairs/{job_id}/report")
    def report(job_id: str):
        with sessions() as session:
            return repair.report(session, job_id, root)

    @api.post("/repairs/{job_id}/decision")
    def decide(job_id: str, request: Request):
        def write(session, key):
            repair.decide(session, job_id, key, request.state.payload, root)
            return repair.status(session, job_id)
        return mutate(request, write)

    return api
