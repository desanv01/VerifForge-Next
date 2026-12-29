"""Create inert review bytes from an already reconciled, authorized recovery.

No path, database connection or unpacking is accepted here. The offline custodian
owns identity checks, fresh restore, scope approval and private registration.
"""
import hashlib
import io
import re
import zipfile

from .journal import digest, encoded, require


def project(workspace, campaigns, tables, checks, unmatched, witness):
    """Each verified member must have one owner and independent size/digest."""
    rows, downloads, quarantine = [], [], []
    bodies = {}
    remaining = dict(witness)
    require(len(remaining) == len(witness) and all(c["match"] for c in checks))

    def add(name, raw, version=""):
        require(type(raw) is bytes)
        key = digest([version, name])
        require(key not in bodies)
        bodies[key] = raw
        downloads.append(dict(id=key, name=name, size=len(raw),
                              sha256=hashlib.sha256(raw).hexdigest()))
        return key

    for index, pair in enumerate(campaigns, 1):
        row, members = pair
        require(row["id"] == row["version"] and "artifacts" not in row)
        links = []
        for pos, (source, body) in enumerate(sorted(members.items()), 1):
            require(source in remaining)
            expected = remaining.pop(source)
            require(expected == (row["id"], len(body), hashlib.sha256(body).hexdigest()))
            # No source paths or executable download extensions in the browser.
            leaf = re.sub(r"[^A-Za-z0-9_.-]", "-", source.split("/")[-1])[:110]
            if not leaf.endswith((".txt", ".zip", ".json")):
                leaf += ".txt"
            links.append(add(f"{index:02}-{pos:02}-{leaf}", body, row["version"]))
        rows.append(dict(row, artifacts=links))
    require(not remaining)
    for index, item in enumerate(unmatched, 1):
        size, fingerprint = item
        require(type(size) is int and size >= 0 and re.fullmatch("[a-f0-9]{64}", fingerprint))
        quarantine.append(dict(id=f"Unlinked-{index:02}",
                               reason=f"No verified campaign membership. Retained privately. {size} bytes. SHA-256 {fingerprint}"))
    summary = {
        "Source": "Historical revision 7",
        "Recovery": "Revision 15, independently restored",
        "Campaigns": str(len(rows)),
        "Replays": str(sum(bool(row["parent"]) for row in rows)),
        "Verified files": str(len(downloads)),
        "Unlinked files": str(len(quarantine)),
    }
    evidence = dict(investigations=rows, tables=tables, checks=checks, summary=summary,
                    quarantine=quarantine, downloads=downloads)
    state = dict(runId=workspace, revision="15", generation=1, operations=[], evidence=evidence)
    add("verification.json", encoded(dict(state, provenance="historical", decision="read-only")))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for f in downloads:
            archive.writestr(zipfile.ZipInfo(f["name"]), bodies[f["id"]])
    add("evidence.zip", buf.getvalue())
    return encoded(state), bodies
