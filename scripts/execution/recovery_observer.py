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
from daily.support import (CONTEXT, HOME, Hold, clean_environment, cli, digest, engine, exclusive, local_path,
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
    name = "vf-recovery-" + ws.state["generation"]
    # Only metadata, in a single read. Never inspect the serialized RQ body.
    script = """
        local out={redis.call('LLEN',KEYS[1]),redis.call('ZCARD',KEYS[2]),
           redis.call('ZCARD',KEYS[3]),redis.call('ZCARD',KEYS[4]),
           redis.call('SCARD',KEYS[5]),redis.call('SISMEMBER',KEYS[5],KEYS[6])}
        if #KEYS == 7 then
            local member=redis.call('ZRANGE',KEYS[2],0,0)[1] or ''
            table.insert(out,member)
            table.insert(out,redis.call('HMGET',KEYS[7],'status','origin','worker_name'))
            table.insert(out,redis.call('HGET','rq:execution:'..member,'worker_name') or '')
        end
        return out"""
    keys = ["rq:queue:" + QUEUE, "rq:wip:" + QUEUE, "rq:failed:" + QUEUE,
            "rq:finished:" + QUEUE, "rq:workers", "rq:worker:" + name]
    if job:
        keys.append("rq:job:" + job)
    rows = cli("exec", "--user", "1000:1000", ident, "valkey-cli", "-s", "/broker/valkey",
               "--raw", "EVAL_RO", script, str(len(keys)), *keys, limit=8).splitlines()
    require(len(rows) == (11 if job else 6) and rows[4:6] == ["1", "1"], "Unknown isolated queue owner.")
    result = dict(zip(("queued", "started", "failed", "finished", "workers"), map(int, rows[:5])))
    if job:
        require(result == dict(queued=0, started=1, failed=0, finished=0, workers=1)
                and re.fullmatch(re.escape(job) + ":[0-9a-f]{32}", rows[6])
                and rows[7:] == ["started", QUEUE, name, name], "Active execution differs.")
        result.update(job_id=job, execution=rows[6], worker=name, status=rows[7], origin=QUEUE)
    return result


def _intersects(source, root):
    # Engine paths may be native Windows binds or Docker Desktop VM aliases.
    path = source.replace(chr(92), "/").casefold().rstrip("/")
    for prefix in ("/run/desktop/mnt/host/", "/host_mnt/"):
        if path.startswith(prefix):
            rest = path[len(prefix):]
            path = rest[:1] + ":" + rest[1:]
    expected = root.as_posix().casefold().rstrip("/")
    return (path + "/").startswith(expected + "/") or (expected + "/").startswith(path + "/")


def attachments(ids):
    """Bound Windows argument length while accounting for every inspected ID."""
    require(ids and len(ids) == len(set(ids)) and all(re.fullmatch("[a-f0-9]{64}", key) for key in ids),
            "Ambiguous container inventory.")
    # One full ID needs 65 characters. Leave room for client paths and options.
    for offset in range(0, len(ids), 96):
        batch = ids[offset:offset + 96]
        pending = set(batch)
        rows = cli("inspect", "--type", "container", "--format", "{{.Id}}|{{json .Mounts}}",
                   *batch, limit=15)
        for line in rows.splitlines():
            key, separator, raw = line.partition("|")
            require(separator and key in pending, "Unrecognized or repeated attachment identity.")
            pending.remove(key)
            mounts = json.loads(raw)
            require(isinstance(mounts, list) and all(isinstance(row, dict) and row.get("Type") in
                    {"volume", "bind", "tmpfs", "image", "cluster", "npipe"} for row in mounts),
                    "Invalid container mount inventory.")
            for row in mounts:
                field = {"volume": "Name", "bind": "Source"}.get(row["Type"])
                if field:
                    require(isinstance(row.get(field), str) and row[field].strip(),
                            "Incomplete storage attachment.")
            yield key, mounts
        require(not pending, "Incomplete attachment inventory.")


def isolation(ws):
    """Compare registered volumes and all current attachment IDs without reading container environments."""
    require(engine() == ws.release["engine"], "Study engine changed.")
    cluster = ws.sql("SELECT (pg_control_system()).system_identifier,oid,pg_postmaster_start_time() "
                     "FROM pg_database WHERE datname='veriforge'")
    require(cluster.split("|") == [ws.state[k] for k in ("cluster", "oid", "server_start")],
            "Database identity changed.")
    services = ws.state["services"]
    channels = {"data": {"db"}, "socket": {"db", "worker", "api"},
                "broker": {"worker", "broker"}, "rpc": {"worker", "simulator"}}
    channels = {key: roles.intersection(services) for key, roles in channels.items() if roles.intersection(services)}
    if set(services) == {"db"}:
        channels.update({k: set() for k in ("broker", "rpc") if k in ws.state["volumes"]})
    require(set(ws.state["volumes"]) == set(channels), "Unexpected volume registry.")
    expected = {ws.vol(k): {services[r]["id"] for r in roles} for k, roles in channels.items()}
    consumers = {k: set() for k in expected}
    allowed = {data["id"] for data in services.values()}
    ids = cli("ps", "-aq", "--no-trunc", limit=8).splitlines()
    require(allowed <= set(ids) and len(ids) == len(set(ids)), "Missing or duplicate study role.")
    # Keep independent metadata calls inside the observation window. Each
    # batch must be complete before any decision can consume the inventory.
    def batch(offset):
        return list(attachments(ids[offset:offset + 96]))
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        inventory = [item for group in pool.map(batch, range(0, len(ids), 96)) for item in group]
    require(len(inventory) == len(ids) and {item[0] for item in inventory} == set(ids),
            "Incomplete attachment inventory.")
    for key, mounts in inventory:
        for row in mounts:
            if row.get("Name") in consumers:
                consumers[row["Name"]].add(key)
            if key not in allowed and row.get("Type") == "bind":
                require(not any(_intersects(row["Source"], root) for root in (ws.root, ws.record.parent / ws.owner)),
                        "Unrelated access to recovery storage.")
    require(consumers == expected and set(ids) == set(cli("ps", "-aq", "--no-trunc", limit=8).splitlines()),
            "Study volume attachment or inventory changed.")
    return {k: sorted(v) for k, v in consumers.items()}


def _size(raw):
    match = re.fullmatch(r"([0-9.]+)\s*([KMGT]?i?B)", raw.strip())
    if not match:
        return None
    unit = match[2]
    return int(float(match[1]) * (1024 if "i" in unit else 1000) ** "BKMGT".index(unit[0]))


def metrics(ids):
    data = cli("stats", "--no-stream", "--no-trunc", "--format",
               "{{.ID}}|{{.CPUPerc}}|{{.MemUsage}}|{{.PIDs}}", *ids, limit=15)
    stats = {}
    for line in data.splitlines():
        short, cpu, mem, count = line.split("|")
        matches = [i for i in ids if len(short) >= 12 and i.startswith(short)]
        require(len(matches) == 1 and matches[0] not in stats, "Unmatched cgroup sample.")
        stats[matches[0]] = dict(cpu_percent=float(cpu.strip("%")), memory_bytes=_size(mem.split("/")[0]),
                                 pids=int(count))
    return stats


def sample(ws):
    checked_at, started = time.time(), time.monotonic()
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
    counters = queue.result() if queue else None
    idle = bool(counters and not any(counters[k] for k in ("queued", "started", "failed")))
    if len(active) == len(ROLES) and idle:
        isolation(ws)
    require(0 <= time.monotonic() - started < 30 and 0 <= time.time() - checked_at < 30,
            "Recovery observation expired during inspection.")
    return dict(workspace_id=ws.owner, generation=ws.state["generation"], checked_at=checked_at,
                disk_free_bytes=available["disk_free_bytes"], roles=roles,
                memory_available_bytes=available["available_mib"] * 1048576, versions=ws.release["versions"],
                ready=len(active) == len(ROLES) and idle and not available["reason"], reason=available["reason"],
                broker=counters)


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


def _orphaned(ws):
    # The host holds both kernel locks throughout arm(). A crash releases
    # them. Only an accepted F1 for this launch allows graceful withdrawal.
    receipt = ws.root / "Receipts" / "F1.json"
    if not ws.state["compute"] or not receipt.exists():
        return False
    from .recovery import _withdraw
    target = read(receipt)["body"]
    if target["generation"] != ws.state["generation"]:
        return False
    with exclusive(HOME / "Locks" / "controlled-recovery", wait=0), \
            exclusive(HOME / "Locks" / digest(str(ws.root).casefold().encode()), wait=0):
        require(target["workspace"] == ws.owner and target["engine"] == engine(), "Observer target changed.")
        from .workspace import select
        current = select(ws.root, RECOVERY)
        if current.state["compute"] and current.state["generation"] == target["generation"]:
            _withdraw(current, watching=True)
            return True
    return False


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
                if _orphaned(ws):
                    break
                if "api" in ws.state["services"] and ws.state["services"]["api"]["id"]:
                    health = sample(ws)
                    save(ws.control / "observer.json", health)
                    # Keep peak usage across samples for the control capacity review.
                    used = sum(item["memory_bytes"] for item in health["roles"].values())
                    peak = folder / (token + ".peak")
                    if not peak.exists() or read(peak)["bytes"] < used:
                        save(peak, {"bytes": used})
            except (Hold, ValueError, KeyError, TypeError, OSError):
                # A failed refresh revokes prior admission, even inside the freshness interval.
                (ws.control / "observer.json").unlink(missing_ok=True)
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
