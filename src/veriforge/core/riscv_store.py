"""RISC-V private extension. One serialized outbox, no changes to Alembic metadata."""
from __future__ import annotations

import time

from sqlalchemy import BigInteger, Column, Integer, JSON, MetaData, String, Table, func, select, text

from veriforge.rtl.runner import digest, encoded
from . import riscv_profile as profile, service
from .database import identifier

metadata = MetaData()


def _table(name, *fields):
    return Table("riscv_" + name, metadata,
                 *(Column(field, String) if isinstance(field, str) else field for field in fields))


slot = _table("slot", Column("id", Integer, primary_key=True), Column("version", Integer), "workspace_id")
jobs = _table("jobs", Column("id", String, primary_key=True), "workspace_id", "generation",
              "release_id", "app_release", Column("ordinal", Integer, unique=True), Column("profile", JSON),
              "preview_sha256", Column("created_at", BigInteger), Column("deadline", BigInteger),
              Column("status", String, server_default="queued"), Column("sent_at", BigInteger),
              "dispatch_error", "lease", Column("heartbeat_at", BigInteger),
              Column("outcome", String, server_default="inconclusive"), "reason", Column("finished_at", BigInteger))
cases = _table("cases", Column("job_id", String, primary_key=True), Column("name", String, primary_key=True),
               Column("ordinal", Integer), "campaign_id", "attempt_id", "parent_attempt_id",
               Column("status", String, server_default="queued"), Column("summary", JSON))
events = _table("events", Column("job_id", String, primary_key=True), Column("revision", Integer, primary_key=True),
                "kind", "name", Column("created_at", BigInteger), "reason",
                Column("request_key", String, unique=True), "request_hash")
versions = _table("versions", Column("job_id", String, primary_key=True), "id", "report_sha256",
                  "manifest_sha256", "export_sha256")
artifacts = _table("artifacts", Column("id", String, primary_key=True), "job_id", "version_id",
                   "name", "path", "sha256", Column("size", BigInteger))


def clock(db):
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(text("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint"))
    return int(time.time())


def fence(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(90909)"))
    else:
        db.execute(text("BEGIN IMMEDIATE"))


def stable(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    else:
        db.execute(text("BEGIN"))


def workspace(db):
    return db.execute(select(slot.c.workspace_id).where(slot.c.id == 1, slot.c.version == 1)).scalar_one()


def verify_role(db, role):
    """Fail startup if a mounted peer socket resolves to an unexpected authority."""
    if db.get_bind().dialect.name != "postgresql":
        return
    actual = db.execute(text("""
        SELECT current_user, current_database(), current_setting('transaction_read_only'),
            has_column_privilege('riscv_jobs','id','INSERT'),
            has_column_privilege('riscv_jobs','status','UPDATE'),
            has_column_privilege('riscv_jobs','lease','UPDATE'),
            has_column_privilege('riscv_cases','summary','UPDATE'),
            has_table_privilege('riscv_versions','INSERT'),
            has_table_privilege('riscv_artifacts','INSERT'),
            has_any_column_privilege('riscv_artifacts','UPDATE'),
            has_table_privilege('riscv_versions','DELETE'),
            has_schema_privilege('public','CREATE')
    """)).one()
    history, worker = role == "vf_history", role == "vf_worker"
    expected = (role, "veriforge", "on" if history else "off", role == "vf_api",
                not history, worker, worker, worker, worker, False, False, False)
    if tuple(actual) != expected:
        raise RuntimeError("RISC-V database role or privileges differ")


def get(db, key):
    job = db.execute(select(jobs).where(jobs.c.id == key)).mappings().one_or_none()
    if not job or job["workspace_id"] != workspace(db):
        raise service.NotFound(key)
    return job


def ordered(db, key):
    return db.execute(select(cases).where(cases.c.job_id == key).order_by(cases.c.ordinal)).mappings().all()


def active_id(db):
    return db.execute(select(jobs.c.id).where(jobs.c.finished_at.is_(None))).scalar_one_or_none()


def count(db):
    return db.scalar(select(func.count()).select_from(jobs))


def revision(db, key):
    return db.scalar(select(func.max(events.c.revision)).where(events.c.job_id == key)) or 0


def emit(db, key, kind, *, name=None, reason=None, request_key=None, request_hash=None):
    db.execute(events.insert().values(job_id=key, revision=revision(db, key)+1, kind=kind, name=name,
                                    created_at=clock(db), reason=reason, request_key=request_key,
                                    request_hash=request_hash))


def timeline(db, key):
    return [dict(revision=e.revision, created_at=e.created_at, kind=e.kind, case=e.name, reason=e.reason)
            for e in db.execute(select(events).where(events.c.job_id == key).order_by(events.c.revision))]


def authorize(db, launch, key, body, request_key, ready):
    """The same payload resumes even after a lost response or capability loss."""
    if (type(body) is not dict or set(body) != {"revision", "preview_sha256"}
            or type(body["revision"]) is not int or type(body["preview_sha256"]) is not str):
        raise ValueError("Invalid approval fields")
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
    fence(db)
    from .riscv_runtime import CONTROL
    if CONTROL.with_name("drain").exists():
        raise service.Conflict("The workspace is draining.")
    if workspace(db) != launch["workspace_id"]:
        raise service.Conflict("Select the original workspace.")
    fingerprint = digest(encoded(dict(target=key, body=body, **profile.binding(launch))))
    previous = db.execute(select(events).where(events.c.request_key == request_key)).first()
    if previous:
        if previous.request_hash != fingerprint:
            raise service.Conflict("This key was used for another request.")
        return previous.job_id
    if key is None:
        reviewed = profile.reviewed(launch, count(db))
        if body["revision"] != reviewed["revision"] or body["preview_sha256"] != digest(encoded(reviewed)):
            raise service.Conflict("Review the current program and cases again.")
        if active_id(db):
            raise service.Conflict("Wait for the current job to settle.")
        ready()
        at = clock(db)
        if at + profile.JOB_SECONDS + profile.SETTLE_SECONDS >= launch["expires_at"]:
            raise service.Conflict("Reopen the workspace to allow enough time for all four cases.")
        key = identifier()
        db.execute(jobs.insert().values(id=key, **profile.binding(launch), ordinal=body["revision"]+1,
                                        profile=reviewed["profile"], preview_sha256=body["preview_sha256"],
                                        created_at=at, deadline=at+profile.JOB_SECONDS))
        control = identifier()
        for n, name in enumerate(profile.CASES, 1):
            db.execute(cases.insert().values(job_id=key, name=name, ordinal=n, campaign_id=identifier(),
                                              attempt_id=control if n == 1 else identifier(),
                                              parent_attempt_id=control if n > 2 else None))
        kind = "approved"
    else:
        job = get(db, key)
        if (job["status"] not in ("queued", "running") or body["revision"] != revision(db, key)
                or body["preview_sha256"] != job["preview_sha256"]
                or any(job[k] != v for k, v in profile.binding(launch).items())):
            raise service.Conflict("Refresh this job before requesting cancellation.")
        db.execute(jobs.update().where(jobs.c.id == key).values(status="cancelling"))
        kind = "cancel_requested"
    emit(db, key, kind, request_key=request_key, request_hash=fingerprint)
    return key


def finish(db, key, status, reason=None, outcome="inconclusive"):
    """Called under the same fence as claim, cancellation and publication."""
    db.execute(cases.update().where(cases.c.job_id == key, cases.c.status == "running")
               .values(status="cancelled" if status == "cancelled" else "failed"))
    db.execute(cases.update().where(cases.c.job_id == key, cases.c.status == "queued").values(status="skipped"))
    db.execute(jobs.update().where(jobs.c.id == key).values(status=status, reason=reason, outcome=outcome,
                                                           finished_at=clock(db), heartbeat_at=None, lease=None))
    emit(db, key, status, reason=reason)


def update_case(db, key, name, status, summary=None):
    values = dict(status=status)
    if summary is not None:
        values["summary"] = summary
    db.execute(cases.update().where(cases.c.job_id == key, cases.c.name == name).values(**values))
    emit(db, key, "case_" + status, name=name, reason=summary.get("reason") if summary else None)


def register(db, key, records):
    version = identifier()
    hashes = {item["path"]: item["sha256"] for item in records}
    db.execute(versions.insert().values(id=version, job_id=key, report_sha256=hashes["report.json"],
                                         manifest_sha256=hashes["manifest.json"], export_sha256=hashes["export.zip"]))
    db.execute(artifacts.insert(), [
        dict(job_id=key, version_id=version, name=item["case"], id=item["id"], path=item["path"],
             size=item["size"], sha256=item["sha256"]) for item in records])
