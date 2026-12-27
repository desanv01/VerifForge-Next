"""Firmware MMIO private extension. One serialized outbox, no changes to Alembic metadata."""
from __future__ import annotations

import re
import time

from sqlalchemy import BigInteger, Column, Integer, JSON, MetaData, String, Table, func, select, text

from veriforge.rtl.runner import digest, encoded
from . import firmware_profile as profile, service
from .database import identifier

metadata = MetaData()


def _table(name, *fields):
    return Table("firmware_" + name, metadata,
                 *(Column(field, String) if isinstance(field, str) else field for field in fields))


slot = _table("slot", Column("id", Integer, primary_key=True), Column("version", Integer), "workspace_id")
jobs = _table("jobs", Column("id", String, primary_key=True), "workspace_id", "generation",
              "release_id", "app_release", "operation",
              "parent_job_id", "parent_version_id", "parent_attempt_id", "parent_report_sha256",
              Column("ordinal", Integer, unique=True), Column("profile", JSON),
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
reviews = _table("reviews", Column("id", String, primary_key=True), "job_id", "version_id",
                 "decision", Column("created_at", BigInteger), Column("revision", Integer), "generation")


def clock(db):
    if db.get_bind().dialect.name == "postgresql":
        return db.scalar(text("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint"))
    return int(time.time())


def fence(db):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(101010)"))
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
    """Check the peer identity and the effective column grants, including inherited rights."""
    if db.get_bind().dialect.name != "postgresql":
        return
    actual = db.execute(text("""
        SELECT current_user, current_database(), current_setting('transaction_read_only'),
            has_schema_privilege('public','CREATE'),
            has_database_privilege(current_database(),'CREATE,TEMPORARY'),
            EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r'
                    AND has_table_privilege(oid,'DELETE,TRUNCATE,TRIGGER'))
    """)).one()
    expected = (role, "veriforge", "on" if role == "vf_history" else "off", False, False, False)
    if tuple(actual) != expected or role not in ("vf_history", "vf_api", "vf_worker"):
        raise RuntimeError("Firmware MMIO database role or privileges differ")
    columns = db.execute(text("""
        SELECT c.relname, a.attname, p.action
          FROM pg_class c JOIN pg_attribute a ON c.oid=a.attrelid
          CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) p(action)
         WHERE c.relnamespace='public'::regnamespace AND c.relkind='r'
           AND a.attnum>0 AND NOT a.attisdropped AND has_column_privilege(c.oid,a.attnum,p.action)
    """))
    grants = {(t.name, k, "SELECT") for t in metadata.tables.values() for k in t.c.keys()}
    if role == "vf_api":
        inserts = {jobs: "id workspace_id generation release_id app_release ordinal operation parent_job_id "
                         "parent_version_id parent_attempt_id parent_report_sha256 profile preview_sha256 "
                         "created_at deadline",
                   cases: "job_id name ordinal campaign_id attempt_id parent_attempt_id",
                   events: "*", reviews: "*"}
        updates = {jobs: "status"}
    elif role == "vf_worker":
        inserts = {events: "*", versions: "*", artifacts: "*"}
        updates = {jobs: "status lease heartbeat_at sent_at dispatch_error outcome reason finished_at",
                   cases: "status summary"}
    else:
        inserts, updates = {}, {}
    for action, allowed in (("INSERT", inserts), ("UPDATE", updates)):
        for table, fields in allowed.items():
            names = table.c.keys() if fields == "*" else fields.split()
            grants.update((table.name, k, action) for k in names)
    if {tuple(row) for row in columns} != grants:
        raise RuntimeError("Firmware MMIO column privileges differ")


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
    number, at = revision(db, key) + 1, clock(db)
    db.execute(events.insert().values(job_id=key, revision=number, kind=kind, name=name,
                                    created_at=at, reason=reason, request_key=request_key,
                                    request_hash=request_hash))
    return number, at


def timeline(db, key):
    return [dict(revision=e.revision, created_at=e.created_at, kind=e.kind, case=e.name, reason=e.reason)
            for e in db.execute(select(events).where(events.c.job_id == key).order_by(events.c.revision))]


def review_history(db, key):
    return [{k: v for k, v in row.items() if k != "job_id"}
            for row in db.execute(select(reviews).where(reviews.c.job_id == key)
                                  .order_by(reviews.c.revision)).mappings()]


def review_hash(workspace, generation, key, body):
    # The approved version already binds its producing releases. A later UI
    # session may review it without changing the identity of that publication.
    return digest(encoded(dict(target=key, review=True, workspace_id=workspace,
                               generation=generation, body=body)))


def _approval_hash(job, slots, request_key, body, origin):
    """Bind the exact POST to the server-assigned job and ordered attempt identities."""
    if type(request_key) is not str or not re.fullmatch("[A-Za-z0-9_.-]{1,128}", request_key):
        raise ValueError("Invalid approval key")
    identities = [{k: slot[k] for k in ("name", "campaign_id", "attempt_id", "parent_attempt_id")}
                  for slot in slots]
    return digest(encoded(dict(kind="approved", revision=1, request_key=request_key, body=body,
                               job_id=job["id"], created_at=job["created_at"], cases=identities, **origin)))


def verify_approval(db, job, slots, *, installed=False):
    """Reconstruct the only valid approval using the original session and release."""
    profile.verify(job, slots, installed=installed)
    query = select(events).where(events.c.job_id == job["id"])
    if job["status"] == "queued":
        if any(item["status"] != "queued" or item["summary"] is not None for item in slots):
            raise ValueError("Unexpected results before claim")
    else:
        query = query.where(events.c.kind == "approved")
    rows = db.execute(query.limit(2)).all()
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous approval")
    event = rows[0]
    origin = {k: job[k] for k in ("workspace_id", "generation", "release_id", "app_release")}
    body = dict(operation=job["operation"], revision=job["ordinal"] - 1, preview_sha256=job["preview_sha256"])
    if job["operation"] == "validate":
        body.update(parent_job_id=job["parent_job_id"], parent_version_id=job["parent_version_id"])
    if (event.kind != "approved" or event.revision != 1 or event.name is not None or event.reason is not None
            or event.created_at != job["created_at"]
            or event.request_hash != _approval_hash(job, slots, event.request_key, body, origin)):
        raise ValueError("Approval does not match this study")


def preview(db, launch, body, root=None):
    from . import firmware_evidence as evidence
    if type(body) is not dict or body.get("operation") not in tuple(profile.ORDER):
        raise ValueError("Invalid operation")
    fields = {"operation", "revision"}
    if body["operation"] == "validate":
        fields.update(("parent_job_id", "parent_version_id"))
        if not all(profile.valid(body.get(k)) for k in ("parent_job_id", "parent_version_id")):
            raise ValueError("Invalid parent ID")
    if body.keys() != fields or type(body["revision"]) is not int:
        raise ValueError("Invalid preview")
    if body["revision"] != count(db):
        raise service.Conflict("Review the current study profile.")
    predecessor = None
    if body["operation"] == "validate":
        predecessor, _ = evidence.original(db, root, body["parent_job_id"], body["parent_version_id"],
                                            profile.release_id())
    return profile.reviewed(launch, body["revision"], body["operation"], predecessor)


def _approve(db, launch, body, request_key, ready, root):
    selection = body.copy()
    pin = selection.pop("preview_sha256", None)
    reviewed = preview(db, launch, selection, root)
    if type(pin) is not str or len(pin) != 64:
        raise ValueError("Invalid approval")
    if pin != digest(encoded(reviewed)):
        raise service.Conflict("Review the current inputs and cases again.")
    if active_id(db):
        raise service.Conflict("Wait for the current job to settle.")
    ready()
    at = clock(db)
    deadline = at + reviewed["job_seconds"]
    if deadline + profile.SETTLE_SECONDS >= launch["expires_at"]:
        raise service.Conflict("Reopen the workspace to allow enough time for the approved cases.")
    key = identifier()
    parent = reviewed["parent"]
    links = {"parent_" + k: v for k, v in (parent or {}).items()}
    db.execute(jobs.insert().values(id=key, **profile.binding(launch), ordinal=body["revision"] + 1,
                                    operation=body["operation"], **links, profile=reviewed["profile"],
                                    preview_sha256=pin, created_at=at, deadline=deadline))
    candidate = identifier()
    for n, name in enumerate(reviewed["case_order"], 1):
        db.execute(cases.insert().values(job_id=key, name=name, ordinal=n, campaign_id=identifier(),
                                          attempt_id=candidate if name == "candidate" else identifier(),
                                          parent_attempt_id=profile.direct_parent(name, parent, candidate)))
    fingerprint = _approval_hash(get(db, key), ordered(db, key), request_key, body, profile.binding(launch))
    db.execute(events.insert().values(job_id=key, revision=1, kind="approved", created_at=at,
                                      request_key=request_key, request_hash=fingerprint))
    return key


def authorize(db, launch, key, body, request_key, ready, *, root=None, review=False):
    """Serialize approvals, review and cancellation. A lost acknowledgement never repeats work."""
    from . import firmware_evidence as evidence
    if type(body) is not dict or type(body.get("revision")) is not int:
        raise ValueError("Invalid review fields")
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
    fence(db)
    from .firmware_runtime import CONTROL
    if CONTROL.with_name("drain").exists():
        raise service.Conflict("The workspace is draining.")
    if workspace(db) != launch["workspace_id"] or not profile.active(launch):
        raise service.Conflict("Select the current workspace and execution session.")
    previous = db.execute(select(events).where(events.c.request_key == request_key)).first()
    if key is None and not review:
        if not previous:
            return _approve(db, launch, body, request_key, ready, root)
        job = get(db, previous.job_id)
        fingerprint = _approval_hash(job, ordered(db, previous.job_id), request_key, body, profile.binding(launch))
    elif review:
        fingerprint = review_hash(launch["workspace_id"], launch["generation"], key, body)
    else:
        fingerprint = digest(encoded(dict(target=key, review=False, body=body, **profile.binding(launch))))
    if previous:
        if previous.request_hash != fingerprint:
            raise service.Conflict("This key was used for another request.")
        return previous.job_id

    if review:
        if (body.keys() != {"revision", "version_id", "decision"} or not profile.valid(body["version_id"])
                or body["decision"] not in ("accept", "reject", "defer")):
            raise ValueError("Invalid review")
        job, _ = evidence.read(db, key, root, required=True)
        if (job["operation"] != "validate" or job["version_id"] != body["version_id"]
                or job["revision"] != body["revision"]
                or (body["decision"] == "accept" and job["outcome"] != "eligible")):
            raise service.Conflict("Refresh and review the verified validation result.")
        number, at = emit(db, key, "reviewed", reason=body["decision"],
                          request_key=request_key, request_hash=fingerprint)
        db.execute(reviews.insert().values(id=identifier(), job_id=key, version_id=job["version_id"],
                                           revision=number, created_at=at, generation=launch["generation"],
                                           decision=body["decision"]))
        return key
    if body.keys() != {"revision", "preview_sha256"} or type(body["preview_sha256"]) is not str:
        raise ValueError("Invalid cancellation")
    job = get(db, key)
    if (job["status"] not in ("queued", "running") or body["revision"] != revision(db, key)
            or body["preview_sha256"] != job["preview_sha256"]
            or any(job[k] != v for k, v in profile.binding(launch).items())):
        raise service.Conflict("Refresh this job before requesting cancellation.")
    db.execute(jobs.update().where(jobs.c.id == key).values(status="cancelling"))
    emit(db, key, "cancel_requested", request_key=request_key, request_hash=fingerprint)
    return key


def withhold(db, key):
    """A failed candidate cannot supply a checkpoint to either direct child."""
    failed = db.scalar(select(cases.c.attempt_id).where(cases.c.job_id == key,
                       cases.c.name == "candidate", cases.c.status == "failed"))
    queued = cases.update().where(cases.c.job_id == key, cases.c.status == "queued")
    if failed:
        db.execute(queued.where(cases.c.parent_attempt_id == failed).values(status="blocked"))
    db.execute(queued.values(status="skipped"))


def finish(db, key, status, reason=None, outcome="inconclusive"):
    """Called under the same fence as claim, cancellation and publication."""
    db.execute(cases.update().where(cases.c.job_id == key, cases.c.status == "running")
               .values(status="cancelled" if status == "cancelled" else "failed"))
    withhold(db, key)
    db.execute(jobs.update().where(jobs.c.id == key).values(status=status, reason=reason, outcome=outcome,
                                                           finished_at=clock(db), heartbeat_at=None, lease=None))
    emit(db, key, status, reason=reason)


def update_case(db, key, name, status, summary=None):
    values = dict(status=status)
    if summary is not None:
        values["summary"] = summary
    db.execute(cases.update().where(cases.c.job_id == key, cases.c.name == name).values(**values))
    emit(db, key, "case_" + status, name=name, reason=summary.get("reason") if summary else None)


def register(db, key, version, records):
    hashes = {item["path"]: item["sha256"] for item in records}
    db.execute(versions.insert().values(id=version, job_id=key, report_sha256=hashes["report.json"],
                                         manifest_sha256=hashes["manifest.json"], export_sha256=hashes["export.zip"]))
    db.execute(artifacts.insert(), [
        dict(job_id=key, version_id=version, name=item["case"], id=item["id"], path=item["path"],
             size=item["size"], sha256=item["sha256"]) for item in records])
