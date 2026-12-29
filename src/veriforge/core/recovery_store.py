"""One dedicated recovery case. Only the isolated owner helper can grant F1/R1/R2."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import sys
import time

from sqlalchemy import BigInteger, DateTime, JSON, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from . import artifacts, fifo_evidence as evidence, fifo_execution as fifo, service
from .database import (
    Attempt, Campaign, Dispatch, EvidenceExport, Finding, ReplayLink, RunEvent,
    database_url, identifier, make_engine, now, session_factory,
)

FIXTURE = "fifo_reset_bug"
HEX32 = re.compile("[a-f0-9]{32}")
HASH = re.compile("[a-f0-9]{64}")
ACTIVE = {"control": "C", "armed": "A", "replacement": "B"}


# Keep these tables out of the application Base and all ordinary migrations.
class RecoveryBase(DeclarativeBase):
    pass


class RecoveryCase(RecoveryBase):
    __tablename__ = "recovery_cases"
    id: Mapped[str] = mapped_column(primary_key=True, default=identifier)
    workspace_id: Mapped[str]
    mode: Mapped[str]
    version: Mapped[int] = mapped_column(default=0)
    state: Mapped[str] = mapped_column(default="fresh")
    generation: Mapped[str | None]
    original_id: Mapped[str | None]
    replacement_id: Mapped[str | None]
    recovery_of: Mapped[str | None]
    export_id: Mapped[str | None]
    delivery: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    export_delivery: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
    receipt_sha256: Mapped[str | None]


class RecoveryEvent(RecoveryBase):
    __tablename__ = "recovery_events"
    case_id: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    generation: Mapped[str]
    action: Mapped[str]
    actor: Mapped[str]
    request_key: Mapped[str | None] = mapped_column(unique=True)
    request_sha256: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def require(ok, message="Recovery binding changed. Inspect the saved case."):
    if not ok:
        raise service.Conflict(message)


def epoch(stamp):
    if stamp is not None:
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def epoch_now(session):
    if session.get_bind().dialect.name == "postgresql":
        return float(session.scalar(text("SELECT extract(epoch FROM clock_timestamp())")))
    return time.time()


def writable(launch):
    return (launch.get("profile") == "recovery" and launch.get("restored") is False
            and launch.get("compute") is True and launch["workspace_id"] == launch["source_workspace"])


def read_case(session, launch, *, lock=False):
    query = select(RecoveryCase)
    if lock:
        require(writable(launch))
        query = query.with_for_update()
    case = session.scalars(query).one_or_none()
    require(case and launch.get("profile") == "recovery" and case.mode == launch["mode"]
            and case.workspace_id == launch["source_workspace"]
            and (launch["restored"] is True and launch["compute"] is False
                 and case.workspace_id != launch["workspace_id"]
                 or launch["restored"] is False and case.workspace_id == launch["workspace_id"]))
    return case


def lock_case(session, launch):
    return read_case(session, launch, lock=True)


def journal(session, case):
    return list(session.scalars(select(RecoveryEvent).where(
        RecoveryEvent.case_id == case.id).order_by(RecoveryEvent.version)))


def event(session, case, action):
    return session.scalars(select(RecoveryEvent).where(
        RecoveryEvent.case_id == case.id, RecoveryEvent.action == action)).one_or_none()


def record(session, case, action, actor, payload, *, key=None, digest=None):
    # Campaign locks expire ORM state. Loading an expired version must never
    # send a partial case update before the version increment.
    with session.no_autoflush:
        case.version += 1
    session.flush()  # The DB trigger checks the version on every update.
    item = RecoveryEvent(case_id=case.id, version=case.version, action=action, actor=actor,
                         generation=case.generation, payload=payload, request_key=key,
                         request_sha256=digest or service.digest(payload))
    session.add(item)
    session.flush()
    return item


def check_grant(session, case, action):
    grant = event(session, case, action)
    require(grant and grant.actor == "host" and grant.generation == case.generation
            and grant.payload["attempt_id"] == case.original_id
            and grant.payload["receipt_sha256"] == case.receipt_sha256
            and grant.payload["expires_at"] == case.expires_at
            and epoch_now(session) < case.expires_at, "Console grant expired or unavailable.")
    return grant.payload


def require_authority(session, case, launch, *, checkpoint_heartbeat=False):
    """Called with the case locked before any worker effect."""
    role = ACTIVE.get(case.state)
    if checkpoint_heartbeat and case.state == "signaling":
        # Keep exactly A's heartbeat alive while the host proves this same
        # started execution. Signal intent never enables another delivery.
        proof, intent = event(session, case, "checkpoint"), event(session, case, "intent")
        require(proof and intent and intent.actor == "host" and proof.actor == "worker"
                and proof.generation == intent.generation == case.generation
                and intent.version == case.version == proof.version + 1
                and proof.payload["ident"] == intent.payload["attempt_id"] == case.original_id
                and proof.payload["job_id"] == intent.payload["job_id"]
                and epoch_now(session) < min(proof.payload["deadline"], proof.payload["rq_deadline"]))
        role = "A"
    require(role and writable(launch) and case.workspace_id == launch["workspace_id"]
            and case.generation == launch["generation"] and case.mode == launch["mode"]
            and (case.mode == "control") == (role == "C")
            and case.expires_at and epoch_now(session) < min(launch["expires_at"], case.expires_at))
    admitted = event(session, case, "replacement" if role == "B" else "submit")
    require(admitted and admitted.generation == case.generation and admitted.actor == "api"
            and admitted.payload["attempt_id"] == (case.replacement_id if role == "B" else case.original_id)
            and admitted.payload["app_head"] == launch["app_head"]
            and admitted.payload["release_id"] == fifo.release_id())
    if role == "A":
        grant = check_grant(session, case, "arm")
        require(grant["lease_sha256"] == lease_hash(session.get(Attempt, case.original_id)))
    elif role == "B":
        check_grant(session, case, "authorize")
        require(case.recovery_of == case.original_id and case.replacement_id != case.original_id)
    return role


def lease_hash(attempt):
    return sha256(attempt.lease.encode()).hexdigest()


def _unpublished(session, case):
    """Dedicated database. A must be the only attempt and must have no accepted output."""
    a, row = fifo.attempt(session, case.original_id)
    row = service.lock(session, row.id)
    a = session.scalar(select(Attempt).where(Attempt.id == case.original_id).with_for_update())
    require(list(session.scalars(select(Attempt.id))) == [a.id]
            and list(session.scalars(select(Campaign.id))) == [row.id]
            and a.execution_status == row.execution_status
            and a.verdict is None and row.verdict is None and a.result is None
            and not fifo.event(session, row, "fifo.published")
            and not any(session.scalar(select(cls).limit(1)) for cls in (ReplayLink, Finding, EvidenceExport)))
    admission = fifo.event(session, row, "fifo.admitted")
    require(admission and admission["workspace_id"] == case.workspace_id
            and admission["generation"] == event(session, case, "submit").generation
            and admission["release_id"] == fifo.release_id() and admission["attempt_id"] == a.id)
    experiment, _, _ = fifo._run_input(session, a.id, admission, root=None)
    require(experiment == evidence.preset(FIXTURE))
    return a, row


def _start(session, key, launch, root):
    plan = evidence.preset(FIXTURE).model_dump(mode="json")
    row = service.create_campaign(session, FIXTURE, plan, key, require_new=True)
    fifo.draft(session, row)
    service.start(session, row.id)
    fifo.admit(session, row, launch, root=root)
    session.flush()
    return fifo.event(session, row, "fifo.admitted")


def apply_request(session, case, launch, action, key, body, *, root, ready):
    """Case lock serializes API, host and queue. No external effects in the transaction."""
    digest = service.digest({"case_id": case.id, "action": action, **body})
    prior = session.scalar(select(RecoveryEvent).where(RecoveryEvent.request_key == key))
    require(body["workspace_id"] == launch["workspace_id"] and body["generation"] == launch["generation"])
    if prior:
        require(prior.case_id == case.id and prior.request_sha256 == digest and prior.action == action)
        return {"case_id": prior.case_id, "action": action, "version": prior.version}
    require(body["version"] == case.version, "Case changed. Refresh before deciding.")
    require(case.state == "fresh" or case.generation == launch["generation"])
    payload = {"app_head": launch["app_head"], "release_id": fifo.release_id()}
    if action == "submit":
        require(case.state == "fresh" and not session.scalar(select(Campaign).limit(1)))
        ready("simulation")
        admission = _start(session, key, launch, root)
        session.refresh(case)
        # PostgreSQL's clock query also autoflushes in SQLAlchemy 2.1.
        # Finish all SQL before changing the locked case.
        expiry = (min(int(epoch_now(session)) + 300, int(launch["expires_at"]))
                  if case.mode == "control" else None)
        case.generation = launch["generation"]
        case.original_id = admission["attempt_id"]
        case.state = "control" if case.mode == "control" else "held"
        case.expires_at = expiry
        payload.update(attempt_id=case.original_id, inputs=admission["inputs"])
    elif action == "replacement":
        require(case.state == "authorized" and case.mode == "drill" and not case.replacement_id)
        check_grant(session, case, "authorize")
        ready("simulation")
        a, row = _unpublished(session, case)
        require(a.execution_status == "interrupted" and event(session, case, "quarantine"))
        admission = _start(session, key, launch, root)
        require(admission["inputs"] == fifo.event(session, row, "fifo.admitted")["inputs"]
                and launch["app_head"] == event(session, case, "submit").payload["app_head"])
        check_grant(session, case, "authorize")
        case.state, case.recovery_of = "replacement", a.id
        case.replacement_id = admission["attempt_id"]
        payload.update(attempt_id=case.replacement_id, recovery_of=a.id, inputs=admission["inputs"])
    elif action == "cancel":
        require(case.state in {"held", *ACTIVE} and not case.export_id)
        a, row = fifo.attempt(session, case.replacement_id or case.original_id)
        row = service.lock(session, row.id)
        require(a.execution_status == row.execution_status and a.execution_status in {"queued", "running"})
        # Cancellation commits the disarm and lease revocation together. Signal intent
        # uses the same case lock, so it cannot be recorded concurrently.
        service.cancel(session, row.id)
        payload.update(attempt_id=a.id)
        session.refresh(case)
        case.state, case.expires_at = "cancelled", None
    elif action == "export":
        require(case.state == "replacement" and not case.export_id and case.replacement_id)
        check_grant(session, case, "authorize")
        ready("export")
        job = artifacts.request_export(session, case.replacement_id, key)
        fifo.admit_export(session, job, launch, root=root)
        check_grant(session, case, "authorize")
        case.export_id = job.id
        payload.update(attempt_id=case.replacement_id, export_id=job.id)
    else:
        raise service.NotFound(action)
    record(session, case, action, "api", payload, key=key, digest=digest)
    return {"case_id": case.id, "action": action, "version": case.version}


def _checkpoint(session, case, a, row, data, stamp):
    delivery = case.delivery
    checkpoint = event(session, case, "checkpoint")
    require(checkpoint and checkpoint.actor == "worker" and checkpoint.generation == case.generation)
    proof = checkpoint.payload
    require(delivery and delivery["acknowledged"] is True and delivery["kind"] == "attempt"
            and delivery["role"] == "A" and delivery["ident"] == a.id and delivery["case_id"] == case.id
            and delivery["job_id"] == data["job_id"] and delivery["worker"] == "vf-recovery-" + case.generation
            and delivery["lease_sha256"] == data["lease_sha256"]
            and all(proof.get(k) == v for k, v in delivery.items())
            and session.get(Dispatch, a.id).sent_at and a.execution_status == "running"
            and fifo.event(session, row, "attempt.running") == {"attempt_id": a.id}
            and fifo.event(session, row, "attempt.checking") == {"attempt_id": a.id}
            and a.heartbeat_at and not a.finished_at)
    if case.state == "armed":
        check_grant(session, case, "arm")
        require(data["verified_sha256"] == proof["verified_sha256"] and HASH.fullmatch(proof["verified_sha256"])
                and proof["entered_at"] <= stamp < min(proof["deadline"], proof["rq_deadline"])
                and proof["deadline"] <= proof["entered_at"] + 25
                and 0 <= stamp - epoch(a.heartbeat_at) <= 20)
    return proof


def _fence(session, a):
    """A is the only job, locked by _unpublished. Probe the old lease in a savepoint."""
    old = a.lease
    require(epoch_now(session) - epoch(a.heartbeat_at) > 300 and service.recover_stale(session) == 1)
    session.flush()
    require(a.execution_status == "interrupted" and a.lease != old and a.finished_at is not None)
    with session.begin_nested() as probe:
        guards = {"claim": service.claim(session, a.id) is None,
                  "heartbeat": not service.heartbeat(session, a.id, old),
                  "finalize": not service.finalize(session, a.id, old, {}, infrastructure_error=True)}
        probe.rollback()
    require(all(guards.values()))
    return guards


def _inventory(files):
    require(isinstance(files, list) and len(files) == 14
            and [f["path"] for f in files] == sorted(evidence.OUTPUT_FILES)
            and all(set(f) == {"path", "sha256", "size"} and HASH.fullmatch(f["sha256"])
                    and type(f["size"]) is int and f["size"] >= 0 for f in files)
            and sum(f["size"] for f in files) <= evidence.MAX_BYTES)


def _host_effect(session, case, action, data, stamp, root):
    if action == "seal":
        from .recovery_evidence import seal
        return seal(session, case, data, root)
    a, row = _unpublished(session, case)
    if action not in {"authorize", "quarantine"}:
        require(data["attempt_id"] == a.id and data["lease_sha256"] == lease_hash(a))
    if action == "arm":
        require(a.execution_status == "queued" and not case.delivery and not a.heartbeat_at
                and not session.get(Dispatch, a.id).sent_at)
        case.receipt_sha256, case.expires_at = data["receipt_sha256"], data["expires_at"]
    elif action in {"intent", "interrupt", "reconcile"}:
        proof = _checkpoint(session, case, a, row, data, stamp)
        _inventory(proof["files"])
        if action == "reconcile":
            return {"guards": _fence(session, a)}
    elif action == "quarantine":
        _inventory(data["files"])
        require(a.execution_status == "interrupted" and data["files"] == event(session, case, "checkpoint").payload["files"])
    elif action == "authorize":
        require(data["attempt_id"] == a.id and a.execution_status == "interrupted"
                and data["generation"] != case.generation and event(session, case, "quarantine"))
        case.generation, case.delivery = data["generation"], None
        case.receipt_sha256, case.expires_at = data["receipt_sha256"], data["expires_at"]
    return {}


_JOB = {"attempt_id", "lease_sha256", "job_id"}
TRANSITIONS = {
    "arm": ("held", "armed", {"attempt_id", "lease_sha256"}),
    "intent": ("armed", "signaling", _JOB | {"verified_sha256"}),
    "interrupt": ("signaling", "interrupted", _JOB),
    "reconcile": ("interrupted", "fenced", _JOB),
    "quarantine": ("fenced", "reconciled", {"files"}),
    "authorize": ("reconciled", "authorized", {"attempt_id"}),
    "seal": ("replacement", "sealed", {"control"}),
}


def host_action(session, action, data, *, root=None):
    """No external effects. Receipt identifiers refer to the independent private console journal."""
    from .recovery_evidence import inspect_case
    require(action in {"inspect", *TRANSITIONS})
    writing = action != "inspect"
    if session.get_bind().dialect.name == "postgresql":
        if writing:
            session.execute(text("SELECT pg_advisory_xact_lock(50505)"))
        else:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        require(session.scalar(text("SELECT current_user = 'postgres' AND current_database() = 'veriforge'")))
    query = select(RecoveryCase)
    case = session.scalars(query.with_for_update() if writing else query).one()
    require(case.workspace_id == data["workspace_id"])
    if not writing:
        require(set(data) == {"workspace_id"})
        return inspect_case(session, case, root)
    before, after, extra = TRANSITIONS[action]
    if action == "seal" and case.mode == "control":
        before, extra = "control", set()
    require(set(data) == {"workspace_id", "case_id", "generation", "version", "expires_at", "receipt_sha256"} | extra)
    stamp = epoch_now(session)
    require(case.state == before and case.id == data["case_id"] and type(data["version"]) is int
            and case.version == data["version"] and HASH.fullmatch(data["receipt_sha256"])
            and HEX32.fullmatch(data["generation"])
            and (case.generation == data["generation"] or action == "authorize")
            and abs(time.time() - stamp) < 5 and type(data["expires_at"]) is int
            and stamp < data["expires_at"] <= stamp + 300)
    result = _host_effect(session, case, action, data, stamp, root)
    case.state = after
    if action in {"interrupt", "seal"}:
        case.expires_at = None
    record(session, case, action, "host", {**data, **result}, digest=service.digest(data))
    projection = inspect_case(session, case, root)
    current = epoch_now(session)
    require(current < data["expires_at"])
    if action == "intent":
        require(current < min(case.expires_at, projection["checkpoint"]["deadline"],
                              projection["checkpoint"]["rq_deadline"]))
    return projection


def main():
    try:
        require(len(sys.argv) == 2 and database_url().startswith("postgresql"))
        raw = sys.stdin.buffer.read(65537)
        require(len(raw) <= 65536)
        engine = make_engine()
        with session_factory(engine).begin() as session:
            projection = host_action(session, sys.argv[1], json.loads(raw), root="/artifacts")
        print(json.dumps(projection, allow_nan=False, separators=(",", ":")))
    except Exception:
        # Lost commit acknowledgements must be resolved by independent readback.
        sys.exit("Recovery operation unavailable. Inspect the saved decision before proceeding.")


if __name__ == "__main__":
    from veriforge.core import recovery_store
    recovery_store.main()
