"""One dispatch reservation per approved effect in the private recovery profile."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import time
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select

from . import artifacts, fifo_evidence, fifo_execution, fifo_runtime, recovery_store, service
from .database import Attempt, Dispatch, EvidenceExport, Finding, now


def _require(condition):
    if not condition:
        raise service.Conflict("Recovery worker binding changed")


def _fingerprint(row):
    return sha256(row.lease.encode()).hexdigest()


def _attempt_id(case, role):
    return case.replacement_id if role == "B" else case.original_id


def _delivery(case, kind):
    return case.delivery if kind == "attempt" else case.export_delivery


def _record(session, case, action, receipt):
    if receipt["kind"] == "attempt":
        case.delivery = receipt
    else:
        case.export_delivery = receipt
    recovery_store.record(session, case, action + "_" + receipt["kind"], "worker", receipt)


def _queued(session, case, role, kind):
    """Prove the singleton queued effect while holding case then campaign."""
    key = _attempt_id(case, role)
    attempt, campaign = fifo_execution.attempt(session, key)
    campaign = service.lock(session, campaign.id)
    _require(campaign.plan == fifo_evidence.preset("fifo_reset_bug").model_dump(mode="json"))
    active = list(session.scalars(select(Attempt.id).where(Attempt.execution_status.in_(["queued", "running"]))))
    exports = list(session.scalars(select(EvidenceExport.id).where(EvidenceExport.status.in_(["queued", "running"]))))
    if kind == "export":
        row = fifo_execution.export(session, case.export_id)
        _require(role == "B" and active == [] and exports == [case.export_id]
                 and row.status == "queued" and row.attempt_id == key and row.sent_at is None
                 and attempt.execution_status == "completed" and attempt.verdict == "design_mismatch")
        return row, None
    row = session.get(Dispatch, key)
    _require(active == [key] and not exports and row is not None and row.sent_at is None and row.error is None
             and attempt.execution_status == campaign.execution_status == "queued"
             and attempt.result is None and attempt.verdict is None and attempt.heartbeat_at is None
             and not artifacts.contained(artifacts.storage_root(), key).exists())
    return row, _fingerprint(attempt)


def reserve(session, launch, worker):
    case = recovery_store.lock_case(session, launch)
    if case.state not in {"armed", "control", "replacement"}:
        return None
    kind = "export" if case.export_id else "attempt"
    if _delivery(case, kind) is not None:
        # Includes an uncertain enqueue. No elapsed time makes it retryable.
        return None
    role = recovery_store.require_authority(session, case, launch)
    _, fingerprint = _queued(session, case, role, kind)
    ident = case.export_id if kind == "export" else _attempt_id(case, role)
    _require(fifo_execution.active(launch) and fifo_runtime.valid_job(kind, ident))
    # The host can display A's one exact future job ID while the queue is
    # still empty. The database reservation still precedes the only send.
    job_id = uuid5(UUID(ident), "vf-recovery-A-v1") if role == "A" else uuid4()
    receipt = dict(case_id=case.id, version=case.version + 1, role=role, worker=worker,
                   job_id=str(job_id), kind=kind, ident=ident, lease_sha256=fingerprint, acknowledged=False)
    _record(session, case, "reserve", receipt)
    return receipt


def _bound(session, case, launch, receipt, *, checkpoint_heartbeat=False):
    role = recovery_store.require_authority(session, case, launch, checkpoint_heartbeat=checkpoint_heartbeat)
    kind = receipt["kind"]
    _require(fifo_execution.active(launch) and case.id == receipt["case_id"] and role == receipt["role"]
             and (case.export_id if kind == "export" else _attempt_id(case, role)) == receipt["ident"]
             and _delivery(case, kind) == receipt)


def send_reserved(session, launch, receipt, enqueue):
    """Called only after the intent commits. Serialize the send with disarming."""
    case = recovery_store.lock_case(session, launch)
    _bound(session, case, launch, receipt)
    _require(not receipt["acknowledged"] and case.version == receipt["version"])
    row, fingerprint = _queued(session, case, receipt["role"], receipt["kind"])
    _require(fingerprint == receipt["lease_sha256"])
    _require(enqueue(receipt).id == receipt["job_id"])
    row.sent_at = now()
    ack = {**receipt, "acknowledged": True}
    _record(session, case, "ack", ack)
    return ack


def hold(sessions, launch, receipt, reason):
    """Only fence our own still-active effect. Never rewrite a terminal decision."""
    with sessions.begin() as session:
        case = recovery_store.lock_case(session, launch)
        prior = _delivery(case, receipt["kind"])
        if (case.state not in {"armed", "control", "replacement"} or case.id != receipt["case_id"]
                or not prior or prior["job_id"] != receipt["job_id"] or case.generation != launch["generation"]):
            return
        if receipt["kind"] == "attempt":
            if session.get(Attempt, receipt["ident"]).execution_status not in {"queued", "running"}:
                return
        elif session.get(EvidenceExport, receipt["ident"]).status == "completed":
            return
        case.state = "hold"
        recovery_store.record(session, case, "hold", "worker", {"job_id": receipt["job_id"], "reason": reason})


def checkpoint_files(result):
    # verify_attempt has just compared each digest AND these exact result.json
    # bytes with the pinned, flat inventory. Do not hash a second path snapshot.
    raw = result.model_dump_json(indent=2).encode()
    files = [dict(path=ref.path, sha256=ref.sha256, size=ref.size_bytes) for ref in result.artifacts]
    files.append(dict(path="result.json", size=len(raw), sha256=sha256(raw).hexdigest()))
    _require(len(files) == 14 and {f["path"] for f in files} == fifo_evidence.OUTPUT_FILES)
    return sorted(files, key=lambda f: f["path"])


@dataclass(frozen=True)
class Execution:
    sessions: object
    launch: dict
    receipt: dict
    job: object

    def guard(self, session, phase):
        receipt = self.receipt
        case = recovery_store.lock_case(session, self.launch)
        beating = phase == "heartbeat" and receipt["role"] == "A"
        _bound(session, case, self.launch, receipt, checkpoint_heartbeat=beating)
        version = receipt["version"] + 1
        if beating:
            _require(case.version == version + 2 if case.state == "signaling"
                     else case.version in (version, version + 1))
        else:
            _require(case.version == version)
        key = receipt["ident"]
        _require(receipt["acknowledged"] is True and self.job.id == receipt["job_id"]
                 and self.job.worker_name == receipt["worker"] and list(self.job.args) == [receipt["kind"], key])
        if receipt["kind"] == "export":
            row = fifo_execution.export(session, key)
            _require(receipt["role"] == "B" and row.attempt_id == case.replacement_id
                     and row.sent_at is not None and row.status in {"queued", "running"})
            return case
        attempt, campaign = fifo_execution.attempt(session, key)
        campaign = service.lock(session, campaign.id)
        expected = "queued" if phase == "claim" else "running"
        _require(session.get(Dispatch, key).sent_at is not None
                 and attempt.execution_status == campaign.execution_status == expected
                 and _fingerprint(attempt) == receipt["lease_sha256"]
                 and attempt.verdict is None and attempt.result is None and attempt.finished_at is None
                 and (phase != "finalize" or receipt["role"] != "A"))
        return case

    def export_active(self):
        with self.sessions() as session:
            self.guard(session, "export")
        return True

    def before_publication(self, result, verified, live):
        if self.receipt["role"] != "A":
            return
        _require(live() and verified is not None and result.verdict == "design_mismatch"
                 and result.failure_signature is not None and result.failure_signature.first_cycle == 14
                 and result.failure_signature.failure_class == "fifo.empty" and len(result.trace) == 18)
        entered = time.time()
        end = time.monotonic() + 25
        deadline = self.job.started_at.timestamp() + fifo_runtime.TIMEOUT["attempt"]
        _require(35 <= deadline - entered <= fifo_runtime.TIMEOUT["attempt"])
        proof = dict(**self.receipt, entered_at=entered, deadline=entered + 25, rq_deadline=deadline,
                     runner_attempt_id=result.attempt_id, verified_sha256=service.digest(verified),
                     files=checkpoint_files(result))
        with self.sessions.begin() as session:
            case = self.guard(session, "checkpoint")
            attempt, campaign = fifo_execution.attempt(session, self.receipt["ident"])
            for event in ("attempt.running", "attempt.checking"):
                _require(fifo_execution.event(session, campaign, event) == {"attempt_id": attempt.id})
            _require(fifo_execution.event(session, campaign, "fifo.published") is None
                     and session.scalar(select(Finding.id).where(Finding.attempt_id == attempt.id)) is None
                     and attempt.heartbeat_at is not None and live() and deadline - time.time() >= 35)
            recovery_store.record(session, case, "checkpoint", "worker", proof)

        # No open transaction. Only the existing heartbeat thread can write,
        # and only until the deadline or withdrawal. A has no publication path.
        while live() and (remaining := min(end - time.monotonic(), proof["deadline"] - time.time())) > 0:
            time.sleep(min(.2, remaining))
        raise TimeoutError("Recovery checkpoint elapsed or authority withdrawn")
