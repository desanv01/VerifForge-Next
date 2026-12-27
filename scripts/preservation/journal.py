"""One private, launcher-locked rehearsal. No engine or application imports."""

import hashlib
import json
import os
import re
import stat
import tempfile
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path


ACTIVE = {"running", "cancelling"}
TERMINAL = {"completed", "failed", "cancelled", "timed_out", "interrupted"}
FORMATS = {".json": "application/json", ".txt": "text/plain", ".zip": "application/zip"}
SLUG = re.compile(r"[a-zA-Z0-9_-]{1,128}")
DIGEST = re.compile(r"[a-f0-9]{64}")
MAX_DOWNLOAD = 17 * 1024 * 1024
MAX_JOURNAL = 4 * 1024 * 1024


def timestamp(seconds=None):
    moment = datetime.now(UTC) if seconds is None else datetime.fromtimestamp(seconds, UTC)
    return moment.isoformat(timespec="milliseconds")


def encoded(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated key")
    return result


def require(condition):
    if not condition:
        raise ValueError("Invalid rehearsal record")


def read_file(path: Path, limit: int) -> bytes:
    """Read a bounded ordinary member by exact name inside a trusted directory."""
    require(not path.parent.is_symlink() and not path.parent.is_junction())
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= limit)
    require(not getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    with path.open("rb") as handle:
        require(os.path.samestat(before, os.fstat(handle.fileno())))
        contents = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
        require(before.st_size == len(contents) == after.st_size)
        require(before.st_mtime_ns == after.st_mtime_ns and after.st_nlink == 1)
    require(os.path.samestat(before, path.lstat()))
    return contents


def _replace(path, data):
    require(len(data) <= MAX_JOURNAL)
    # Keep incomplete staging on failure. Only the atomically installed name is authoritative.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".journal-", delete=False) as stage:
        stage.write(data)
        stage.flush()
        os.fsync(stage.fileno())
    os.replace(stage.name, path)
    if os.name != "nt":
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    require(read_file(path, MAX_JOURNAL) == data)


def _text(value):
    return isinstance(value, str) and len(value) <= 2048 and value.isprintable()


def check_evidence(evidence, published):
    shapes = {
        "tables": {"name": str, "rows": int, "sha256": str},
        "checks": {"name": str, "expected": str, "observed": str, "match": bool},
        "investigations": {"id": str, "project": str, "version": str, "parent": str,
                           "sha256": str, "artifacts": list},
        "quarantine": {"id": str, "reason": str},
        "downloads": {"id": str, "name": str, "size": int, "sha256": str},
    }
    require(isinstance(evidence, dict) and set(evidence) <= {*shapes, "summary"})
    summary = evidence.get("summary", {})
    require(isinstance(summary, dict) and all(_text(k) and _text(v) for k, v in summary.items()))
    for group, shape in shapes.items():
        rows = evidence.get(group, [])
        require(isinstance(rows, list))
        for row in rows:
            require(isinstance(row, dict) and row.keys() == shape.keys())
            for key, kind in shape.items():
                value = row[key]
                require(type(value) is kind)
                if kind is str:
                    require(_text(value))
                if kind is int:
                    require(value >= 0)
            if "sha256" in row:
                require(DIGEST.fullmatch(row["sha256"]))
    ids = set()
    names = set()
    for item in evidence.get("downloads", []):
        require(published and SLUG.fullmatch(item["id"]) and item["id"].lower() not in names)
        require(not Path(item["id"]).is_reserved())
        names.add(item["id"].lower())
        ids.add(item["id"])
        require(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,185}\.(json|txt|zip)", item["name"]))
        require(not Path(item["name"]).is_reserved() and item["size"] <= MAX_DOWNLOAD)
    require(not published or ids)
    if published:
        from .fixtures import artifacts, history
        approved = artifacts()
        versions = history()
        for record in versions:
            record["artifacts"] = [hashlib.sha256(name.encode()).hexdigest() for name in record["artifacts"]]
        require(versions == evidence.get("investigations") and evidence.get("checks")
                and all(row["match"] for row in evidence["checks"]))
        by_id = {d["id"]:d for d in evidence["downloads"]}
        require(len(by_id)==len(approved)+2)
        for path in (*approved,"preservation.json","preservation.zip"):
            file = by_id.get(hashlib.sha256(path.encode()).hexdigest())
            require(file and file["name"]==path.replace("/","-") and file["size"]>0)
            if path in approved:
                require(file["sha256"]==hashlib.sha256(approved[path]).hexdigest()
                        and file["size"]==len(approved[path]))
    owners = {}
    for row in evidence.get("investigations", []):
        version = row["version"]
        require(published and SLUG.fullmatch(version) and version not in owners)
        require(row["project"] and row["id"])
        owners[version] = row["project"], row["id"]
        for item in row["artifacts"]:
            require(_text(item) and item in ids)
            ids.remove(item)  # Distinct associations require distinct IDs, even for equal bytes.
    for row in evidence.get("investigations", []):
        parent = row["parent"]
        if parent:
            require(parent != row["version"] and owners.get(parent) == owners[row["version"]])


class Journal:
    """Caller holds the process-wide lease and serializes updates within the process."""

    def __init__(self, root: Path, run_id: str, revision: str, release: str, writer: bool):
        require(revision in {"13", "14", "15"} and run_id and release)
        require(root.is_dir() and not root.is_symlink() and not root.is_junction())
        self.path = root / "journal.json"
        self.stages = ("capture", "restore", "clone", "verify" if revision == "15" else "migrate",
                       "recover", "publish")
        self.identity = {"runId": run_id, "revision": revision, "release": release}
        self.fault = False
        if not os.path.lexists(self.path):
            require(writer and not any(root.glob(".journal-*")) and not (root / "files").exists())
            self.save({**self.identity, "generation": 0, "operations": [], "evidence": {}})
            return
        self.saved = read_file(self.path, MAX_JOURNAL)
        packet = json.loads(self.saved, object_pairs_hook=unique)
        state = packet["state"]
        require(packet["sha256"] == digest(state))
        self._check(state)
        self.state = state
        if self.active:
            # No action is restarted or assumed rolled back. A separate review is required.
            index = len(state["operations"]) - 1
            state["operations"][index].update(
                execution="interrupted", finishedAt=timestamp(),
                error="Controller interrupted. Inspect the retained copy before starting a fresh run.",
            )
            state["generation"] += 1
            if writer:
                self.save(state)

    def _check(self, state):
        require(state.keys() == {*self.identity, "operations", "generation", "evidence"})
        require(all(state[key] == value for key, value in self.identity.items()))
        ops = state["operations"]
        require(isinstance(ops, list) and len(ops) <= len(self.stages))
        require(type(state["generation"]) is int and state["generation"] >= len(ops))
        seen = set()
        for i, op in enumerate(ops):
            require(op.keys() == {"operationId", "stage", "requestHash", "grant", "grantDigest",
                                  "startedAt", "finishedAt", "budgetSeconds", "phase", "execution", "error"})
            require(op["stage"] == self.stages[i] and op["operationId"] not in seen)
            seen.add(op["operationId"])
            require(op["execution"] in ACTIVE | TERMINAL and DIGEST.fullmatch(op["requestHash"]))
            require(i == len(ops) - 1 or op["execution"] == "completed")
            require(digest(op["grant"]) == op["grantDigest"] and op["grant"]["stage"] == op["stage"])
            require(all(op["grant"][k] == v for k, v in self.identity.items()))
        check_evidence(state["evidence"], self._published(state))

    def recheck(self):
        try:
            require(read_file(self.path, MAX_JOURNAL) == self.saved)
        except (OSError, ValueError):
            self.fault = True
            raise

    def _published(self, state):
        ops = state["operations"]
        return len(ops) == len(self.stages) and ops[-1]["execution"] == "completed"

    @property
    def published(self):
        return self._published(self.state)

    @property
    def active(self):
        ops = self.state["operations"]
        return bool(ops and ops[-1]["execution"] in ACTIVE)

    @property
    def next_stage(self):
        ops = self.state["operations"]
        if self.fault or self.published or (ops and ops[-1]["execution"] != "completed"):
            return None
        return self.stages[len(ops)]

    def save(self, state):
        self._check(state)
        require(not self.fault)
        try:
            if hasattr(self, "saved"):
                self.recheck()
            data = encoded({"state": state, "sha256": digest(state)})
            _replace(self.path, data)
        except Exception:
            self.fault = True
            raise
        self.state, self.saved = state, data

    def record(self, *, new=None, evidence=None, **changes):
        updated = deepcopy(self.state)
        updated["generation"] += 1
        if new is not None:
            updated["operations"].append(new)
        if changes:
            updated["operations"][-1].update(changes)
        if evidence is not None:
            updated["evidence"].update(evidence)
        self.save(updated)

    def download(self, item):
        data = read_file(self.path.parent / "files" / item["id"], item["size"])
        require(len(data) == item["size"] and hashlib.sha256(data).hexdigest() == item["sha256"])
        return data

    def public(self):
        state = deepcopy(self.state)
        for op in state["operations"]:
            for key in ("requestHash", "grantDigest", "grant"):
                del op[key]
        checks = state["evidence"].get("checks", [])
        mismatch = any(not row["match"] for row in checks)
        settled = state["operations"] and state["operations"][-1]["execution"] == "completed"
        return {
            **state, "nextStage": self.next_stage,
            "integrity": "mismatch" if mismatch else "match" if checks and settled else "unknown",
            "adoption": "rejected" if mismatch else "inconclusive",
            "decision": "defer", "provenance": "synthetic",
        }
