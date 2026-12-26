"""Private, transaction-per-message stdin/stdout protocol. No network, key or browser interface."""
from __future__ import annotations

import json
import secrets
import sys

from sqlalchemy import select

from veriforge.planner import flash, guided_context
from veriforge.rtl.runner import digest, encoded, strict_json

from . import database, fifo_execution as fifo, fifo_runtime, guided, guided_store as db, service


def seal():
    """Called as the maintenance principal after removing login and stopping all writers."""
    with database.session_factory(database.make_engine()).begin() as session:
        db.fence(session, sealing=True)
        rows = session.execute(select(db.calls).where(db.calls.c.state.in_(db.PENDING))).mappings().all()
        for call in rows:
            state = db.revoke(session, call, expired=db.clock(session) >= call["expires_at"])
            db.record(session, call["investigation_id"], state, call["id"])
        return len(rows)


def _check(test):
    if not test:
        raise ValueError("Private operation refused")


def _summary(call):
    return dict(id=call["id"], investigation_id=call["investigation_id"], round=call["round"],
                sha256=call["sha256"], body=call["preview"]["payload"], expires_at=call["expires_at"])


def _set(session, call, state, **values):
    updated = session.execute(db.calls.update().where(db.calls.c.id == call["id"],
                              db.calls.c.state == call["state"]).values(state=state, **values))
    _check(updated.rowcount == 1)
    db.record(session, call["investigation_id"], state, call["id"])
    return {"ok": True, "state": state}


def _validate(session, inv, call, root):
    preview = guided.render(session, inv, call["round"], call["feedback_id"], call["feedback_sha256"], root=root)
    _check(encoded(preview) == encoded(call["preview"]) and call["sha256"] == preview["sha256"])
    guided_context.validate_body(preview["payload"], call["sha256"], call["round"], live=inv["mode"] == "live")


def _eligible(session, inv, call):
    return db.current_state(call, inv, fifo_runtime.current(), db.clock(session)) == "invoked"


def _complete(session, inv, call, receipt, root):
    _check(call["invoked_at"] is not None and isinstance(receipt, dict)
           and receipt.get("mode") == inv["mode"] and receipt.get("request_sha256") == call["sha256"])
    if call["receipt"] is not None:
        _check(encoded(call["receipt"]) == encoded(receipt))
        return {"ok": True, "state": call["state"]}
    _check(call["state"] in ("invoked", "unknown"))
    if inv["mode"] == "rehearsal":
        _check(encoded(receipt) == encoded(flash.rehearsal_receipt(call["preview"]["payload"])))
    previous = None
    if call["round"] == 2:
        previous = db.get(session, db.feedback, call["feedback_id"], inv["id"])["data"]["operations"]
    decoded = flash.decode(receipt, previous)
    state, reason = decoded["status"], decoded["reason"]
    try:
        _validate(session, inv, call, root)
    except (ValueError, service.Conflict, service.NotFound):
        state, reason = "unknown", "binding_changed"
    if not _eligible(session, inv, call):
        state, reason = "unknown", "late_receipt"
    if state in ("accepted", "stop", "repeated"):
        response_id = decoded["identity"]["id"]
        previous_ids = session.scalars(select(db.calls.c.identity).where(db.calls.c.id != call["id"]))
        if any(identity and identity.get("id") == response_id for identity in previous_ids):
            state, reason = "rejected", "duplicate_response"
    result = _set(session, call, state, receipt=receipt, reason=reason, identity=decoded["identity"],
                  usage=decoded["usage"], response_sha256=receipt["sha256"])
    if state in ("accepted", "repeated"):
        proposal = guided.propose(session, inv, decoded["proposal"], call=call)
        db.record(session, inv["id"], "model", proposal["id"])
    return result


def process(session, request, *, root=None):
    """Return only after the caller commits. A lost invocation acknowledgement is never replayed."""
    action = request["action"]
    expected = {"action", "workspace_id", "generation", "release", "app_release", "mode"}
    _check(action in ("pending", "claim", "invoke", "active", "abort", "complete", "recover"))
    if action != "pending":
        expected.update(("call_id", "sha256"))
    if action not in ("pending", "claim"):
        expected.add("token")
    if action in ("complete", "recover"):
        expected.add("receipt")
    if action == "recover":
        expected.add("original_generation")
    _check(request.keys() == expected and all(type(request[k]) is str for k in expected - {"receipt"}))
    db.fence(session)
    launch = fifo_runtime.current()
    _check(fifo.active(launch) and request["mode"] == db.mode(session)
           and request["release"] == fifo.release_id() and request["generation"] == launch["generation"]
           and request["app_release"] == db.app_release() and db.clock(session) < launch["expires_at"]
           and request["workspace_id"] == launch["workspace_id"])
    if action == "pending":
        db.expire(session, launch)
        query = select(db.calls).where(db.calls.c.state == "pending")
    else:
        query = select(db.calls).where(db.calls.c.id == request["call_id"],
                                       db.calls.c.sha256 == request["sha256"])
    call = session.execute(query).mappings().one_or_none()
    if action == "pending" and call is None:
        return {"ok": True, "call": None}
    _check(call is not None and call["generation"] == request.get("original_generation", launch["generation"]))
    inv = db.get(session, db.investigations, call["investigation_id"])
    _check(inv["workspace_id"] == launch["workspace_id"] and inv["release_id"] == request["release"]
           and inv["mode"] == request["mode"] and inv["app_release"] == request["app_release"])
    if "token" in expected:
        _check(call["owner_hash"] and secrets.compare_digest(call["owner_hash"], digest(request["token"].encode())))
    if action == "active":
        active = (_eligible(session, inv, call) and db.clock(session) < call["expires_at"]
                  and not db.status(session)["held"])
        return {"ok": True, "active": active}
    if action == "abort":
        _check(call["state"] in ("claimed", "invoked"))
        return _set(session, call, "unknown" if call["state"] == "invoked" else "cancelled")
    if action in ("complete", "recover"):
        return _complete(session, inv, call, request["receipt"], root)
    _check(call["state"] == ("claimed" if action == "invoke" else "pending"))
    _validate(session, inv, call, root)
    # The launcher creates the external reservation between claim and invoke.
    # A live claim cannot use a slot reserved by an earlier sender or another workspace.
    if action != "invoke":
        _check(not db.status(session)["held"])
    _check(fifo.active(launch))
    at = db.clock(session)
    if db.current_state(call, inv, launch, at) != call["state"]:
        _set(session, call, "expired")
        return {"ok": True, "call": None} if action == "pending" else {"ok": False, "error": "expired"}
    if action == "pending":
        return {"ok": True, "call": _summary(call)}
    if action == "claim":
        token = secrets.token_urlsafe(32)
        response = _set(session, call, "claimed", owner_hash=digest(token.encode()))
        return {**response, "call": _summary(call), "token": token}
    previous = list(session.scalars(select(db.calls.c.invocation).where(db.calls.c.invocation.is_not(None))))
    _check(len(previous) + 1 == call["round"])
    return _set(session, call, "invoked", invoked_at=at, invocation=call["round"])


def main():
    try:
        channel = sys.argv[1:] == ["--channel"]
        _check(channel or not sys.argv[1:])
        url = "postgresql+psycopg://vf_api@/veriforge?host=/socket"
        _check(database.database_url() == url)
        engine = database.make_engine(url.replace("vf_api@", "vf_guided@"))
        sessions = database.session_factory(engine)
        if channel:
            # Linux container only. Also bound a detached owner if its client dies.
            import signal
            signal.alarm(390)
        while True:
            if channel:
                raw = sys.stdin.buffer.readline(400035)
                if not raw:
                    return
                _check(raw.endswith(b"\n"))
                nonce, _, raw = raw[:-1].partition(b" ")
                _check(len(nonce) == 32 and all(c in b"0123456789abcdef" for c in nonce))
            else:
                raw = sys.stdin.buffer.read(400001)
            _check(len(raw) <= 400000)
            request = strict_json(raw)
            # No open transaction during user input or a provider exchange.
            with sessions.begin() as session:
                result = process(session, request)
                _check(fifo_runtime.enabled())
            prefix = nonce.decode("ascii") + " " if channel else ""
            print(prefix + json.dumps(result, allow_nan=False, separators=(",", ":")), flush=True)
            if not channel or result.get("ok") is not True:
                return
    except Exception:
        print('{"ok":false,"error":"refused"}', flush=True)


if __name__ == "__main__":
    main()
