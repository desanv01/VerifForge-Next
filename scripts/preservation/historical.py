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
    verifies_inventory_on_download = True

    def __init__(self, root: Path, pin: str, release: str):
        _require(isinstance(pin, str) and DIGEST.fullmatch(pin))
        _require(isinstance(release, str) and SLUG.fullmatch(release))
        self._root = root.absolute()
        _require(".." not in self._root.parts)
        self._pin = pin
        self._release = release
        self._anchors = ()
        self.fault = False
        self._state, _ = self._verify()

    def _verify(self, requested=None):
        _require(not self.fault)
        try:
            for path, saved in self._anchors:
                _require(read_file(path, 4096) == saved)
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

    @property
    def pin(self):
        return self._pin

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


def registered(base: Path):
    """Resolve the operator's fixed registration independently in the reader."""
    home = Path(os.environ["LOCALAPPDATA"])
    _require(home.is_absolute() and ".." not in home.parts)
    store = home / "VerifForgeNext" / "Preservation"
    archive = store / "Historical"
    for folder in (archive, store / "Releases", store / "Installations"):
        for parent in reversed(folder.parents):
            _directory(parent)
        _directory(folder)
    marker = store / "archive-release.json"
    launch = read_file(marker, 4096)
    release = json.loads(launch, object_pairs_hook=unique)
    _require(release == {"head": base.name} and re.fullmatch("[a-f0-9]{40}", base.name))
    _require(base == store / "Releases" / base.name)
    _directory(base)
    package = json.loads(read_file(store / "Installations" / (base.name + ".json"), MAX_JOURNAL),
                         object_pairs_hook=unique)
    _require(package["head"] == base.name)
    # Check the installed package again, even for a direct invocation.
    def verify_folder(folder):
        _directory(folder)
        for item in folder.iterdir():
            if stat.S_ISDIR(item.lstat().st_mode):
                yield from verify_folder(item)
            else:
                yield item.relative_to(base).as_posix(), hashlib.sha256(read_file(item, MAX_DOWNLOAD)).hexdigest()
    _require(dict(verify_folder(base)) == package["files"])
    pointer = archive / "adopted.json"
    raw = read_file(pointer, 4096)
    record = json.loads(raw, object_pairs_hook=unique)
    _require(isinstance(record, dict) and record.keys() == {"id", "sha256"}
             and re.fullmatch("[a-f0-9]{32}", record["id"]))
    history = Historical(archive / record["id"], record["sha256"], base.name)
    _require(history.state["runId"] == record["id"])
    history._anchors = ((pointer, raw), (marker, launch))
    history.recheck()
    return history
