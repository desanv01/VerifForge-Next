"""Admission and independent readback for the installed FIFO studies profile."""
from __future__ import annotations

from contextlib import contextmanager
import csv
from dataclasses import dataclass
from io import StringIO
from itertools import zip_longest
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from veriforge.adapters import get_adapter
from veriforge.contracts import AttemptResult, Experiment
from veriforge.evidence.workflow import _screen_content, fifo_archive, read_fifo_archive
from veriforge.rtl import oracle
from veriforge.rtl.runner import (
    OUTPUT_FILES, ROOT, check_observations, digest, encoded, harness_identity,
    reviewed_contract, stimulus_for, strict_json,
)
from . import artifacts, service
from .database import Campaign, ReplayLink
from .planner_experiments import resolve_attempt_experiment

FIFO = get_adapter("rtl.fifo.v1")
DOWNLOADS = frozenset((*FIFO.portable_artifacts, "dump.vcd"))
MAX_BYTES = 10 * 1024 * 1024
BUDGET = {"max_cycles": 100, "wall_time_seconds": 120.0, "max_artifact_bytes": MAX_BYTES}
TOOL_NAMES = ("verilator", "cocotb", "python", "gcc", "make")
HASH = re.compile("[0-9a-f]{64}")
RELEASE = re.compile("sha256:[0-9a-f]{64}")
RUNNER_ID = re.compile("attempt-[0-9a-f]{32}")


def validate_plan(plan) -> Experiment:
    experiment = FIFO.validate_experiment(plan)
    if (experiment.parameters.width != 8 or experiment.parameters.depth != 4
            or experiment.budget.model_dump() != BUDGET
            or experiment.objective_ids != ("FIFO_BEHAVIOR",)
            or not oracle.expand(experiment)[0]["reset"]):
        raise ValueError("Expected the reviewed 8-bit depth-four FIFO profile, starting with reset")
    return experiment


def preset(project_id) -> Experiment:
    plan = strict_json((ROOT / "targets/fifo/directed.json").read_bytes())
    return validate_plan({**plan, "fixture_id": project_id, "budget": BUDGET})


def _input(raw, stimulus):
    return {"stimulus_sha256": digest(raw), "stimulus_size": len(raw),
            "sample_count": len(stimulus), "canonical_sha256": digest(encoded(stimulus))}


def preview(plan):
    experiment = validate_plan(plan)
    raw, stimulus = stimulus_for(experiment)
    return {"plan": experiment.model_dump(mode="json"), "stimulus": stimulus,
            "expected": oracle.expected_trace(stimulus, experiment.parameters.depth),
            **_input(raw, stimulus), "identity": FIFO.expected_identity(experiment),
            **FIFO.fixture_source(experiment.fixture_id), **harness_identity()}


def _environment(environment, release):
    harness = harness_identity()
    if (not isinstance(environment, dict)
            or environment.keys() != {"tools", "platform", "release", *harness}
            or not isinstance(environment["platform"], str)
            or not 1 <= len(environment["platform"]) <= 256
            or not RELEASE.fullmatch(environment["release"])
            or any(not HASH.fullmatch(environment[key]) for key in harness)):
        raise ValueError("Incomplete FIFO execution identity")
    if release is not None and (environment["release"] != release
                                or any(environment[key] != value for key, value in harness.items())):
        raise ValueError("Installed FIFO simulator or harness changed")
    from veriforge.contracts import ToolVersion
    tools = tuple(ToolVersion.model_validate(row) for row in environment["tools"])
    if (tuple(tool.name for tool in tools) != TOOL_NAMES
            or not tools[0].version.startswith("Verilator 5.042 ")
            or tools[1].version != "2.0.1" or not tools[2].version.startswith("3.12.")):
        raise ValueError("Unqualified simulator toolchain")
    return tools


def _checked(experiment, files, environment, *, release=None):
    """Rebuild the verdict solely from trusted code and original observed pins."""
    from veriforge.contracts import EvidenceIdentity
    source = FIFO.fixture_source(experiment.fixture_id)
    if (digest(files["fifo.sv"]) != source["source_file_hash"]
            or files["checker.py"] != Path(oracle.__file__).read_bytes()
            or files["contract.json"] != reviewed_contract(experiment.parameters).model_dump_json(indent=2).encode()
            or files["experiment.json"] != experiment.model_dump_json(indent=2).encode()):
        raise ValueError("FIFO source, checker, contract or typed plan changed")
    tools = _environment(environment, release)
    identity = EvidenceIdentity(**FIFO.expected_identity(experiment), environment_hash=digest(encoded(environment)))
    raw, stimulus = stimulus_for(experiment, files["stimulus.json"])
    facts = _input(raw, stimulus)
    consumed = {key: facts[key] for key in ("stimulus_sha256", "stimulus_size", "sample_count")}
    trace, signature = check_observations(experiment, stimulus, strict_json(files["observed.json"]), identity)
    outcome = {"execution_status": "completed", "verdict": "design_mismatch" if signature else "pass_within_scope",
               "trace": [row.model_dump(mode="json") for row in trace],
               "failure_signature": signature.model_dump(mode="json") if signature else None,
               "requirement_coverage": list(experiment.objective_ids), "identity": identity.model_dump(),
               "tool_versions": [tool.model_dump() for tool in tools]}
    return {**facts, "consumed": consumed, "environment": environment, **source,
            "raw_plan_sha256": digest(files["experiment.json"])}, outcome


@contextmanager
def _inventory(directory):
    """Pin the installed attempt directory once. Every permitted name is a fixed leaf."""
    artifacts.no_links(directory)
    if os.name != "posix":
        if set(os.listdir(directory)) != OUTPUT_FILES:
            raise ValueError("Unexpected FIFO inventory")
        yield None
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if set(os.listdir(fd)) != OUTPUT_FILES:
            raise ValueError("Unexpected FIFO inventory")
        yield fd
        artifacts.no_links(directory)
        if not os.path.samestat(os.fstat(fd), directory.lstat()) or set(os.listdir(fd)) != OUTPUT_FILES:
            raise ValueError("FIFO directory changed during read")
    finally:
        os.close(fd)


def _leaf(directory, directory_fd, name, size):
    if name not in OUTPUT_FILES or not 0 <= size <= MAX_BYTES:
        raise ValueError("Invalid FIFO file")
    if directory_fd is None:
        path = artifacts.contained(directory, name)
        if path.stat().st_nlink != 1:
            raise ValueError("Hard-linked FIFO evidence")
        return artifacts.snapshot_bytes(path, size, size=size)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory_fd), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or opened.st_size != size:
            raise ValueError("Unsafe or incomplete FIFO file")
        raw = stream.read(size + 1)
        current = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (not os.path.samestat(opened, current) or current.st_nlink != 1
                or current.st_size != size or len(raw) != size):
            raise ValueError("FIFO file changed during read")
        return raw


def _verified_files(directory, experiment, result, *, stimulus_bytes=None, release=None):
    directory = Path(directory).absolute()
    experiment = validate_plan(experiment)
    result = AttemptResult.model_validate(result)
    refs = result.artifacts
    if (result.experiment_id != experiment.experiment_id or not RUNNER_ID.fullmatch(result.attempt_id)
            or result.execution_status != "completed" or result.uncertainties
            or result.verdict not in {"pass_within_scope", "design_mismatch"}
            or result.usage.cycles != experiment.cycle_count
            or result.usage.wall_time_seconds > experiment.budget.wall_time_seconds
            or len(refs) != len(OUTPUT_FILES) - 1
            or {ref.path for ref in refs} != OUTPUT_FILES - {"result.json"}
            or len({ref.artifact_id for ref in refs}) != len(refs)
            or result.usage.artifact_bytes != sum(ref.size_bytes for ref in refs)
            or result.usage.artifact_bytes >= MAX_BYTES):
        raise ValueError("Incomplete or ambiguous FIFO evidence")
    files = {}
    report = result.model_dump_json(indent=2).encode()
    with _inventory(directory) as fd:
        if (len(report) + result.usage.artifact_bytes > MAX_BYTES
                or _leaf(directory, fd, "result.json", len(report)) != report):
            raise ValueError("FIFO result differs from the original runner record")
        for ref in refs:
            raw = _leaf(directory, fd, ref.path, ref.size_bytes)
            if digest(raw) != ref.sha256:
                raise ValueError("FIFO artifact hash differs")
            files[ref.path] = raw
    environment = strict_json(files["environment.json"])
    facts, outcome = _checked(experiment, files, environment, release=release)
    record = result.model_dump(mode="json")
    job = strict_json(files["job.json"])
    if (files["environment.json"] != encoded(environment)
            or files["consumed.json"] != encoded(facts["consumed"])
            or (stimulus_bytes is not None and stimulus_bytes != files["stimulus.json"])
            or encoded({key: record[key] for key in outcome}) != encoded(outcome)
            or files["built.marker"] != b"build completed; functional verdict pending"
            or not files["dump.vcd"] or not files["results.xml"]
            or not isinstance(job, dict) or job.get("stimulus_sha256") != facts["stimulus_sha256"]
            or encoded(job.get("sample_count")) != encoded(facts["sample_count"])
            or encoded(job.get("parameters")) != encoded({"WIDTH": 8, "DEPTH": 4, "RESET_BUG": facts["variant"]})):
        raise ValueError("FIFO consumption, build or independent verdict mismatch")
    return files, facts, outcome


def verify_attempt(directory, experiment, result, *, stimulus_bytes=None, release=None):
    """Reject diagnostics, substituted replay inputs and incomplete or false verdicts."""
    try:
        return _verified_files(directory, experiment, result, stimulus_bytes=stimulus_bytes, release=release)[1]
    except (KeyError, TypeError, OSError) as error:
        raise ValueError("Invalid FIFO attempt evidence") from error


@dataclass(frozen=True)
class Snapshot:
    """Only for the current request. Never cache across requests or worker admissions."""
    experiment: Experiment
    result: AttemptResult
    campaign: Campaign
    files: dict[str, bytes]
    facts: dict
    outcome: dict
    lineage: dict

    def compatible(self, release):
        environment = self.facts["environment"]
        return (environment["release"] == release
                and all(environment[key] == value for key, value in harness_identity().items()))

    def download(self, artifact_id):
        ref = next((r for r in self.result.artifacts if r.artifact_id == artifact_id), None)
        if ref is None or ref.path not in DOWNLOADS:
            raise service.NotFound(artifact_id)
        raw = self.files[ref.path]
        try:
            _screen_content(raw)
        except ValueError as error:
            raise service.Conflict("Artifact unsafe for download") from error
        return raw, ref


def snapshot(session, attempt_id, *, root=None, release=None):
    attempt, campaign = artifacts.owned_attempt(session, attempt_id)
    try:
        record = resolve_attempt_experiment(session, attempt)
        experiment = validate_plan(record.plan)
        result = AttemptResult.model_validate(attempt.result)
        link = session.get(ReplayLink, campaign.id)
        if (attempt.execution_status != "completed" or campaign.execution_status != "completed"
                or result.verdict != campaign.verdict or result.verdict != attempt.verdict
                or campaign.adapter_id != FIFO.adapter_id or record.adapter_id != FIFO.adapter_id
                or record.ordinal != 1 or campaign.completion_policy != "single"
                or campaign.project_id != experiment.fixture_id or campaign.contract_id != experiment.contract_id
                or record.identity != FIFO.expected_identity(experiment) or campaign.identity != record.identity
                or encoded(record.plan) != encoded(campaign.plan)
                or encoded(record.contract_snapshot) != encoded(reviewed_contract().model_dump(mode="json"))
                or encoded(attempt.result) != encoded(result.model_dump(mode="json"))
                or record.origin != ("replay" if link else "manual")
                or link and (link.owner != "local" or link.source_attempt_id == attempt_id)):
            raise ValueError("FIFO evidence lineage differs")
        directory = artifacts.contained(artifacts.storage_root(root), attempt.id)
        files, facts, outcome = _verified_files(directory, experiment, result, release=release)
        lineage = dict(experiment_record_id=record.id, parent_attempt_id=link.source_attempt_id if link else None,
                       runner_attempt_id=result.attempt_id, attempt_id=attempt.id, campaign_id=campaign.id)
        return Snapshot(experiment, result, campaign, files, facts, outcome, lineage)
    except (TypeError, ValueError, OSError, KeyError) as error:
        raise service.Conflict("Checked FIFO evidence unavailable or inconsistent") from error


def compare(session, first_id, second_id, *, root=None):
    return compare_snapshots(snapshot(session, first_id, root=root), snapshot(session, second_id, root=root))


def compare_snapshots(source: Snapshot, target: Snapshot):
    a, files_a, left, ids_a = source.result, source.files, source.facts, source.lineage
    b, files_b, right, ids_b = target.result, target.files, target.facts, target.lineage
    first_id, second_id = ids_a["attempt_id"], ids_b["attempt_id"]
    first = next((i for i, (x, y) in enumerate(zip_longest(a.trace, b.trace)) if x != y), None)
    env_a, env_b = left["environment"], right["environment"]
    same = {"same_stimulus": files_a["stimulus.json"] == files_b["stimulus.json"], "same_trace": first is None,
            "same_signature": a.failure_signature == b.failure_signature,
            "same_environment": env_a == env_b, "same_tools": a.tool_versions == b.tool_versions,
            "same_release": env_a["release"] == env_b["release"],
            "same_source": a.identity.source_hash == b.identity.source_hash,
            "same_contract": a.identity.contract_hash == b.identity.contract_hash,
            "same_checker": a.identity.checker_hash == b.identity.checker_hash,
            "same_plan": a.identity.experiment_hash == b.identity.experiment_hash}
    exact = (ids_b["parent_attempt_id"] == first_id
             and all(ids_a[key] != ids_b[key] for key in ("runner_attempt_id", "campaign_id", "experiment_record_id"))
             and all(same[key] for key in ("same_stimulus", "same_environment", "same_plan",
                                          "same_source", "same_contract", "same_checker")))
    reproduced = exact and all(same.values()) and a.verdict == b.verdict
    status = "different"
    if reproduced:
        status = "defect_reproduced" if a.failure_signature else "pass_reproduced"
    elif (same["same_stimulus"] and same["same_environment"] and not same["same_source"]
          and left["source_file_hash"] == right["source_file_hash"]):
        status = "variant_comparison"
    return {"first_id": first_id, "second_id": second_id, "first_difference": first, **same,
            "exact_replay": exact, "reproduced": reproduced, "status": status}


def sample_csv(study: Snapshot):
    result, raw = study.result, study.files["stimulus.json"]
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("cycle", "operation_index", "reset", "write", "read", "value",
                     "predicted_write_accepted", "predicted_read_accepted", "expected_data", "observed_data",
                     "expected_empty", "observed_empty", "expected_full", "observed_full"))
    for sample, inputs in zip(result.trace, strict_json(raw), strict=True):
        writer.writerow((sample.cycle, sample.operation_index, inputs["reset"], inputs["write"],
                         inputs["read"], inputs["value"], sample.write_accepted, sample.read_accepted,
                         sample.expected_data, sample.observed_data, sample.expected_empty, sample.observed_empty,
                         sample.expected_full, sample.observed_full))
    return output.getvalue().encode()


def _lineage(ids):
    if set(ids) != {"workspace_id", "export_id", "campaign_id", "experiment_record_id",
                    "attempt_id", "runner_attempt_id", "parent_attempt_id"}:
        raise ValueError("Incomplete FIFO export lineage")
    if (not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", ids["workspace_id"])
            or not RUNNER_ID.fullmatch(ids["runner_attempt_id"])):
        raise ValueError("Invalid workspace or runner identity")
    keys = ["export_id", "campaign_id", "experiment_record_id", "attempt_id"]
    if ids["parent_attempt_id"] is not None:
        keys.append("parent_attempt_id")
    if (len({ids[key] for key in keys}) != len(keys)
            or any(not isinstance(ids[key], str) or str(UUID(ids[key])) != ids[key] for key in keys)):
        raise ValueError("Invalid FIFO export selection")


def _portable(experiment, files, facts, outcome, ids):
    _lineage(ids)
    report = (
        f"VerifForge FIFO studies\n{experiment.fixture_id} / {experiment.experiment_id}\n"
        f"Attempt {ids['attempt_id']}\nRunner {ids['runner_attempt_id']}\n"
        f"Execution completed. Verdict {outcome['verdict']} over {facts['sample_count']} samples.\n"
        "Data, empty and full are measured after each edge. Accepted reads and writes are predictions.\n"
        "Only these inputs were checked. The included checker is inert source for review.\n"
        "Compare with the registered export to confirm origin. Hashes alone establish consistency.\n"
    ).encode()
    members = {"experiment.json": files["experiment.json"], "REPORT.txt": report,
               **{"artifacts/" + path: files[path] for path in FIFO.portable_artifacts}}
    manifest = {"schema_version": "fifo-studies.v1", "adapter_id": FIFO.adapter_id,
                "experiment": experiment.model_dump(mode="json"), "lineage": ids,
                **outcome, **facts,
                "members": {path: {"sha256": digest(raw), "size_bytes": len(raw)}
                            for path, raw in members.items()}}
    return {**members, "manifest.json": encoded(manifest)}


def build_zip(session, job, workspace_id, *, root=None):
    """Only the lease owner may publish the returned bounded byte string."""
    from .fifo_execution import event
    study = snapshot(session, job.attempt_id, root=root)
    experiment, result, campaign = study.experiment, study.result, study.campaign
    files, facts, outcome, ids = study.files, study.facts, study.outcome, study.lineage.copy()
    receipt = event(session, campaign, "fifo.published")
    if (not receipt or any(receipt[key] != ids[key] for key in
                           ("attempt_id", "experiment_record_id", "runner_attempt_id"))
            or receipt["verified_sha256"] != service.digest(facts)
            or receipt["result_sha256"] != service.digest(result.model_dump(mode="json"))
            or receipt["release_id"] != facts["environment"]["release"]):
        raise ValueError("FIFO publication changed")
    if ids["parent_attempt_id"]:
        comparison = compare_snapshots(snapshot(session, ids["parent_attempt_id"], root=root), study)
        if encoded(receipt["comparison"]) != encoded(comparison):
            raise ValueError("Replay publication changed")
    ids.update(export_id=job.id, workspace_id=workspace_id)
    data = fifo_archive(_portable(experiment, files, facts, outcome, ids))
    if verify_zip(data)["status"] != "unverified":
        raise ValueError("Generated FIFO archive did not verify")
    return data


def verify_zip(data: bytes, *, selected=None):
    """Check the whole archive and recompute the outcome without executing uploaded content."""
    response = {"sha256": digest(data), "size_bytes": len(data), "manifest": None,
                "status": "corrupt_or_unsupported"}
    try:
        members = read_fifo_archive(data)
        manifest = strict_json(members["manifest.json"])
        experiment = validate_plan(strict_json(members["experiment.json"]))
        files = {name.removeprefix("artifacts/"): raw for name, raw in members.items()}
        facts, outcome = _checked(experiment, files, manifest["environment"])
        ids = manifest["lineage"]
        if members != _portable(experiment, files, facts, outcome, ids):
            return response
    except (TypeError, KeyError, ValueError, AttributeError, OverflowError, RecursionError):
        return response
    status = "unverified"
    if selected is not None:
        if ids["attempt_id"] != selected.attempt_id:
            status = "different_attempt"
        elif (selected.status == "completed" and ids["export_id"] == selected.id
              and response["sha256"] == selected.sha256 and len(data) == selected.size_bytes):
            status = "matches_selected_export"
    return {**response, "status": status, "manifest": manifest}
