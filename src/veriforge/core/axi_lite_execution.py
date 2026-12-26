"""One approved AXI-Lite workspace. Admission and publication share the normal DB transactions."""
from __future__ import annotations

import hashlib
import os
import re
import threading
from uuid import UUID

from sqlalchemy import select, update

from veriforge.contracts import AttemptResult
from veriforge.rtl.runner import encoded

from . import artifacts, axi_lite_evidence as evidence, axi_lite_runtime, service
from .database import Attempt, Dispatch, EvidenceExport, ReplayLink, RunEvent, identifier, now
from . import axi_lite_profile as profile, repair_jobs, repair_runtime
from .repair_models import RepairCase, RepairJob
from .planner_experiments import resolve_attempt_experiment
from .worker import LeaseCancellation, installed_identity

ADAPTER = profile.ADAPTER
CONTRACT = "axil-registers-v1"
PROJECTS = (profile.ORIGINAL, profile.CANDIDATE)
DESIGN = evidence.DESIGN
HARNESS = tuple(profile.HARNESS)


def release_id():
    value = os.environ.get("VF_AXI_LITE_RELEASE", "")
    if not re.fullmatch("sha256:[a-f0-9]{64}", value):
        raise RuntimeError("AXI-Lite simulator image is not registered")
    return value


def binding(launch):
    # No pairing secrets or raw launcher controls go into events or job payloads.
    return {"schema": "axi_lite-admission.v1", "workspace_id": launch["workspace_id"],
            "generation": launch["generation"], "release_id": release_id()}


def active(launch):
    try:
        return launch["compute"] is True and axi_lite_runtime.enabled() and axi_lite_runtime.current() == launch
    except (RuntimeError, OSError, ValueError):
        return False


def campaign(session, key):
    row = service.owned(session, key)
    if (row.adapter_id != ADAPTER or row.project_id not in PROJECTS
            or row.contract_id != CONTRACT or row.completion_policy != "single"):
        raise service.NotFound(key)
    return row


def attempt(session, key):
    row = session.get(Attempt, key)
    if row is None:
        raise service.NotFound(key)
    return row, campaign(session, row.campaign_id)


def reserved(session, row):
    return session.scalar(select(RepairCase).where(RepairCase.campaign_id == row.id))


def independent(session, key):
    row = campaign(session, key)
    if reserved(session, row):
        raise service.Conflict("Only the repair job may operate on a reserved investigation.")
    return row


def export(session, key):
    row = artifacts.owned_export(session, key)
    attempt(session, row.attempt_id)
    return row


def event(session, row, kind):
    return session.scalars(select(RunEvent.payload).where(
        RunEvent.campaign_id == row.id, RunEvent.kind == kind)).one_or_none()


def _inputs(experiment):
    preview = profile.preview(experiment.model_dump(mode="json"))
    return {key: preview[key] for key in (
        "identity", *HARNESS, "applied_cycles_sha256", "source_file_hash", "variant",
        "stimulus_sha256", "stimulus_size", "canonical_sha256", "sample_count",
    )}


def draft(session, row):
    if event(session, row, "axi_lite.draft") is None:
        service.emit(session, row, "axi_lite.draft", {
            "schema": "axi_lite-draft.v1", "release_id": release_id(),
            "inputs": _inputs(profile.validate_plan(row.plan)),
        })


def published(session, key, *, root=None, release=None):
    """Re-open the selected publication, including the raw result and its DB association."""
    row, parent = attempt(session, key)
    receipt = event(session, parent, "axi_lite.published")
    if not receipt or row.verdict not in DESIGN:
        raise service.Conflict("No checked AXI-Lite evidence for this attempt")
    study = evidence.snapshot(session, key, root=root, release=release)
    admission = event(session, parent, "axi_lite.admitted")
    case = reserved(session, parent)
    source = study.lineage["parent_attempt_id"]
    comparison = receipt.get("comparison")
    if (not admission or admission["attempt_id"] != key or receipt["inputs"] != admission["inputs"]
            or admission["lease"] != row.lease or not session.get(Dispatch, key)
            or admission["case_id"] != (case.id if case else None)
            or case and (case.attempt_id != key or case.execution_lease != row.lease or source)
            or service.digest(admission) != receipt["admission_sha256"]
            or admission["release_id"] != receipt["release_id"]
            or admission["experiment_record_id"] != receipt["experiment_record_id"]
            or bool(source) != bool(admission["parent"]) or bool(source) != bool(comparison)):
        raise service.Conflict("Publication differs from its admission.")
    if source:
        _, original = attempt(session, source)
        saved = event(session, original, "axi_lite.published")
        if (not saved or admission["parent"] != {
                "source_attempt_id": source, "publication_sha256": service.digest(saved)}):
            raise service.Conflict("Replay differs from its admitted parent.")
        # Recheck the selected source, even when only the child is reopened.
        # Its own possible ancestors do not affect this pairwise comparison.
        original_study = evidence.snapshot(session, source, root=root)
        if (saved["attempt_id"] != source or saved["verified_sha256"] != service.digest(original_study.facts)
                or saved["result_sha256"] != service.digest(original_study.result.model_dump(mode="json"))
                or service.digest(comparison) != service.digest(evidence.compare_snapshots(original_study, study))):
            raise service.Conflict("Replay comparison or source evidence changed.")
    if (receipt["attempt_id"] != key or receipt["runner_attempt_id"] != study.result.attempt_id
            or receipt["result_sha256"] != service.digest(row.result)
            or receipt["verified_sha256"] != service.digest(study.facts)
            or receipt["experiment_record_id"] != study.lineage["experiment_record_id"]
            or receipt["release_id"] != study.facts["environment"]["release"]):
        raise service.Conflict("Saved attempt no longer matches its publication")
    return study, receipt


def checked(session, key, *, root=None, release=None):
    study, receipt = published(session, key, root=root, release=release)
    return study.experiment, study.files["stimulus.json"], study.facts, receipt


def _parent(session, key, experiment, *, root):
    original, raw, verified, receipt = checked(session, key, root=root, release=release_id())
    if original != experiment:
        raise service.Conflict("Replay input differs from its source")
    return raw, verified, service.digest(receipt)


def admit(session, row, launch, *, root=None, case=None):
    """Only called for a freshly queued draft or replay inside its creation transaction."""
    if not active(launch) or not axi_lite_runtime.headroom(launch, "attempt"):
        raise repair_jobs.RepairDisabled("Reopen the workspace with a fresh execution grant.")
    queued = session.scalars(select(Attempt).where(Attempt.campaign_id == row.id)).one()
    record = resolve_attempt_experiment(session, queued)
    experiment = profile.validate_plan(record.plan)
    inputs = _inputs(experiment)
    if (row.project_id != experiment.fixture_id or record.identity != inputs["identity"]
            or row.identity != record.identity or record.plan != row.plan):
        raise service.Conflict("Installed AXI-Lite inputs differ from this investigation")
    link = session.get(ReplayLink, row.id)
    parent = None
    if case is not None:
        if (link is not None or case.attempt_id != queued.id or case.campaign_id != row.id
                or case.execution_lease != queued.lease
                or case.experiment_id != record.id or case.plan != record.plan):
            raise service.Conflict("Reserved child differs from the approved experiment.")
    elif link is not None:
        raw, _, digest = _parent(session, link.source_attempt_id, experiment, root=root)
        parent = {"source_attempt_id": link.source_attempt_id, "publication_sha256": digest}
        inputs.update(stimulus_sha256=hashlib.sha256(raw).hexdigest(), stimulus_size=len(raw))
    elif event(session, row, "axi_lite.draft") != {
            "schema": "axi_lite-draft.v1", "release_id": release_id(), "inputs": inputs}:
        raise service.Conflict("Installed inputs changed. Review and save a new draft.")
    service.emit(session, row, "axi_lite.admitted", {
        **binding(launch), "attempt_id": queued.id, "lease": queued.lease, "experiment_record_id": record.id,
        "inputs": inputs, "parent": parent, "case_id": case.id if case else None,
    })


def admit_export(session, job, launch, *, root=None):
    if not active(launch) or not axi_lite_runtime.headroom(launch, "export"):
        raise repair_jobs.RepairDisabled("Reopen the workspace with a fresh execution grant.")
    _, row = attempt(session, job.attempt_id)
    row = service.lock(session, row.id)
    # A concurrent identical request may have committed between the route's
    # first lookup and request_export. Serialize the event with its campaign.
    if session.scalar(select(RunEvent.id).where(
            RunEvent.campaign_id == row.id, RunEvent.kind == "axi_lite.export.requested",
            RunEvent.payload["export_id"].as_string() == job.id)):
        return
    _, _, _, receipt = checked(session, job.attempt_id, root=root)
    service.emit(session, row, "axi_lite.export.requested", {
        **binding(launch), "attempt_id": job.attempt_id, "export_id": job.id, "lease": job.lease,
        "publication_sha256": service.digest(receipt),
    })


def _run_input(session, key, admission, *, root):
    current, row = attempt(session, key)
    record = resolve_attempt_experiment(session, current)
    experiment = profile.validate_plan(record.plan)
    if (record.id != admission["experiment_record_id"] or record.adapter_id != ADAPTER
            or current.lease != admission["lease"] or not session.get(Dispatch, key)
            or record.identity != installed_identity(experiment) or row.identity != record.identity
            or row.project_id != experiment.fixture_id or row.plan != record.plan):
        raise ValueError("Unexpected experiment binding")
    inputs = _inputs(experiment)
    link = session.get(ReplayLink, row.id)
    tools = None
    case = reserved(session, row)
    if ((case.id if case else None) != admission["case_id"]
            or case and (case.attempt_id != key or case.execution_lease != current.lease or link
                         or not 1 <= case.ordinal <= len(profile.PLAN_HASHES)
                         or case.plan_hash != profile.PLAN_HASHES[case.ordinal - 1]
                         or case.experiment_id != record.id or case.plan_hash != record.plan_hash)):
        raise ValueError("Child ownership changed")
    if link is None:
        origin = "replay" if case and case.role == "reproduce" else "manual"
        if admission["parent"] is not None or record.origin != origin:
            raise ValueError("Missing replay link")
        raw = encoded(profile.preview(record.plan)["stimulus"])
    else:
        raw, verified, digest = _parent(session, link.source_attempt_id, experiment, root=root)
        if (record.origin != "replay" or link.owner != "local" or admission["parent"] != {
                "source_attempt_id": link.source_attempt_id, "publication_sha256": digest}):
            raise ValueError("Parent changed after admission")
        tools = verified["environment"]["tools"]
    inputs.update(stimulus_sha256=hashlib.sha256(raw).hexdigest(), stimulus_size=len(raw))
    if inputs != admission["inputs"]:
        raise ValueError("Frozen AXI-Lite inputs changed")
    return experiment, raw, tools


def _authorized(admission, launch, key):
    return bool(admission and admission.get("attempt_id") == key
                and all(admission.get(k) == v for k, v in binding(launch).items()) and active(launch))


def _interrupt_queued(session, key, launch):
    """A consumed delivery cannot be retried. Fence only its original, unclaimed lease."""
    try:
        queued, row = attempt(session, key)
    except service.NotFound:
        return
    if queued.execution_status != "queued":
        return
    row = service.lock(session, row.id)
    admission = event(session, row, "axi_lite.admitted")
    if (row.execution_status != "queued" or queued.execution_status != "queued"
            or not _authorized(admission, launch, key) or admission["lease"] != queued.lease
            or not session.get(Dispatch, key)):
        return
    queued.lease, queued.finished_at = identifier(), now()
    queued.execution_status = row.execution_status = "interrupted"
    service.emit(session, row, "attempt.interrupted", {
        "attempt_id": key, "reason": "Worker could not claim the queued delivery within its grant.",
    })


def dispatchable(session, key, launch, runtime, *, lock=False):
    """Check the durable reservation and its current authority at send and claim."""
    try:
        queued, row = attempt(session, key)
    except service.NotFound:
        return False
    # A duplicate delivery after completion must not even increment the repair version.
    if (queued.execution_status != "queued" or row.execution_status != "queued"
            or runtime.running() != "RUNNING" or not axi_lite_runtime.headroom(launch, "attempt")):
        return False
    authority = repair_runtime.allowed(session, key, runtime=runtime, lock=lock)
    if authority is False:
        return False
    admission = event(session, row, "axi_lite.admitted")
    return bool(queued.execution_status == row.execution_status == "queued"
                and _authorized(admission, launch, key) and admission["lease"] == queued.lease
                and (authority is True) == (admission["case_id"] is not None)
                and session.get(Dispatch, key))


def _valid_id(key):
    try:
        return isinstance(key, str) and str(UUID(key)) == key
    except ValueError:
        return False


def execute_attempt(attempt_id, *, runner, sessions=None, root=None):
    """Fixed worker entry. The caller supplies the isolated simulator transport."""
    if not _valid_id(attempt_id) or not axi_lite_runtime.enabled():
        return {"accepted": False}
    launch = axi_lite_runtime.current()
    sessions = sessions or axi_lite_runtime.worker_sessions()
    runtime = axi_lite_runtime.binding(root)
    with sessions.begin() as session:
        if not dispatchable(session, attempt_id, launch, runtime, lock=True):
            _interrupt_queued(session, attempt_id, launch)
            return {"accepted": False}
        _, row = attempt(session, attempt_id)
        admission = event(session, row, "axi_lite.admitted")
        authority = True if admission["case_id"] is not None else None
        claim = service.claim(session, attempt_id)
        if not claim:
            return {"accepted": False}
        session.flush()
        if not active(launch) or claim[0] != admission["lease"]:
            session.rollback()
            return {"accepted": False}
        lease, _, _ = claim
        campaign_id = row.id

    done, lost = threading.Event(), threading.Event()

    def live():
        return not lost.is_set() and active(launch)

    def authorized(session, *, lock=False):
        if not live():
            reason = "grant or heartbeat"
        elif runtime.running() != "RUNNING":
            reason = "worker readiness"
        elif repair_runtime.allowed(session, attempt_id, runtime=runtime, lock=lock) is not authority:
            reason = "job authority"
        else:
            return True
        print("AXI-Lite attempt fenced:", reason, flush=True)
        return False

    token = LeaseCancellation(sessions, attempt_id, lease, control=runtime.running, authorization=authorized)

    def heartbeat():
        while not done.wait(10):
            try:
                with sessions.begin() as session:
                    if authorized(session) and service.heartbeat(session, attempt_id, lease):
                        continue
            except Exception as exc:
                print("AXI-Lite heartbeat failed:", type(exc).__name__, flush=True)
            lost.set()
            return

    pulse = threading.Thread(target=heartbeat, daemon=True)
    pulse.start()
    try:
        with sessions() as session:
            experiment, raw, tools = _run_input(session, attempt_id, admission, root=root)
        output = artifacts.contained(artifacts.storage_root(root), attempt_id)
        if output.exists() or token.is_set():
            raise ValueError("Output or lease unavailable")
        result = AttemptResult.model_validate(runner(
            experiment, output, cancel_event=token, stimulus_bytes=raw, attempt_id=attempt_id,
        ))
        with sessions.begin() as session:
            if not authorized(session, lock=True):
                raise ValueError("Job authority revoked")
            row = service.lock(session, campaign_id)
            if not live() or token.cancelled or not service.authorized(session, attempt_id, lease):
                raise ValueError("Lease revoked")
            service.emit(session, row, "attempt.checking", {"attempt_id": attempt_id})

        verified = None
        if result.verdict in DESIGN:
            verified = evidence.verify_attempt(output, experiment, result, stimulus_bytes=raw, release=release_id(),
                                               attempt_id=attempt_id)
            if tools is not None and verified["environment"]["tools"] != tools:
                raise ValueError("Replay toolchain changed")
        else:
            # Diagnostics are never admitted for replay or export. Do not disclose
            # runner exception strings, partial traces, scratch files or paths.
            result = result.model_copy(update={"trace": (), "artifacts": (),
                                                "uncertainties": ("No checked design evidence is available.",),
                                                "requirement_coverage": ()})
        with sessions.begin() as session:
            if not authorized(session, lock=True):
                raise ValueError("Job authority revoked")
            row = service.lock(session, campaign_id)
            if (not live() or token.cancelled or not service.authorized(session, attempt_id, lease)
                    or event(session, row, "axi_lite.admitted") != admission):
                raise ValueError("Lease or admission changed")
            _run_input(session, attempt_id, admission, root=root)
            payload = result.model_dump(mode="json")
            if not service.finalize(session, attempt_id, lease, payload):
                return {"accepted": False}
            session.flush()
            if verified is not None:
                comparison = None
                if admission["parent"]:
                    parent_id = admission["parent"]["source_attempt_id"]
                    if session.get(Attempt, parent_id).result["attempt_id"] == result.attempt_id:
                        raise ValueError("Runner reused the parent attempt")
                    comparison = evidence.compare_snapshots(
                        published(session, parent_id, root=root)[0],
                        evidence.snapshot(session, attempt_id, root=root),
                    )
                service.emit(session, row, "axi_lite.published", {
                    "schema": "axi_lite-publication.v1", "attempt_id": attempt_id,
                    "experiment_record_id": admission["experiment_record_id"],
                    "runner_attempt_id": result.attempt_id, "release_id": release_id(),
                    "admission_sha256": service.digest(admission),
                    "result_sha256": service.digest(payload), "verified_sha256": service.digest(verified),
                    "inputs": admission["inputs"], "comparison": comparison,
                })
            session.flush()
            if authority is True:
                # The attempt is terminal inside this transaction. Its job
                # lock is still held. Recheck the deadline after all I/O.
                case = session.get(RepairCase, admission["case_id"])
                job = session.get(RepairJob, case.job_id)
                if not repair_jobs._fresh(job, runtime.policy(), runtime.running, repair_jobs._at()):
                    raise ValueError("Repair expired during publication")
            if not live() or runtime.running() != "RUNNING":
                raise ValueError("Publication revoked")
        return {"accepted": True}
    except Exception as error:
        with sessions.begin() as session:
            permitted = authorized(session, lock=True)
            service.lock(session, campaign_id)
            if not service.authorized(session, attempt_id, lease):
                return {"accepted": False}
            if not permitted or token.cancelled:
                service.cancel(session, campaign_id)
                return {"accepted": False}
            accepted = service.finalize(session, attempt_id, lease, {
                "error_type": type(error).__name__,
                "uncertainties": ["Execution or evidence validation failed before publication."],
            }, infrastructure_error=True)
        return {"accepted": accepted, "infrastructure_error": True}
    finally:
        done.set()
        pulse.join(timeout=2)


def export_authority(session, job, launch, *, consumed=False):
    if job.status != "queued":
        return None
    _, row = attempt(session, job.attempt_id)
    admission = session.scalars(select(RunEvent.payload).where(
        RunEvent.campaign_id == row.id, RunEvent.kind == "axi_lite.export.requested",
        RunEvent.payload["export_id"].as_string() == job.id)).one_or_none()
    if (not _authorized(admission, launch, job.attempt_id) or admission["lease"] != job.lease
            or admission["publication_sha256"] != service.digest(event(session, row, "axi_lite.published"))):
        return None
    ready = axi_lite_runtime.readiness()
    if (not axi_lite_runtime.headroom(launch, "export")
            or not all(ready.get(key) for key in ("worker", "queue", "export"))):
        if consumed:
            session.execute(update(EvidenceExport).where(
                EvidenceExport.id == job.id, EvidenceExport.attempt_id == job.attempt_id,
                EvidenceExport.status == "queued", EvidenceExport.lease == admission["lease"],
            ).values(status="failed", error_type="ClaimUnavailable", lease=identifier(), finished_at=now()))
        return None
    return admission


def execute_export(export_id, *, sessions=None, root=None):
    if not _valid_id(export_id) or not axi_lite_runtime.enabled():
        return {"accepted": False}
    sessions = sessions or axi_lite_runtime.worker_sessions()
    launch = axi_lite_runtime.current()
    with sessions.begin() as session:
        try:
            job = export(session, export_id)
        except service.NotFound:
            return {"accepted": False}
        admission = export_authority(session, job, launch, consumed=True)
        if not admission:
            return {"accepted": False}

    def build(session, job, workspace_id, *, root):
        _, receipt = published(session, job.attempt_id, root=root)
        if admission["lease"] != job.lease or admission["publication_sha256"] != service.digest(receipt):
            raise ValueError("Publication changed")
        return evidence.build_zip(session, job, workspace_id, root=root)

    return artifacts.execute_export(export_id, sessions=sessions, root=root,
                                    workspace_id=launch["workspace_id"], build_zip=build,
                                    guard=lambda: active(launch))
