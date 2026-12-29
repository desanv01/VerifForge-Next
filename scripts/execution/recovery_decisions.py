"""One authorized local decision per operation. Never redeliver an uncertain command."""
import concurrent.futures
import json
import time

from daily.runtime import OWNER, inspection
from daily.support import Hold, cli, digest, engine, local_path, read, require
from . import recovery_observer as observer
from .recovery_custody import evidence_inventory, fence, quarantine
from .runtime import ROLES


def host(ws, action="inspect", **fields):
    require(action in {"inspect", "arm", "intent", "interrupt", "reconcile", "quarantine", "authorize", "seal"},
            "Invalid decision.")
    require(not ws.state.get("snapshot") or action == "inspect", "Restored studies are read-only.")
    observer.identity(ws, "db")
    message = dict(workspace_id=ws.state["source_workspace"], **fields)
    cmd = ["run", "-i", "--rm", "--pull", "never", "--name", ws.prefix + "-decision",
           "--label", OWNER + "=" + ws.owner, "--user", "70:70", "--network", "none",
           "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--memory", "640m", "--pids-limit", "96", "--cpus", "2",
           "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777",
           *ws._mount("socket", False), *ws._mount("artifacts", False),
           "-e", "VERIFORGE_DATABASE_URL=postgresql+psycopg://postgres@/veriforge?host=/socket",
           "-e", "VF_FIFO_RELEASE=" + ws.release["simulator"],
           "--entrypoint", "/opt/app-venv/bin/python", ws.release["image"],
           "-m", "veriforge.core.recovery_store", action]
    result = json.loads(cli(*cmd, data=json.dumps(message).encode(), limit=30,
                            step="Recovery " + action + ". If uncertain, inspect first"))
    require(result["workspace_id"] == ws.state["source_workspace"] and result["mode"] == ws.state["mode"],
            "Response identity differs.")
    return result


def receipt(ws, name, body):
    """Create by exclusive open. A torn or ambiguous intent must hold, never overwrite."""
    import os
    path = local_path(ws.root / "Receipts" / (name + ".json"))
    raw = json.dumps(dict(owner=ws.owner, head=ws.release["head"], operation=name, at=time.time(),
                          body=body), allow_nan=False, sort_keys=True).encode()
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(path.read_bytes() == raw, "Recovery receipt readback failed.")
    return digest(raw)


def change(ws, case, action, pin, *, ttl=None, **fields):
    return host(ws, action, case_id=case["id"], version=case["version"],
                generation=ws.state["generation"] if action == "authorize" else case["generation"],
                receipt_sha256=pin, expires_at=ttl or int(time.time()) + 290, **fields)


def binding(ws, case, stage):
    original = case["original"]
    target = dict(stage=stage, workspace=ws.owner, case=case["id"], version=case["version"],
                  generation=ws.state["generation"], application=ws.release["head"],
                  attempt=original["id"], lease_sha256=original["lease_sha256"],
                  receipt=case["receipt_sha256"], cluster=ws.state["cluster"])
    if stage == "F1":
        worker = observer.identity(ws, "worker")
        target.update(worker=worker["Id"], start=worker["State"]["StartedAt"],
                      pid=worker["State"]["Pid"], image=worker["Image"])
    return target


def decision(ws, case, stage, preview=False):
    require(not ws.state["snapshot"] and ws.state["mode"] == "drill", "A fresh drill is required.")
    require(case["state"] == {"F1": "held", "R1": "interrupted", "R2": "reconciled"}[stage],
            "Decision unavailable in this state.")
    target = binding(ws, case, stage)
    code = stage + "-" + digest(json.dumps(target, sort_keys=True).encode())[:16]
    if preview:
        return dict(target=target, confirmation=code)
    allowed = {"F1": "Release only this attempt. One worker SIGKILL after verification and before publication.",
               "R1": "Fence the proven stale attempt and retain its unpublished files. No new run.",
               "R2": "Authorize one new linked campaign, its checked export and isolated restore."}
    print(allowed[stage], flush=True)
    print(json.dumps(target, sort_keys=True, indent=2), flush=True)
    start = time.monotonic()
    confirm = input("Type " + code + " to approve within five minutes. Enter declines: ").strip()
    require(confirm == code and time.monotonic() - start <= 300, "Decision declined or expired.")
    require(engine() == ws.release["engine"] and binding(ws, host(ws), stage) == target, "Target changed.")
    return receipt(ws, stage, target), int(time.time()) + 290


def _state(ws):
    query = """SELECT json_build_object(
       'case_id', c.id, 'version', c.version, 'state', c.state, 'generation', c.generation,
       'attempt_id', a.id, 'status', a.execution_status,
       'lease_sha256', encode(sha256(convert_to(a.lease,'UTF8')),'hex'),
       'heartbeat', extract(epoch from a.heartbeat_at), 'now',extract(epoch from clock_timestamp()),
       'no_output', a.result IS NULL AND a.verdict IS NULL AND NOT EXISTS(SELECT FROM findings)
                    AND NOT EXISTS(SELECT FROM evidence_exports),
       'sent', d.sent_at IS NOT NULL, 'delivery',c.delivery,
       'events',(SELECT json_agg(kind ORDER BY sequence) FROM run_events WHERE campaign_id=a.campaign_id),
       'checkpoint',(SELECT payload FROM recovery_events WHERE action='checkpoint'))
       FROM recovery_cases c JOIN attempts a ON a.id=c.original_id
       JOIN dispatches d ON d.attempt_id=a.id
       WHERE (SELECT count(*) FROM attempts)=1 AND (SELECT count(*) FROM campaigns)=1
       AND (SELECT count(*) FROM dispatches)=1 AND c.mode='drill'"""
    return json.loads(ws.sql("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL ROLE vf_history; "
                             + query + "; ROLLBACK;"))


def _worker(ws, before):
    require(not (ws.control / "drain").exists() and
            digest((ws.control / "session.json").read_bytes()) == ws.state["session_pin"],
            "Recovery access changed.")
    obj = observer.identity(ws, "worker")
    require(obj["Id"] == before["worker"] and obj["State"]["Pid"] == before["pid"]
            and obj["State"]["StartedAt"] == before["start"], "Worker identity changed.")
    tree = observer.processes(obj["Id"])
    require(len(tree) == 2 and any(r["pid"] == before["pid"] for r in tree)
            and any(r["ppid"] == before["pid"] and r["name"].startswith("python") for r in tree),
            "Unexpected worker process tree.")
    return tree


def _proof(ws, case, before, sql, state):
    cp, delivery = sql["checkpoint"], sql["delivery"]
    require(sql["case_id"] == case["id"] and sql["generation"] == case["generation"] == ws.state["generation"]
            and sql["attempt_id"] == case["original_id"] and sql["state"] == state
            and sql["lease_sha256"] == case["original"]["lease_sha256"] and sql["sent"]
            and sql["no_output"] and sql["status"] == "running" and delivery["acknowledged"] is True
            and cp["ident"] == sql["attempt_id"] and cp["lease_sha256"] == sql["lease_sha256"]
            and cp["role"] == "A" and all(cp[key] == v for key, v in delivery.items())
            and cp["worker"] == "vf-recovery-" + ws.state["generation"]
            and sql["events"].count("attempt.running") == sql["events"].count("attempt.checking") == 1
            and sql["events"][-1] == "attempt.checking" and 0 <= sql["now"] - sql["heartbeat"] < 20
            and cp["rq_deadline"] - cp["entered_at"] >= 35 and cp["deadline"] - cp["entered_at"] <= 25,
            "No unique live checkpoint.")
    require(time.time() < min(cp["deadline"], cp["rq_deadline"], case["expires_at"]),
            "The interruption window closed.")
    evidence_inventory(ws.artifacts / sql["attempt_id"], cp["files"])
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        queue = pool.submit(observer.broker, ws, cp["job_id"])
        tree = _worker(ws, before)
        sample = dict(sql=sql, processes=tree, broker=queue.result())
    history = observer.events(ws, before["worker"])
    require([r["action"] for r in history] == ["create", "start"], "Worker event coverage changed.")
    return sample


def _settle_peers(ws):
    # Do not call ordinary stop/revoke. A remains running until R1.
    (ws.control / "session.json").unlink(missing_ok=True)
    for role in ROLES:
        if role in ws.state["services"]:
            ws.stop_role(role)
    for channel in ("broker", "rpc"):
        if channel in ws.state["volumes"]:
            ws.retire_volume(channel)
    fence(ws)
    ws.persist(compute=False)
    observer.end(ws)

def _causal_exit(ws, before, minimum):
    ident = before["worker"]
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        obj = inspection(ident)
        ws._check("worker", obj, ws.state["services"]["worker"]["operation"])
        state = obj["State"]
        if state["Status"] == "exited":
            require(state["Pid"] == 0 and not state["OOMKilled"] and state["ExitCode"] == 137
                    and not obj["RestartCount"] and state["StartedAt"] == before["start"],
                    "Worker exit was not the authorized fault.")
            history = observer.events(ws, ident)
            if len(history) >= 4:
                require([r["action"] for r in history] == ["create", "start", "kill", "die"]
                        and history[2]["signal"] == "9" and history[3]["exit"] == "137"
                        and minimum <= history[2]["at"] <= history[3]["at"],
                        "Loss has no matching causal event sequence.")
                require(not cli("ps", "--no-trunc", "-q", "--filter", "id=" + ident)
                        and ws.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='vf_worker'") == "0",
                        "Worker or connections still present.")
                return history
        time.sleep(.4)
    raise Hold("Worker exit evidence incomplete. Retain the case for inspection.")


def arm(ws):
    case = host(ws)
    before = binding(ws, case, "F1")
    _worker(ws, before)
    initial = _state(ws)
    require(initial["status"] == "queued" and initial["no_output"] and not initial["sent"]
            and not initial["delivery"] and not initial["checkpoint"]
            and set(p.name for p in ws.artifacts.iterdir()) <= {".fifo-ready", ".fifo-ready.pending"}
            and [r["action"] for r in observer.events(ws, before["worker"])] == ["create", "start"],
            "Queued baseline or observer differs.")
    queue = observer.broker(ws)
    require(queue == dict(queued=0, started=0, failed=0, finished=0, workers=1), "Unexpected initial queue.")
    pin, expires = decision(ws, case, "F1")
    receipt(ws, "baseline", dict(sql=initial, broker=queue, target=before))
    keys = dict(attempt_id=case["original_id"], lease_sha256=case["original"]["lease_sha256"])
    end = time.monotonic() + 180
    case = change(ws, case, "arm", pin, ttl=expires, **keys)
    while True:
        require(time.monotonic() < end and time.time() < expires, "Dispatch observation expired.")
        first = _state(ws)
        require(first["state"] == "armed", "The approved attempt stopped or changed.")
        if first["checkpoint"]:
            break
        time.sleep(.35)
    cp = first["checkpoint"]
    first_sample = _proof(ws, case, before, first, "armed")
    while True:
        require(time.time() + 6 < cp["deadline"] and time.monotonic() < end, "No second live sample.")
        second = _state(ws)
        require(second["checkpoint"] == cp, "Checkpoint changed.")
        if second["heartbeat"] > first["heartbeat"]:
            break
        time.sleep(.4)
    second_sample = _proof(ws, case, before, second, "armed")
    require(first_sample["processes"] == second_sample["processes"]
            and engine() == ws.release["engine"], "Worker or engine changed.")
    keys.update(job_id=cp["job_id"])
    pin = receipt(ws, "observed", [first_sample, second_sample])
    pending = change(ws, {**case, "version": second["version"]}, "intent", pin, ttl=expires,
                     verified_sha256=cp["verified_sha256"], **keys)
    require(pending["state"] == "signaling" and pending["checkpoint"] == cp,
            "Signal approval was not committed.")
    require(_worker(ws, before) == first_sample["processes"], "Worker changed after intent.")
    last = _state(ws)
    require(last["state"] == "signaling" and last["checkpoint"] == cp and last["no_output"]
            and last["status"] == "running" and last["lease_sha256"] == keys["lease_sha256"]
            and last["version"] == pending["version"], "Effect already changed.")
    evidence_inventory(ws.artifacts / keys["attempt_id"], cp["files"])
    stamp = time.time_ns()
    receipt(ws, "signal-intent", dict(worker=before["worker"], at=stamp, evidence=pin))
    require(time.monotonic() < end and time.time() + 2 < min(cp["deadline"], cp["rq_deadline"], expires),
            "Signal window closed. Do not retry.")
    ident = before["worker"]
    require(cli("kill", "--signal", "KILL", ident, limit=15, step="One authorized worker interruption") == ident,
            "Unacknowledged signal. Inspect only.")
    history = _causal_exit(ws, before, stamp - 1_000_000_000)
    post = _state(ws)
    require(post["events"] == first["events"] and post["status"] == "running" and post["no_output"]
            and post["lease_sha256"] == keys["lease_sha256"] and post["delivery"] == first["delivery"],
            "An unexpected effect followed worker loss.")
    evidence_inventory(ws.artifacts / keys["attempt_id"], cp["files"])
    proof = receipt(ws, "loss", dict(events=history, sql=post, residual=observer.broker(ws)))
    saved = change(ws, pending, "interrupt", proof, **keys)
    _settle_peers(ws)
    require(_state(ws)["heartbeat"] == post["heartbeat"], "Heartbeat advanced after loss.")
    return dict(state=saved["state"], attempt_id=keys["attempt_id"], receipt=proof,
                stale_after=post["heartbeat"] + 300)


def reconcile(ws):
    require(not ws.state["snapshot"] and set(ws.state["services"]) == {"db"},
            "Use only the isolated stopped-writer cluster.")
    fence(ws)
    case = host(ws)
    proof = local_path(ws.root / "Receipts" / "loss.json")
    saved = read(proof)
    require(saved["owner"] == ws.owner and saved["body"]["sql"]["attempt_id"] == case["original_id"]
            and saved["body"]["sql"]["heartbeat"] == case["original"]["heartbeat_at"],
            "Loss record differs from the claim.")
    original = case["original_id"]
    if case["state"] == "interrupted":
        require(case["epoch_now"] > case["original"]["heartbeat_at"] + 300,
                "Wait for the ordinary 300-second stale interval, then inspect again.")
        pin, expiry = decision(ws, case, "R1")
        case = change(ws, case, "reconcile", pin, ttl=expiry, attempt_id=original,
                      lease_sha256=case["original"]["lease_sha256"], job_id=case["delivery"]["job_id"])
    require(case["state"] == "fenced" and case["guards"] == dict(claim=True, heartbeat=True, finalize=True)
            and case["original"]["lease_sha256"] != saved["body"]["sql"]["lease_sha256"]
            and case["original"]["execution_status"] == "interrupted"
            and case["quarantine"] is None, "Incomplete stale or late-write proof.")
    inventory = case["checkpoint"]["files"]
    pin = quarantine(ws, original, inventory)
    accepted = change(ws, case, "quarantine", pin, files=inventory)
    require(accepted["state"] == "reconciled", "Custody commit is uncertain.")
    ws.stop()
    return dict(state="reconciled", quarantined=len(inventory), original=original, receipt=pin)
