"""Reviewed candidate only. The job lock spans evidence verification and release of each child."""
from __future__ import annotations

import json
import time
from datetime import timedelta

from sqlalchemy import select

from veriforge.contracts import canonical_hash
from veriforge.evidence import CandidateProvenance
from . import axi_lite_evidence as evidence, axi_lite_execution as execution
from . import axi_lite_profile as profile, axi_lite_runtime as runtime, repair_jobs as jobs, service
from .database import ReplayLink, RunEvent, now
from .repair_models import RepairCase, RepairJob

REQUEST = {"kind": "candidate", "candidate_fixture_id": profile.CANDIDATE}
DECISION = "axi_lite.repair.decision"


def _parent(session, key, root, *, release=None):
    _, row = execution.attempt(session, key)
    if (row.project_id != profile.ORIGINAL or execution.reserved(session, row)
            or session.get(ReplayLink, row.id) or not execution.event(session, row, "axi_lite.draft")):
        raise service.Conflict("Select the original run with ignored byte strobes.")
    parent, _ = execution.published(session, key, root=root, release=release)
    try:
        evidence.require_original(parent)
    except ValueError as exc:
        raise service.Conflict("The checked original failure differs from the reviewed witness.") from exc
    return parent


def _labels():
    return [("reproduce", "original-failure-replay"),
            *((case.role, case.label) for case in profile.suite().cases)]


def preview(session, key, binding):
    release = execution.release_id()
    parent = _parent(session, key, binding.root, release=release)
    plans = profile.seven_plans()
    policy = binding.policy()
    document = {
        "original_attempt_id": key, "original_result_hash": service.digest(parent.result.model_dump(mode="json")),
        "release_id": release, "policy_hash": canonical_hash(policy), "suite_hash": profile.SUITE_HASH,
        "reserved_cycles": sum(plan.cycle_count for plan in plans),
        "reserved_artifact_bytes": sum(plan.budget.max_artifact_bytes for plan in plans),
        "limits": policy.model_dump(mode="json"),
        "cases": [{**profile.preview(plan), "ordinal": ordinal, "role": role, "label": label}
                  for ordinal, (plan, (role, label)) in enumerate(zip(plans, _labels(), strict=True), 1)],
    }
    return {**document, "confirmation": service.digest(document)}


def owned(session, key):
    job = jobs._owned(session, key)
    _, row = execution.attempt(session, job.original_attempt_id)
    if (job.kind != "candidate" or job.candidate_fixture_id != profile.CANDIDATE
            or row.project_id != profile.ORIGINAL or execution.reserved(session, row)):
        raise service.NotFound(key)
    return job


def _validate(session, job):
    rows = jobs._cases(session, job)
    expected = profile.seven_plans()
    policy = jobs.RepairPolicy.model_validate(job.policy)
    if (job.kind != "candidate" or job.candidate_fixture_id != profile.CANDIDATE
            or job.owner != "local" or job.provenance != CandidateProvenance().model_dump(mode="json")
            or len(rows) != 7 or job.next_ordinal != 8 or job.reserved_cycles != 204
            or job.reserved_bytes != 28 * 1024 * 1024
            or not policy.enabled or not policy.runtime_configured or not policy.runtime_identity
            or policy.max_wall_seconds != 2100 or policy.max_cases != len(rows)
            or policy.max_reserved_artifact_bytes != job.reserved_bytes
            or policy.max_total_cycles != job.reserved_cycles or policy.max_reduction_attempts != job.max_attempts
            or job.suite_hash != profile.SUITE_HASH
            or service.digest(job.suite) != service.digest(profile.suite().model_dump(mode="json"))
            or job.policy_hash != canonical_hash(policy)
            or profile.validate_plan(job.original_plan) != expected[0]
            or job.request_hash != service.digest({"original_attempt_id": job.original_attempt_id,
                "request": jobs.RepairRequest(**REQUEST).model_dump(mode="json"), "policy": job.policy_hash})):
        raise service.Conflict("Repair profile changed.")
    for n, (case, plan, label) in enumerate(zip(rows, expected, _labels(), strict=True), 1):
        if (case.ordinal != n or (case.role, case.label) != label or case.plan_hash != canonical_hash(plan)
                or profile.validate_plan(case.plan) != plan):
            raise service.Conflict("The reserved repair cases changed.")
    return rows


def _bind_active(session, job, binding):
    if job.status != "active":
        return
    case = session.get(RepairCase, job.active_case_id)
    row = execution.campaign(session, case.campaign_id)
    if execution.event(session, row, "axi_lite.admitted"):
        if (row.execution_status == "queued" and
                jobs._at() + timedelta(seconds=binding.queued_headroom) >= jobs._utc(job.deadline_at)):
            raise jobs.RepairDisabled("Insufficient time to claim this child.")
        return
    if (job.policy_hash != canonical_hash(binding.policy()) or binding.running() != "RUNNING"
            or now() + timedelta(seconds=runtime.TIMEOUT["attempt"]) >= jobs._utc(job.deadline_at)):
        raise jobs.RepairDisabled("Insufficient time or authority to release the child.")
    execution.admit(session, row, runtime.current(), root=binding.root, case=case)


def admit(session, key, request_key, confirmation, binding):
    _, row = execution.attempt(session, key)
    service.lock(session, row.id)
    reviewed = preview(session, key, binding)
    if reviewed["confirmation"] != confirmation:
        raise service.Conflict("Review the current parent, configuration and seven checks before authorizing.")
    policy = binding.policy()
    prior = session.scalar(select(RepairJob).where(
        RepairJob.owner == "local", RepairJob.create_key == request_key))
    if not prior:
        if (canonical_hash(policy) != reviewed["policy_hash"] or binding.running() != "RUNNING"
                or time.time() + policy.max_wall_seconds + 30 >= runtime.current()["expires_at"]):
            raise jobs.RepairDisabled("Reopen the workspace with a fresh execution grant.")
        if session.scalar(select(RepairJob.id).where(
                RepairJob.owner == "local", RepairJob.original_attempt_id == key, RepairJob.status == "active")):
            raise service.Conflict("This parent already has an active job.")
    job = jobs.admit(session, key, request_key, REQUEST, policy=policy, control=binding.running, root=binding.root)
    _validate(session, job)
    if job.original_result_hash != reviewed["original_result_hash"]:
        raise service.Conflict("Parent changed during review.")
    if not prior:
        _bind_active(session, job, binding)
    return job


def _check_candidate(session, job, root):
    rows = _validate(session, job)
    parent = _parent(session, job.original_attempt_id, root)
    if (service.digest(job.original_result) != job.original_result_hash
            or service.digest(parent.result.model_dump(mode="json")) != job.original_result_hash):
        raise service.Conflict("Parent result differs from the admitted original.")
    runners = {parent.result.attempt_id}
    reproduced = False
    for case in rows:
        if case.status != "completed":
            continue
        study, _ = execution.published(session, case.attempt_id, root=root)
        if (study.result.attempt_id in runners or study.campaign.id != case.campaign_id
                or study.lineage["experiment_record_id"] != case.experiment_id
                or study.experiment.model_dump(mode="json") != case.plan
                or service.digest(study.result.model_dump(mode="json")) != case.result_hash
                or service.digest(case.result) != case.result_hash
                or study.facts["environment"] != parent.facts["environment"]
                or study.result.identity.environment_hash != parent.result.identity.environment_hash):
            raise service.Conflict("A repair result or its environment changed.")
        runners.add(study.result.attempt_id)
        if case.ordinal == 1:
            try:
                evidence.require_reproduction(parent, study)
            except ValueError:
                return False
            reproduced = True
    return reproduced


def advance_one(session, key, binding):
    """Keep the case receipt atomic with the attempt, lease and dispatch outbox."""
    job = jobs.advance(session, key, policy=binding.policy(), control=binding.running,
                       root=binding.root, check_candidate=_check_candidate)
    try:
        _bind_active(session, job, binding)
    except (ValueError, service.Conflict, RuntimeError):
        jobs._stop(session, job, "interrupted", "next_child_admission_fenced", now())


def report(session, key, root):
    job = owned(session, key)
    wrapped = jobs.report(session, key)
    body = wrapped["report"]
    try:
        extra = {}
        if job.status == "completed":
            if (job.active_case_id or any(case.status != "completed" for case in jobs._cases(session, job))
                    or not _check_candidate(session, job, root)):
                raise ValueError("Candidate evidence differs")
            candidate = jobs._candidate_report(session, job, root)
            if candidate["validation"]["status"] != job.reason:
                raise ValueError("Disposition differs")
            extra = {"family_candidate_report": candidate}
        else:
            _validate(session, job)
        if service.digest(jobs._report_body(session, job, extra)) != wrapped["sha256"]:
            raise ValueError("Report differs")
    except (KeyError, OSError, ValueError, service.NotFound) as exc:
        raise service.Conflict("Report integrity check failed. Inspect the saved evidence.") from exc
    return {**wrapped, "canonical_json": json.dumps(body, sort_keys=True, separators=(",", ":"))}


def _decisions(session, job):
    _, parent = execution.attempt(session, job.original_attempt_id)
    return list(session.scalars(select(RunEvent).where(
        RunEvent.campaign_id == parent.id, RunEvent.kind == DECISION,
        RunEvent.payload["job_id"].as_string() == job.id).order_by(RunEvent.sequence)))


def status(session, key):
    job = owned(session, key)
    decisions = [{"decision": row.payload["decision"], "report_hash": row.payload["report_hash"],
                  "created_at": jobs._utc(row.created_at)} for row in _decisions(session, job)]
    return {**jobs.status(session, key), "created_at": jobs._utc(job.created_at),
            "updated_at": jobs._utc(job.updated_at), "decisions": decisions}


def decide(session, key, request_key, body, root):
    if set(body) != {"decision", "report_hash"} or body["decision"] not in ("accept", "reject"):
        raise ValueError("Unsupported review decision.")
    job = owned(session, key)
    _, parent = execution.attempt(session, job.original_attempt_id)
    parent = service.lock(session, parent.id)
    if (not job.report_hash or body["report_hash"] != job.report_hash
            or body["decision"] == "accept" and (job.status != "completed" or job.reason != "validated_under_checks")):
        raise service.Conflict("Review the verified report before accepting the configuration.")
    report(session, key, root)
    payload = {**body, "job_id": key, "key_hash": service.digest({"key": request_key})}
    for row in _decisions(session, job):
        if row.payload["key_hash"] == payload["key_hash"]:
            if row.payload != payload:
                raise service.Conflict("The review key already belongs to another decision.")
            return
    if runtime.control() != "RUNNING":
        raise service.Conflict("Reopen with a ready simulator before recording a decision.")
    _parent(session, job.original_attempt_id, root, release=execution.release_id())
    service.emit(session, parent, DECISION, payload)
    session.flush()
