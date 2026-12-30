"""Controller for a fresh local study. No general Docker or signal interface."""
import json
from pathlib import Path
import re
import time

from daily.runtime import Runtime
from daily.support import HOME, Hold, digest, engine, exclusive, files, local_path, read, require, save
from guided.privacy import private_storage
from . import recovery_decisions as decisions, recovery_observer as observer
from .profile import RECOVERY
from .workspace import create, select, setup, snapshot, snapshot_info

PARENT = HOME / "Workspaces" / "Recovery studies"
CONTROL = RECOVERY.storage / "Control"


def _reference(ws):
    path = local_path(CONTROL / (ws.release["head"] + ".json"))
    registered = read(path)
    root = local_path(registered["root"])
    require(root.parent == local_path(PARENT) and root != ws.root, "A separate clean control is required.")
    other = select(root, RECOVERY)
    sealed = read(root / "Receipts" / "control.json")
    require(not other.state["services"] and other.state["mode"] == "control"
            and other.owner != ws.owner and other.state["cluster"] != ws.state["cluster"]
            and not other.state["snapshot"] and other.release == ws.release
            and registered["sha256"] == digest((root / "Receipts" / "control.json").read_bytes())
            and sealed["owner"] == other.owner and sealed["head"] == ws.release["head"]
            and sealed["body"]["files"] == files(other.artifacts), "The clean control changed or is active.")
    peak = sealed["body"]["peak_bytes"]
    require(type(peak) is int and peak > 0 and ws.state.get("control_peak_bytes", peak) == peak,
            "Control telemetry changed.")
    if "control_peak_bytes" not in ws.state:
        ws.persist(control_peak_bytes=peak)
    return sealed["body"]["control"]


def _seal_report(ws):
    require(not ws.state["snapshot"] and ws.state.get("compute"), "Use the live study to seal the report.")
    case = decisions.host(ws)
    require(case["generation"] == ws.state["generation"] and case["control"],
            "The checked result is unavailable.")
    extra = {}
    if case["mode"] == "drill":
        require(case["export"] and case["export"]["status"] == "completed", "Prepare the verified export first.")
        extra["control"] = _reference(ws)
    decisions.verify_receipts(ws)
    if case["state"] != "sealed":
        pin = decisions.receipt(ws, "report-" + str(case["version"]), case)
        case = decisions.change(ws, case, "seal", pin, **extra)
    require(case["state"] == "sealed" and case["report_sha256"], "Report readback failed.")
    return dict(state="sealed", case_id=case["id"], report_sha256=case["report_sha256"])


def _uncertain(ws):
    """Best-effort before graceful shutdown. Never treated as a loss receipt."""
    from daily.runtime import inspection
    diagnostic = dict(owner=ws.owner, generation=ws.state.get("generation"), at=time.time(), accepted=False)
    def observe(key, sample):
        try:
            diagnostic[key] = sample()
        except Exception:
            diagnostic[key] = {"unavailable": True}
    def worker():
        entry = ws.state["services"]["worker"]
        item = ws._check("worker", inspection(entry["id"]), entry["operation"])
        return {k: item["State"][k] for k in ("StartedAt", "FinishedAt", "Pid", "ExitCode", "Status", "OOMKilled")}
    if "worker" in ws.state["services"]:
        ident = ws.state["services"]["worker"]["id"]
        observe("worker", worker)
        observe("daemon", lambda: observer.events(ws, ident))
        observe("processes", lambda: observer.processes(ident))
    observe("sql", lambda: decisions._state(ws))
    observe("inventory", lambda: files(ws.artifacts))
    if "broker" in ws.state["services"]:
        observe("broker", lambda: observer.broker(ws))
        observe("started", lambda: observer.broker(ws, diagnostic["sql"]["delivery"]["job_id"]))
    save(observer.directory(ws) / ("inconclusive-" + str(time.time_ns()) + ".json"), diagnostic)


def _withdraw(ws, *, watching=False):
    """No cancellation, lease rotation, evidence cleanup or retry on uncertainty."""
    (ws.control / "session.json").unlink(missing_ok=True)
    diagnostic = "retained"
    try:
        _uncertain(ws)
    except Exception:
        diagnostic = "unavailable"
    ws.persist(withdrawn=ws.state.get("generation"), diagnostics=diagnostic)
    try:
        for role in ("api", "worker", "simulator", "broker"):
            if role in ws.state["services"]:
                # The ordinary stop is graceful with no kill escalation. After
                # signal intent, wait for the worker to go idle before any stop.
                if role == "worker" and (ws.root / "Receipts" / "signal-intent.json").exists():
                    until = time.monotonic() + 90
                    while ws.service(role)["State"]["Running"] and observer.broker(ws)["started"]:
                        require(time.monotonic() < until, "Uncertain worker is not idle. Preserve the case.")
                        time.sleep(1)
                ws.stop_role(role)
        if "db" in ws.state["services"]:
            try:
                decisions.fence(ws)
            finally:
                ws.persist(compute=False)
                Runtime.stop(ws)
        return dict(state="withdrawn", outcome="inconclusive", retained="database, channels and all evidence")
    finally:
        if not watching:
            observer.end(ws)


def _stop(ws):
    if not ws.state["services"]:
        observer.end(ws)
        return dict(state="stopped")
    try:
        case = decisions.host(ws)
        if case["state"] in {"interrupted", "fenced"}:
            decisions._settle_peers(ws, retain=True)
            return Runtime.stop(ws)
        if case["state"] not in {"fresh", "sealed", "reconciled", "cancelled"}:
            return _withdraw(ws)
        result = ws.stop()
    except BaseException:
        if ws.state["services"] and not ws.state.get("withdrawn"):
            _withdraw(ws)
        raise
    finally:
        observer.end(ws)
    if case["mode"] == "control" and case["state"] == "sealed" and not ws.state["snapshot"]:
        path = ws.root / "Receipts" / "control.json"
        if not path.exists():
            folder = observer.directory(ws)
            peak = read(folder / (read(folder / "owner.json")["token"] + ".peak"))["bytes"]
            require(type(peak) is int and peak > 0, "Missing control peak sample.")
            pin = decisions.receipt(ws, "control", dict(control=case["control"], files=files(ws.artifacts),
                                                       peak_bytes=peak))
            save(CONTROL / (ws.release["head"] + ".json"), dict(root=str(ws.root), sha256=pin))
    return result


def _open(ws, compute):
    require(not compute or not ws.state["snapshot"], "A restored recovery study is permanently read-only.")
    if ws.state["services"].get("api"):
        return ws.open(compute)
    ws.ensure_db()
    if compute:
        status = observer.capacity(ws.root)
        require(not status["reason"], status["reason"] or "Check resource availability.")
        case = decisions.host(ws)
        require(not ws.state.get("withdrawn") and case["state"] in ("fresh", "reconciled"),
                "This case can open only for history.")
        if case["mode"] == "drill":
            _reference(ws)
            saved, _ = snapshot_info(Path(ws.state.get("baseline", "")), RECOVERY)
            require(saved["id"] == ws.owner and saved["release"] == ws.release, "Missing baseline.")
    observer.begin(ws)
    try:
        out = ws.open(compute)
        return {**out, "workspace": str(ws.root), "mode": ws.state["mode"]}
    except BaseException:
        # No automatic retry or cancellation. Keep ownership records until inspected.
        if not ws.state["services"].get("api"):
            observer.end(ws)
        raise


def _inspect(ws):
    result = dict(workspace=str(ws.root), workspace_id=ws.owner, mode=ws.state["mode"],
                  release=ws.release["head"], restored=bool(ws.state["snapshot"]),
                  roles={role: ws.service(role)["State"]["Status"] for role in ws.state["services"]},
                  state=ws.state["phase"], capacity=observer.capacity(ws.root))
    if "db" in ws.state["services"]:
        case = decisions.host(ws)
        result["case"] = case
        stage = {"held": "F1", "interrupted": "R1", "reconciled": "R2"}.get(case["state"])
        if stage and ws.state["mode"] == "drill" and not ws.state["snapshot"]:
            if stage == "R1":
                result["stale_after"] = case["original"]["heartbeat_at"] + 300
                if set(ws.state["services"]) != {"db"} or case["epoch_now"] <= result["stale_after"]:
                    return result
            elif not ws.state["compute"]:
                return result
            decisions.verify_receipts(ws)
            preview = decisions.decision(ws, case, stage, preview=True)
            if stage == "F1":
                result["baseline"] = decisions.preflight(ws, preview["target"])
            result["decision"] = preview
    return result


def _run(ws, op):
    require(ws.state["phase"] == "ready", "Check recovery workspace setup.")
    if op == "inspect":
        if not ws.state["services"] and ws.state["mode"] == "drill" and (ws.root / "Receipts" / "loss.json").exists():
            ws.ensure_db()
        return _inspect(ws)
    if op == "stop":
        return _stop(ws)
    if op == "backup":
        require(not ws.state["snapshot"] and not ws.state.get("withdrawn")
                and not ws.state["services"] and set(ws.state["volumes"]) == {"data"},
                "Stop and settle this case before taking a backup. Retain interrupted channels.")
        return snapshot(ws)
    if op in {"enable", "history"}:
        return _open(ws, op == "enable")
    if op == "observe":
        sample = observer.sample(ws)
        save(local_path(ws.control / "observer.json"), sample)
        return sample
    require(not ws.state["snapshot"], "A restored recovery workspace is history only.")
    if op == "seal":
        return _seal_report(ws)
    if op == "reconcile":
        ws.ensure_db()
        return decisions.reconcile(ws)
    require(ws.state["compute"] and set(ws.state["services"]) == set(observer.ROLES)
            and ws.state["mode"] == "drill", "Open this drill in execution mode first.")
    _reference(ws)
    status = observer.sample(ws)
    require(status["ready"], "Check available resources.")
    if op == "arm":
        try:
            return decisions.arm(ws)
        except BaseException:
            if (ws.root / "Receipts" / "F1.json").exists():
                _withdraw(ws)
            raise
    require(op == "authorize", "Unrecognized recovery operation.")
    case = decisions.host(ws)
    pin, expiry = decisions.decision(ws, case, "R2")
    result = decisions.change(ws, case, "authorize", pin, ttl=expiry, attempt_id=case["original_id"])
    return dict(state=result["state"], expires_at=result["expires_at"], case_id=result["id"])


_REVIEWED_READER = "6937ac2dc29f727427c177d90ba20e6d93800be915ac81e000ad4375ce742e82"


def _reader_matches(actual):
    # The sole normalized field is the reader's own pin. Every other byte and
    # the complete path set are bound, including this verifier and its callers.
    # controller_inputs has already checked the local paths on the operational host.
    # Only read this module here, never a manifest-supplied path.
    source = Path(__file__).resolve(strict=True).read_bytes().replace(b"\r\n", b"\n")
    path = "scripts/execution/recovery.py"
    if (actual.get(path) != digest(source) or source.count(_REVIEWED_READER.encode()) != 1):
        return False
    normalized = dict(actual)
    normalized[path] = digest(source.replace(_REVIEWED_READER.encode(), b"0" * 64))
    return digest(json.dumps(normalized, sort_keys=True).encode()) == _REVIEWED_READER


def _verify_controller(release, op):
    """Keep old evidence bound to its producing release. Never upgrade its execution grant."""
    actual = decisions.controller_inputs()
    if release["controller"] == actual:
        return
    prior = release["controller"]
    if op in ("history", "restore") and release["profile"] == "recovery" and _reader_matches(actual):
        registered = read(RECOVERY.installed)
        head = "640eacecf2402e2b5a6b4e8e3ede4dd075b26409"
        require(registered["head"] == head
                and registered == read(RECOVERY.storage / "Installations" / (head + ".json"))
                and digest(json.dumps(registered["controller"], sort_keys=True).encode())
                == "2620d73a3e2751c2e9837dafedf52fd1d21c44cef75b48550bd81b234dea444b",
                "Check the registered read-only recovery release.")
        if release == registered:
            return
        # Apply the existing exact two-file compatibility check to the older producer.
        actual = registered["controller"]
    require(op in ("history", "restore") and release["profile"] == "recovery"
            and release["head"] == "78fc8adadc3fdd8ac2c48dbd0f84495b7086b02f"
            and digest(json.dumps(prior, sort_keys=True).encode())
            == "06a41395fbf59a2e9d5acf47e1c44c07e582a2fdc7d02e4c859dea2f7474a5bf",
            "This operation requires the exact installed recovery controller.")
    # Both installations must remain registered. The new reader may differ
    # only in the census and this read-only admission check.
    installed = read(RECOVERY.installed)
    require(re.fullmatch("[0-9a-f]{40}", installed["head"]) and installed["head"] != release["head"]
            and installed["controller"] == actual and prior.keys() == actual.keys()
            and {p for p in prior if prior[p] != actual[p]} == {"scripts/daily/backup.py",
                                                                 "scripts/execution/recovery.py"}
            and all(installed[k] == release[k] for k in ("engine", "profile", "pg", "compose", "policy"))
            and installed == read(RECOVERY.storage / "Installations" / (installed["head"] + ".json")),
            "Install the reviewed recovery reader before reopening this release.")


def perform(args, op):
    require(not args.online and not args.packet and not getattr(args, "rehearsal", False),
            "Recovery uses the reviewed offline release only.")
    require(not (args.json and op in {"arm", "authorize", "reconcile"}),
            "A separate live console decision is required.")
    if op == "install":
        from daily.install import install
        RECOVERY.storage.mkdir(parents=True, exist_ok=True)
        private_storage(RECOVERY.storage)
        return install(False, execution=True, profile=RECOVERY)
    parent = local_path(PARENT)
    root = local_path(args.workspace)
    require(root.parent == parent and re.fullmatch("[A-Za-z0-9][A-Za-z0-9 _-]{0,60}", root.name),
            "Select one direct folder under " + str(PARENT))
    with exclusive(HOME / "Locks" / "controlled-recovery", wait=5), \
            exclusive(HOME / "Locks" / digest(str(root).casefold().encode()), wait=5):
        identity = engine()
        if op in {"control", "drill", "restore"}:
            require((op == "restore") == bool(args.snapshot), "Choose an exact registered recovery snapshot.")
            source = local_path(args.snapshot) if args.snapshot else None
            if source:
                metadata, _ = snapshot_info(source, RECOVERY)
                require(metadata["release"] == read(RECOVERY.storage / "Installations" /
                                                     (metadata["release"]["head"] + ".json")),
                        "Restore requires the original release.")
            release = metadata["release"] if source else read(RECOVERY.installed)
            _verify_controller(release, op)
            ws = create(root, identity, source, RECOVERY, rehearsal=op == "drill")
            try:
                setup(ws)
            finally:
                if ws.state["phase"] == "ready":
                    ws.stop()
                elif (op == "restore" and ws.state["phase"] in ("initialized", "schema")
                      and set(ws.state["services"]) == {"db"}):
                    # Keep the unadmitted copy for diagnosis, without serving it or leaving a writer.
                    Runtime.stop(ws)
            if op == "drill":
                _reference(ws)
                snap = snapshot(ws)
                ws.persist(baseline=snap["snapshot"])
            return dict(state="ready", workspace=str(root), workspace_id=ws.owner, restored=bool(source),
                        mode=ws.state["mode"], baseline=ws.state.get("baseline"))
        ws = select(root, RECOVERY)
        require(ws.release["engine"] == identity and re.fullmatch("[0-9a-f]{40}", ws.release["head"])
                and ws.release == read(RECOVERY.storage / "Installations" / (ws.release["head"] + ".json")),
                "Recovery engine or registered release changed.")
        private_storage(RECOVERY.storage, ws.root, ws.control, ws.record, ws.root / "Receipts", ws.root / "Quarantine")
        ws.verify_install()
        if op not in ("stop", "inspect"):
            _verify_controller(ws.release, op)
        return _run(ws, op)

def menu(args, display):
    from argparse import Namespace

    folder = None
    actions = {"1": "history", "2": "enable", "3": "inspect", "4": "stop", "5": "backup", "6": "restore",
               "7": "install", "8": "control", "9": "drill", "f": "arm", "r": "reconcile",
               "a": "authorize", "s": "seal"}
    while True:
        print("\nControlled recovery   |  " + (folder.name if folder else "Choose a fresh control first"))
        print(" 1  History     2  Enable       3  Inspect     4  Stop    5  Backup     6  Restore")
        print(" 7  Install     8  New control  9  New isolated drill      W  Choose folder")
        print(" F  F1 interrupt    R  R1 reconcile    A  R2 authorize    S  Seal report     B  Back")
        print("Storage:", PARENT)
        choice = input("Choose an action: ").strip().lower()
        if choice == "b":
            return
        if choice == "w":
            folder = PARENT / input("Registered recovery folder name: ").strip()
            continue
        if choice not in actions:
            continue
        op = actions[choice]
        source = None
        if op == "restore":
            source = input("Registered Recovery snapshot folder: ").strip().strip('"')
        if op in {"restore", "control", "drill"}:
            folder = PARENT / input("New folder name (letters, spaces, digits, - or _): ").strip()
        if op != "install" and not folder:
            print("Choose a recovery folder.")
            continue
        if op == "enable" and input("Enable this isolated study? [y/N] ").lower() != "y":
            continue
        item = Namespace(action="recovery-" + op, workspace=folder, snapshot=source,
                         packet=None, json=False, online=False, no_browser=args.no_browser)
        display(item)
