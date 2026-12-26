"""Query definitions for Guided's isolated schema. Never register on Alembic's Base."""
from __future__ import annotations

import os
import time

from sqlalchemy import BigInteger, Column, Integer, JSON, MetaData, String, Table, func, select, text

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
                        "release_id", "mode", Column("expires_at", BigInteger))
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


def now():
    return int(time.time())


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


def status(session):
    rows = session.execute(select(calls.c.state, calls.c.invocation, calls.c.usage))
    used = 0
    held = False
    for state, invocation, usage in rows:
        used += int(invocation is not None or state in ("pending", "claimed"))
        if invocation is not None and state != "invoked":
            held |= state == "unknown" or not usage or not usage.get("known") or usage.get("overrun", False)
    return {"mode": mode(session), "remaining": max(0, 2 - used), "held": bool(held)}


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
    row = {"id": identifier(), "created_at": now(), **fields}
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
