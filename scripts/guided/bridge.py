"""One foreground Guided FIFO grant. The provider secret never enters Docker.

The controller holds the workspace lock through completion. The two create-only
host reservations are shared across all live workspaces and survive a restore.
They are intentionally consumed on an ambiguous invocation. A new budget
requires a separate versioned authorization, never deleting a reservation.
"""
import json
import os
import sys
import time
from pathlib import Path

from daily.support import Hold, digest, exclusive, local_path, read, require
from execution.profile import GUIDED
from .channel import OwnerChannel

SOURCES = ("scripts/guided/owner.py", "scripts/guided/__init__.py", "scripts/guided/bridge.py",
           "scripts/guided/privacy.py", "scripts/guided/channel.py",
           "src/veriforge/planner/flash.py", "src/veriforge/planner/guided_context.py",
           "src/veriforge/planner/usage.py")
ROOT = Path(__file__).resolve().parents[2]


def sender_pins(base):
    pins = {}
    for name in SOURCES:
        source = base / name
        require(source.is_file() and not source.is_symlink() and source.stat().st_nlink == 1
                and source.resolve() == source.absolute(), "Use the installed Guided sender sources.")
        pins[name] = digest(source.read_bytes())
    return pins


def _load(release):
    require(sys.flags.isolated and sys.dont_write_bytecode, "Use VerifForge-Next.cmd to review a request.")
    require(sender_pins(ROOT) == release["sender"], "Sender differs from this release. No request sent.")
    # Load the reviewed local source directly, never an adjacent bytecode cache.
    file = ROOT / SOURCES[0]
    raw = file.read_bytes()
    require(digest(raw) == release["sender"][SOURCES[0]], "Sender file changed.")
    namespace = {"__file__": str(file), "__name__": "guided.owner"}
    exec(compile(raw, str(file), "exec"), namespace)
    return namespace["send"]


def _reserve(directory, record):
    """An interruption before fsync can only fail closed. No overwrite or resubmit."""
    directory.mkdir(parents=True, exist_ok=True)
    first = directory / "1.json"
    second = directory / "2.json"
    require(not second.exists(), "The two-request budget is already reserved.")
    if record["round"] == 2:
        prior = read(first)
        require(prior.get("round") == 1 and prior["call"] != record["call"]
                and all(prior[k] == record[k] for k in ("workspace", "investigation", "release"))
                and read(directory / "accepted.json") == prior,
                "Follow-up requires an acknowledged first response for this investigation.")
        target = second
    else:
        require(record["round"] == 1 and not first.exists(),
                "First request already reserved. Check history. Do not retry.")
        target = first
    _create(target, record)


def _create(path, record):
    with path.open("xb") as stream:
        stream.write(json.dumps(record, sort_keys=True).encode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())


_FINAL = {"accepted", "stop", "repeated", "unknown", "rejected"}


def _reply(action, raw):
    def unique(items):
        data = dict(items)
        require(len(data) == len(items), "Duplicate private reply fields.")
        return data

    response = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(response, dict) and response.get("ok") is True,
            "Grant held or expired. Refresh the investigation.")
    fields = {"pending": {"call"}, "claim": {"call", "token", "state"}, "active": {"active"}}
    states = {"claim": {"claimed"}, "invoke": {"invoked"}, "abort": {"unknown", "cancelled"},
              "complete": _FINAL, "recover": _FINAL}
    require(set(response) == {"ok"} | fields.get(action, {"state"})
            and (action not in states or response["state"] in states[action])
            and (action != "active" or type(response["active"]) is bool), "Unexpected grant response.")
    return response


def process(ws, machine=False):
    mode = ws.state.get("mode")
    require(ws.profile == GUIDED and mode in ("rehearsal", "live") and ws.state.get("compute")
            and not ws.state["snapshot"], "Enable execution in the original Guided workspace.")
    live = mode == "live"
    require(not live or (not machine and sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()),
            "A private interactive console is required. Do not pass a key on the command line.")
    ws.verify_install(True)
    api = ws.service("api")
    require(api and api["State"]["Running"], "Guided API unavailable.")
    ws.probe()
    send = _load(ws.release)
    current = read(ws.control / "session.json")
    require(current["workspace_id"] == ws.owner and current["generation"] == ws.state["generation"]
            and current["compute"] and current["expires_at"] > time.time(), "Expired Guided session.")
    context = dict(mode=mode, workspace_id=ws.owner, generation=current["generation"], app_release=ws.release["head"],
                   release=ws.release["simulator"])

    def private(action, **fields):
        wire = json.dumps(dict(context, action=action, **fields), allow_nan=False).encode()
        require(len(wire) <= 384 * 1024, "Owner receipt exceeds the transfer bound.")
        raw = channel.exchange(wire, timeout=12 if action == "active" else 60)
        require(len(raw) < 32768, "Invalid grant response.")
        return _reply(action, raw)

    with exclusive(GUIDED.storage / "Locks" / "foreground", wait=0), OwnerChannel(api["Id"]) as channel:
        # Spool only a bounded, filtered response and the *spent* owner token.
        # This folder is never mounted into a job, included in an export or
        # considered an authorization. Recovery always precedes a new request.
        from .privacy import private_storage
        spool = local_path(ws.record.parent / ws.owner / "custody")
        spool.mkdir(exist_ok=True)
        ledger = local_path(ws.authority)
        private_storage(spool, ledger)
        pending = spool / "unsettled.json"
        if pending.exists():
            private_storage(pending)
            saved = read(pending)
            record = saved["record"]
            require(record["workspace"] == ws.owner and record["release"] == ws.release["head"]
                    and saved["binding"]["sha256"] == record["sha256"]
                    and saved["binding"]["call_id"] == record["call"], "Wrong release for receipt recovery.")
            result = private("recover", **saved["binding"], receipt=saved["receipt"],
                             original_generation=record["generation"])
            return _finish(pending, ledger, record, mode, result, recovered=True)
        call = private("pending")["call"]
        if not call:
            return {"state": "No request awaiting approval"}
        body = call["body"].encode("utf-8")
        require(0 < len(body) <= 7168 and digest(body) == call["sha256"] and call["round"] in (1, 2)
                and all(ch.isprintable() for ch in call["body"]), "Request preview is invalid.")
        if live:
            print("\nDeepSeek Flash   |   https://api.deepseek.com/chat/completions")
            print("One request, zero retries. Local peak reservation USD 0.0043008.")
            print("Provider billing can differ. External processing and caching apply.")
            print("Round", call["round"], "  Request", call["id"], "  UTF-8 bytes", len(body))
            print(call["body"])
            print("SHA-256", call["sha256"])
            print("Leave at least 100 seconds on the grant for final checks and delivery.")
            print("Confirm the question contains no confidential or identifying data.")
            if input("Compare with the browser. Type SEND to approve this request only: ") != "SEND":
                return {"state": "No submission. Cancel in the browser or allow the grant to expire."}

        binding = dict(call_id=call["id"], sha256=call["sha256"])
        record = dict(workspace=ws.owner, release=ws.release["head"], generation=current["generation"],
                      investigation=call["investigation_id"], call=call["id"], round=call["round"],
                      sha256=call["sha256"])
        claimed = private("claim", **binding)
        require(claimed["call"] == call, "Request changed. Stop and review.")
        binding["token"] = claimed["token"]
        started = False

        def authorize():
            nonlocal started
            require(not started and time.time() + (100 if live else 0) < min(call["expires_at"], current["expires_at"]),
                    "The one-use grant expired or was consumed.")
            require(sender_pins(ROOT) == ws.release["sender"], "Sender changed since preview.")
            started = True
            if live:
                _reserve(ledger, record)
            private("invoke", **binding)
            return True

        def cancelled():
            return (private("active", **binding).get("active") is not True
                    or time.time() >= min(call["expires_at"], current["expires_at"]))

        try:
            receipt = send(call["body"], call["sha256"], call["round"], authorize, mode, cancelled=cancelled)
            require(started, "Submission was not authorized.")
            _create(pending, {"record": record, "binding": binding, "receipt": receipt})
            result = private("complete", **binding, receipt=receipt)
        except (Exception, KeyboardInterrupt):
            if pending.exists():
                raise Hold("Receipt pending. Choose M again to settle locally without sending.") from None
            try:
                private("abort", **binding)
            except Exception:
                pass  # A lost acknowledgement never triggers a new provider request.
            if started:
                raise Hold("Submission uncertain. Stop, reconcile and check history. Never resend.") from None
            raise Hold("No submission. Check the private prompt and current approval.") from None
        return _finish(pending, ledger, record, mode, result)


def _finish(pending, ledger, record, mode, result, *, recovered=False):
    require(result.get("state") in _FINAL, "Invalid receipt acknowledgement.")
    if mode == "live" and record["round"] == 1 and result["state"] == "accepted":
        require(read(ledger / "1.json") == record, "Check the original request reservation.")
        marker = ledger / "accepted.json"
        if marker.exists():
            require(read(marker) == record, "First acknowledgement differs from reservation.")
        else:
            _create(marker, record)
    pending.unlink()
    settled = {"state": result["state"], "round": record["round"], "mode": mode,
               "request_sha256": record["sha256"]}
    if recovered:
        settled["receipt_recovered"] = True
    return settled
