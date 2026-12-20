"""Closed, read-only projection of one independently accepted FIFO recording.

Shared by the isolated Windows launcher and the installed reader. Only the Python
standard library is needed. No module from the packet is imported or executed.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from typing import TypedDict


ACCEPTANCE = "4fae384b844d3cf3e89b06f9efc998353cfa8b19299de6d3fe3374eb1a9dae3a"
INVENTORY = "f517531feac3fd6756ba42295b790808f1ffabbc1534d798c292fcf5dd7dae65"
RESULT = "6858980bd3cd5a867d5ecb007ae3d58b002ab3b4eaa372c0aaa1b2b24d3ba8d4"
STIMULUS = "4dc7c1d7edd4197addfa6cbbec9b6936550db43389036918c9cd8c41025f0417"
# Independent of both the directory contents and the current session.
FIFO_SHA256 = "16f73d050a9925f293455856437a9a9a0a4a906bd6b22583a883af3c6644d0e9"
FORMAT = "veriforge.recorded-fifo.v1"
MANIFEST = "manifest.json"
ARTIFACTS = ("fifo.sv", "checker.py", "contract.json", "experiment.json", "environment.json",
             "observed.json", "stimulus.json", "result.json")
SUBJECT = ("campaign_id", "project_id", "contract_id", "db_attempt_id", "runner_attempt_id",
           "experiment_record_id")


class Sample(TypedDict):
    cycle: int
    operation_index: int
    reset: bool
    read: bool
    write: bool
    value: int
    read_accepted: bool
    write_accepted: bool
    expected_data: int
    observed_data: int
    expected_empty: bool
    observed_empty: bool
    expected_full: bool
    observed_full: bool


class Trace(TypedDict):
    record_key: str
    project_id: str
    campaign_id: str
    db_attempt_id: str
    runner_attempt_id: str
    experiment_record_id: str
    experiment_id: str
    contract_id: str
    execution_status: str
    verdict: str
    identity: dict[str, str]
    tool_versions: list[dict[str, str]]
    source: str
    contract: str
    source_sha256: str
    result_sha256: str
    stimulus_sha256: str
    stimulus_bytes: int
    trace: list[Sample]


@dataclass(frozen=True)
class FifoRecording:
    trace: Trace
    stimulus: bytes


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def canonical(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _check(ok):
    if not ok:
        raise ValueError("FIFO recording does not match the approved evidence")


def decode(raw: bytes):
    def unique(items):
        obj = dict(items)
        _check(len(items) == len(obj))
        return obj

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=lambda _: _check(False))


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def read_leaf(path: Path, expected: str, limit: int = 65536) -> bytes:
    """Bound the read, refuse aliases and hash the same bytes that will be served."""
    before = path.lstat()
    _check(_regular(before) and before.st_size <= limit and path.resolve(strict=True) == path.absolute())
    with path.open("rb") as stream:
        current = os.fstat(stream.fileno())
        _check(_regular(current) and os.path.samestat(before, current))
        raw = stream.read(limit + 1)
    _check(len(raw) == before.st_size and digest(raw) == expected)
    return raw


def _rows(result, experiment, stimulus, observed):
    operations = experiment["operations"]
    samples = result["trace"]
    _check(len(operations) == len(stimulus) == len(samples) == len(observed) == result["usage"]["cycles"] == 18)
    rows = []
    for i, (op, pins, sample, actual) in enumerate(zip(operations, stimulus, samples, observed, strict=True)):
        kind = op["op"]
        inputs = dict(operation_index=i, reset=kind == "reset" or op.get("reset", False),
                      write=kind == "write" or op.get("write", False),
                      read=kind == "read" or op.get("read", False), value=op.get("value", 0))
        _check(pins == inputs and i == sample["cycle"] == sample["operation_index"] == actual["cycle"])
        for signal in ("empty", "full", "data"):
            _check(actual[signal] == sample["observed_" + signal] == sample["expected_" + signal])
        rows.append({**sample, **pins})
    return rows


def project(bodies: dict[str, bytes], subject: dict) -> FifoRecording:
    """Reconstruct the original composite identity and join all 18 recorded observations."""
    result = decode(bodies["result.json"])
    experiment = decode(bodies["experiment.json"])
    contract = decode(bodies["contract.json"])
    environment = decode(bodies["environment.json"])
    source = digest(bodies["fifo.sv"])
    stimulus = bodies["stimulus.json"]
    _check(result == decode(bodies["db-result.json"]) and digest(canonical(result)) == RESULT
           and result["schema_version"] == experiment["schema_version"] == contract["schema_version"] == "1"
           and result["attempt_id"] == subject["runner_attempt_id"]
           and result["experiment_id"] == experiment["experiment_id"]
           and result["execution_status"] == "completed" and result["verdict"] == "pass_within_scope"
           and result["failure_signature"] is None and environment["tools"] == result["tool_versions"]
           and experiment["fixture_id"] == subject["project_id"] == "fifo_correct"
           and experiment["contract_id"] == contract["contract_id"] == subject["contract_id"]
           and experiment["parameters"] == contract["parameters"] == {"depth": 4, "width": 8}
           and len(stimulus) == 1313 and digest(stimulus) == STIMULUS)
    # Source identity includes the fixture variant and its elaboration parameters.
    identity = dict(source_hash=digest(canonical(dict(source=source, variant=0, parameters=experiment["parameters"]))),
                    contract_hash=digest(canonical(contract)), experiment_hash=digest(canonical(experiment)),
                    checker_hash=digest(bodies["checker.txt"]), environment_hash=digest(canonical(environment)))
    _check(identity == result["identity"] and identity["checker_hash"] == contract["checker"]["sha256"])
    for ref in result["artifacts"]:
        if ref["path"] in ARTIFACTS:
            data = bodies["checker.txt" if ref["path"] == "checker.py" else ref["path"]]
            _check(ref["size_bytes"] == len(data) and ref["sha256"] == digest(data))
    rows = _rows(result, experiment, decode(stimulus), decode(bodies["observed.json"]))
    trace: Trace = {
        **subject, "record_key": FIFO_SHA256, "experiment_id": experiment["experiment_id"],
        "execution_status": result["execution_status"], "verdict": result["verdict"],
        "identity": identity, "tool_versions": result["tool_versions"],
        "source": bodies["fifo.sv"].decode(), "contract": bodies["contract.json"].decode(),
        "source_sha256": source, "result_sha256": RESULT, "stimulus_sha256": STIMULUS,
        "stimulus_bytes": len(stimulus), "trace": rows,
    }
    return FifoRecording(trace, stimulus)


def load_fifo(directory: Path, manifest_sha256: str) -> FifoRecording:
    """Read one closed inventory. The caller also validates the read-only packet mount."""
    try:
        _check(manifest_sha256 == FIFO_SHA256 and directory.resolve(strict=True) == directory.absolute())
        manifest = decode(read_leaf(directory / MANIFEST, FIFO_SHA256))
        entries = manifest["files"]
        _check(manifest["format"] == FORMAT and set(manifest["subject"]) == set(SUBJECT)
               and {item.name for item in directory.iterdir()} == set(entries) | {MANIFEST})
        bodies = {name: read_leaf(directory / name, ref["sha256"], ref["bytes"])
                  for name, ref in entries.items()}
        return project(bodies, manifest["subject"])
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise ValueError("FIFO recording unavailable. Stop and verify the enrolled packet.") from exc
