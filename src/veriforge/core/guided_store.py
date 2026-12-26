"""Query definitions for Guided's isolated schema. Never register on Alembic's Base."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import time

from sqlalchemy import BigInteger, Column, Integer, JSON, MetaData, String, Table, func, select, text

from veriforge.rtl.runner import encoded, strict_json
from . import fifo_runtime, service
from .database import identifier

metadata = MetaData()
slot = Table("guided_slot", metadata, Column("id", Integer, primary_key=True),
             Column("version", Integer), Column("mode", String))


def _table(name, *fields):
    return Table("guided_" + name, metadata, Column("id", String, primary_key=True),
                 Column("created_at", BigInteger, nullable=False),
                 *(Column(field, String) if isinstance(field, str) else field for field in fields))


investigations = _table("investigations", "project_id", "question", "workspace_id", "generation",
                        "release_id", "app_release", "mode", Column("expires_at", BigInteger))
calls = _table("calls", "investigation_id", Column("round", Integer), "generation",
               Column("state", String, server_default="pending"), "sha256", Column("preview", JSON),
               "feedback_id", "feedback_sha256", Column("expires_at", BigInteger), "owner_hash",
               Column("invoked_at", BigInteger), Column("invocation", Integer), Column("receipt", JSON),
               "reason", Column("usage", JSON), Column("identity", JSON), "response_sha256")
proposals = _table("proposals", "investigation_id", Column("round", Integer), "origin", "call_id",
                   "parent_id", Column("seed", BigInteger), Column("operations", JSON),
                   Column("occupancy", JSON), "plan_sha256", "stimulus_sha256")
runs = _table("runs", "investigation_id", "proposal_id", "kind", "campaign_id", "attempt_id")
feedback = _table("feedback", "investigation_id", "attempt_id", "sha256", Column("data", JSON),
                  Column("proof", JSON))
events = _table("events", "investigation_id", Column("revision", Integer), "kind", "object_id",
                Column("request_key", String, unique=True), "request_hash")

# Only the private sender principal can select the receipt and proof of ownership.
PUBLIC_CALL = tuple(c for c in calls.c if c.name not in {"owner_hash", "receipt"})
PENDING = ("pending", "claimed", "invoked")
AUTHORITY = Path("/authority")


def now():
    return int(time.time())


def clock(session):
    if session.get_bind().dialect.name == "postgresql":
        return session.scalar(text("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint"))
    return now()


def app_release():
    value = os.getenv("VF_GUIDED_APP", "")
    if not re.fullmatch("[a-f0-9]{40}", value):
        raise RuntimeError("Missing Guided application pin")
    return value


def fence(session, *, sealing=False):
    """Serialize all slot decisions before investigation, call and campaign access."""
    if session.get_bind().dialect.name == "postgresql":
        if not sealing:
            session.execute(text("SELECT pg_advisory_xact_lock_shared(50505)"))
        session.execute(text("SELECT pg_advisory_xact_lock(80808)"))
    else:
        session.execute(text("BEGIN IMMEDIATE"))
    if not sealing and fifo_runtime.CONTROL.with_name("drain").exists():
        raise service.Conflict("The workspace is draining.")


def mode(session):
    actual = session.scalar(select(slot.c.mode).where(slot.c.id == 1, slot.c.version == 1))
    if actual not in ("live", "rehearsal") or actual != os.environ.get("VF_GUIDED_MODE"):
        raise RuntimeError("Wrong Guided workspace mode")
    return actual


def current_state(call, inv, launch, at):
    """Project expired authority in History without writing to the restored database."""
    state = call["state"]
    if state not in PENDING:
        return state
    same = (launch["compute"] and inv["workspace_id"] == launch["workspace_id"]
            and inv["app_release"] == app_release() and call["generation"] == launch["generation"]
            and inv["release_id"] == os.environ["VF_FIFO_RELEASE"])
    eligible = (same and inv["created_at"] <= call["created_at"] <= at
                and call["expires_at"] <= min(inv["expires_at"], launch["expires_at"], call["created_at"] + 300)
                and at < min(launch["expires_at"], inv["expires_at"]))
    if state == "invoked":
        if not eligible or not call["created_at"] <= call["invoked_at"] <= at < call["invoked_at"] + 100:
            return "unknown"
    elif not eligible or at >= call["expires_at"]:
        return "expired"
    return state


def expire(session, launch):
    """Persist stale operations under the slot fence, never silently freeing a possible send."""
    at = clock(session)
    rows = session.execute(select(*PUBLIC_CALL).where(calls.c.state.in_(PENDING))).mappings().all()
    for call in rows:
        inv = get(session, investigations, call["investigation_id"])
        if current_state(call, inv, launch, at) != call["state"]:
            state = revoke(session, call, expired=True)
            record(session, inv["id"], state, call["id"])


def _record(name):
    path = AUTHORITY / name
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= 4096:
        raise ValueError("Unverified host reservation")
    with path.open("rb") as stream:
        raw = stream.read(4097)
    data = strict_json(raw)
    if len(raw) != info.st_size or type(data) is not dict:
        raise ValueError("Incomplete host reservation")
    return data


def _aligned(invoked, launch):
    """Match the host ledger exactly. Never return any of its contents over HTTP."""
    if not AUTHORITY.is_dir() or AUTHORITY.is_symlink():
        return False
    acknowledged = _record("accepted.json")
    for number in (1, 2):
        item = invoked.get(number)
        external = _record(f"{number}.json")
        if not item:
            if external is not None or (number == 1 and acknowledged is not None):
                return False
            continue
        call, inv = item
        expected = dict(workspace=launch["workspace_id"], release=app_release(),
                        generation=call["generation"], investigation=inv["id"], call=call["id"],
                        round=number, sha256=call["sha256"])
        if (inv["workspace_id"] != expected["workspace"] or inv["app_release"] != expected["release"]
                or inv["release_id"] != os.environ["VF_FIFO_RELEASE"]
                or encoded(external) != encoded(expected)):
            return False
        if number == 1 and (call["state"] == "accepted" or acknowledged is not None):
            if call["state"] != "accepted" or encoded(acknowledged) != encoded(expected):
                return False
    return True


def status(session):
    profile = mode(session)
    launch, at = fifo_runtime.current(), clock(session)
    rows = session.execute(select(*PUBLIC_CALL).where(
        calls.c.invocation.is_not(None) | calls.c.state.in_(PENDING))).mappings().all()
    invoked, pending, held = {}, 0, False
    for call in rows:
        inv = get(session, investigations, call["investigation_id"])
        state = current_state(call, inv, launch, at)
        if call["invocation"] is None:
            pending += int(state in ("pending", "claimed"))
            continue
        invoked[call["invocation"]] = call, inv
        usage = call["usage"]
        if state != "invoked":
            held |= state == "unknown" or not usage or not usage.get("known") or usage.get("overrun", False)
    if profile == "live":
        try:
            held |= not _aligned(invoked, launch)
        except (OSError, ValueError):
            held = True
    return {"mode": profile, "remaining": 0 if held else max(0, 2 - len(invoked) - pending), "held": bool(held)}


def get(session, table, key, investigation_id=None):
    if type(key) is not str or not 1 <= len(key) <= 128:
        raise ValueError("Invalid selection")
    query = select(*PUBLIC_CALL) if table is calls else select(table)
    if investigation_id is not None:
        query = query.where(table.c.investigation_id == investigation_id)
    row = session.execute(query.where(table.c.id == key)).mappings().one_or_none()
    if row is None:
        raise service.NotFound(key)
    return dict(row)


def children(session, table, key):
    query = select(*PUBLIC_CALL) if table is calls else select(table)
    query = query.where(table.c.investigation_id == key)
    order = table.c.revision if table is events else table.c.created_at
    return [dict(r) for r in session.execute(query.order_by(order, table.c.id)).mappings()]


def revision(session, key):
    return session.scalar(select(func.max(events.c.revision)).where(events.c.investigation_id == key)) or 0


def add(session, table, **fields):
    row = {"id": identifier(), "created_at": clock(session), **fields}
    session.execute(table.insert().values(**row))
    return row


def record(session, investigation_id, kind, object_id, *, key=None, request_hash=None):
    return add(session, events, investigation_id=investigation_id, kind=kind, object_id=object_id,
               revision=revision(session, investigation_id) + 1, request_key=key, request_hash=request_hash)


def revoke(session, call, *, expired=False):
    if call["state"] not in PENDING:
        raise service.Conflict("The request is already settled.")
    state = "unknown" if call["state"] == "invoked" else "expired" if expired else "cancelled"
    session.execute(calls.update().where(calls.c.id == call["id"]).values(state=state))
    return state
