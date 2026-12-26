"""Explicit Create, recovery, snapshot restore and normal Open stay separate."""
from pathlib import Path
import re
import secrets
import shutil
import time

from .runtime import Runtime, OWNER, volume
from . import recordings
from .support import (HOME, PACKET, ROOT, Hold, cli, local_path,
                      read, require, save, verify_packet)

DEFAULT = HOME / "Workspaces" / "Firmware studies"


def select(root):
    descriptor = read(root / "workspace.json")
    wid = descriptor["id"]
    require(re.fullmatch("[0-9a-f]{32}", wid), "Invalid workspace.")
    ws = Runtime(read(HOME / "Registry" / (wid + ".json")))
    require(ws.root == root and ws.owner == wid and descriptor == {"id": wid, "format": 1},
            "This folder does not match its registered workspace.")
    return ws


def remember_workspace(ws):
    # Opening an isolated verification target must not redirect the owner's next launch.
    if not ws.state.get("snapshot"):
        save(HOME / "last.json", {"workspace": str(ws.root)})


def register(root, engine_id, packet=None, snapshot=None):
    require(root.parent != root and (not root.exists() or root.is_dir() and not any(root.iterdir())),
            "Create requires a new, empty directory. Use Open for existing records.")
    require(not root.is_relative_to(ROOT) and not root.is_relative_to(HOME / "Registry")
            and not root.is_relative_to(HOME / "Backups"), "Choose a personal workspace outside this checkout.")
    from execution.profile import MARKERS, PROFILES
    require(not any(root.is_relative_to(p.storage) for p in PROFILES)
            and not root.is_relative_to(HOME / "BackupRegistry")
            and not any((parent / name).exists() for parent in root.parents
                        for name in MARKERS),
            "Use a separate folder outside all workspaces and controller storage.")
    release = read(HOME / "installed.json")
    require(release["engine"] == engine_id, "Installed on a different engine. Check Docker Desktop.")
    backup = None
    if snapshot:
        from .backup import load_backup
        backup = load_backup(snapshot)
        release = recordings.compatible(HOME, release, backup["release"])
        packet = None if backup["empty"] else snapshot / "packet"
    if packet:
        verify_packet(packet)
    require(shutil.disk_usage(root.anchor).free > 128 * 1024 * 1024, "Insufficient host storage for setup.")
    wid = secrets.token_hex(16)
    ws = Runtime(dict(root=str(root), id=wid, data_id=backup["data_id"] if backup else wid,
                      release=release, trusted=True, empty=not packet, services={}, volumes={},
                      phase="creating", snapshot=str(snapshot) if snapshot else None, files={}))
    ws.control.mkdir(parents=True)
    ws.policy.mkdir()
    for name in ("hba", "ident", "grants.sql", "seal.sql"):
        raw = (ROOT / "infra/app/daily" / name).read_bytes().replace(b"\r\n", b"\n")
        (ws.policy / name).write_bytes(raw)
    for folder in ("packet", "prefs", "artifacts"):
        (root / folder).mkdir(parents=True)
    if packet:
        for name in PACKET:
            shutil.copyfile(packet / name, root / "packet" / name)
        if backup and recordings.enrolled(backup):
            shutil.copytree(packet / "fifo", root / "packet/fifo", symlinks=True)
            ws.state["fifo"] = recordings.registration(ws.state, release)
    if snapshot:
        shutil.copytree(snapshot / "artifacts", root / "artifacts", dirs_exist_ok=True, symlinks=True)
        ws.state["files"] = backup["artifacts"]
    ws.verify_install()
    ws.persist()
    save(root / "workspace.json", {"id": wid, "format": 1})
    return ws


def reconcile_services(ws):
    """Reconcile only an exact held operation, never adopt by name."""
    require(not cli("ps", "-aq", "--filter", f"name=^/{ws.prefix}-helper$"),
            "A setup helper is still present. Inspect it before recovery.")
    pending = ws.state.get("pending_volume")
    if pending:
        kind, birth = pending
        claim = volume(ws.prefix + "-" + kind)
        if claim:
            require(claim["Labels"] == {OWNER: ws.owner, "io.veriforge.operation": birth},
                    "Unrecognized volume. Preserve it for recovery.")
            ws.state["volumes"][kind] = claim
        ws.persist(pending_volume=None)
    for role, record in list(ws.state["services"].items()):
        if not cli("ps", "-aq", "--filter", f"name=^/{ws.prefix}-{role}$"):
            if record["id"]:
                require(not cli("ps", "-aq", "--filter", "id=" + record["id"]),
                        "Service was renamed. Check ownership.")
            del ws.state["services"][role]
            ws.persist()
        else:
            ws.service(role)


def finish_setup(ws):
    s = ws.state
    require(s["phase"] in {"creating", "initialized", "schema", "grants", "admission", "seal", "inspect"},
            "This workspace cannot resume setup.")
    ws.verify_install()
    if s["phase"] == "creating":
        require("data" not in s["volumes"], "Initialization uncertain. Retain the volume for diagnosis.")
        ws.initialize_data()
    ws.ensure_db()
    if s["phase"] == "initialized":
        if ws.sql("SELECT count(*) FROM pg_database WHERE datname='veriforge'", "postgres") == "0":
            ws.sql("CREATE DATABASE veriforge", "postgres")
        oid = ws.sql("SELECT oid FROM pg_database WHERE datname='veriforge'")
        require(oid.isdigit(), "Database identity missing.")
        ws.persist(oid=oid, phase="schema")
    if s["phase"] == "schema":
        count = ws.sql("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
        if count == "0":
            if s["snapshot"]:
                from .backup import load_backup, restore_db
                snapshot = Path(s["snapshot"])
                restore_db(ws, snapshot, load_backup(snapshot))
            else:
                ws.client("migrate")
        require(ws.sql("SELECT version_num FROM public.alembic_version") == "15edarepairjobs",
                "Unsupported or interrupted schema. Preserve the volume.")
        ws.persist(phase="grants")
    if s["phase"] == "grants":
        if ws.sql("SELECT count(*) FROM pg_roles WHERE rolname IN ('vf_writer','vf_reader')") == "0":
            ws.sql((ws.policy / "grants.sql").read_text())
        ws.persist(phase="admission")
    if s["phase"] == "admission":
        # A lost acknowledgement does not permit a second writer. Check independently
        # for committed rows, then either seal and verify, or submit to a proven empty DB.
        count = ws.sql("SELECT concat_ws(',',(SELECT count(*) FROM projects),"
                       "(SELECT count(*) FROM investigations),(SELECT count(*) FROM investigation_versions),"
                       "(SELECT count(*) FROM investigation_artifacts))")
        require(ws.sql("SELECT count(*) FROM pg_stat_activity WHERE usename='vf_writer'") == "0",
                "The prior writer may still be active.")
        intent = {"workspace": s["data_id"], "packet": PACKET, "operation": "daily-status-v1"}
        imported = not s["empty"] and not s["snapshot"]
        if imported and (count != "0,0,0,0" or "admission_intent" in s):
            require(s.get("admission_intent") == intent, "Missing or changed admission intent.")
        if count == "0,0,0,0" and imported:
            ws.persist(admission_intent=intent)
            result = ws.client("admit")
            ws.persist(writer_receipt=result)
        else:
            require(count == ("0,0,0,0" if s["empty"] else "1,1,1,114"),
                    "Partial or unexpected record. Keep the existing data for recovery.")
        ws.persist(phase="seal")
    if s["phase"] == "seal":
        ws.sql((ws.policy / "seal.sql").read_text())
        ws.persist(phase="inspect")
    if s["phase"] == "inspect":
        observed = ws.client("empty" if s["empty"] else "inspect")
        require(s.get("writer_receipt", observed) == observed, "Writer and reader disagree.")
        ws.persist(baseline=observed)
        if s["snapshot"]:
            from .backup import load_backup, verify_clone
            path = Path(s["snapshot"])
            verify_clone(ws, path, load_backup(path))
            ws.persist(clone_check="matched")
        save(ws.control / "baseline.json", observed)
        ws.persist(phase="ready")


def status(ws):
    state = ws.state
    result = dict(workspace=ws.root.name, workspace_id=ws.owner, phase=state["phase"],
                  release=ws.release["head"], trusted=state["trusted"], checked_at=int(time.time()),
                  fifo_sha256=recordings.enrolled(state),
                  database="stopped", reader="stopped", state="stopped",
                  optional={name: ("detected" if shutil.which(name) else "not on PATH")
                            for name in ("iverilog", "verilator", "vivado", "kicad-cli")},
                  provider="DeepSeek Flash disabled", usage="recorded only",
                  free_gib=shutil.disk_usage(ws.root).free // 2**30)
    if state.get("recording_change"):
        result.update(state="recovery required", access="withdrawn")
        return result
    if state["phase"] != "ready":
        result["state"] = "retired" if state["phase"] == "retired" else "setup incomplete"
        return result
    ws.vol("data")
    for role, field in (("db", "database"), ("reader", "reader")):
        service = ws.service(role)
        if service:
            result[field] = service["State"]["Status"]
            result["state"] = "partial"
    if result["reader"] == result["database"] == "running":
        probe = ws.probe()
        # The controller has no browser credential, so its own request will be unpaired
        # even when the owner's tab is connected.
        result.update(state="available" if probe["state"] == "unpaired" else probe["state"],
                      url=probe["url"], generation=probe["generation"])
    if not state["trusted"]:
        result["access"] = "withdrawn"
    elif (state.get("access_expires") or float("inf")) <= time.time():
        result["access"] = "confirm review"
    else:
        result["access"] = "approved"
    return result


def perform(ws, action):
    if action == "status":
        return status(ws)
    if action == "stop":
        return ws.stop()
    if action == "withdraw":
        # The caller revokes local session authority before contacting Docker.
        ws.stop_role("reader")
        return {"state": "withdrawn"}
    if ws.state.get("recording_change"):
        require(action == "recover", "Pending recording change. Use Recover before opening or approving.")
        return recordings.resume(ws, HOME)
    if action in ("use-installed", "rollback-release", "enroll-fifo", "withdraw-fifo"):
        return recordings.change(ws, HOME, action)
    if action == "approve":
        ws.verify_install()
        ws.persist(trusted=True, access_expires=None)
        return {"state": "approved", "release": ws.release["head"]}
    if action == "recover":
        reconcile_services(ws)
        if ws.state["phase"] != "ready":
            finish_setup(ws)
        return status(ws)
    if action == "backup":
        from .backup import backup
        require(ws.state["phase"] == "ready", "Finish setup before backup.")
        return {"state": "snapshot created", "snapshot": str(backup(ws))}
    if action == "retire-clone":
        require(ws.state.get("snapshot") and ws.state.get("clone_check") == "matched"
                and ws.state["phase"] == "ready",
                "Only a verified disposable restore can be retired.")
        ws.stop()
        ws.retire_volume("data")
        ws.persist(phase="retired", trusted=False)
        return {"state": "retired", "retained": "source, backup and clone records"}
    if action == "verify":
        ws.verify_install()
        require(ws.state["phase"] == "ready" and ws.state["trusted"], "Review this workspace first.")
        ws.ensure_db()
        data = ws.client("empty" if ws.state["empty"] else "inspect")
        require(data == ws.state["baseline"], "Stored evidence differs from baseline.")
        return {"state": "verified", "artifacts": data["artifact_count"],
                "fifo_sha256": recordings.enrolled(ws.state),
                "inventory": data.get("artifacts_sha256"), "server_start": ws.state["server_start"]}
    require(ws.state["trusted"] and (ws.state.get("access_expires") or float("inf")) > time.time(),
            "Review required. Use Approve for this workspace, then restart the reader.")
    if action == "restart-db":
        ws.stop()
    if action == "restart-api":
        ws.stop_role("reader")
    return ws.open()
