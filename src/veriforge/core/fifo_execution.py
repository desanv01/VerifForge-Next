"""One approved FIFO workspace. Admission and publication share the normal DB transactions."""
from __future__ import annotations

import hashlib
import os
import re
import threading
from uuid import UUID

from sqlalchemy import select

from veriforge.contracts import AttemptResult
from veriforge.rtl.runner import encoded

from . import artifacts, fifo_evidence as evidence, fifo_runtime, service
from .database import (
    Attempt, ReplayLink, RunEvent, make_engine, session_factory,
)
from .families import FIFO_ADAPTER
from .planner_experiments import resolve_attempt_experiment
from .worker import LeaseCancellation, installed_identity

PROJECTS = ("fifo_correct", "fifo_reset_bug")
DESIGN = {"design_mismatch", "pass_within_scope"}


def release_id():
    value = os.environ.get("VF_FIFO_RELEASE", "")
    if not re.fullmatch("sha256:[a-f0-9]{64}", value):
        raise RuntimeError("FIFO simulator image is not registered")
    return value


def binding(launch):
    # No pairing secrets or raw launcher controls go into events or job payloads.
    return {"schema": "fifo-admission.v1", "workspace_id": launch["workspace_id"],
            "generation": launch["generation"], "release_id": release_id()}


def active(launch):
    try:
        return launch["compute"] is True and fifo_runtime.enabled() and fifo_runtime.current() == launch
    except (RuntimeError, OSError, ValueError):
        return False


def campaign(session, key):
    row = service.owned(session, key)
    if (row.adapter_id != FIFO_ADAPTER or row.project_id not in PROJECTS
            or row.contract_id != "fifo-v1" or row.completion_policy != "single"):
        raise service.NotFound(key)
    return row


def attempt(session, key):
    row = session.get(Attempt, key)
    if row is None:
        raise service.NotFound(key)
    return row, campaign(session, row.campaign_id)


def export(session, key):
    row = artifacts.owned_export(session, key)
    attempt(session, row.attempt_id)
    return row


def event(session, row, kind):
    return session.scalars(select(RunEvent.payload).where(
        RunEvent.campaign_id == row.id, RunEvent.kind == kind)).one_or_none()


def _inputs(experiment):
    preview = evidence.preview(experiment.model_dump(mode="json"))
    return {key: preview[key] for key in (
        "identity", "driver_hash", "runner_hash", "adapter_hash", "source_file_hash", "variant",
        "stimulus_sha256", "stimulus_size", "canonical_sha256", "sample_count",
    )}


def draft(session, row):
    if event(session, row, "fifo.draft") is None:
        service.emit(session, row, "fifo.draft", {
            "schema": "fifo-draft.v1", "release_id": release_id(),
            "inputs": _inputs(evidence.validate_plan(row.plan)),
        })


def published(session, key, *, root=None, release=None):
    """Re-open the selected publication, including the raw result and its DB association."""
    row, parent = attempt(session, key)
    receipt = event(session, parent, "fifo.published")
    if not receipt or row.verdict not in DESIGN:
        raise service.Conflict("No checked FIFO evidence for this attempt")
    study = evidence.snapshot(session, key, root=root, release=release)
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


def admit(session, row, launch, *, root=None):
    """Only called for a freshly queued draft or replay inside its creation transaction."""
    queued = session.scalars(select(Attempt).where(Attempt.campaign_id == row.id)).one()
    record = resolve_attempt_experiment(session, queued)
    experiment = evidence.validate_plan(record.plan)
    inputs = _inputs(experiment)
    if (row.project_id != experiment.fixture_id or record.identity != inputs["identity"]
            or row.identity != record.identity or record.plan != row.plan):
        raise service.Conflict("Installed FIFO inputs differ from this investigation")
    link = session.get(ReplayLink, row.id)
    parent = None
    if link is not None:
        raw, _, digest = _parent(session, link.source_attempt_id, experiment, root=root)
        parent = {"source_attempt_id": link.source_attempt_id, "publication_sha256": digest}
        inputs.update(stimulus_sha256=hashlib.sha256(raw).hexdigest(), stimulus_size=len(raw))
    elif event(session, row, "fifo.draft") != {
            "schema": "fifo-draft.v1", "release_id": release_id(), "inputs": inputs}:
        raise service.Conflict("Installed inputs changed. Review and save a new draft.")
    service.emit(session, row, "fifo.admitted", {
        **binding(launch), "attempt_id": queued.id, "experiment_record_id": record.id,
        "inputs": inputs, "parent": parent,
    })


def admit_export(session, job, launch, *, root=None):
    _, row = attempt(session, job.attempt_id)
    row = service.lock(session, row.id)
    # A concurrent identical request may have committed between the route's
    # first lookup and request_export. Serialize the event with its campaign.
    if session.scalar(select(RunEvent.id).where(
            RunEvent.campaign_id == row.id, RunEvent.kind == "fifo.export.requested",
            RunEvent.payload["export_id"].as_string() == job.id)):
        return
    _, _, _, receipt = checked(session, job.attempt_id, root=root)
    service.emit(session, row, "fifo.export.requested", {
        **binding(launch), "attempt_id": job.attempt_id, "export_id": job.id,
        "publication_sha256": service.digest(receipt),
    })


def _run_input(session, key, admission, *, root):
    current, row = attempt(session, key)
    record = resolve_attempt_experiment(session, current)
    experiment = evidence.validate_plan(record.plan)
    if (record.id != admission["experiment_record_id"] or record.adapter_id != FIFO_ADAPTER
            or record.identity != installed_identity(experiment) or row.identity != record.identity
            or row.project_id != experiment.fixture_id or row.plan != record.plan):
        raise ValueError("Unexpected experiment binding")
    inputs = _inputs(experiment)
    link = session.get(ReplayLink, row.id)
    tools = None
    if link is None:
        if admission["parent"] is not None or record.origin != "manual":
            raise ValueError("Missing replay link")
        raw = encoded(evidence.preview(record.plan)["stimulus"])
    else:
        raw, verified, digest = _parent(session, link.source_attempt_id, experiment, root=root)
        if (record.origin != "replay" or link.owner != "local" or admission["parent"] != {
                "source_attempt_id": link.source_attempt_id, "publication_sha256": digest}):
            raise ValueError("Parent changed after admission")
        tools = verified["environment"]["tools"]
    inputs.update(stimulus_sha256=hashlib.sha256(raw).hexdigest(), stimulus_size=len(raw))
    if inputs != admission["inputs"]:
        raise ValueError("Frozen FIFO inputs changed")
    return experiment, raw, tools


def _authorized(admission, launch, key):
    return bool(admission and admission.get("attempt_id") == key
                and all(admission.get(k) == v for k, v in binding(launch).items()) and active(launch))


def _valid_id(key):
    try:
        return isinstance(key, str) and str(UUID(key)) == key
    except ValueError:
        return False


def execute_attempt(attempt_id, *, runner, sessions=None, root=None, recovery=None):
    """Fixed worker entry. The caller supplies the isolated simulator transport."""
    if not _valid_id(attempt_id) or not fifo_runtime.enabled():
        return {"accepted": False}
    launch = fifo_runtime.current()
    if (launch.get("profile") == "recovery") != (recovery is not None):
        return {"accepted": False}
    sessions = sessions or session_factory(make_engine())
    with sessions.begin() as session:
        if recovery is not None:
            recovery.guard(session, "claim")
        try:
            _, row = attempt(session, attempt_id)
        except service.NotFound:
            return {"accepted": False}
        admission = event(session, row, "fifo.admitted")
        if not _authorized(admission, launch, attempt_id):
            return {"accepted": False}
        claim = service.claim(session, attempt_id)
        if not claim:
            return {"accepted": False}
        session.flush()
        if not active(launch):
            session.rollback()
            return {"accepted": False}
        lease, _, _ = claim
        campaign_id = row.id

    done, lost = threading.Event(), threading.Event()

    def live():
        return not lost.is_set() and active(launch)

    token = LeaseCancellation(sessions, attempt_id, lease, control=lambda: "RUNNING" if live() else "STOPPED")

    def heartbeat():
        while not done.wait(3 if recovery is not None else 10):
            try:
                with sessions.begin() as session:
                    if recovery is not None:
                        recovery.guard(session, "heartbeat")
                    if live() and service.heartbeat(session, attempt_id, lease):
                        continue
            except Exception:
                pass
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
        result = AttemptResult.model_validate(runner(experiment, output, cancel_event=token, stimulus_bytes=raw))
        with sessions.begin() as session:
            if recovery is not None:
                recovery.guard(session, "checking")
            row = service.lock(session, campaign_id)
            if not live() or token.cancelled or not service.authorized(session, attempt_id, lease):
                raise ValueError("Lease revoked")
            service.emit(session, row, "attempt.checking", {"attempt_id": attempt_id})

        verified = None
        if result.verdict in DESIGN:
            verified = evidence.verify_attempt(output, experiment, result, stimulus_bytes=raw, release=release_id())
            if tools is not None and verified["environment"]["tools"] != tools:
                raise ValueError("Replay toolchain changed")
        elif result.verdict == "property_failure":
            raise ValueError("Unexpected FIFO verdict")
        else:
            # Diagnostics are never admitted for replay or export. Do not disclose
            # runner exception strings, partial traces, scratch files or paths.
            result = result.model_copy(update={"trace": (), "artifacts": (), "uncertainties": (),
                                                "requirement_coverage": ()})
        if recovery is not None:
            recovery.before_publication(result, verified, live)
        with sessions.begin() as session:
            if recovery is not None:
                recovery.guard(session, "finalize")
            row = service.lock(session, campaign_id)
            if (not live() or token.cancelled or not service.authorized(session, attempt_id, lease)
                    or event(session, row, "fifo.admitted") != admission):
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
                    comparison = evidence.compare(session, parent_id, attempt_id, root=root)
                service.emit(session, row, "fifo.published", {
                    "schema": "fifo-publication.v1", "attempt_id": attempt_id,
                    "experiment_record_id": admission["experiment_record_id"],
                    "runner_attempt_id": result.attempt_id, "release_id": release_id(),
                    "result_sha256": service.digest(payload), "verified_sha256": service.digest(verified),
                    "inputs": admission["inputs"], "comparison": comparison,
                })
            session.flush()
            if not live():
                raise ValueError("Publication revoked")
        return {"accepted": True}
    except Exception as error:
        if recovery is not None:
            # The dedicated worker fences uncertain effects. Never turn a lost
            # publication reply or a checkpoint timeout into another finalizer.
            raise
        with sessions.begin() as session:
            service.lock(session, campaign_id)
            if not service.authorized(session, attempt_id, lease):
                return {"accepted": False}
            if not live() or token.cancelled:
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


def execute_export(export_id, *, sessions=None, root=None, recovery=None):
    if not _valid_id(export_id) or not fifo_runtime.enabled():
        return {"accepted": False}
    sessions = sessions or session_factory(make_engine())
    launch = fifo_runtime.current()
    if (launch.get("profile") == "recovery") != (recovery is not None):
        return {"accepted": False}
    with sessions() as session:
        if recovery is not None:
            recovery.guard(session, "claim")
        try:
            job = export(session, export_id)
        except service.NotFound:
            return {"accepted": False}
        if job.status != "queued":
            return {"accepted": False}
        _, row = attempt(session, job.attempt_id)
        admission = session.scalars(select(RunEvent.payload).where(
            RunEvent.campaign_id == row.id, RunEvent.kind == "fifo.export.requested",
            RunEvent.payload["export_id"].as_string() == job.id)).one_or_none()
        if (not _authorized(admission, launch, job.attempt_id)
                or admission["publication_sha256"] != service.digest(event(session, row, "fifo.published"))):
            return {"accepted": False}
    return artifacts.execute_export(
        export_id, sessions=sessions, root=root, fifo_workspace=launch["workspace_id"],
        guard=lambda: active(launch) and (recovery is None or recovery.export_active()))
