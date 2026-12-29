"""Read an independently pinned revision 15 projection. No writer or recovery path."""

import hashlib
import json
import os
import re
import stat
from copy import deepcopy
from pathlib import Path, PureWindowsPath
from uuid import UUID

from .journal import DIGEST, MAX_DOWNLOAD, MAX_JOURNAL, SLUG, read_file, unique


MAX_ROWS = 4096
MAX_TOTAL = 512 * 1024 * 1024
REPORTS = {"verification.json", "evidence.zip"}
FILENAME = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,185}\.(json|txt|zip)")


def _require(ok):
    if not ok:
        raise ValueError("Invalid historical archive")


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 2048 and value.isprintable() and value.strip()


def _count(value):
    return type(value) is int and 0 <= value < 2**53


def _rows(evidence, group, fields, key="id"):
    rows = evidence[group]
    _require(isinstance(rows, list) and len(rows) <= MAX_ROWS and (rows or group == "quarantine"))
    seen = set()
    for row in rows:
        _require(isinstance(row, dict) and row.keys() == fields)
        _require(_text(row[key]) and row[key].casefold() not in seen)
        seen.add(row[key].casefold())
        yield row


def _history(evidence, unclaimed):
    campaigns = {}
    attempts = set()
    experiments = set()
    fields = {"id", "version", "project", "parent", "sha256", "artifacts", "adapter",
              "execution", "verdict", "attempt", "events", "findings", "experiment"}
    for row in _rows(evidence, "investigations", fields):
        key, parent = row["id"], row["parent"]
        _require(SLUG.fullmatch(key) and row["version"] == key and SLUG.fullmatch(row["project"]))
        _require(parent == "" or SLUG.fullmatch(parent))
        _require(DIGEST.fullmatch(row["sha256"]))
        _require(row["adapter"] in ("rtl.fifo.v1", "rtl.arithmetic.v1"))
        _require(_count(row["events"]) and _count(row["findings"]))
        experiment = row["experiment"]
        _require(isinstance(experiment, str) and str(UUID(experiment)) == experiment
                 and experiment not in experiments)
        experiments.add(experiment)
        status, attempt = row["execution"], row["attempt"]
        _require(status in ("completed", "draft", "cancelled"))
        if status == "draft":
            _require(attempt == "")
        else:
            _require(SLUG.fullmatch(attempt) and attempt.lower() not in attempts)
            attempts.add(attempt.lower())
        artifacts = row["artifacts"]
        _require(isinstance(artifacts, list) and len(artifacts) <= len(unclaimed))
        if status == "completed":
            _require(artifacts and row["verdict"] in ("design_mismatch", "pass_within_scope"))
        else:
            _require(not artifacts and row["verdict"] == "none")
        for item in artifacts:
            _require(isinstance(item, str) and item in unclaimed)
            del unclaimed[item]  # Equal bytes are allowed, shared associations are not.
        campaigns[key] = row
    _require(len(unclaimed) == len(REPORTS) and set(unclaimed.values()) == REPORTS)

    # Walk each edge once, including chains whose parents are listed after their children.
    checked = set()
    for key, row in campaigns.items():
        chain = set()
        while key and key not in checked:
            _require(key not in chain)
            chain.add(key)
            key = campaigns[key]["parent"]
            if key:
                _require(key in campaigns and campaigns[key]["project"] == row["project"])
        checked.update(chain)


def _manifest(raw):
    state = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    _require(isinstance(state, dict) and state.keys() == {
        "runId", "revision", "generation", "operations", "evidence",
    })
    _require(re.fullmatch(r"[0-9a-f]{32}", state["runId"]) and state["revision"] == "15")
    _require(type(state["generation"]) is int and state["generation"] == 1 and state["operations"] == [])
    evidence = state["evidence"]
    _require(isinstance(evidence, dict) and evidence.keys() == {
        "summary", "tables", "checks", "quarantine", "downloads", "investigations",
    })
    summary = evidence["summary"]
    _require(isinstance(summary, dict) and 0 < len(summary) <= MAX_ROWS)
    _require(all(_text(k) and _text(v) for k, v in summary.items()))
    for table in _rows(evidence, "tables", {"name", "rows", "sha256"}, "name"):
        _require(_count(table["rows"]) and DIGEST.fullmatch(table["sha256"]))
    for check in _rows(evidence, "checks", {"name", "expected", "observed", "match"}, "name"):
        _require(check["match"] is True and _text(check["expected"])
                 and check["expected"] == check["observed"])
    downloads = {}
    names = set()
    total = 0
    for item in _rows(evidence, "downloads", {"id", "name", "size", "sha256"}):
        name, size = item["name"], item["size"]
        _require(DIGEST.fullmatch(item["id"]) and DIGEST.fullmatch(item["sha256"]))
        _require(FILENAME.fullmatch(name) and ".." not in name and not PureWindowsPath(name).is_reserved())
        _require(name.lower() not in names and type(size) is int and 0 < size <= MAX_DOWNLOAD)
        names.add(name.lower())
        downloads[item["id"]] = name
        total += size
    _require(total <= MAX_TOTAL)
    for record in _rows(evidence, "quarantine", {"id", "reason"}):
        _require(SLUG.fullmatch(record["id"]) and record["id"].lower() not in downloads)
        _require(_text(record["reason"]))
    _history(evidence, downloads)
    return state


def _directory(path):
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode))
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return info


def _inventory(path, expected):
    # Compare directory entries as exact strings even on case-insensitive filesystems.
    missing = set(expected)
    with os.scandir(path) as entries:
        for entry in entries:
            _require(entry.name in missing)
            missing.remove(entry.name)
    _require(not missing)


class Historical:
    """Read-only log for Controller. Caller serializes requests under its existing lock."""

    active = False
    published = True
    next_stage = None

    def __init__(self, root: Path, pin: str, release: str):
        _require(isinstance(pin, str) and DIGEST.fullmatch(pin))
        _require(isinstance(release, str) and SLUG.fullmatch(release))
        self._root = root.absolute()
        _require(".." not in self._root.parts)
        self._pin = pin
        self._release = release
        self.fault = False
        self._state, _ = self._verify()

    def _verify(self, requested=None):
        _require(not self.fault)
        try:
            root = self._root
            for ancestor in reversed(root.parents):
                _directory(ancestor)
            folder = root / "files"
            before = _directory(root)
            _inventory(root, {"archive.json", "files"})
            files_before = _directory(folder)
            raw = read_file(root / "archive.json", MAX_JOURNAL)
            _require(hashlib.sha256(raw).hexdigest() == self._pin)
            state = _manifest(raw)
            items = state["evidence"]["downloads"]
            _inventory(folder, (item["id"] for item in items))
            selected = None
            for item in items:
                data = read_file(folder / item["id"], item["size"])
                _require(len(data) == item["size"] and hashlib.sha256(data).hexdigest() == item["sha256"])
                if item == requested:
                    selected = data
            _require(requested is None or selected is not None)
            for path, prior in ((root, before), (folder, files_before)):
                after = _directory(path)
                _require(os.path.samestat(prior, after) and prior.st_mtime_ns == after.st_mtime_ns)
            _require(read_file(root / "archive.json", MAX_JOURNAL) == raw)
            return state, selected
        except (OSError, ValueError, TypeError, RecursionError):
            self.fault = True
            raise ValueError("Historical archive verification failed") from None

    def recheck(self):
        self._verify()

    def download(self, item):
        if not isinstance(item, dict) or type(item.get("size")) is not int:
            self.fault = True
            raise ValueError("Invalid historical download")
        return self._verify(item)[1]

    @property
    def state(self):
        _require(not self.fault)
        return deepcopy(self._state)

    def public(self):
        return {
            **self.state, "release": self._release, "nextStage": None, "integrity": "match",
            "adoption": "accepted", "decision": "read-only", "provenance": "historical",
        }
