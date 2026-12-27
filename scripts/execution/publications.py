"""Reconcile installed evidence only under the controller lock with both writers stopped."""
import json
from pathlib import PurePosixPath
import re
import secrets

from daily.support import files, local_path, require, save

_UUID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"
_INVENTORY = """
SELECT json_build_object(
  'attempts', (SELECT coalesce(json_object_agg(a.id,a.result),'{}') FROM attempts a
    WHERE a.execution_status='completed' AND EXISTS
      (SELECT FROM run_events e WHERE e.campaign_id=a.campaign_id
         AND e.kind='axi_lite.published' AND e.payload->>'attempt_id'=a.id)),
  'exports', (SELECT coalesce(json_object_agg(id,json_build_array(lease,sha256)),'{}')
    FROM evidence_exports WHERE status='completed'));
"""


def reconcile(ws, *, guided=False):
    require(set(ws.state["services"]) == {"db"}, "Stop study roles before checking files.")
    root = ws.artifacts
    require(local_path(root) == ws.root / "artifacts", "Check the registered evidence folder.")
    query = _INVENTORY.replace("axi_lite.published", "fifo.published") if guided else _INVENTORY
    records = json.loads(ws.sql(query))
    expected = records["attempts"]
    exports = records["exports"]
    require(all(re.fullmatch(_UUID, key) for key in (*expected, *exports)), "Unknown publication ID.")
    # Refuse links before moving anything. Never move a published attempt,
    # even if it is unreadable. History must retain the exact failure.
    inventory = files(root)
    missing, damaged, orphans = [], [], []
    for key, result in expected.items():
        names = {item["path"]: item["sha256"] for item in result["artifacts"]}
        actual = {k.split("/", 1)[1]: v for k, v in inventory.items() if k.startswith(key + "/")}
        if not (set(names) | {"result.json"}) <= actual.keys():
            missing.append(key)
        elif ({p.name for p in (root / key).iterdir()} != set(names) | {"result.json"}
              or any(actual[n] != h for n, h in names.items())):
            damaged.append(key)
        else:
            path = root / key / "result.json"
            # PostgreSQL JSON preserves the insertion order of the worker's
            # model_dump. Match the indented UTF-8 wire form, including types
            # and whitespace. A comparison of parsed dicts erases both.
            wire = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False).encode()
            if path.stat().st_size != len(wire) or path.read_bytes() != wire:
                damaged.append(key)
    for key, (lease, sha) in exports.items():
        require(re.fullmatch(_UUID, lease), "Unknown export lease.")
        item = "exports/" + key + "/" + lease + ".zip"
        if item not in inventory:
            missing.append(key)
        elif inventory[item] != sha:
            damaged.append(key)

    for path in root.iterdir():
        if path.name in expected or path.name == (".fifo-ready" if guided else ".axi_lite-ready"):
            continue
        if path.name == "exports" and path.is_dir():
            for directory in path.iterdir():
                if directory.name not in exports:
                    orphans.append(directory)
                elif directory.is_dir():
                    name = exports[directory.name][0] + ".zip"
                    orphans.extend(f for f in directory.iterdir() if f.name != name)
        elif re.fullmatch(_UUID + r"|\.pending-" + _UUID + r"-[a-z0-9_]+|\.health-[a-z0-9_]+", path.name):
            orphans.append(path)
        else:
            damaged.append("unexpected entry")

    return _retain(ws, root, missing, damaged, orphans)


def reconcile_riscv(ws):
    return reconcile_study(ws, "riscv")


def reconcile_study(ws, family):
    """Match the complete job tree. Only quarantine uncommitted top-level publications."""
    require(family in ("riscv", "firmware"), "Unknown study publication.")
    require(set(ws.state["services"]) == {"db"}, "Stop study roles before checking files.")
    root = ws.artifacts
    require(local_path(root) == ws.root / "artifacts", "Check the registered evidence folder.")
    census = json.loads(ws.sql(f"""SELECT json_build_object(
        'versions', (SELECT coalesce(json_agg(json_build_array(coalesce(j.id,v.job_id),j.status,
                     v.id,v.report_sha256,v.manifest_sha256,v.export_sha256)),'[]')
                     FROM {family}_jobs j FULL JOIN {family}_versions v ON j.id=v.job_id
                     WHERE j.status='completed' OR v.job_id IS NOT NULL),
        'files', (SELECT coalesce(json_agg(json_build_array(job_id,version_id,path,sha256,size)),
                     '[]') FROM {family}_artifacts))"""))
    wanted, versions, invalid = {}, {}, set()
    for job, status, version, report, manifest, export in census["versions"]:
        require(re.fullmatch(_UUID, job) and job not in wanted, "Invalid study version metadata.")
        wanted[job] = {}
        versions[job] = version, {"report.json": report, "manifest.json": manifest, "export.zip": export}
        if not version or status not in {"completed", "failed"}:
            invalid.add(job)
    for job, version, path, sha, size in census["files"]:
        require(re.fullmatch(_UUID, job) and re.fullmatch(r"[a-zA-Z0-9_./-]+", path)
                and not set(path.split("/")).intersection({"", ".", ".."})
                and re.fullmatch("[a-f0-9]{64}", sha) and type(size) is int and size >= 0,
                "Invalid study publication metadata.")
        if job not in versions or versions[job][0] != version:
            invalid.add(job)
        group = wanted.setdefault(job, {})
        require(path not in group, "Duplicate study file reference.")
        group[path] = (sha, size)
    actual = files(root)
    missing, damaged, orphans = [], [], []
    for job, entries in wanted.items():
        expected = {job + "/" + key for key in entries}
        parents = {parent.as_posix() for key in expected for parent in PurePosixPath(key).parents
                   if parent.as_posix() not in (".", job)}
        if not {"report.json", "manifest.json", "export.zip"} <= entries.keys() or not expected <= actual.keys():
            missing.append(job)
        elif (job in invalid or any(entries[key][0] != pin for key, pin in versions[job][1].items())
              or {p.relative_to(root).as_posix() for p in (root / job).rglob("*") if p.is_dir()} != parents
              or {p for p in actual if p.startswith(job + "/")} != expected
              or any(actual[job + "/" + key] != sha or (root / job / key).stat().st_size != size
                     for key, (sha, size) in entries.items())):
            damaged.append(job)
    for item in root.iterdir():
        if item.name in wanted or (item.name == f".{family}-ready" and item.is_file()):
            continue
        if re.fullmatch(_UUID + r"|\.pending-" + _UUID + r"-[a-z0-9_]+|\.health-[a-z0-9_]+", item.name):
            orphans.append(item)
        else:
            damaged.append("unexpected entry")
    return _retain(ws, root, missing, damaged, orphans)


def _retain(ws, root, missing, damaged, orphans):
    quarantine = ws.root / "Quarantine"
    require(local_path(quarantine) == quarantine, "Invalid quarantine directory.")
    if orphans:
        # These bytes have no publication in PostgreSQL. Keep their original
        # paths and digests outside the mounted evidence and snapshot trees.
        dest = quarantine / secrets.token_hex(16)
        require(local_path(dest) == dest, "Invalid quarantine directory.")
        dest.mkdir(parents=True, exist_ok=False)
        for path in orphans:
            relative = path.relative_to(root)
            target = dest / "retained" / relative
            require(local_path(path) == path and path.is_relative_to(root)
                    and local_path(target) == target and target.is_relative_to(dest),
                    "Study publication path changed.")
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
        save(dest / "inventory.json", {"workspace": ws.owner, "files": files(dest / "retained")})
    quarantined = len(list(quarantine.iterdir())) if quarantine.is_dir() else 0
    ws.persist(publications={"missing": missing, "damaged": damaged, "quarantines": quarantined})
    return not missing and not damaged
