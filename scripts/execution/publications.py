"""Reconcile AXI or Guided FIFO files only under the controller lock with both writers stopped."""
import json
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
