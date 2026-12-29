"""Cold checks and separately registered private custody for Controlled recovery."""
import json
import re
import shutil
from pathlib import Path

from daily.backup import _census
from daily.support import digest, files, local_path, read, require, save
from guided.privacy import private_storage
from .publications import _INVENTORY, _UUID
from .runtime import SEAL

OUTPUT = frozenset("result.json built.marker checker.py consumed.json contract.json dump.vcd environment.json "
                   "execution.log experiment.json fifo.sv job.json observed.json results.xml stimulus.json".split())


def prepare(ws, source, saved):
    private_storage(ws.profile.storage, ws.root)
    for name in ("Quarantine", "Receipts"):
        folder = ws.root / name
        if source:
            shutil.copytree(source / name, folder, symlinks=True)
            require(files(folder) == saved["custody"][name], "Restored private custody changed.")
        else:
            folder.mkdir()
        private_storage(folder)


def verify_identity(ws):
    values = ws.sql("""
        SELECT workspace_id,mode FROM recovery_cases;
        SELECT count(*) FROM pg_roles WHERE rolname IN ('vf_api','vf_worker','vf_history')
          AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls);
        SELECT count(*) FROM pg_tables WHERE schemaname='public' AND (
          NOT has_table_privilege('vf_history',tablename,'SELECT')
          OR has_table_privilege('vf_history',tablename,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER'));
        SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
          WHERE r.rolname IN ('vf_api','vf_worker','vf_history');
    """).splitlines()
    require(values == [ws.state["source_workspace"] + "|" + ws.state["mode"], "3", "0", "0"],
            "Different recovery case or database authority.")


def evidence_inventory(folder, expected):
    require(isinstance(expected, list) and len(expected) == len(OUTPUT), "Incomplete checkpoint inventory.")
    known = {f["path"]: f["sha256"] for f in expected}
    require(set(known) == OUTPUT and files(local_path(folder)) == known
            and {p.name for p in folder.iterdir()} == OUTPUT, "Unpublished file membership or bytes changed.")
    require(all(type(f["size"]) is int and f["size"] == (folder / f["path"]).stat().st_size for f in expected)
            and sum(f["size"] for f in expected) <= 10 * 1024**2, "Unexpected unpublished evidence size.")
    return known


def quarantine(ws, attempt, expected):
    """Idempotent custody step. Never promote the staged runner result."""
    require(re.fullmatch(_UUID, attempt) and set(ws.state["services"]) == {"db"},
            "Quarantine requires the stopped worker and exact attempt.")
    fence(ws)
    require(ws.sql(f"SELECT count(*) FROM attempts a JOIN recovery_cases c ON c.original_id=a.id "
                   f"WHERE a.id='{attempt}' AND c.state='fenced' AND a.execution_status='interrupted' "
                   "AND a.result IS NULL AND a.verdict IS NULL") == "1", "Lease has not been fenced.")
    source = local_path(ws.artifacts / attempt)
    folder = local_path(ws.root / "Quarantine")
    target = local_path(folder / attempt)
    intent, receipt = folder / "intent.json", folder / "receipt.json"
    record = dict(workspace_id=ws.owner, attempt_id=attempt, files=expected)
    require(source.exists() != target.exists(), "Quarantine location is ambiguous.")
    if intent.exists():
        require(read(intent) == record, "Unmatched prior custody intent.")
    else:
        require(source.is_dir() and not any(folder.iterdir()), "Unexpected custody contents.")
        evidence_inventory(source, expected)
        save(intent, record)
    if source.exists():
        require(not receipt.exists(), "Source appeared after quarantine.")
        evidence_inventory(source, expected)
        source.rename(target)
    evidence_inventory(target, expected)
    if not receipt.exists():
        save(receipt, record)
    require(read(receipt) == record, "Quarantine receipt changed.")
    return digest(receipt.read_bytes())


def fence(ws):
    require(set(ws.state["services"]) == {"db"}, "Stop the recovery roles before fencing.")
    ws.sql(SEAL)
    require(ws.sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('vf_worker','vf_api')") == "0",
            "Study writers are still connected.")


def seal(ws):
    fence(ws)
    verify_identity(ws)
    require(ws.sql(ws.count) == "0", "Unfinished attempt. Inspect this case before continuing.")
    require(_census(ws, fifo_studies=True)["schema_sha256"] == ws.state["schema"],
            "Recovery schema fingerprint differs.")
    current = json.loads(ws.sql(_INVENTORY.replace("axi_lite.published", "fifo.published")))
    pinned = {}
    for key, value in current["attempts"].items():
        require(re.fullmatch(_UUID, key), "Invalid publication.")
        refs = {r["path"]: r["sha256"] for r in value["artifacts"]}
        require(set(refs) == OUTPUT - {"result.json"} and len(value["artifacts"]) == 13,
                "Invalid result inventory.")
        refs["result.json"] = digest(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode())
        pinned.update({key + "/" + name: sha for name, sha in refs.items()})
    for key, (lease, pin) in current["exports"].items():
        require(all(re.fullmatch(_UUID, x) for x in (key, lease)), "Invalid export identity.")
        pinned[f"exports/{key}/{lease}.zip"] = pin
    actual = files(ws.artifacts)
    actual.pop(".fifo-ready", None)
    require(actual == pinned, "Recovery evidence is missing, unpublished or changed. Inspect the case.")
    folder = local_path(ws.root / "Quarantine")
    saved = json.loads(ws.sql("SELECT coalesce((SELECT payload::text FROM recovery_events "
                              "WHERE action='quarantine'),'null')"))
    if saved is not None:
        receipt = read(folder / "receipt.json")
        pin = ws.sql("SELECT request_sha256 FROM recovery_events WHERE action='quarantine'")
        require(receipt["workspace_id"] == ws.state["source_workspace"]
                and receipt == read(folder / "intent.json")
                and receipt["attempt_id"] == ws.sql("SELECT original_id FROM recovery_cases")
                and digest((folder / "receipt.json").read_bytes()) in (pin, saved.get("receipt_sha256"))
                and {p.name for p in folder.iterdir()} == {"intent.json", "receipt.json", receipt["attempt_id"]},
                "Quarantine binding changed.")
        evidence_inventory(folder / receipt["attempt_id"], receipt["files"])
    else:
        require(not any(folder.iterdir()), "Unsettled quarantine.")
    return True


def backup(ws, path):
    require(not ws.state["snapshot"], "History-only restores cannot become new sources.")
    require(ws.sql("SELECT state FROM recovery_cases") in ("fresh", "sealed", "cancelled"),
            "An unsettled case cannot be backed up as complete.")
    private_storage(path.parent, path, path / "database.dump")
    custody = {}
    for name in ("Quarantine", "Receipts"):
        source = local_path(ws.root / name)
        custody[name] = files(source)
        shutil.copytree(source, path / name, symlinks=True)
        require(files(source) == files(path / name) == custody[name], "Custody changed during backup.")
    return dict(custody=custody, mode=ws.state["mode"], source_workspace=ws.owner)


def verify_backup(path, saved):
    private_storage(path.parent, path, path / "database.dump")
    require(saved["mode"] in {"control", "drill"} and saved["id"] == saved["source_workspace"]
            and saved["release"]["profile"] == "recovery"
            and set(saved["custody"]) == {"Quarantine", "Receipts"}, "Invalid recovery backup.")
    for name, inventory in saved["custody"].items():
        require(files(local_path(path / name)) == inventory, "Private backup custody changed.")
