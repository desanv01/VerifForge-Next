"""Verify one AXI-Lite publication or portable selection using installed code only."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
from itertools import zip_longest
import os
from pathlib import Path
import re
import stat
import struct
from uuid import UUID
from xml.etree import ElementTree
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from sqlalchemy import select

from veriforge.adapters import get_adapter
from veriforge.axi_lite import AxiLiteExperiment, AxiLiteTrace, oracle, reviewed_contract
from veriforge.axi_lite.waveform import INPUTS, OUTPUTS, check_vcd
from veriforge.contracts import AttemptResult, ToolVersion, canonical_hash
from veriforge.evidence.workflow import _screen_content
from veriforge.rtl.runner import digest, encoded, strict_json

from . import axi_lite_profile as profile, artifacts, service
from .axi_lite_profile import MAX_BYTES
from .axi_lite_transport import OUTPUT_FILES, RELEASE, binding
from .database import Campaign, ReplayLink
from .planner_experiments import resolve_attempt_experiment
from .repair_models import RepairCase, RepairJob

AXI_LITE = get_adapter(profile.ADAPTER)
DOWNLOADS = frozenset((*AXI_LITE.portable_artifacts, "dump.vcd"))
RUNNER_ID = re.compile("attempt-[0-9a-f]{32}")
HASH = re.compile("[0-9a-f]{64}")
SIGNATURE = {
    "requirement_id": "AXIL_READ", "failure_class": "axil.read_value", "first_cycle": 7,
    "expected": "(0, 297481181)", "observed": "(0, 2864434397)",
    "signature_hash": "94a92ca3c042d3481c194c6a1220017ac61df37eebdcc4428165d3a50789aa69",
}
DESIGN = {"pass_within_scope", "property_failure", "design_mismatch"}


def _tools(rows):
    tools = tuple(ToolVersion.model_validate(row) for row in rows)
    if (tuple(tool.name for tool in tools) != ("verilator", "gcc", "make", "cocotb", "python")
            or not tools[0].version.startswith("Verilator 5.042 ") or not tools[1].version.endswith(" 13.3.0")
            or tools[2].version != "GNU Make 4.3" or tools[3].version != "2.0.1"
            or tools[4].version != "3.12.3"):
        raise ValueError("Unqualified AXI-Lite toolchain")
    return [tool.model_dump(mode="json") for tool in tools]


def _checked(experiment, files):
    """Reconstruct portable facts from the pinned inputs and complete pre-edge observations."""
    preview = profile.preview(experiment)
    if (files["experiment.json"] != experiment.model_dump_json(indent=2).encode()
            or files["registers.sv"] != preview["source"].encode()
            or digest(files["checker.py"]) != profile.CHECKER_HASH
            or digest(files["checker-contracts.py"]) != profile.HARNESS["contracts_hash"]
            or files["contract.json"] != reviewed_contract().model_dump_json(indent=2).encode()
            or files["stimulus.json"] != encoded(preview["stimulus"])):
        raise ValueError("AXI-Lite input or source snapshot changed")
    trace = strict_json(files["observed.json"])
    native = AxiLiteTrace.model_validate(trace)
    # Schema defaults must never supply a missing recorded pin, even in an
    # unchecked tail after the first discrepancy.
    if encoded(trace) != encoded(native.model_dump(mode="json")):
        raise ValueError("Incomplete AXI-Lite observations")
    check = oracle.check(experiment, native)
    if check.verdict not in DESIGN or files["check.json"] != check.model_dump_json(indent=2).encode():
        raise ValueError("Invalid or inconsistent independent AXI-Lite check")
    signature = None
    if check.failure:
        f = check.failure
        signature = dict(requirement_id=f.requirement_id, failure_class=f.failure_class, first_cycle=f.cycle,
                         expected=f.expected, observed=f.observed,
                         signature_hash=digest(encoded({"contract": profile.CONTRACT_HASH,
                            "checker": profile.CHECKER_HASH, "class": f.failure_class, "requirement": f.requirement_id})))
    facts = {key: preview[key] for key in ("stimulus_sha256", "stimulus_size", "sample_count",
             "canonical_sha256", "applied_cycles_sha256", "source_file_hash", "variant", "plan_hash")}
    facts.update(raw_plan_sha256=digest(files["experiment.json"]), checked_cycles=check.checked_cycles)
    outcome = {"execution_status": "completed", "verdict": check.verdict, "check": check.model_dump(mode="json"),
               "failure_signature": signature, "trace": trace, "identity": preview["identity"]}
    return facts, outcome


def _build(files, facts):
    job = strict_json(files["job.json"])
    output, build = job["output"], job["build"]
    if (not re.fullmatch(r"/tmp/run-[a-z0-9_]+", output)
            or not re.fullmatch(r"/tmp/veriforge-axil-[a-z0-9_]+", build)
            or files["job.json"] != encoded(dict(output=output, build=build, source=output + "/registers.sv",
                stimulus=output + "/stimulus.json", observed=output + "/observed.json",
                parameters=dict(MUTANT=facts["variant"]), waves=True))
            or not all(token in files["execution.log"] for token in
                       (b"Verilator runtime SHA256SUMS", b"Vtop__ALL.cpp", b"verilator.cpp", b" -o axil_registers"))
            or b"verilated.cpp" in files["execution.log"]
            or files["built.marker"] != b"build completed; verdict pending"):
        raise ValueError("Unexpected AXI-Lite job or incomplete build")
    raw = files["results.xml"]
    if len(raw) > 16384 or b"<!" in raw or b"\0" in raw:
        raise ValueError("Unsupported simulator result")
    try:
        xml = ElementTree.fromstring(raw)
    except ElementTree.ParseError as error:
        raise ValueError("Malformed simulation result") from error
    cases = xml.findall("./testsuite/testcase")
    if (xml.tag != "testsuites" or len(xml) != 1 or len(cases) != 1 or len(cases[0])
            or any(node.tag not in {"testsuites", "testsuite", "testcase", "property"} for node in xml.iter())
            or len(xml.findall(".//testcase")) != 1
            or cases[0].get("classname") != "veriforge.axi_lite.sim_test"
            or cases[0].get("name") != "observe"
            or cases[0].get("sim_time_ns") != str(facts["sample_count"] * 11.0)):
        raise ValueError("Missing or failed AXI-Lite simulation")


def _read_files(directory, result):
    """Read fixed leaves once against one pinned directory and their registered digests."""
    directory = Path(directory).absolute()
    artifacts.no_links(directory)
    files = {}
    report = result.model_dump_json(indent=2).encode()
    sizes = {ref.path: ref.size_bytes for ref in result.artifacts}
    native = sorted(OUTPUT_FILES - {"binding.json", "result.json"})
    expected = [(name, f"artifact-{i}") for i, name in enumerate(native)] + [("binding.json", "execution-binding")]
    if ([(ref.path, ref.artifact_id) for ref in result.artifacts] != expected
            or any(ref.media_type != ("application/json" if ref.path.endswith(".json") else "text/plain")
                   for ref in result.artifacts)
            or sum(sizes.values()) != result.usage.artifact_bytes or len(report) + sum(sizes.values()) > MAX_BYTES):
        raise ValueError("Unexpected AXI-Lite inventory or size")
    sizes["result.json"] = len(report)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if os.name == "posix" else None
    try:
        root = fd if fd is not None else directory
        if set(os.listdir(root)) != OUTPUT_FILES:
            raise ValueError("AXI-Lite inventory changed")
        for name, size in sizes.items():
            if fd is None:
                path = artifacts.contained(directory, name)
                if path.stat().st_nlink != 1:
                    raise ValueError("Linked AXI-Lite artifact")
                files[name] = artifacts.snapshot_bytes(path, size, size=size)
                continue
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or opened.st_size != size:
                    raise ValueError("Unsafe AXI-Lite artifact")
                files[name] = stream.read(size + 1)
                current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (not os.path.samestat(opened, current) or current.st_nlink != 1
                        or current.st_size != size or len(files[name]) != size):
                    raise ValueError("AXI-Lite artifact changed while reading")
        artifacts.no_links(directory)
        if (set(os.listdir(root)) != OUTPUT_FILES
                or fd is not None and not os.path.samestat(os.fstat(fd), directory.lstat())
                or files.pop("result.json") != report
                or any(digest(files[ref.path]) != ref.sha256 for ref in result.artifacts)):
            raise ValueError("AXI-Lite result or artifacts changed")
        return files
    finally:
        if fd is not None:
            os.close(fd)


def _verified(directory, experiment, result, *, attempt_id, release=None, stimulus_bytes=None):
    experiment = profile.validate_plan(experiment)
    result = AttemptResult.model_validate(result)
    if (not RUNNER_ID.fullmatch(result.attempt_id) or result.experiment_id != experiment.experiment_id
            or result.execution_status != "completed" or result.verdict not in DESIGN
            or result.uncertainties or result.trace or result.requirement_coverage
            or result.usage.cycles != experiment.cycle_count
            or not 0 < result.usage.wall_time_seconds <= experiment.budget.wall_time_seconds):
        raise ValueError("Incomplete AXI-Lite attempt")
    files = _read_files(directory, result)
    receipt = strict_json(files["binding.json"])
    env = strict_json(files["environment.json"])
    harness = profile.harness_identity()
    if (files["binding.json"] != binding(attempt_id, result, receipt["release"])
            or files["environment.json"] != encoded(env) or env.keys() != {"platform", "tools", *harness}
            or not env["platform"].startswith("Linux-") or len(env["platform"]) > 256
            or any(env[key] != value for key, value in harness.items())
            or release is not None and release != receipt["release"]
            or stimulus_bytes is not None and files["stimulus.json"] != stimulus_bytes):
        raise ValueError("Incompatible AXI-Lite execution, environment or replay input")
    facts, outcome = _checked(experiment, files)
    outcome["identity"]["environment_hash"] = digest(files["environment.json"])
    outcome["tool_versions"] = _tools(env["tools"])
    record = result.model_dump(mode="json")
    if any(encoded(record[key]) != encoded(outcome[key]) for key in outcome if key not in {"trace", "check"}):
        raise ValueError("Result differs from the independent AXI-Lite check")
    _build(files, facts)
    facts["vcd_samples_sha256"] = check_vcd(files["dump.vcd"], profile.expand(experiment),
                                           outcome["trace"]["observations"], facts["variant"])
    facts.update(environment={**env, "release": receipt["release"]}, binding=receipt,
                 vcd_sha256=digest(files["dump.vcd"]), vcd_rising_edges=experiment.cycle_count)
    return files, facts, outcome


def verify_attempt(directory, experiment, result, *, attempt_id, release=None, stimulus_bytes=None):
    try:
        return _verified(directory, experiment, result, attempt_id=attempt_id, release=release,
                         stimulus_bytes=stimulus_bytes)[1]
    except (AttributeError, KeyError, TypeError, OSError) as error:
        raise ValueError("Invalid AXI-Lite attempt evidence") from error


@dataclass(frozen=True)
class Snapshot:
    """Request-local only. Reopen on each publication, read or download."""
    experiment: AxiLiteExperiment
    result: AttemptResult
    campaign: Campaign
    files: dict[str, bytes]
    facts: dict
    outcome: dict
    lineage: dict

    def compatible(self, release):
        environment = self.facts["environment"]
        return (environment["release"] == release
                and all(environment[key] == value for key, value in profile.harness_identity().items()))

    def download(self, artifact_id):
        ref = next((ref for ref in self.result.artifacts if ref.artifact_id == artifact_id), None)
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
        experiment = profile.validate_plan(record.plan)
        result = AttemptResult.model_validate(attempt.result)
        link = session.get(ReplayLink, campaign.id)
        case = session.scalar(select(RepairCase).where(RepairCase.campaign_id == campaign.id))
        if case:
            job = session.get(RepairJob, case.job_id)
            if (link or job is None or job.owner != "local" or job.kind != "candidate"
                    or case.experiment_id != record.id or case.attempt_id != attempt_id
                    or not 1 <= case.ordinal <= 7 or case.plan_hash != profile.PLAN_HASHES[case.ordinal - 1]
                    or case.plan_hash != canonical_hash(experiment) or encoded(case.plan) != encoded(record.plan)):
                raise ValueError("Repair case differs from the selected AXI-Lite attempt")
        elif not link and experiment != profile.preset(experiment.fixture_id):
            raise ValueError("Only the reviewed witness may be run directly")
        origin = "replay" if link or case and case.ordinal == 1 else "manual"
        if (attempt.execution_status != "completed" or campaign.execution_status != "completed"
                or result.verdict != campaign.verdict or result.verdict != attempt.verdict
                or campaign.adapter_id != profile.ADAPTER or record.adapter_id != profile.ADAPTER
                or record.ordinal != 1 or campaign.completion_policy != "single"
                or campaign.project_id != experiment.fixture_id or campaign.contract_id != experiment.contract_id
                or record.identity != AXI_LITE.expected_identity(experiment) or campaign.identity != record.identity
                or encoded(record.plan) != encoded(campaign.plan)
                or encoded(record.contract_snapshot) != encoded(reviewed_contract().model_dump(mode="json"))
                or encoded(attempt.result) != encoded(result.model_dump(mode="json")) or record.origin != origin
                or link and (link.owner != "local" or link.source_attempt_id == attempt_id)):
            raise ValueError("AXI-Lite publication lineage differs")
        directory = artifacts.contained(artifacts.storage_root(root), attempt.id)
        files, facts, outcome = _verified(directory, experiment, result, attempt_id=attempt.id, release=release)
        ids = dict(experiment_record_id=record.id, parent_attempt_id=link.source_attempt_id if link else None,
                   runner_attempt_id=result.attempt_id, attempt_id=attempt.id, campaign_id=campaign.id,
                   job_id=case.job_id if case else None, ordinal=case.ordinal if case else None)
        return Snapshot(experiment, result, campaign, files, facts, outcome, ids)
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        raise service.Conflict("Checked AXI-Lite evidence unavailable or inconsistent") from error


def compare_snapshots(source: Snapshot, target: Snapshot):
    a, b = source.result, target.result
    ids_a, ids_b = source.lineage, target.lineage
    env_a, env_b = source.facts["environment"], target.facts["environment"]

    observations = zip_longest(source.outcome["trace"]["observations"], target.outcome["trace"]["observations"])
    first = next((i for i, (x, y) in enumerate(observations) if x != y), None)
    same = {"same_check": source.outcome["check"] == target.outcome["check"],
            "same_vcd_samples": source.facts["vcd_samples_sha256"] == target.facts["vcd_samples_sha256"],
            "same_stimulus": source.files["stimulus.json"] == target.files["stimulus.json"],
            "same_trace": first is None, "same_signature": a.failure_signature == b.failure_signature,
            "same_environment": env_a == env_b, "same_tools": a.tool_versions == b.tool_versions,
            "same_release": env_a["release"] == env_b["release"],
            "same_source": a.identity.source_hash == b.identity.source_hash,
            "same_contract": a.identity.contract_hash == b.identity.contract_hash,
            "same_checker": a.identity.checker_hash == b.identity.checker_hash,
            "same_plan": a.identity.experiment_hash == b.identity.experiment_hash}
    exact = (ids_b["parent_attempt_id"] == ids_a["attempt_id"]
             and all(ids_a[key] != ids_b[key] for key in ("attempt_id", "runner_attempt_id", "campaign_id",
                                                         "experiment_record_id"))
             and all(same[key] for key in ("same_stimulus", "same_environment", "same_plan",
                                          "same_source", "same_contract", "same_checker")))
    reproduced = exact and all(same.values()) and a.verdict == b.verdict
    status = "different"
    if reproduced:
        status = "defect_reproduced" if a.failure_signature else "pass_reproduced"
    elif same["same_stimulus"] and same["same_environment"] and not same["same_source"]:
        status = "variant_comparison"
    return {"first_id": ids_a["attempt_id"], "second_id": ids_b["attempt_id"], "first_difference": first,
            **same, "exact_replay": exact, "reproduced": reproduced, "status": status}


def require_original(study: Snapshot):
    if (study.experiment != profile.preset() or study.result.verdict != "design_mismatch"
            or study.facts["checked_cycles"] != 8 or study.result.failure_signature is None
            or study.result.failure_signature.model_dump(mode="json") != SIGNATURE):
        raise ValueError("Expected the reviewed cycle-7 strobe witness")
    rows = study.outcome["trace"]["observations"]
    for channel, expected in (("aw", [2, 4]), ("w", [2, 4]), ("ar", [6]), ("b", [3, 5]), ("r", [7])):
        offers = []
        transfers = []
        for i, (drive, observed) in enumerate(zip(profile.expand(study.experiment), rows, strict=True)):
            sender, receiver = (drive, observed) if channel in {"aw", "w", "ar"} else (observed, drive)
            if sender[channel + "_valid"]:
                offers.append(i)
                if receiver[channel + "_ready"]:
                    transfers.append(i)
        if offers != expected or transfers != expected:
            raise ValueError("The original AXI-Lite handshake schedule changed")
    if (rows[3]["b_resp"], rows[5]["b_resp"], rows[7]["r_resp"], rows[7]["r_data"]) != (0, 0, 0, 0xAABBCCDD):
        raise ValueError("The original AXI-Lite responses changed")


def require_reproduction(parent: Snapshot, study: Snapshot):
    require_original(parent)
    require_original(study)
    comparison = compare_snapshots(parent, study)
    if (not all(value for key, value in comparison.items() if key.startswith("same_"))
            or any(parent.lineage[key] == study.lineage[key] for key in
                   ("attempt_id", "runner_attempt_id", "campaign_id", "experiment_record_id"))):
        raise ValueError("AXI-Lite reproduction differs from the original or reused its identity")


def sample_csv(study: Snapshot):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("cycle", *INPUTS, *OUTPUTS, "checked"))
    for row, got in zip(profile.expand(study.experiment), study.outcome["trace"]["observations"], strict=True):
        writer.writerow((got["cycle"], *(int(row[name]) for name in INPUTS), *(int(got[name]) for name in OUTPUTS),
                         int(got["cycle"] < study.facts["checked_cycles"])))
    return output.getvalue().encode()


# Keep the seven portable artifacts. Waveform and CSV have separate endpoints.
MEMBERS = ("manifest.json", "experiment.json", "REPORT.txt",
           *("artifacts/" + name for name in AXI_LITE.portable_artifacts))


def _lineage(ids, plan):
    if (set(ids) != {"workspace_id", "export_id", "campaign_id", "experiment_record_id",
                     "attempt_id", "runner_attempt_id", "parent_attempt_id", "job_id", "ordinal"}
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", ids["workspace_id"])
            or not RUNNER_ID.fullmatch(ids["runner_attempt_id"])):
        raise ValueError("Incomplete AXI-Lite archive selection")
    keys = ["export_id", "campaign_id", "experiment_record_id", "attempt_id"]
    if ids["parent_attempt_id"] is not None:
        keys.append("parent_attempt_id")
    ordinal = ids["ordinal"]
    if ids["job_id"] is not None:
        keys.append("job_id")
        if (type(ordinal) is not int or not 1 <= ordinal <= 7 or ids["parent_attempt_id"] is not None
                or profile.PLAN_HASHES[ordinal - 1] != canonical_hash(plan)):
            raise ValueError("Invalid case selection")
    elif ordinal is not None or (ids["parent_attempt_id"] is None and plan != profile.preset(plan.fixture_id)):
        raise ValueError("Missing repair or replay origin")
    if (len({ids[key] for key in keys}) != len(keys)
            or any(type(ids[key]) is not str or str(UUID(ids[key])) != ids[key] for key in keys)):
        raise ValueError("Ambiguous AXI-Lite selection")


def _portable(plan, files, ids, provenance):
    _lineage(ids, plan)
    hashes = ("environment_hash", "vcd_sha256", *profile.HARNESS)
    if (provenance.keys() != {"release", "tools", *hashes}
            or not RELEASE.fullmatch(provenance["release"])
            or any(not HASH.fullmatch(provenance[key]) for key in hashes)
            or any(provenance[key] != value for key, value in profile.HARNESS.items())):
        raise ValueError("Invalid AXI-Lite provenance")
    facts, outcome = _checked(plan, files)
    outcome["identity"]["environment_hash"] = provenance["environment_hash"]
    outcome["tool_versions"] = _tools(provenance["tools"])
    report = (
        f"VerifForge AXI-Lite studies\n{plan.fixture_id} / {plan.experiment_id}\n"
        f"Attempt {ids['attempt_id']}\nRunner {ids['runner_attempt_id']}\n"
        f"Execution completed. Verdict {outcome['verdict']} over {plan.cycle_count} rising edges.\n"
        f"Checked {facts['checked_cycles']} settled pre-edge rows. Ignore payloads while VALID is low.\n"
        "The included checker is inert source for review. Only the recorded inputs were checked.\n"
        "Verify the registered export digest to establish origin. Verify the waveform separately.\n"
    ).encode()
    members = {"experiment.json": files["experiment.json"], "REPORT.txt": report,
               **{"artifacts/" + path: files[path] for path in AXI_LITE.portable_artifacts}}
    manifest = {"schema_version": "axi-lite-studies.v1", "adapter_id": plan.adapter,
                "experiment": plan.model_dump(mode="json"), "lineage": ids,
                "provenance": provenance, **facts, **outcome,
                "members": {path: {"sha256": digest(raw), "size_bytes": len(raw)}
                            for path, raw in members.items()}}
    return {**members, "manifest.json": encoded(manifest)}


def _archive(members):
    if set(members) != set(MEMBERS) or sum(map(len, members.values())) > MAX_BYTES:
        raise ValueError("Unexpected AXI-Lite archive contents")
    output = BytesIO()
    with ZipFile(output, "w", allowZip64=False) as archive:
        for name in MEMBERS:
            _screen_content(members[name])
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100444 << 16
            archive.writestr(info, members[name], compress_type=ZIP_STORED)
    if output.tell() > MAX_BYTES:
        raise ValueError("Oversized AXI-Lite export")
    return output.getvalue()


def _read_archive(data):
    # Bound the directory before constructing ZipFile. Only canonical stored entries
    # are admitted. Nothing is extracted, decompressed, imported or executed.
    if not 22 <= len(data) <= MAX_BYTES:
        raise ValueError("Invalid AXI-Lite archive size")
    size = sum(46 + len(name) for name in MEMBERS)
    if struct.unpack("<4s4H2LH", data[-22:]) != (
            b"PK\x05\x06", 0, 0, len(MEMBERS), len(MEMBERS), size, len(data) - 22 - size, 0):
        raise ValueError("Unexpected AXI-Lite ZIP directory")
    with ZipFile(BytesIO(data), allowZip64=False) as archive:
        entries = archive.infolist()
        if (tuple(entry.orig_filename for entry in entries) != MEMBERS
                or sum(entry.file_size for entry in entries) > MAX_BYTES
                or any(entry.compress_type != ZIP_STORED or entry.compress_size != entry.file_size
                       or entry.flag_bits or entry.extra or entry.comment for entry in entries)):
            raise ValueError("Unexpected AXI-Lite ZIP encoding")
        return {entry.filename: archive.read(entry) for entry in entries}


def build_zip(session, job, workspace_id, *, root=None):
    from .axi_lite_execution import published
    study, receipt = published(session, job.attempt_id, root=root)
    ids = dict(study.lineage, workspace_id=workspace_id, export_id=job.id)
    if ids["parent_attempt_id"]:
        parent, _ = published(session, ids["parent_attempt_id"], root=root)
        if encoded(compare_snapshots(parent, study)) != encoded(receipt["comparison"]):
            raise ValueError("Replay comparison changed")
    environment = study.facts["environment"]
    provenance = {key: environment[key] for key in ("release", "tools", *profile.HARNESS)}
    provenance.update(environment_hash=study.result.identity.environment_hash, vcd_sha256=study.facts["vcd_sha256"])
    data = _archive(_portable(study.experiment, study.files, ids, provenance))
    if verify_zip(data)["status"] != "unverified":
        raise ValueError("Generated AXI-Lite archive failed independent readback")
    return data


def verify_zip(data, *, selected=None):
    response = {"sha256": digest(data), "size_bytes": len(data), "manifest": None,
                "status": "corrupt_or_unsupported"}
    try:
        members = _read_archive(data)
        manifest = strict_json(members["manifest.json"])
        plan = profile.validate_plan(strict_json(members["experiment.json"]))
        ids = manifest["lineage"]
        files = {name.removeprefix("artifacts/"): raw for name, raw in members.items()}
        if _archive(_portable(plan, files, ids, manifest["provenance"])) != data:
            return response
    except (BadZipFile, KeyError, ValueError, TypeError, AttributeError, OverflowError, RuntimeError,
            EOFError, OSError, struct.error, RecursionError):
        return response
    status = "unverified"
    if selected is not None:
        if ids["attempt_id"] != selected.attempt_id:
            status = "different_attempt"
        elif (selected.status == "completed" and ids["export_id"] == selected.id
              and response["sha256"] == selected.sha256 and len(data) == selected.size_bytes):
            status = "matches_selected_export"
    return {**response, "status": status, "manifest": manifest}
