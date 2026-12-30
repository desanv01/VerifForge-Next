"""Path-free public reset exercise and synthetic report comparison.

The trusted caller supplies simulator observations and authenticates the stored
membership. This adapter launches nothing and grants no native capability.
"""
import json

from . import functional, recipes, validation
from .authority import BLOCKERS, CHECKER_SHA256, REQUIREMENTS, digest, encode, project


def _functional(variant: str, evidence: dict) -> dict[str, bytes]:
    result = functional.check(variant, evidence)
    trace = encode(evidence)
    summary = {
        **result, "trace_sha256": digest(trace), "checker_sha256": CHECKER_SHA256,
        "requirements_sha256": digest(REQUIREMENTS),
    }
    return {result["trace_file"]: trace, f"F-{variant}.json": encode(summary)}


def stage(stage_id: str, functional: dict | None = None) -> dict[str, bytes]:
    """Produce one flat member set. K's synthetic parent is fixed by the recipe.

    Publication still requires rereading the actual O artifacts in report().
    """
    if stage_id in ("F-O", "F-K"):
        return _functional(stage_id[-1], functional)
    if functional is not None or stage_id not in recipes.PHASES:
        raise ValueError("unknown or inconsistent report stage")
    reports = recipes.generate(stage_id)
    original = None
    if stage_id.endswith("K"):
        parent = stage_id[0] + "-O"
        original, _ = validation.validate(parent, recipes.generate(parent))
    _, summary = validation.validate(stage_id, reports, original)
    return {stage_id + ".json": encode(summary),
            **{stage_id + "-" + name: raw for name, raw in reports.items()}}


def _members(variant: str) -> set[str]:
    result = {f"F-{variant}-trace.json", f"F-{variant}.json"}
    for stage_id in ("S-" + variant, "R-" + variant):
        result.add(stage_id + ".json")
        result.update(f"{stage_id}-{name}.rpt" for name in recipes.names(stage_id))
    return result


def report(files: dict[str, bytes]) -> dict:
    """Re-read exactly one complete original or a complete O/K pair."""
    original, candidate = _members("O"), _members("K")
    if type(files) is not dict or files.keys() not in (original, original | candidate):
        raise ValueError("incomplete or unexpected rehearsal membership")
    if any(type(v) is not bytes or not 0 < len(v) <= 65536 for v in files.values()):
        raise ValueError("invalid rehearsal member")
    paired = files.keys() != original
    stages, records, comparisons = {}, {}, {}
    for variant in ("OK" if paired else "O"):
        name = f"F-{variant}"
        trace = files[name + "-trace.json"]
        try:
            evidence = json.loads(trace.decode("ascii"))
        except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("malformed reset trace") from exc
        expected = _functional(variant, evidence)
        if any(files[k] != raw for k, raw in expected.items()):
            raise ValueError("noncanonical trace or functional summary mismatch")
        stages[name] = json.loads(files[name + ".json"])
        for prefix in ("S-", "R-"):
            stage_id = prefix + variant
            reports = {n + ".rpt": files[f"{stage_id}-{n}.rpt"] for n in recipes.names(stage_id)}
            parent = records.get(prefix + "O")
            record, summary = validation.validate(stage_id, reports, parent)
            if encode(summary) != files[stage_id + ".json"]:
                raise ValueError("report summary or lineage mismatch")
            stages[stage_id], records[stage_id] = summary, record
            if parent:
                comparisons[record.design_phase] = validation.compare(parent, record)
    witness = stages["F-O"]["mismatches"] == [1, 5]
    if paired:
        for key in ("testbench_sha256", "tool_version", "checker_sha256", "requirements_sha256"):
            if stages["F-O"][key] != stages["F-K"][key]:
                raise ValueError("functional comparison identity drift")
    result = {
        "schema_version": "vivado.rehearsal.v1", "provenance": "synthetic_rehearsal",
        "project": project(), "requirements": json.loads(REQUIREMENTS),
        "stages": stages, "comparison": comparisons,
        "public_control": {"original_witness": witness, "candidate_verified":
                           paired and witness and stages["F-K"]["verdict"] == "pass"},
        "eligibility": {"native": False, "disposition": "inconclusive", "blockers": BLOCKERS,
                        "board": "unassessed", "human_decision": None},
        "members": {name: digest(raw) for name, raw in files.items()},
    }
    # Return precisely the same list/dict structure as a persisted JSON copy.
    return json.loads(encode(result))
