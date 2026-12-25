"""Registered, physically separate FIFO studies and verified cold snapshots."""
import os
from pathlib import Path
import re
import secrets
import shutil

from daily.backup import _census, _CONNECTION, _verified_dump
from daily.support import HOME, ROOT, digest, docker, engine, exclusive, files, local_path, read, require, save
from daily.workspace import reconcile_services
from .install import ACTIVE
from .runtime import FifoRuntime, ROLES

DEFAULT = HOME / "Workspaces" / "FIFO studies"
REGISTRY = HOME / "FIFO" / "Registry"
BACKUPS = HOME / "FIFO" / "Backups"
POLICY = ROOT / "infra/app/execution"


def select(root):
    mark = read(root / "fifo.json")
    key = mark["id"]
    require(re.fullmatch("[0-9a-f]{32}", key) and mark == {"id": key, "format": "fifo.v1"},
            "Invalid FIFO workspace marker.")
    ws = FifoRuntime(read(REGISTRY / (key + ".json")))
    require(ws.root == root and ws.owner == key, "Select the original registered FIFO workspace.")
    return ws


def snapshot_info(path):
    path = local_path(path)
    require(path.parent == BACKUPS and re.fullmatch("[a-f0-9]{32}", path.name),
            "Choose a registered FIFO snapshot.")
    pointer = read(HOME / "FIFO/BackupRegistry" / (path.name + ".json"))
    header = path / "manifest.json"
    saved = read(header)
    require(pointer["sha256"] == digest(header.read_bytes()) and saved["snapshot"] == path.name
            and saved["artifacts"] == files(local_path(path / "artifacts")), "Backup was modified.")
    return saved, _verified_dump(path, saved)


def snapshot(ws):
    require(not ws.state["services"], "Stop FIFO studies before making a backup.")
    ws.verify_install()
    server = ws.ensure_db()
    try:
        ws.seal()
        census = _census(ws, fifo_studies=True)
        inventory = files(ws.artifacts)
        path = BACKUPS / secrets.token_hex(16)
        local_path(path).mkdir(parents=True, exist_ok=False)
        raw = docker("exec", "--user", "70:70", server, "pg_dump", *_CONNECTION,
                     "--format=custom", "--schema=public", "--no-security-labels", "--no-comments",
                     step="Create private FIFO snapshot", limit=120)
        with (path / "database.dump").open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copytree(ws.artifacts, path / "artifacts", symlinks=True)
        require(files(ws.artifacts) == inventory == files(path / "artifacts")
                and _census(ws, fifo_studies=True) == census, "Evidence changed during backup.")
        save(path / "manifest.json", dict(id=ws.owner, cluster=ws.state["cluster"], snapshot=path.name,
             dump_bytes=len(raw), dump_sha256=digest(raw), release=ws.release, census=census, artifacts=inventory))
        save(HOME / "FIFO/BackupRegistry" / (path.name + ".json"),
             {"sha256": digest((path / "manifest.json").read_bytes())})
        snapshot_info(path)
        ws.persist(last_snapshot=str(path))
        return {"state": "verified snapshot", "snapshot": str(path)}
    finally:
        ws.stop()


def create(root, engine_id, source=None):
    require(root.parent != root and not root.is_relative_to(ROOT) and not root.is_relative_to(HOME / "FIFO")
            and not root.is_relative_to(HOME / "Registry") and not root.is_relative_to(HOME / "Backups")
            and not root.exists(), "Use a new personal folder outside project and controller storage.")
    require(not any((p / marker).exists() for p in root.parents for marker in ("workspace.json", "fifo.json")),
            "Nested workspace refused.")
    saved = snapshot_info(source)[0] if source else None
    release = saved["release"] if saved else read(ACTIVE)
    require(release["engine"] == engine_id and release["policy"] == files(POLICY), "Review installation first.")
    key = secrets.token_hex(16)
    ws = FifoRuntime(dict(root=str(root), id=key, data_id=key, phase="creating", services={}, volumes={},
                          compute=False, release=release, snapshot=str(source) if source else None))
    root.mkdir(parents=True, exist_ok=False)
    ws.control.mkdir(parents=True)
    shutil.copytree(POLICY, ws.policy)
    if saved:
        shutil.copytree(source / "artifacts", ws.artifacts, symlinks=True)
    else:
        ws.artifacts.mkdir()
    ws.verify_install()
    ws.persist()
    save(root / "fifo.json", {"format": "fifo.v1", "id": key})
    return ws


def setup(ws):
    state = ws.state
    ws.verify_install()
    if state["phase"] == "creating":
        require(not state["volumes"], "Initialization uncertain. Retain storage and inspect before continuing.")
        ws.initialize_data()
    server = ws.ensure_db()
    if state["phase"] == "initialized":
        if ws.sql("SELECT count(*) FROM pg_database WHERE datname='veriforge'", "postgres") == "0":
            ws.sql("CREATE DATABASE veriforge", "postgres")
        ws.persist(oid=ws.sql("SELECT oid FROM pg_database WHERE datname='veriforge'"), phase="schema")
    if state["phase"] == "schema":
        if ws.sql("SELECT count(*) FROM pg_tables WHERE schemaname='public'") == "0":
            if state["snapshot"]:
                saved, raw = snapshot_info(Path(state["snapshot"]))
                require(ws.owner != saved["id"] and state["cluster"] != saved["cluster"],
                        "A restore needs a new physical workspace.")
                docker("exec", "-i", "--user", "70:70", server, "pg_restore", *_CONNECTION,
                       "--single-transaction", "--exit-on-error", "--schema=public",
                       data=raw, step="Restore FIFO snapshot", limit=120)
            else:
                ws.client("migrate")
        require(ws.sql("SELECT version_num FROM alembic_version") == "15edarepairjobs", "Schema needs review.")
        if not state["snapshot"]:
            ws.admin("seed")
        if ws.sql("SELECT count(*) FROM pg_roles WHERE rolname IN ('vf_api','vf_worker','vf_history')") == "0":
            ws.sql((ws.policy / "roles.sql").read_text())
        census = _census(ws, fifo_studies=True)
        if state["snapshot"]:
            saved, _ = snapshot_info(Path(state["snapshot"]))
            require(census == saved["census"] and files(ws.artifacts) == saved["artifacts"]
                    and ws.release == saved["release"], "Restored records do not match.")
        ws.persist(phase="ready", schema=census["schema_sha256"])
    return {"state": state["phase"], "workspace_id": ws.owner,
            "restore_verified": bool(state["snapshot"]), "workspace": str(ws.root)}


def run(args):
    action = args.action.removeprefix("fifo-")
    if action == "install":
        from daily.install import install
        return install(args.online, execution=True)
    root = local_path(args.workspace)
    require(root.name and root.name.isprintable() and len(root.name) <= 128, "Invalid FIFO workspace name.")
    with exclusive(HOME / "Locks" / digest(str(root).casefold().encode())):
        engine_id = engine()
        if action in {"create", "restore"}:
            require(action == "create" or args.snapshot, "Select a snapshot for restore.")
            return setup(create(root, engine_id, local_path(args.snapshot) if action == "restore" else None))
        ws = select(root)
        require(engine_id == ws.release["engine"], "Check Docker Desktop engine identity.")
        if action == "recover":
            reconcile_services(ws)
            if ws.state["phase"] != "ready":
                return setup(ws)
            return ws.stop(cancel=True)
        if action in {"stop", "cancel-stop"}:
            return ws.stop(cancel=action == "cancel-stop")
        if action == "status":
            roles = {}
            for role in ("db", *ROLES):
                obj = ws.service(role)
                roles[role] = obj["State"]["Status"] if obj else "stopped"
            return {"workspace": str(root), "workspace_id": ws.owner, "state": ws.state["phase"],
                    "release": ws.release["head"], "roles": roles, "compute": ws.state.get("compute")}
        require(ws.state["phase"] == "ready", "Use FIFO recovery first.")
        if action == "backup":
            return snapshot(ws)
        if action in {"use-installed", "rollback"}:
            require(not ws.state["services"], "Stop FIFO studies first.")
            saved, _ = snapshot_info(Path(ws.state.get("last_snapshot") or "."))
            require(saved["id"] == ws.owner and saved["artifacts"] == files(ws.artifacts),
                    "A current verified backup is required.")
            ws.verify_install()
            ws.ensure_db()
            try:
                require(_census(ws, fifo_studies=True) == saved["census"],
                        "Saved studies changed. Create a fresh FIFO backup.")
            finally:
                ws.stop()
            release = read(ACTIVE) if action == "use-installed" else ws.state.get("previous")
            require(release and release["engine"] == engine_id and release["pg"] == ws.release["pg"]
                    and release["policy"] == ws.release["policy"], "Release needs a separate migration.")
            ws.release = release
            ws.verify_install()
            ws.persist(previous=ws.state["release"], release=release)
            return {"state": "selected", "release": release["head"]}
        if action == "restart-api":
            require(ws.state["services"].get("api") and ws.sql(
                "SELECT count(*) FROM attempts WHERE execution_status IN ('queued','running')") == "0",
                "Restart requires an idle API.")
            ws.stop_role("api")
            ws._start("api")
            return ws.probe(45)
        require(action in {"history", "enable"}, "Unknown FIFO action.")
        return ws.open(compute=action == "enable")
