"""Transactional public rehearsal store. Never resolves a path or a vendor job."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

from sqlalchemy import text

from . import fifo_execution, service

REPORT = "report.json"
ARCHIVE = "rehearsal.zip"
BUSY = ("queued", "running", "cancelling")


def require(condition):
    if not condition:
        raise service.Conflict("Rehearsal state or membership changed")


def rows(db, query, **values):
    return [dict(row) for row in db.execute(text(query), values).mappings()]


def one(db, query, **values):
    records = rows(db, query, **values)
    require(len(records) == 1)
    return records[0]


def study(db, workspace, *, lock=False):
    sql = """SELECT * FROM vivado_studies WHERE workspace_id=:workspace
             AND profile='public-rehearsal-v1'
             AND (SELECT version_num FROM alembic_version)='15edarepairjobs'"""
    return one(db, sql + (" FOR UPDATE" if lock else ""), workspace=workspace)


def record(db, attempt_id, action):
    version = db.scalar(text("UPDATE vivado_studies SET version=version+1 RETURNING version"))
    db.execute(text("INSERT INTO vivado_events(seq,attempt_id,action) VALUES(:seq,:id,:action)"),
               dict(seq=version, id=attempt_id, action=action))
    return version


def finish(db, attempt_id, status):
    require(status in ("completed", "cancelled", "held"))
    require(db.execute(text("""UPDATE vivado_attempts SET status=:status, finished_at=clock_timestamp()
                               WHERE id=:id AND status IN ('queued','running','cancelling')"""),
                       dict(status=status, id=attempt_id)).rowcount == 1)
    return record(db, attempt_id, status)


def recover(session, workspace_id, generation):
    """Owner only, after controller has proved both worker and simulator stopped."""
    require(session.scalar(text("SELECT current_user")) == "postgres")
    study(session, workspace_id, lock=True)
    active = rows(session, """SELECT * FROM vivado_attempts
                              WHERE status IN ('queued','running','cancelling')""")
    for row in active:
        require(row["generation"] == generation and row["workspace_id"] == workspace_id)
        finish(session, row["id"], "held")
    return len(active)


def encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(data):
    return sha256(data).hexdigest()


def archive(files):
    stream = BytesIO()
    with ZipFile(stream, "w") as target:
        for name, body in sorted(files.items()):
            member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100444 << 16
            target.writestr(member, body)
    return stream.getvalue()


def _sealed(raw, attempt, decision):
    from veriforge.vivado.rehearsal import report

    require(0 < len(raw) <= 192 and REPORT not in raw and ARCHIVE not in raw
            and len({name.lower() for name in raw} | {REPORT, ARCHIVE}) == len(raw) + 2
            and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", name)
                    and not name.endswith(".") and type(body) is bytes and 0 < len(body) <= 1 << 20
                    for name, body in raw.items())
            and sum(map(len, raw.values())) <= 8 << 20)
    result = dict(report(dict(raw)))
    paired = "F-K" in result["stages"]
    require(attempt["stage"] == ("candidate" if paired else "original")
            and paired == (attempt["parent_id"] is not None)
            and (decision is None or paired))
    result.update(attempt_id=attempt["id"], stage=attempt["stage"], parent_id=attempt["parent_id"],
                  human_decision=decision)
    files = {**raw, REPORT: encoded(result)}
    require(len(files[REPORT]) <= 1 << 20)
    files[ARCHIVE] = archive(files)
    return files


def publish(db, attempt, raw, decision=None):
    for name, body in _sealed(raw, attempt, decision).items():
        if decision is not None and name not in (REPORT, ARCHIVE):
            continue
        db.execute(text("""INSERT INTO vivado_files(attempt_id,publication,name,size,sha256,body)
                           VALUES(:id,:publication,:name,:size,:digest,:body)"""),
                   dict(id=attempt["id"], publication=1 if decision is None else 2,
                        name=name, size=len(body), digest=digest(body), body=body))


def decision_for(db, ident):
    decisions = rows(db, "SELECT outcome,reason FROM vivado_decisions WHERE attempt_id=:id", id=ident)
    return decisions[0] if decisions else None


def verified(db, attempt, *, publication=None):
    """Reparse the registered reports, not a cached UI verdict or ZIP manifest."""
    require(attempt["status"] == "completed")
    ident = attempt["id"]
    decision = decision_for(db, ident)
    latest = 2 if decision else 1
    publication = publication or latest
    require(publication in range(1, latest + 1))
    items = rows(db, """SELECT * FROM vivado_files WHERE attempt_id=:id
                        ORDER BY publication,name""", id=ident)
    members, metadata, initial = {}, {}, {}
    for item in items:
        body = bytes(item["body"])
        require(len(body) == item["size"] and digest(body) == item["sha256"])
        if item["publication"] == 1:
            initial[item["name"]] = body
        if item["publication"] <= publication:
            name = item["name"]
            members[name] = body
            metadata[name] = {key: item[key] for key in ("id", "name", "size", "sha256")}
    require(len(items) == len(members) + (latest - 1) * 2)
    raw = {k: v for k, v in members.items() if k not in (REPORT, ARCHIVE)}
    if publication == 2:
        require(initial == _sealed(raw, attempt, None))
    require(members == _sealed(raw, attempt, decision if publication == 2 else None))
    if attempt["parent_id"]:
        parent = one(db, "SELECT * FROM vivado_attempts WHERE id=:id", id=attempt["parent_id"])
        require(parent["stage"] == "original" and parent["study_id"] == attempt["study_id"])
        prior, _, _ = verified(db, parent)
        require(prior.items() <= raw.items())
    return raw, members, metadata


def download(db, ident, *, export=False):
    records = rows(db, "SELECT * FROM vivado_files WHERE id=:id", id=ident)
    if not records or (records[0]["name"] == ARCHIVE) != export:
        raise service.NotFound(ident)
    item = records[0]
    attempt = one(db, "SELECT * FROM vivado_attempts WHERE id=:id", id=item["attempt_id"])
    _, files, metadata = verified(db, attempt, publication=item["publication"])
    return metadata[item["name"]], files[item["name"]]


def attempts(db):
    return rows(db, """SELECT a.* FROM vivado_attempts a
                       JOIN vivado_events e ON a.id=e.attempt_id AND e.action='approve'
                       ORDER BY e.seq""")


def next_stage(history):
    if history and history[-1]["status"] in (*BUSY, "held"):
        return None
    complete = [a["stage"] for a in history if a["status"] == "completed"]
    return "original" if not complete else "candidate" if complete == ["original"] else None


def describe(db, root, selected=None):
    history = attempts(db)
    attempt = history[-1] if history else None
    if selected:
        attempt = next((a for a in history if a["id"] == selected), None)
        if not attempt:
            raise service.NotFound(selected)
    events = rows(db, "SELECT seq,at,action,attempt_id FROM vivado_events ORDER BY seq")
    require(len(events) == root["version"])
    keys = ("id", "stage", "status", "started_at", "heartbeat_at", "finished_at")
    view = dict(id=root["id"], version=root["version"], next_stage=next_stage(history),
                status=attempt["status"] if attempt else "idle", attempt_id=attempt and attempt["id"],
                attempts=[{k: a[k] for k in keys} for a in history], events=events,
                files=[], export=None, report=None, decision=None)
    if attempt and attempt["status"] == "completed":
        _, members, metadata = verified(db, attempt)
        view.update(export=metadata.pop(ARCHIVE), files=list(metadata.values()),
                    report=json.loads(members[REPORT]), decision=decision_for(db, attempt["id"]))
    return view


def lookup(db, key):
    return rows(db, """SELECT attempt_id,version,request_sha256,
                       CASE WHEN action IN ('cancelled','cancelling') THEN 'cancel' ELSE action END AS action
                       FROM vivado_requests WHERE request_key=:key""", key=key)


def approve(db, root, launch, history, data):
    stage = data["stage"]
    require(stage == next_stage(history))
    parent = None
    if stage == "candidate":
        original = next(a for a in history if a["status"] == "completed")
        _, files, _ = verified(db, original)
        require(json.loads(files[REPORT])["public_control"]["original_witness"] is True)
        parent = original["id"]
    values = dict(id=str(uuid4()), study=root["id"], parent=parent, stage=stage,
                  workspace=launch["workspace_id"], generation=launch["generation"],
                  head=launch["app_head"], release=fifo_execution.release_id(),
                  expires=launch["expires_at"], key=data["request_key"])
    db.execute(text("""INSERT INTO vivado_grants(request_key,workspace_id,generation,app_head,release,stage,expires_at)
                       VALUES(:key,:workspace,:generation,:head,:release,:stage,to_timestamp(:expires))"""), values)
    db.execute(text("""INSERT INTO vivado_attempts(id,study_id,parent_id,stage,request_key,workspace_id,generation)
                       VALUES(:id,:study,:parent,:stage,:key,:workspace,:generation)"""), values)
    return values["id"]


def mutate(db, launch, study_id, action, data, ready):
    root = study(db, launch["source_workspace"], lock=True)
    require(root["id"] == study_id and launch["compute"] and not launch["restored"]
            and data["workspace_id"] == launch["workspace_id"] == root["workspace_id"])
    fingerprint = digest(encoded([study_id, action, data]))
    previous = lookup(db, data["request_key"])
    if previous:
        require(previous[0]["request_sha256"] == fingerprint)
        return previous[0]["attempt_id"]
    history = attempts(db)
    latest = history[-1] if history else None
    ident = latest and latest["id"]
    require(data["expected_version"] == root["version"] and data["attempt_id"] == ident)
    if action == "approve":
        require(ready())
        ident = approve(db, root, launch, history, data)
    elif action == "cancel":
        require(latest and latest["status"] in ("queued", "running")
                and latest["generation"] == launch["generation"])
        action = "cancelled" if latest["status"] == "queued" else "cancelling"
        db.execute(text("""UPDATE vivado_attempts SET status=:status,
                           finished_at=CASE WHEN :status='cancelled' THEN clock_timestamp() END
                           WHERE id=:id"""), dict(status=action, id=ident))
    else:
        require(action in ("decision", "verify") and latest and latest["status"] == "completed")
        raw, _, _ = verified(db, latest)
        if action == "decision":
            require(latest["stage"] == "candidate" and not decision_for(db, ident))
            decision = {k: data[k] for k in ("outcome", "reason")}
            db.execute(text("INSERT INTO vivado_decisions(attempt_id,outcome,reason) VALUES(:id,:outcome,:reason)"),
                       dict(id=ident, **decision))
            publish(db, latest, raw, decision)
    version = record(db, ident, action)
    db.execute(text("""INSERT INTO vivado_requests(request_key,version,attempt_id,action,request_sha256)
                       VALUES(:key,:version,:id,:action,:digest)"""),
               dict(key=data["request_key"], version=version, id=ident, action=action, digest=fingerprint))
    return ident
