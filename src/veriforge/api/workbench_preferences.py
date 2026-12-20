"""Closed, versioned presentation state for a single paired daily reader.

A saved view contains locators only. The running catalog is always authoritative.
All saves run synchronously on the single reader's event loop after authorization.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Case = Literal["bad", "bad-replay", "candidate", "candidate-replay"]
Kind = Literal["status", "fifo", "compare"]
MAX_BYTES = 16384


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Filter(_Model):
    source: Literal["all", "status", "fifo"]
    cases: Annotated[list[Case], Field(max_length=4)]
    result: Literal["all", "mismatch", "pass"]
    type: Literal["all", "case", "transfer", "artifact", "cycle"]
    sort: Literal["relevance", "name"]


class Tab(_Model):
    kind: Kind
    case_id: Case
    right: Case | Literal["fifo"]
    swapped: bool
    side: Literal["left", "right"]
    panel: Literal["overview", "transfers", "source", "evidence", "identity"]
    transfer: Annotated[int, Field(ge=0, le=8)]
    cycle: Annotated[int, Field(ge=0, le=17)]
    row: Annotated[str, Field(max_length=36)] | None
    offset: Annotated[int, Field(ge=0, lt=16777216)]
    scroll: Annotated[int, Field(ge=0, le=1000000)]


class Recent(_Model):
    kind: Kind
    at: Annotated[int, Field(gt=0, le=8640000000000)]


class Preferences(_Model):
    tabs: Annotated[list[Tab], Field(max_length=8)]
    active: Kind | Literal["home"]
    recent: Annotated[list[Recent], Field(max_length=20)]
    rail: Annotated[int, Field(ge=184, le=360)]
    inspector: Annotated[int, Field(ge=260, le=480)]
    expanded: bool
    theme: Literal["system", "light", "dark"]
    filter: Filter
    saved: Annotated[list[Filter], Field(max_length=10)]


def _check(condition):
    if not condition:
        raise ValueError("Invalid Workbench selection")


def validate(state, *, status, fifo, rows):
    """Validate a locator against the exact inventory acquired at reader startup."""
    prefs = Preferences.model_validate(state)
    kinds = {t.kind for t in prefs.tabs}
    _check(len(kinds) == len(prefs.tabs) and (prefs.active == "home" or prefs.active in kinds))
    _check(status or not (prefs.tabs or prefs.recent))
    _check(fifo or not any(r.kind == "fifo" for r in prefs.recent))
    for f in (prefs.filter, *prefs.saved):
        _check(len(f.cases) == len(set(f.cases)))
    # Case checkboxes can be toggled in any order. Treat equal sets as one filter.
    _check(len({(f.source, tuple(sorted(f.cases)), f.result, f.type, f.sort)
                for f in prefs.saved}) == len(prefs.saved))
    for tab in prefs.tabs:
        if tab.kind == "compare":
            _check(tab.right != tab.case_id and (tab.right != "fifo" or fifo))
        else:
            _check(tab.right == "candidate" and tab.side == "left" and not tab.swapped)
        if tab.kind == "fifo":
            _check(fifo and tab.case_id == "candidate-replay" and tab.transfer == 0)
        if tab.case_id.startswith("bad") and not (
            tab.kind == "compare" and tab.right.startswith("candidate")
        ):
            _check(tab.transfer < 4)
        if tab.row is None:
            _check(tab.offset == 0)
        else:
            _check(tab.kind == "status" and tab.panel == "evidence" and tab.row in rows)
            case, length = rows[tab.row]
            _check(case in (None, tab.case_id) and tab.offset < max(1, length))
    return prefs.model_dump()


class ViewStore:
    def __init__(self, directory: Path, catalog, rows):
        self.path = directory / "workbench-v2.json"
        self.catalog = catalog
        self.rows = rows
        self.binding = {k: catalog[k] for k in ("workspace_id", "catalog_sha256")}

    def _state(self, value):
        return validate(value, status=self.catalog["status"] is not None,
                        fifo=self.catalog["fifo"] is not None, rows=self.rows)

    def read(self):
        result = dict(self.binding, generation=self.catalog["generation"], revision=0, state=None)
        if self.path.is_symlink():
            raise ValueError("Linked preferences are unsupported")
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return result
        try:
            _check(len(raw) <= MAX_BYTES)
            saved = json.loads(raw)
            _check(isinstance(saved, dict) and set(saved) == {*self.binding, "state", "version", "revision"})
            _check(type(saved["revision"]) is int and 0 < saved["revision"] < 2**53-1)
            _check(saved["version"] == 2 and all(saved[k] == v for k, v in self.binding.items()))
            result["state"] = self._state(saved["state"])
            # Reject duplicate fields, unexpected encodings and noncanonical replacements.
            _check(raw == self._encode(result["state"], saved["revision"]))
            result["revision"] = saved["revision"]
        except (ValueError, RecursionError):
            # Require an explicit replacement of this exact stale preference.
            result.update(state=None, stale=True, revision=1 + int.from_bytes(sha256(raw).digest()[:6], "big"))
        return result

    def _encode(self, state, revision):
        return json.dumps(dict(self.binding, version=2, revision=revision, state=state),
                          sort_keys=True, separators=(",", ":")).encode()

    def write(self, payload):
        current = self.read()
        _check(set(payload) == {*self.binding, "generation", "revision", "state"})
        _check(type(payload["revision"]) is int and all(
            payload[k] == current[k] for k in (*self.binding, "generation", "revision")
        ))
        revision = current["revision"] + 1
        _check(revision < 2**53-1)
        raw = self._encode(self._state(payload["state"]), revision)
        _check(len(raw) <= MAX_BYTES)
        stream = tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)
        observed = self.read()
        if observed["revision"] != revision or observed["state"] != payload["state"]:
            raise OSError("View write unconfirmed")
        return observed
