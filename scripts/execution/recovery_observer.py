"""Local launch telemetry. Fixed projection and socket queries, no broker payloads."""
import concurrent.futures
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from execution.recovery_observer import watch
    watch(Path(sys.argv[1]), sys.argv[2])
    raise SystemExit

from daily.runtime import OWNER, inspection
from daily.support import (CONTEXT, Hold, clean_environment, cli, engine, local_path,
                           read, require, save)
from .profile import RECOVERY
from .riscv import capacity as memory

ROLES = ("db", "api", "worker", "simulator", "broker")
QUEUE = "vf-live-fifo"


def capacity(root):
    result = memory()
    result["disk_free_bytes"] = shutil.disk_usage(root).free
    if result["disk_free_bytes"] < 8 * 1024**3:
        result["reason"] = "Controlled recovery needs 8 GiB of free workspace storage."
    return result


def identity(ws, role):
    entry = ws.state["services"][role]
    ident = entry["id"]
    obj = ws._check(role, inspection(ident), entry["operation"])
    require(obj["State"]["Running"] and not obj["State"].get("Paused")
            and obj["State"]["Pid"] > 0 and not obj["RestartCount"],
            "A required recovery process is absent or changed.")
    return obj


def processes(ident):
    data = cli("top", ident, "-eo", "pid,ppid,comm", limit=8)
    rows = []
    for line in data.splitlines()[1:]:
        pid, parent, name = line.split(None, 2)
        rows.append(dict(pid=int(pid), ppid=int(parent), name=name[:48]))
    require(0 < len(rows) <= 128, "Unable to identify the owned process tree.")
    return rows


def broker(ws, job=None):
    ident = identity(ws, "broker")["Id"]
    def query(*argv):
        return cli("exec", "--user", "1000:1000", ident, "valkey-cli", "-s", "/broker/valkey",
                   "--raw", *argv, limit=8)
    # RQ 2 stores a started execution member as job-id:execution-id.
    script = ("return {redis.call('LLEN',KEYS[1]),redis.call('ZCARD',KEYS[2]),"
              "redis.call('ZCARD',KEYS[3]),redis.call('ZCARD',KEYS[4]),"
              "redis.call('SCARD',KEYS[5]),redis.call('ZRANGE',KEYS[2],0,1)}")
    rows = query("EVAL_RO", script, "5", "rq:queue:" + QUEUE, "rq:wip:" + QUEUE,
                 "rq:failed:" + QUEUE, "rq:finished:" + QUEUE, "rq:workers").splitlines()
    require(len(rows) >= 5, "Unknown isolated queue state.")
    result = dict(zip(("queued", "started", "failed", "finished", "workers"), map(int, rows[:5])))
    if job:
        require(len(rows) == 6 and result["started"] == result["workers"] == 1
                and result["queued"] == result["failed"] == 0 and rows[5].split(":")[0] == job,
                "Queue ownership or active execution differs.")
        result["job_id"] = job
    return result


def _size(raw):
    match = re.fullmatch(r"([0-9.]+)\s*([KMGT]?i?B)", raw.strip())
    if not match:
        return None
    unit = match[2]
    return int(float(match[1]) * (1024 if "i" in unit else 1000) ** "BKMGT".index(unit[0]))


def metrics(ids):
    data = cli("stats", "--no-stream", "--no-trunc", "--format",
               "{{.ID}}|{{.CPUPerc}}|{{.MemUsage}}", *ids, limit=15)
    stats = {}
    for line in data.splitlines():
        key, cpu, mem = line.split("|")
        stats[key] = dict(cpu_percent=float(cpu.strip("%")), memory_bytes=_size(mem.split("/")[0]))
    return stats


def sample(ws):
    roles = {}
    def observe(role):
        service = identity(ws, role)
        key = service["Id"]
        return key, dict(id=key[:12], status=service["State"]["Status"], processes=processes(key))
    active = [r for r in ROLES if r in ws.state["services"]]
    require("db" in active and "api" in active, "No study services.")
    ids = [ws.state["services"][r]["id"] for r in active]
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        counters = pool.submit(metrics, ids)
        queue = pool.submit(broker, ws) if "broker" in active else None
        for role, (key, data) in zip(active, pool.map(observe, active)):
            roles[role] = {**data, **counters.result()[key]}
    available = capacity(ws.root)
    return dict(workspace_id=ws.owner, generation=ws.state["generation"], checked_at=time.time(),
                disk_free_bytes=available["disk_free_bytes"], roles=roles,
                memory_available_bytes=available["available_mib"] * 1048576, versions=ws.release["versions"],
                ready=len(active) == len(ROLES) and not available["reason"], reason=available["reason"],
                broker=queue.result() if queue else None)


def directory(ws):
    return local_path(ws.record.parent / ws.owner / "observer")


def _events(ws, since, destination, started, failed):
    # A continuous stream starts before launch. No substitution with a late empty cache.
    args = [shutil.which("docker.exe"), "--context", CONTEXT, "events", "--since", str(since),
            "--filter", "type=container", "--filter", "label=" + OWNER + "=" + ws.owner,
            "--format", "{{json .}}"]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                          env=clean_environment(), creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        started.append(proc)
        try:
            with destination.open("xb", buffering=0) as stream:
                for line in proc.stdout:
                    event = json.loads(line)
                    action = event["Action"]
                    if action not in ("create", "start", "kill", "oom", "stop", "die", "destroy", "restart"):
                        continue
                    attr = event["Actor"]["Attributes"]
                    require(attr.get(OWNER) == ws.owner, "Foreign daemon event.")
                    entry = dict(at=event["timeNano"], action=action, id=event["Actor"]["ID"],
                                 exit=attr.get("exitCode"), signal=attr.get("signal"))
                    stream.write(json.dumps(entry, sort_keys=True).encode() + b"\n")
                    os.fsync(stream.fileno())
        finally:
            failed.set()
            if proc.poll() is None:
                proc.terminate()


def watch(root, token):
    from .workspace import select
    ws = select(local_path(root), RECOVERY)
    folder = directory(ws)
    ticket = read(folder / "owner.json")
    require(ticket["token"] == token and engine() == ws.release["engine"], "Unknown observer.")
    started, failed = [], threading.Event()
    thread = threading.Thread(target=_events, args=(ws, ticket["since"], folder / (token + ".jsonl"),
                                                    started, failed), daemon=True)
    thread.start()
    seconds = time.monotonic()
    try:
        while not started and not failed.wait(.1):
            require(time.monotonic() - seconds < 15, "Event stream unavailable.")
        while not failed.is_set() and time.monotonic() - seconds < 28800:
            if (folder / (token + ".stop")).exists():
                break
            require(read(folder / "owner.json")["token"] == token, "Observer registration changed.")
            save(folder / (token + ".live"), dict(pid=os.getpid(), at=time.time()))
            try:
                ws = select(root, RECOVERY)
                if "api" in ws.state["services"] and ws.state["services"]["api"]["id"]:
                    health = sample(ws)
                    save(ws.control / "observer.json", health)
                    # Keep peak usage across samples for the control capacity review.
                    used = sum(item["memory_bytes"] for item in health["roles"].values())
                    peak = folder / (token + ".peak")
                    if not peak.exists() or read(peak)["bytes"] < used:
                        save(peak, {"bytes": used})
            except (Hold, ValueError, KeyError, TypeError, OSError):
                pass  # A missing or stale sample cannot grant admission.
            failed.wait(3)
    finally:
        if started and started[0].poll() is None:
            started[0].terminate()
        thread.join(8)
        save(folder / (token + ".done"), dict(pid=os.getpid(), closed=not thread.is_alive(),
                                             planned=(folder / (token + ".stop")).exists()))


def begin(ws):
    folder = directory(ws)
    folder.mkdir(parents=True, exist_ok=True)
    pin = folder / "owner.json"
    if pin.exists():
        require(read(folder / (read(pin)["token"] + ".done"))["closed"], "Stop the earlier observer.")
    token = secrets.token_hex(16)
    save(pin, dict(token=token, since=int(time.time()) - 1))
    proc = subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(ws.root), token],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=clean_environment(), creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(150):
        if proc.poll() is not None:
            break
        if (folder / (token + ".live")).is_file() and (folder / (token + ".jsonl")).is_file():
            return
        time.sleep(.2)
    save(folder / (token + ".stop"), {})
    raise Hold("Unable to start the scoped recovery observer.")


def end(ws):
    folder = directory(ws)
    if not (folder / "owner.json").exists():
        return
    token = read(folder / "owner.json")["token"]
    save(folder / (token + ".stop"), {})
    for _ in range(150):
        done = folder / (token + ".done")
        if done.exists():
            require(read(done)["closed"], "Observer shutdown incomplete.")
            return
        time.sleep(.3)
    raise Hold("Recovery observer exit pending.")


def events(ws, ident):
    folder = directory(ws)
    token = read(folder / "owner.json")["token"]
    require(not (folder / (token + ".done")).exists()
            and 0 <= time.time() - read(folder / (token + ".live"))["at"] < 30, "Lost event observer.")
    lines = (folder / (token + ".jsonl")).read_bytes().splitlines()
    return [row for row in map(json.loads, lines) if row["id"] == ident]
