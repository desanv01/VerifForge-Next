"""Match a host-reviewed historical completion to one exact admitted original.

The normalized record is an independent review input. Only the fixed controller
receipt protocol below is supported. Report interpretation supplies no execution
authority.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Annotated, Literal, Mapping

from pydantic import Field, StrictBool, StrictInt, ValidationError

from veriforge.contracts import Identifier, Sha256, WireModel
from veriforge.contracts.engineering import EvidenceReference

from .investigation import (
    MAX_BYTES, REPORTS, SYNTH_REPORTS, VivadoExecution, VivadoInvestigation,
    VivadoProjectIdentity, investigate_vivado_reports,
)
from .readiness import CLOCK_PERIOD_NS, EXERCISE3_HASHES, PART, TOP
from .repair_execution import PROFILES


class CaptureArtifact(WireModel):
    name: Identifier
    reference: EvidenceReference
    bytes: Annotated[StrictInt, Field(gt=0, le=MAX_BYTES)]


class OriginalAssociation(WireModel):
    project_id: Identifier
    version_id: Identifier
    content_sha256: Sha256
    revision_id: Identifier
    revision_sha256: Sha256
    attempt_id: Identifier
    configuration: EvidenceReference
    requirements: EvidenceReference
    recipe: EvidenceReference
    receipt: CaptureArtifact
    sources: Annotated[tuple[CaptureArtifact, ...], Field(min_length=3, max_length=3)]
    reports: Annotated[tuple[CaptureArtifact, ...], Field(min_length=6, max_length=10)]


class Settlement(WireModel):
    active_owned_processes: StrictInt
    job_handle_closed: StrictBool
    reader_settled: StrictBool
    pipe_closed: StrictBool
    errors: Annotated[tuple[Identifier, ...], Field(max_length=16)]


class CompletionReview(WireModel):
    schema_version: Literal["vivado.completed-original-review.v1"]
    scope: Literal["recorded_native_characterization"]
    association: OriginalAssociation
    profile: Literal["synthesis", "routed"]
    part: Literal["xc7a200tsbg484-1"]
    top: Literal["exercise3_nexys_video_top"]
    clock_period_ps: Literal[10000]
    plan_sha256: Sha256
    controller_sha256: Sha256
    launcher_sha256: Sha256
    tool_sha256: Sha256
    tool_version: Annotated[str, Field(pattern=r"^2026\.1\+build\.[0-9]{1,12}$")]
    provenance_sha256: Sha256
    receipt_persisted: StrictBool
    exit_code: StrictInt
    limit_reason: None
    settlement: Settlement


def _require(predicate):
    if not predicate:
        raise ValueError("completed original authority unavailable or mismatched")


def _hash(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
    return sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value.model_dump(mode="json"), sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def _unique(pairs):
    values = dict(pairs)
    _require(len(values) == len(pairs))
    return values


def _invalid_constant(_):
    raise ValueError("invalid completed original receipt constant")


def _check_receipt(raw, record, artifacts):
    receipt = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant)
    _require(type(receipt) is dict and receipt.get("success") is True and
             receipt.get("receipt_persisted") is True and type(receipt.get("exit_code")) is int and
             receipt["exit_code"] == 0 and "limit_reason" in receipt and receipt["limit_reason"] is None)
    _require(receipt.get("plan_sha256") == record.plan_sha256 and
             receipt.get("script_sha256") == record.association.recipe.sha256)
    cleanup = receipt.get("cleanup")
    _require(type(cleanup) is dict and type(cleanup.get("active_owned_processes_after_cleanup")) is int and
             cleanup["active_owned_processes_after_cleanup"] == 0 and
             all(cleanup.get(key) is True for key in ("job_handle_closed", "reader_settled", "pipe_closed")) and
             cleanup.get("errors") == [])
    manifest = receipt.get("artifacts")
    _require(type(manifest) is dict)
    for item in artifacts:
        binding = manifest.get(item.name)
        _require(type(binding) is dict and type(binding.get("bytes")) is int and
                 binding == {"bytes": item.bytes, "sha256": item.reference.sha256})


@dataclass(frozen=True, slots=True)
class ReviewedCompletedOriginal:
    """Host-only record and pins supplied after independent capture review."""

    record: bytes
    record_sha256: str
    provenance_sha256: str
    plan: bytes

    def checked_record(self) -> CompletionReview:
        _require(_hash(self.record) == self.record_sha256)
        try:
            record = CompletionReview.model_validate_json(self.record, strict=True)
        except ValidationError:
            raise ValueError("invalid typed completed original review") from None
        # Canonical equality rejects duplicate keys and alternate encodings.
        _require(_canonical(record) == self.record)
        _require(_hash(self.plan) == record.plan_sha256)
        _require(record.provenance_sha256 == self.provenance_sha256)
        return record


def verify_completed_original(
    capture: ReviewedCompletedOriginal,
    association: OriginalAssociation,
    project: VivadoProjectIdentity,
    *,
    profile: str,
    launcher_sha256: str | None,
    provenance: bytes,
    receipt: bytes,
    recipe: bytes,
    reports: Mapping[str, bytes],
) -> VivadoInvestigation:
    """Return historical report interpretation only after full identity closure."""
    _require(type(capture) is ReviewedCompletedOriginal and type(association) is OriginalAssociation)
    record = capture.checked_record()
    _require(record.association == association and record.profile == profile)
    _require(association.receipt.name == "receipt" and project.functional_specification_sha256 is None)
    _require(_hash(provenance) == capture.provenance_sha256)
    _require(_hash(receipt) == association.receipt.reference.sha256 and len(receipt) == association.receipt.bytes)
    _require(association.receipt.reference.revision_id == association.revision_id and
             association.receipt.reference.attempt_id == association.attempt_id)
    _require((project.part, project.top, project.clock_period_ns) == (PART, TOP, CLOCK_PERIOD_NS))
    _require(_hash(recipe) == project.recipe_sha256 == association.recipe.sha256 == PROFILES[profile][2])
    _require(record.controller_sha256 == PROFILES[profile][1] and record.launcher_sha256 == launcher_sha256)
    _require(record.receipt_persisted and record.exit_code == 0 and record.limit_reason is None)
    settlement = record.settlement
    _require(settlement.active_owned_processes == 0 and settlement.job_handle_closed and
             settlement.reader_settled and settlement.pipe_closed and not settlement.errors)

    expected_sources = {s.name: (s.sha256, s.size_bytes) for s in project.sources}
    _require({name: sha for name, (sha, _) in expected_sources.items()} == EXERCISE3_HASHES)
    _require(len(association.sources) == len(expected_sources) and
             {item.name: (item.reference.sha256, item.bytes) for item in association.sources} == expected_sources)
    _require(all(item.reference.revision_id == association.revision_id for item in association.sources))

    expected_names = {name + ".rpt" for name in (REPORTS if profile == "routed" else SYNTH_REPORTS)}
    _require(len(association.reports) == len(expected_names) and
             {item.name for item in association.reports} == expected_names == set(reports))
    for item in association.reports:
        _require(item.reference.revision_id == association.revision_id and
                 item.reference.attempt_id == association.attempt_id and
                 _hash(reports[item.name]) == item.reference.sha256 and len(reports[item.name]) == item.bytes)
    _check_receipt(receipt, record, association.sources + association.reports)

    result = investigate_vivado_reports(
        project, VivadoExecution("completed", 0, association.receipt.reference.sha256), reports,
    )
    _require(result.complete_report_set and result.design_phase == profile and result.tool_version == record.tool_version)
    return result
