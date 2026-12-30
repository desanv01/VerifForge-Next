"""Closed, public rehearsal profile. No native authority can be minted here."""
from dataclasses import asdict
from difflib import unified_diff
from hashlib import sha256
import json
from pathlib import Path

from . import functional
from .investigation import VivadoProjectIdentity
from .readiness import CLOCK_PERIOD_NS, EXERCISE3_HASHES, PART, TOP, SourceIdentity


def encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


PROFILE = "public_reset_synthetic_reports.v1"
CLOCK = "sys_clk_pin"
TOOL = "2026.1+build.6511674"
CHECKER_SHA256 = digest(Path(functional.__file__).read_bytes())
# Empty native authority by construction. These bytes describe a parser fixture,
# never a substitute XDC, board handout, approved exception or private wrapper.
WRAPPER = b"SYNTHETIC parser identity only. Functional top is vf_reset.\n"
CONSTRAINTS = b"# SYNTHETIC report profile only. sys_clk_pin period 10.000 ns. No board constraints.\n"
REQUIREMENTS = encode({
    "profile": PROFILE, "functional_top": "vf_reset",
    "sampling": "Drive rst,d at low clk. After each rising edge q is 0 on rst=1, else d.",
    "reset": "synchronous active high, priority over data, valid on every sampled edge",
    "vectors": functional.VECTORS, "expected": functional.EXPECTED,
    "clock": CLOCK, "period_ns": CLOCK_PERIOD_NS, "cdc": "single synchronous domain in fixture",
    "io": [["rst", "input"], ["d", "input"], ["q", "output"]],
    "exceptions": [], "board_authority": None,
})
BLOCKERS = (
    "historical_capture_not_native_authority", "current_reviewed_source_association_missing",
    "independent_function_reset_and_cdc_authority_missing",
    "board_clock_io_and_exception_authority_missing",
    "native_controller_unqualified", "device_and_license_unverified",
    "current_stage_grants_absent", "licensed_original_and_candidate_evidence_missing",
)


def identity(variant: str, recipe_sha256: str) -> VivadoProjectIdentity:
    # v1 uses three fixed filenames. Keep the aliases strictly local to the
    # parser and bind the exact public bytes instead of copying historical pins.
    blobs = (functional.rtl(variant), WRAPPER, CONSTRAINTS)
    sources = tuple(SourceIdentity(name, digest(data), len(data))
                    for name, data in zip(EXERCISE3_HASHES, blobs, strict=True))
    if any(s.sha256 == EXERCISE3_HASHES[s.name] for s in sources):
        raise ValueError("native source cannot be used in the public fixture")
    return VivadoProjectIdentity(PART, TOP, CLOCK_PERIOD_NS, sources, recipe_sha256, digest(REQUIREMENTS))


def project() -> dict:
    original, candidate = functional.rtl("O"), functional.rtl("K")
    diff = "".join(unified_diff(original.decode().splitlines(True), candidate.decode().splitlines(True),
                                "original/vf_reset.v", "candidate/vf_reset.v"))
    return {
        "profile": PROFILE, "part": PART, "top": TOP, "clock": CLOCK,
        "clock_period_ns": CLOCK_PERIOD_NS, "tool": TOOL, "tool_scope": "synthetic_header_only",
        "functional_top": "vf_reset", "board_revision": None,
        "requirements_sha256": digest(REQUIREMENTS), "checker_sha256": CHECKER_SHA256,
        "original_sha256": digest(original), "candidate_sha256": digest(candidate),
        "xdc_sha256": digest(CONSTRAINTS), "xdc_scope": "synthetic_marker_only",
        "diff": diff, "diff_sha256": digest(diff.encode()),
    }


def association(stage: str, profile: VivadoProjectIdentity) -> str:
    return digest(encode({"stage": stage, "profile": PROFILE, "identity": asdict(profile),
                          "checker": CHECKER_SHA256, "diff": project()["diff_sha256"]}))
