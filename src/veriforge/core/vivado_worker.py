"""Spend a single rehearsal grant. No retries or time-based lease takeover."""
from __future__ import annotations

import json
import threading
import time
from uuid import uuid4

from sqlalchemy import text

from . import fifo_execution, vivado_runtime, vivado_store as store
from .vivado_store import one, require


def _locked(db, launch):
    root = store.study(db, launch["workspace_id"], lock=True)
    require(launch["compute"] and vivado_runtime.current() == launch)
    return root


def _bound(db, launch, ticket, *, claimed=False):
    root = _locked(db, launch)
    row = one(db, """SELECT a.*,g.app_head,g.release,g.expires_at>clock_timestamp() AS granted,
                       r.version, r.request_sha256,
                       (SELECT e.attempt_id FROM vivado_events e WHERE e.action='approve'
                        AND e.seq<r.version ORDER BY e.seq DESC LIMIT 1) AS previous_id,
                       a.created_at > clock_timestamp()-interval '120 seconds' AS fresh,
                       a.heartbeat_at > clock_timestamp()-interval '30 seconds' AS observed,
                       a.started_at > clock_timestamp()-interval '120 seconds' AS within_budget
                       FROM vivado_attempts a JOIN vivado_grants g USING(request_key)
                       JOIN vivado_requests r ON r.request_key=a.request_key AND r.attempt_id=a.id
                       AND r.action='approve' WHERE a.id=:id""", id=ticket["id"])
    request = dict(workspace_id=launch["workspace_id"], stage=row["stage"], attempt_id=row["previous_id"],
                   request_key=row["request_key"], expected_version=row["version"] - 1)
    require(row["request_sha256"] == store.digest(store.encoded([root["id"], "approve", request]))
            and row["granted"] and row["generation"] == launch["generation"]
            and row["study_id"] == root["id"] and row["workspace_id"] == launch["workspace_id"]
            and row["app_head"] == launch["app_head"] and row["release"] == fifo_execution.release_id()
            and row["job_id"] == ticket["job_id"])
    if claimed:
        require(row["observed"] and row["status"] in ("running", "cancelling") and row["lease"] == ticket["lease"]
                and row["within_budget"] and time.monotonic() < ticket["until"])
    else:
        require(row["status"] == "queued" and row["lease"] is None and row["fresh"])
    return row


def expire_queued(db, launch):
    """A reservation does not restart the queue deadline or permit a second send."""
    root = _locked(db, launch)
    expired = store.rows(db, """SELECT id FROM vivado_attempts
                               WHERE study_id=:study AND generation=:generation AND status='queued'
                               AND created_at <= clock_timestamp()-interval '120 seconds' FOR UPDATE""",
                         study=root["id"], generation=launch["generation"])
    for row in expired:
        store.finish(db, row["id"], "held")


def reserve(db, launch):
    _locked(db, launch)
    pending = store.rows(db, """SELECT id,created_at > clock_timestamp()-interval '120 seconds' AS fresh
                               FROM vivado_attempts WHERE status='queued' AND job_id IS NULL
                               AND generation=:generation""", generation=launch["generation"])
    if not pending:
        return None
    ident = pending[0]["id"]
    if not pending[0]["fresh"]:
        store.finish(db, ident, "held")
        return None
    ticket = dict(id=ident, job_id=None)
    _bound(db, launch, ticket)
    ticket["job_id"] = str(uuid4())
    db.execute(text("UPDATE vivado_attempts SET job_id=:job_id WHERE id=:id"), ticket)
    store.record(db, ident, "reserve")
    return ticket


def hold(sessions, launch, ticket):
    """Fence an uncertain send or a failed check without rewriting settled results."""
    with sessions.begin() as db:
        store.study(db, launch["workspace_id"], lock=True)
        row = one(db, "SELECT * FROM vivado_attempts WHERE id=:id", id=ticket["id"])
        if (row["job_id"] == ticket["job_id"] and row["generation"] == launch["generation"]
                and row["lease"] == ticket.get("lease") and row["status"] in store.BUSY):
            store.finish(db, row["id"], "held")


def _observe(sessions, launch, ticket, stop, interrupted):
    while not stop.wait(2):
        try:
            with sessions.begin() as db:
                row = _bound(db, launch, ticket, claimed=True)
                if row["status"] == "cancelling":
                    # Retain the lease until the simulator acknowledges settlement.
                    interrupted.set()
                db.execute(text("UPDATE vivado_attempts SET heartbeat_at=clock_timestamp() WHERE id=:id"),
                           dict(id=row["id"]))
        except Exception:
            interrupted.set()
            return


def _checkpoint(db, launch, ticket, interrupted):
    row = _bound(db, launch, ticket, claimed=True)
    if row["status"] == "cancelling":
        store.finish(db, row["id"], "cancelled")
        return None
    require(not interrupted.is_set())
    return row


def execute(sessions, launch, ticket):
    from veriforge.vivado.rehearsal import stage
    from .vivado_transport import simulate

    ident = ticket["id"]
    lease = str(uuid4())
    with sessions.begin() as db:
        row = _bound(db, launch, ticket)
        raw = {}
        if row["parent_id"]:
            parent = one(db, "SELECT * FROM vivado_attempts WHERE id=:id", id=row["parent_id"])
            raw, files, _ = store.verified(db, parent)
            require(parent["stage"] == "original" and
                    json.loads(files[store.REPORT])["public_control"]["original_witness"] is True)
        db.execute(text("""UPDATE vivado_attempts SET status='running',lease=:lease,
                           started_at=clock_timestamp(),heartbeat_at=clock_timestamp() WHERE id=:id"""),
                   dict(id=ident, lease=lease))
        store.record(db, ident, "running")
    ticket.update(lease=lease, until=time.monotonic() + 120)
    stop, interrupted = threading.Event(), threading.Event()
    observer = threading.Thread(target=_observe, args=(sessions, launch, ticket, stop, interrupted), daemon=True)
    observer.start()
    try:
        with sessions.begin() as db:
            if not _checkpoint(db, launch, ticket, interrupted):
                return False
        functional = simulate(row["stage"])
        with sessions.begin() as db:
            if not _checkpoint(db, launch, ticket, interrupted):
                return False
            store.record(db, ident, "simulated")
        suffix = {"original": "-O", "candidate": "-K"}[row["stage"]]
        for prefix in ("F", "S", "R"):
            group = stage(prefix + suffix, functional if prefix == "F" else None)
            require(not raw.keys() & group.keys())
            raw.update(group)
    finally:
        stop.set()
        observer.join(5)
    require(not observer.is_alive())
    with sessions.begin() as db:
        if not _checkpoint(db, launch, ticket, interrupted):
            return False
        store.publish(db, row, raw)
        _bound(db, launch, ticket, claimed=True)
        store.finish(db, ident, "completed")
    return True
