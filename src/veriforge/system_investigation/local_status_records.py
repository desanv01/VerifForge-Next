"""Pure admission of one reviewed, external local firmware STATUS cohort."""
from dataclasses import dataclass
import difflib
import json
import re
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from veriforge.contracts import EvidenceIdentity, FailureSignature, Identifier, Sha256, WireModel, canonical_hash
from veriforge.contracts.engineering import EvidenceReference
from veriforge.firmware.contracts import FactComparison, PlatformProfile, RegisterContract
from veriforge.firmware.executable import FirmwarePreparation, extract_native_decode
from veriforge.firmware.extract import extract_header
from veriforge.firmware.harness import HarnessOutput, check_observation
from veriforge.firmware.workflow import compare_register_facts
from . import native_tool_records as native
from . import records

Label = Literal["bad", "candidate", "bad-replay", "candidate-replay"]
StatusVerdict = Literal["design_mismatch", "pass_within_scope"]
LABELS = ("bad", "candidate", "bad-replay", "candidate-replay")
FIRMWARE = "src/veriforge/firmware/"
FIXTURE = "targets/firmware/executable/"
CONTROLLER = "scripts/ci_firmware_acceptance.py"
SNAPSHOT = "/tmp/firmware-snapshot"
INTERPRETER = "/opt/app-venv/bin/python"
SOURCE_PATHS = {
    "start.S": FIXTURE + "start.S",
    "main.c": FIXTURE + "main.c",
    "independent_probe.S": FIXTURE + "independent_probe.S",
    "link.ld": FIXTURE + "link.ld",
    "native_registers.sv": FIXTURE + "native_registers.sv",
    "firmware_top.sv": FIXTURE + "firmware_top.sv",
    "register-contract.json": FIXTURE + "register-contract.json",
    "picorv32.v": "targets/riscv/upstream/picorv32.v",
    "picorv32_top.sv": "targets/riscv/picorv32_top.sv",
    "original-bad-registers.h": FIXTURE + "offset_bug/registers.h",
}
PROGRAM = ("start.o", "independent_probe.o", "main.o", "firmware.elf", "firmware.bin", "firmware.map",
           "disassembly.txt", "elf_headers.txt")
PREPARED = frozenset(SOURCE_PATHS) | {"registers.h", "address-check.json"}
READBACK = {"preparation.json", "observation.json", "execution-identities.json", "simulation-job.json", "results.xml"}
CHECKER_RESULT = "independent-checker-result"
REFERENCE_SCOPE = "Spike MMIO unsupported; independent literal MMIO checker only"
_AUTHORITY_SEAL, _ADMISSION_SEAL = object(), object()


class StatusSettlementPins(WireModel):
    closed_inventory_sha256: Sha256
    independent_readback_sha256: Sha256
    worker_settlement_sha256: Sha256
    checker_settlement_sha256: Sha256


class LocalStatusCase(WireModel):
    label: Label
    external_run_id: Identifier
    producer_execution_status: Literal["completed"] = "completed"
    design_verdict: StatusVerdict
    identity: EvidenceIdentity
    replay_of_execution: EvidenceReference | None = None
    settlement: StatusSettlementPins
    artifacts: Annotated[dict[Identifier, EvidenceReference], Field(min_length=27, max_length=28)]


class LocalStatusReport(WireModel):
    schema_version: Literal["firmware.local-status-report.v1"] = "firmware.local-status-report.v1"
    origin: Literal["successor_local_native"] = "successor_local_native"
    project_revision_ref: EvidenceReference
    source_manifest_ref: EvidenceReference
    tool_metadata_ref: EvidenceReference
    image_manifest_sha256: Sha256
    cases: Annotated[tuple[LocalStatusCase, ...], Field(min_length=4, max_length=4)]
    source_generation_ancestry: Literal["unresolved"] = "unresolved"
    physical_authority: Literal["unresolved"] = "unresolved"


class ReviewedStatusCase(WireModel):
    label: Label
    external_run_id: Identifier
    execution_sha256: Sha256
    checker_result_sha256: Sha256
    settlement: StatusSettlementPins


class LocalStatusHostReview(WireModel):
    """Pins obtained from host approval, independently of submitted report bytes."""
    project_id: Identifier
    revision_id: Identifier
    reviewed_by: Identifier
    report_ref: EvidenceReference
    installed_validator_sha256: Sha256
    image_manifest_sha256: Sha256
    source_manifest_sha256: Sha256
    tool_metadata_sha256: Sha256
    cases: Annotated[tuple[ReviewedStatusCase, ...], Field(min_length=4, max_length=4)]


class LocalStatusVerifiedArtifact(WireModel):
    reference: EvidenceReference
    size_bytes: Annotated[StrictInt, Field(ge=0, le=records.MAX_ARTIFACT_BYTES)]
    roles: tuple[Literal["local_report", "project_revision", "source_manifest", "tool_metadata",
                         "local_execution", "local_checker_result", "local_observation", "local_program",
                         "local_preparation", "local_diagnostic"], ...]


class LocalStatusAdmissionEnvelope(WireModel):
    schema_version: Literal["engineering.admission.v4"] = "engineering.admission.v4"
    operation: Literal["admission_only"] = "admission_only"
    new_execution: Literal["not_run"] = "not_run"
    project_id: Identifier
    revision_id: Identifier
    report_ref: EvidenceReference
    project_revision_ref: EvidenceReference
    host_review_sha256: Sha256
    validator_implementation_sha256: Sha256
    artifacts: Annotated[tuple[LocalStatusVerifiedArtifact, ...], Field(max_length=records.MAX_ARTIFACTS)]
    total_artifact_bytes: Annotated[StrictInt, Field(ge=0, le=records.MAX_TOTAL_BYTES)]


# Store-facing names. The report and envelope remain separate wire objects.
LocalStatusInvestigation = LocalStatusReport
LocalStatusAdmission = LocalStatusAdmissionEnvelope


@dataclass(frozen=True, init=False)
class TrustedLocalStatusAuthority:
    _review_bytes: bytes
    _seal: object

    def __new__(cls, *args, **kwargs):
        raise TypeError("local STATUS authority requires the trusted host factory")


@dataclass(frozen=True, init=False)
class AdmittedLocalStatus:
    envelope: LocalStatusAdmissionEnvelope
    report: LocalStatusReport
    project_revision: records.EngineeringProjectRevision
    artifacts: tuple[records.ArtifactBytes, ...]
    _encoded: bytes
    _seal: object

    def __new__(cls, *args, **kwargs):
        raise TypeError("local STATUS admission requires exact validation")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def create_local_status_authority(review):
    """Host only. Supply an already approved review and hash of installed code.

    An application must never call this factory on a request or reconstruct the
    review from the stored envelope. Ownership and the authenticated review
    source are service responsibilities.
    """
    _require(type(review) is LocalStatusHostReview, "typed trusted local STATUS review required")
    raw = records._encode(review)
    checked = records._decode(raw, LocalStatusHostReview, records.MAX_ENVELOPE_BYTES)
    _require(tuple(case.label for case in checked.cases) == LABELS, "review must name the ordered four-case cohort")
    _require(len({case.external_run_id for case in checked.cases}) == 4, "review must name distinct native runs")
    _require(len({case.settlement.independent_readback_sha256 for case in checked.cases}) == 4
             and len({pin for case in checked.cases for pin in (case.settlement.worker_settlement_sha256,
                                                               case.settlement.checker_settlement_sha256)}) == 8,
             "review must bind distinct independent and role receipts")
    _require(checked.report_ref.revision_id == checked.revision_id and checked.report_ref.attempt_id is None,
             "review report revision differs")
    authority = object.__new__(TrustedLocalStatusAuthority)
    object.__setattr__(authority, "_review_bytes", raw)
    object.__setattr__(authority, "_seal", _AUTHORITY_SEAL)
    return authority


def _role(name):
    if name == CHECKER_RESULT:
        return "local_checker_result"
    if name == "execution.json":
        return "local_execution"
    if name == "observation.json":
        return "local_observation"
    if name == "results.xml":
        return "local_diagnostic"
    if name in PROGRAM:
        return "local_program"
    return "local_preparation"


def _case_artifact_names(candidate):
    names = PREPARED | READBACK | set(PROGRAM) | {"execution.json", CHECKER_RESULT}
    return names | {"candidate.diff"} if candidate else names


def _check_inputs(case, data, source):
    candidate = case.label.startswith("candidate")
    replay = case.label.endswith("-replay")
    sources = dict(SOURCE_PATHS, **{"registers.h": FIXTURE + ("candidate" if candidate else "offset_bug") + "/registers.h"})
    for name, path in sources.items():
        _require(native._hash(data[name]) == source.get(path), "native source snapshot differs from source manifest")
    plan_id = "fw-regmap-offset-candidate-v1" if candidate else "fw-regmap-offset-bug-v1"
    plan = FirmwarePreparation(fixture_id=plan_id)
    prep = native._json(data["preparation.json"])
    prep_keys = ("schema_version", "execution_status", "preparation", "profile", "profile_hash", "contract_hash",
                 "candidate_provenance", "original_bad_hash", "selected_header_hash", "preparer_hash",
                 "fact_extractor_hash", "address_checker_hash", "core_revision", "runtime_files",
                 "shared_runtime_files", "source_files", "recipes", "recipe_status", "expected_observation", "limitations")
    native._keys(prep, prep_keys)
    _require(prep["schema_version"] == "firmware.executable-preparation.v1" and prep["execution_status"] == "not_run"
             and prep["recipe_status"] == "prepared_not_executed"
             and native._canonical(prep["preparation"]) == records._encode(plan), "fixed firmware plan or bounds differ")
    profile = PlatformProfile()
    contract = records._decode(data["register-contract.json"], RegisterContract)
    _require(native._canonical(prep["profile"]) == records._encode(profile) and prep["profile_hash"] == canonical_hash(profile)
             and prep["core_revision"] == profile.core_revision and prep["contract_hash"] == canonical_hash(contract),
             "prepared firmware requirements/profile differ")
    _require(prep["candidate_provenance"] == ("curated_header_offset_restoration" if candidate else None)
             and prep["original_bad_hash"] == native._hash(data["original-bad-registers.h"])
             and prep["selected_header_hash"] == native._hash(data["registers.h"]), "prepared header provenance differs")
    for field, name in (("preparer_hash", "executable.py"), ("fact_extractor_hash", "extract.py"),
                        ("address_checker_hash", "workflow.py")):
        _require(prep[field] == source.get(FIRMWARE + name), "prepared extractor or checker identity differs")
    _require(prep["runtime_files"] == {name: source.get(FIRMWARE + name)
                                      for name in ("harness.py", "sim_test.py", "sim_job.py")}
             and prep["shared_runtime_files"] == {name: source.get("src/veriforge/riscv/" + name)
                                                 for name in ("memory.py", "profile.py", "contracts.py")},
             "prepared runtime identity differs")
    prepared = PREPARED | {"candidate.diff"} if candidate else PREPARED
    expected_files = {name: {"sha256": native._hash(data[name]), "size_bytes": len(data[name])} for name in prepared}
    _require(native._canonical(prep["source_files"]) == native._canonical(expected_files), "prepared raw inventory differs")
    comparison = compare_register_facts(contract,
        extract_header(data["registers.h"], "registers.h", tuple(row.header_macro for row in contract.registers)),
        extract_native_decode(data["native_registers.sv"]))
    _require(records._decode(data["address-check.json"], FactComparison) == comparison
             and comparison.verdict == ("facts_agree" if candidate else "mismatch"), "recomputed register check differs")
    expected_issues = [] if candidate else [("status", "header", 0x40000004, 0x40000008)]
    _require([(issue.register_name, issue.artifact, issue.expected_address, issue.observed_address)
              for issue in comparison.issues] == expected_issues, "unexpected register source discrepancy")
    recipes = native._firmware_recipes()
    _require(prep["recipes"] == {phase: argv for phase, argv in recipes.items() if phase != "simulator"},
             "prepared compile recipe differs")
    recipes["simulator"] = [INTERPRETER, "-m", "veriforge.firmware.sim_job", SNAPSHOT]
    execution = native._json(data["execution.json"])
    native._keys(execution, ("schema_version", "completed", "fixture_id", "replay", "commands", "files", "wall_seconds"),
                 ("replay_original_hash",) if replay else ())
    _require(execution["schema_version"] == "firmware.ci-execution.v1" and execution["completed"] is True
             and execution["fixture_id"] == plan_id and execution["replay"] is replay, "completed native execution differs")
    _require(type(execution["wall_seconds"]) in (int, float) and 0 <= execution["wall_seconds"] <= 120,
             "bounded native execution required")
    expected_parent = case.replay_of_execution.sha256 if replay else None
    _require(execution.get("replay_original_hash") == expected_parent, "replay execution digest differs")
    phases = ("simulator",) if replay else tuple(recipes)
    commands = execution["commands"]
    _require(type(commands) is list and len(commands) == len(phases), "native execution phases differ")
    for command, phase in zip(commands, phases, strict=True):
        native._keys(command, ("phase", "argv", "returncode", "wall_seconds"))
        _require(command["phase"] == phase and command["argv"] == recipes[phase]
                 and type(command["returncode"]) is int and command["returncode"] == 0
                 and type(command["wall_seconds"]) in (int, float)
                 and 0 <= command["wall_seconds"] <= execution["wall_seconds"], "native phase argv, exit or bounds differ")
    _require(execution["files"] == {name: native._hash(raw) for name, raw in data.items()
                                   if name not in ("execution.json", CHECKER_RESULT)}, "native execution raw closure differs")
    _require(native._json(data["execution-identities.json"]) == {
        "elf_sha256": native._hash(data["firmware.elf"]), "binary_sha256": native._hash(data["firmware.bin"]),
        "preparation_sha256": native._hash(data["preparation.json"])}, "native executable identity differs")
    _require(native._json(data["simulation-job.json"]) == {
        "preparation": plan.model_dump(mode="json"), "binary": SNAPSHOT + "/firmware.bin",
        "trace": SNAPSHOT + "/observation.json"}, "native simulation job differs")
    return plan, prep


def _check_result(case, data, source, tools):
    candidate = case.label.startswith("candidate")
    plan, prep = _check_inputs(case, data, source)
    words = native._elf_program(data["firmware.elf"], data["firmware.bin"], firmware=True,
                                disassembly=data["disassembly.txt"], attributes=data["elf_headers.txt"])
    observation = records._decode(data["observation.json"], HarnessOutput)
    _require(all(words.get(event.rvfi_pc_rdata) == event.rvfi_insn for event in observation.events),
             "observed retired instruction differs from the checked ELF")
    checked = check_observation(observation, plan)
    _require(checked.execution_status == case.producer_execution_status == "completed"
             and checked.verdict == case.design_verdict == ("pass_within_scope" if candidate else "design_mismatch"),
             "recomputed native verdict differs")
    mmio = [row for row in observation.transfers if not row.instruction and 0x40000000 <= row.address < 0x40000010]
    _require(len(mmio) == (9 if candidate else 4) and checked.first_mmio_sequence == (None if candidate else 2),
             "native MMIO case shape differs")
    last = observation.events[-1]
    _require((last.rvfi_mem_addr, last.rvfi_mem_wmask, last.rvfi_mem_wdata) == (0x8000FF00, 15, 1 if candidate else 2),
             "retired completion mailbox differs")
    checker_source = {key: value for key, value in source.items() if key.startswith(FIRMWARE) or key == CONTROLLER}
    checker_hash = native._semantic(checker_source)
    _require(checker_hash == native.FIRMWARE_CHECKER_HASH, "unsupported firmware checker version")
    identity = EvidenceIdentity(source_hash=native._semantic(prep), experiment_hash=canonical_hash(plan),
        checker_hash=checker_hash, contract_hash=native._semantic([prep["contract_hash"], prep["profile_hash"]]),
        environment_hash=native._semantic(tools))
    _require(identity == case.identity, "recomputed scope identities differ")
    first, signature = None, None
    if not candidate:
        bus, probe = mmio[2:]
        _require((bus.sequence, bus.cycle, bus.address, bus.write_strobes, bus.write_data,
                  probe.address, probe.write_strobes, probe.read_data)
                 == (31, 95, 0x40000008, 15, 0x55667788, 0x40000004, 0, 0), "local STATUS witness differs")
        requirement = "FIRMWARE_STATUS_ADDRESS"
        first = dict(requirement_id=requirement, mmio_sequence=2, bus_sequence=bus.sequence,
            cycle=bus.cycle, expected_address=0x40000004, observed_address=bus.address,
            expected_probe=0x55667788, observed_probe=probe.read_data)
        signature = FailureSignature(requirement_id=requirement, failure_class="firmware.status_offset",
            first_cycle=bus.cycle, expected=json.dumps({"address": 0x40000004, "probe": 0x55667788}, sort_keys=True),
            observed=json.dumps({"address": bus.address, "probe": probe.read_data}, sort_keys=True),
            signature_hash=native._semantic(dict(checker=checker_hash, contract=identity.contract_hash,
                                                 requirement=requirement))).model_dump(mode="json")
    expected = dict(identity=identity.model_dump(mode="json"),
        program_hashes={name: native._hash(data[name]) for name in PROGRAM},
        observation_sha256=native._hash(data["observation.json"]),
        semantic_hash=canonical_hash(observation), check=checked.model_dump(mode="json"),
        first_conflict=first, failure_signature=signature, cycles=observation.cycles,
        selected_header_hash=prep["selected_header_hash"], original_bad_hash=prep["original_bad_hash"],
        candidate_diff_sha256=native._hash(data["candidate.diff"]) if candidate else None,
        replay_original_hash=case.replay_of_execution.sha256 if case.replay_of_execution else None,
        execution_sha256=native._hash(data["execution.json"]), reference_support=REFERENCE_SCOPE)
    _require(native._canonical(native._json(data[CHECKER_RESULT])) == native._canonical(expected),
             "original independent checker result differs from complete recomputation")


def _check_correction(before, after):
    old, updated = before["registers.h"], after["registers.h"]
    bad_line = b"#define STATUS_ADDR 0x40000008u\n"
    good_line = b"#define STATUS_ADDR 0x40000004u\n"
    _require(old.count(bad_line) == 1 and old.replace(bad_line, good_line, 1) == updated,
             "STATUS restoration must be the exact one-line header change")
    delta = "".join(difflib.unified_diff(old.decode().splitlines(keepends=True),
        updated.decode().splitlines(keepends=True), fromfile="offset_bug/registers.h",
        tofile="candidate/registers.h")).encode()
    _require(after["candidate.diff"] == delta, "exact STATUS restoration diff differs")
    _require(all(before[name] == after[name] for name in (*SOURCE_PATHS, "start.o", "independent_probe.o"))
             and before["firmware.elf"] != after["firmware.elf"] and before["firmware.bin"] != after["firmware.bin"],
             "protected native source/object or expected executable delta differs")


def _check_local_tools(tools, image):
    names = {"riscv64-unknown-elf-" + tool for tool in ("gcc", "as", "ld", "objcopy", "objdump", "readelf")}
    names |= {"verilator", "g++", "make"}
    image_info, interpreter, installed = (tools.get(key) for key in ("expected_image", "python", "tools"))
    _require(tools.get("schema") == "n9.local-firmware-tools.v1" and tools.get("origin") == "successor_local_observed"
             and type(image_info) is dict and image_info.get("manifest") == "sha256:" + image
             and type(interpreter) is dict and interpreter.get("path") == INTERPRETER
             and type(installed) is dict and set(installed) == names, "exact local tool origin or identity differs")
    for tool in (interpreter, *installed.values()):
        _require(type(tool) is dict and type(tool.get("version")) is str and 1 <= len(tool["version"]) <= 512
                 and type(tool.get("sha256")) is str and re.fullmatch("[a-f0-9]{64}", tool["sha256"]),
                 "bounded local version and executable identity required")


def admit_local_status(artifacts, *, authority):
    """Validate owned, reviewed local evidence from exact bytes without I/O."""
    _require(type(authority) is TrustedLocalStatusAuthority and getattr(authority, "_seal", None) is _AUTHORITY_SEAL,
             "trusted local STATUS authority required")
    review = records._decode(authority._review_bytes, LocalStatusHostReview, records.MAX_ENVELOPE_BYTES)
    _require(type(artifacts) is tuple and 1 <= len(artifacts) <= records.MAX_ARTIFACTS,
             "bounded exact local status artifact tuple required")
    _require(all(type(row) is records.ArtifactBytes and type(row.data) is bytes for row in artifacts),
             "typed exact artifact bytes required")
    total = sum(len(row.data) for row in artifacts)
    _require(total <= records.MAX_TOTAL_BYTES, "local firmware evidence byte cap exceeded")
    supplied, verified = {}, []
    for item in artifacts:
        item = records.ArtifactBytes(reference=records._reference(item.reference), data=item.data)
        key = records._key(item.reference)
        _require(key not in supplied, "duplicate local artifact identity")
        supplied[key] = item
    seen = set()

    def resolve(reference, role, attempt=None):
        key = records._key(reference)
        _require(reference.revision_id == review.revision_id and reference.attempt_id == attempt
                 and key in supplied and supplied[key].reference == reference and key not in seen,
                 "missing, duplicate or out-of-scope evidence reference")
        seen.add(key)
        data = supplied[key].data
        verified.append(LocalStatusVerifiedArtifact(reference=reference, size_bytes=len(data), roles=(role,)))
        return data

    report_raw = resolve(review.report_ref, "local_report")
    report = records._decode(report_raw, LocalStatusReport, records.MAX_ENVELOPE_BYTES)
    _require(report_raw == records._encode(report), "canonical local STATUS report required")
    _require(report.image_manifest_sha256 == review.image_manifest_sha256
             and report.source_manifest_ref.sha256 == review.source_manifest_sha256
             and report.tool_metadata_ref.sha256 == review.tool_metadata_sha256, "local report differs from host review")
    revision_raw = resolve(report.project_revision_ref, "project_revision")
    revision = records._decode(revision_raw, records.EngineeringProjectRevision)
    _require(revision_raw == records._encode(revision)
             and (revision.project_id, revision.revision_id) == (review.project_id, review.revision_id)
             and revision.source_refs == (report.source_manifest_ref,)
             and revision.configuration_hash == report.source_manifest_ref.sha256, "owned source revision binding differs")
    source = native._json(resolve(report.source_manifest_ref, "source_manifest"))
    _require(1 <= len(source) <= 64 and all(type(value) is str and re.fullmatch("[a-f0-9]{64}", value)
                                          for value in source.values()), "bounded local source identity map required")
    tools = native._json(resolve(report.tool_metadata_ref, "tool_metadata"))
    _check_local_tools(tools, report.image_manifest_sha256)
    _require(tuple(case.label for case in report.cases) == LABELS, "ordered local STATUS case closure differs")
    original = {}
    for case, pin in zip(report.cases, review.cases, strict=True):
        candidate = case.label.startswith("candidate")
        _require(set(case.artifacts) == _case_artifact_names(candidate), "local STATUS artifact role closure differs")
        _require((case.label, case.external_run_id, case.settlement, case.artifacts["execution.json"].sha256,
                  case.artifacts[CHECKER_RESULT].sha256) == (pin.label, pin.external_run_id, pin.settlement,
                  pin.execution_sha256, pin.checker_result_sha256), "native case differs from independent host review")
        data = {name: resolve(reference, _role(name), case.external_run_id) for name, reference in case.artifacts.items()}
        if case.label.endswith("-replay"):
            parent, before = original[case.label.removesuffix("-replay")]
            _require(case.replay_of_execution == parent.artifacts["execution.json"]
                     and case.identity == parent.identity and data["execution.json"] != before["execution.json"]
                     and all(data[name] == before[name] for name in data
                             if name not in ("execution.json", CHECKER_RESULT, "results.xml")),
                     "saved replay differs from exact local parent")
        else:
            _require(case.replay_of_execution is None, "original cannot have replay parent")
            original[case.label] = (case, data)
        _check_result(case, data, source, tools)
    _check_correction(original["bad"][1], original["candidate"][1])
    _require(seen == set(supplied), "unreferenced local status artifact")
    envelope = LocalStatusAdmissionEnvelope(project_id=review.project_id, revision_id=review.revision_id,
        report_ref=review.report_ref, project_revision_ref=report.project_revision_ref,
        host_review_sha256=native._hash(authority._review_bytes),
        validator_implementation_sha256=review.installed_validator_sha256, artifacts=tuple(verified),
        total_artifact_bytes=total)
    encoded = records._encode(envelope)
    _require(len(encoded) <= records.MAX_ENVELOPE_BYTES, "local STATUS envelope size exceeded")
    admitted = object.__new__(AdmittedLocalStatus)
    for name, value in dict(envelope=envelope, report=report, project_revision=revision,
                            artifacts=tuple(supplied[records._key(row.reference)] for row in verified),
                            _encoded=encoded, _seal=_ADMISSION_SEAL).items():
        object.__setattr__(admitted, name, value)
    return admitted


def serialize_local_status(admitted):
    _require(type(admitted) is AdmittedLocalStatus and getattr(admitted, "_seal", None) is _ADMISSION_SEAL,
             "exact validated local STATUS admission required")
    return admitted._encoded


def decode_local_status(envelope_bytes):
    """Decode the version header/envelope for store dispatch; no trust is granted."""
    envelope = records._decode(envelope_bytes, LocalStatusAdmissionEnvelope, records.MAX_ENVELOPE_BYTES)
    _require(records._encode(envelope) == envelope_bytes, "canonical stored local STATUS admission required")
    return envelope


def read_local_status(envelope_bytes, artifacts, *, authority):
    """Re-admit stored bytes using an independently supplied durable host review."""
    decode_local_status(envelope_bytes)
    admitted = admit_local_status(artifacts, authority=authority)
    _require(serialize_local_status(admitted) == envelope_bytes, "canonical stored local STATUS admission differs")
    return admitted


def project_local_status(admitted):
    """Project bounded validated local results. Storage supplies any public IDs."""
    serialize_local_status(admitted)
    supplied = {records._key(item.reference): item.data for item in admitted.artifacts}

    def data(reference):
        return supplied[records._key(reference)]

    # Reopen the sealed report bytes, never project a mutated nested model.
    report = records._decode(data(admitted.envelope.report_ref), LocalStatusReport, records.MAX_ENVELOPE_BYTES)
    cases = []
    for case in report.cases:
        result = native._json(data(case.artifacts[CHECKER_RESULT]))
        observation = records._decode(data(case.artifacts["observation.json"]), HarnessOutput)
        mmio = []
        for bus in observation.transfers:
            if not bus.instruction and 0x40000000 <= bus.address < 0x40000010:
                mmio.append(dict(index=len(mmio), bus_sequence=bus.sequence, cycle=bus.cycle, address=bus.address,
                                 write_strobes=bus.write_strobes, write_data=bus.write_data, read_data=bus.read_data))
        cases.append(dict(label=case.label, external_run_id=case.external_run_id,
            producer_execution_status=case.producer_execution_status, design_verdict=case.design_verdict,
            identity=case.identity.model_dump(mode="json"), mmio=mmio, first_conflict=result["first_conflict"],
            failure_signature=result["failure_signature"], replay_of_execution=(
                case.replay_of_execution.model_dump(mode="json") if case.replay_of_execution else None),
            artifacts={name: case.artifacts[name].model_dump(mode="json") for name in
                       ("execution.json", CHECKER_RESULT, "observation.json", "firmware.elf", "firmware.bin", "registers.h")}))
    return dict(domain="firmware", schema_version="firmware.local-status-investigation.v1", data=dict(
        origin=report.origin, operation="admission_only", new_execution="not_run", cases=cases,
        correction=dict(before_header=report.cases[0].artifacts["registers.h"].model_dump(mode="json"),
                        restored_header=report.cases[1].artifacts["registers.h"].model_dump(mode="json"),
                        diff=report.cases[1].artifacts["candidate.diff"].model_dump(mode="json")),
        source_generation_ancestry=report.source_generation_ancestry, physical_authority=report.physical_authority))
