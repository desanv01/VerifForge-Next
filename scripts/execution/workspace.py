"""Registered, physically separate studies and verified cold snapshots."""
import os
from pathlib import Path
import re
import secrets
import shutil

from daily.backup import _census, _CONNECTION, _verified_dump
from daily.support import HOME, ROOT, digest, docker, engine, exclusive, files, local_path, read, require, save
from daily.workspace import reconcile_services
from .profile import FIFO, GUIDED, RISCV, FIRMWARE, RECOVERY, VIVADO, MARKERS, PROFILES, for_action
from .runtime import StudyRuntime, ROLES

DEFAULT = FIFO.default


def _compatible_riscv(current, candidate):
    # Saved publications bind the producer modules, profile and installed tool identities.
    # A release change must never reinterpret valid history as damaged evidence.
    for field in ("simulator_inputs", "toolchain", "versions"):
        require(current.get(field) and current[field] == candidate.get(field),
                "Study producer or validator changed. Keep this release and use a separate workspace.")


def select(root, profile=FIFO):
    mark = read(root / f"{profile.slug}.json")
    key = mark["id"]
    require(re.fullmatch("[0-9a-f]{32}", key) and mark == {"id": key, "format": f"{profile.slug}.v1"},
            "Invalid study workspace marker.")
    ws = StudyRuntime(read(profile.storage / "Registry" / (key + ".json")), profile)
    require(ws.root == root and ws.owner == key and ws.release.get("profile", "fifo") == profile.slug, "Select the original registered study workspace.")
    return ws


def snapshot_info(path, profile=FIFO):
    path = local_path(path)
    require(path.parent == profile.storage / "Backups" and re.fullmatch("[a-f0-9]{32}", path.name),
            "Choose a registered study snapshot.")
    pointer = read(profile.storage / "BackupRegistry" / (path.name + ".json"))
    header = path / "manifest.json"
    if profile == GUIDED:
        from guided.privacy import private_storage
        private_storage(profile.storage, path.parent, path, header, path / "database.dump")
    saved = read(header)
    require(pointer["sha256"] == digest(header.read_bytes()) and saved["snapshot"] == path.name
            and saved["artifacts"] == files(local_path(path / "artifacts")), "Backup was modified.")
    if profile == RECOVERY:
        from .recovery_custody import verify_backup
        verify_backup(path, saved)
    return saved, _verified_dump(path, saved)


def snapshot(ws):
    require(not ws.state["services"], "Stop studies before making a backup.")
    if ws.profile == GUIDED:
        require(not (ws.record.parent / ws.owner / "custody" / "unsettled.json").exists(),
                "Choose M on the original installed release to reconcile the local receipt first.")
    ws.verify_install()
    server = ws.ensure_db()
    try:
        require(ws.seal(), "Missing or damaged evidence. Inspect history before taking a new backup.")
        census = _census(ws, fifo_studies=True)
        inventory = files(ws.artifacts)
        path = ws.profile.storage / "Backups" / secrets.token_hex(16)
        local_path(path).mkdir(parents=True, exist_ok=False)
        if ws.profile == GUIDED:
            from guided.privacy import private_storage
            private_storage(GUIDED.storage, path.parent, path)
            # Check the inherited descriptor on the actual file while it is empty.
            (path / "database.dump").touch(exist_ok=False)
            private_storage(path / "database.dump")
        raw = docker("exec", "--user", "70:70", server, "pg_dump", *_CONNECTION,
                     "--format=custom", "--schema=public", "--no-security-labels", "--no-comments",
                     step="Create private study snapshot", limit=120)
        with (path / "database.dump").open("r+b" if ws.profile == GUIDED else "xb") as stream:
            require(os.fstat(stream.fileno()).st_size == 0, "Unexpected data in new snapshot.")
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        shutil.copytree(ws.artifacts, path / "artifacts", symlinks=True)
        require(files(ws.artifacts) == inventory == files(path / "artifacts")
                and _census(ws, fifo_studies=True) == census, "Evidence changed during backup.")
        custody = {}
        if ws.profile == VIVADO:
            custody["source_workspace"] = ws.state["source_workspace"]
        if ws.profile == RECOVERY:
            from .recovery_custody import backup
            custody = backup(ws, path)
        save(path / "manifest.json", dict(id=ws.owner, cluster=ws.state["cluster"], snapshot=path.name,
             dump_bytes=len(raw), dump_sha256=digest(raw), release=ws.release, census=census, artifacts=inventory,
             **({"source_workspace": ws.sql(f"SELECT workspace_id FROM {ws.profile.slug}_slot WHERE id=1 AND version=1")}
                if ws.profile in (RISCV, FIRMWARE) else {}),
             **({"mode": ws.state["mode"]} if ws.profile == GUIDED else {}), **custody))
        save(ws.profile.storage / "BackupRegistry" / (path.name + ".json"),
             {"sha256": digest((path / "manifest.json").read_bytes())})
        snapshot_info(path, ws.profile)
        ws.persist(last_snapshot=str(path))
        return {"state": "verified snapshot", "snapshot": str(path)}
    finally:
        ws.stop()


def create(root, engine_id, source=None, profile=FIFO, *, rehearsal=False):
    require(root.parent != root and not root.is_relative_to(ROOT)
            and not any(root.is_relative_to(p.storage) for p in PROFILES)
            and not any(root.is_relative_to(HOME / d) for d in ("Registry", "Backups", "BackupRegistry"))
            and not root.exists(), "Use a new personal folder outside project and controller storage.")
    require(not any((p / marker).exists() for p in root.parents for marker in MARKERS),
            "Nested workspace refused.")
    saved = snapshot_info(source, profile)[0] if source else None
    release = saved["release"] if saved else read(profile.installed)
    require(release.get("profile", "fifo") == profile.slug and release["engine"] == engine_id and release["policy"] == files(profile.policy), "Review installation first.")
    key = secrets.token_hex(16)
    ws = StudyRuntime(dict(root=str(root), id=key, data_id=key, phase="creating", services={}, volumes={},
                          compute=False, release=release, snapshot=str(source) if source else None,
                          **({"mode": saved["mode"] if saved else ("rehearsal" if rehearsal else "live")}
                             if profile == GUIDED else {})), profile)
    if profile == VIVADO:
        ws.state.update(mode="rehearsal", source_workspace=saved["source_workspace"] if saved else key)
    if profile == RECOVERY:
        ws.state.update(mode=saved["mode"] if saved else ("drill" if rehearsal else "control"),
                        source_workspace=saved["source_workspace"] if saved else key)
    root.mkdir(parents=True, exist_ok=False)
    if profile == RECOVERY:
        from .recovery_custody import prepare
        prepare(ws, source, saved)
    ws.control.mkdir(parents=True)
    shutil.copytree(profile.policy, ws.policy)
    if saved:
        shutil.copytree(source / "artifacts", ws.artifacts, symlinks=True)
    else:
        ws.artifacts.mkdir()
    ws.verify_install()
    ws.persist()
    save(root / f"{profile.slug}.json", {"format": f"{profile.slug}.v1", "id": key})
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
                saved, raw = snapshot_info(Path(state["snapshot"]), ws.profile)
                require(ws.owner != saved["id"] and state["cluster"] != saved["cluster"],
                        "A restore needs a new physical workspace.")
                docker("exec", "-i", "--user", "70:70", server, "pg_restore", *_CONNECTION,
                       "--single-transaction", "--exit-on-error", "--schema=public",
                       data=raw, step="Restore study snapshot", limit=120)
            else:
                ws.client("migrate")
        require(ws.sql("SELECT version_num FROM alembic_version") == "15edarepairjobs", "Schema needs review.")
        if not state["snapshot"]:
            if ws.profile == VIVADO and ws.sql("SELECT to_regclass('public.vivado_studies') IS NULL") == "t":
                ws.sql(f"SET vf.vivado_workspace = '{ws.owner}';\n"
                       + (ws.policy / "schema-v1.sql").read_text(encoding="utf-8"))
            if ws.profile == RECOVERY and ws.sql("SELECT to_regclass('public.recovery_cases') IS NULL") == "t":
                require(state["mode"] in ("drill", "control"), "Unknown recovery mode.")
                ws.sql(f"SET vf.recovery_workspace = '{ws.owner}'; SET vf.recovery_mode = '{state['mode']}';\n"
                       + (ws.policy / "schema-v1.sql").read_text(encoding="utf-8"))
            if ws.profile == GUIDED and ws.sql("SELECT to_regclass('public.guided_slot') IS NULL") == "t":
                ws.sql(f"SET vf.guided_mode = '{state['mode']}';\n"
                       + (ws.policy / "schema-v1.sql").read_text(encoding="utf-8"))
            if ws.profile in (RISCV, FIRMWARE):
                if ws.sql(f"SELECT to_regclass('public.{ws.profile.slug}_slot') IS NULL") == "t":
                    ws.sql(f"SET vf.{ws.profile.slug}_workspace = '{ws.owner}';\n"
                           + (ws.policy / "schema-v1.sql").read_text(encoding="utf-8"))
            elif ws.profile != VIVADO:
                ws.admin("seed")
        if ws.sql("SELECT count(*) FROM pg_roles WHERE rolname IN ('vf_api','vf_worker','vf_history')") == "0":
            ws.sql((ws.policy / "roles.sql").read_text(encoding="utf-8"))
        if ws.profile == GUIDED:
            from guided.privacy import verify_roles
            verify_roles(ws)
            require(ws.sql("SELECT mode FROM guided_slot WHERE id=1 AND version=1") == state["mode"],
                    "Guided mode or schema version mismatch.")
        if ws.profile in (RISCV, FIRMWARE):
            expected = (snapshot_info(Path(state["snapshot"]), ws.profile)[0]["source_workspace"]
                        if state["snapshot"] else ws.owner)
            require(ws.sql(f"SELECT workspace_id FROM {ws.profile.slug}_slot WHERE id=1 AND version=1") == expected,
                    "Study workspace or schema version mismatch.")
        if ws.profile == VIVADO:
            from .vivado_host import verify_identity
            verify_identity(ws)
        if ws.profile == RECOVERY:
            from .recovery_custody import verify_identity
            verify_identity(ws)
        census = _census(ws, fifo_studies=True)
        if state["snapshot"]:
            saved, _ = snapshot_info(Path(state["snapshot"]), ws.profile)
            require(census == saved["census"] and files(ws.artifacts) == saved["artifacts"]
                    and ws.release == saved["release"], "Restored records do not match.")
        ws.persist(phase="ready", schema=census["schema_sha256"])
    return {"state": state["phase"], "workspace_id": ws.owner,
            "restore_verified": bool(state["snapshot"]), "workspace": str(ws.root)}


def run(args):
    profile = for_action(args.action)
    action = args.action.removeprefix(profile.slug + "-")
    if profile == RECOVERY:
        from .recovery import perform
        return perform(args, action)
    if action == "install":
        from daily.install import install
        return install(args.online, execution=True, profile=profile)
    root = local_path(args.workspace)
    require(root.name and root.name.isprintable() and len(root.name) <= 128, "Invalid study workspace name.")
    with exclusive(HOME / "Locks" / digest(str(root).casefold().encode())):
        engine_id = engine()
        if action in {"create", "restore"}:
            require(action == "create" or args.snapshot, "Select a snapshot for restore.")
            new = create(root, engine_id, local_path(args.snapshot) if action == "restore" else None,
                         profile, rehearsal=getattr(args, "rehearsal", False))
            try:
                return setup(new)
            finally:
                if profile == VIVADO:
                    new.stop()
        ws = select(root, profile)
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
            details = {}
            if profile == VIVADO:
                from .vivado_host import capacity, discovery
                details = dict(capacity=capacity(root), restored=bool(ws.state["snapshot"]),
                               mode="rehearsal", native=discovery())
            if profile == FIRMWARE:
                from .firmware import capacity
                details = {"capacity": capacity(root), "restored": bool(ws.state["snapshot"])}
            return {**details, **({"mode": ws.state["mode"], "restored": bool(ws.state["snapshot"])}
                       if profile == GUIDED else {}), "workspace": str(root), "workspace_id": ws.owner, "state": ws.state["phase"],
                    "publications": ws.state.get("publications"),
                    "release": ws.release["head"], "roles": roles, "compute": ws.state.get("compute"),
                    "workspace_free_bytes": shutil.disk_usage(root).free,
                    "simulator_image": ws.release["simulator"], "versions": ws.release.get("versions")}
        require(ws.state["phase"] == "ready", "Use workspace recovery first.")
        if profile == GUIDED and action == "provider":
            from guided.bridge import process
            return process(ws, args.json)
        if action == "backup":
            return snapshot(ws)
        if action in {"use-installed", "rollback"}:
            require(not ws.state["services"], "Stop studies first.")
            if profile == GUIDED:
                require(not (ws.record.parent / ws.owner / "custody" / "unsettled.json").exists(),
                        "Reconcile the local receipt before switching releases.")
            saved, _ = snapshot_info(Path(ws.state.get("last_snapshot") or "."), profile)
            require(saved["id"] == ws.owner and saved["artifacts"] == files(ws.artifacts),
                    "A current verified backup is required.")
            ws.verify_install()
            ws.ensure_db()
            try:
                if profile == GUIDED:
                    from guided.privacy import verify_roles
                    verify_roles(ws)
                require(_census(ws, fifo_studies=True) == saved["census"],
                        "Saved studies changed. Create a fresh backup.")
            finally:
                ws.stop()
            release = read(profile.installed) if action == "use-installed" else ws.state.get("previous")
            require(release and release.get("profile", "fifo") == profile.slug and release["engine"] == engine_id and release["pg"] == ws.release["pg"]
                    and release["policy"] == ws.release["policy"], "Release needs a separate migration.")
            if profile in (RISCV, FIRMWARE, VIVADO):
                _compatible_riscv(ws.release, release)
                if profile == FIRMWARE:
                    from .firmware import reader_identity
                    require(ws.release["simulator"] == release["simulator"] and
                            reader_identity(ws.release["image"]) == reader_identity(release["image"]),
                            "Firmware simulator or evidence reader changed. Use a separate workspace.")
            ws.release = release
            ws.verify_install()
            ws.persist(previous=ws.state["release"], release=release)
            return {"state": "selected", "release": release["head"]}
        if action == "restart-api":
            return ws.restart_api()
        require(action in {"history", "enable"}, "Unknown study action.")
        return ws.open(compute=action == "enable")
