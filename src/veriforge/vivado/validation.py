"""Read only the public rehearsal format, never arbitrary native report text."""
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

from . import recipes
from .authority import CLOCK, TOOL, association, digest, encode
from .investigation import (
    VivadoExecution, VivadoInvestigation, compare_vivado_candidate, investigate_vivado_reports,
)


VALIDATOR_SHA256 = digest(Path(__file__).read_bytes())


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _timing(rows, timing, filename, first_line):
    # In this closed exercise each path group has one observed endpoint.
    _require(len(rows) == 5, "missing or duplicate timing rows")
    values = list(map(Decimal, rows[1].split()))
    _require(len(values) == 12 and len(timing) == 6, "missing timing metrics")
    for index, key in enumerate(("wns", "whs", "wpws")):
        worst, total, failing, endpoints = values[index * 4:index * 4 + 4]
        _require(worst == Decimal(str(timing[key + "_ns"])) and worst >= 0 and total == failing == 0
                 and endpoints == 1, "timing or endpoint coverage failed")
    paths = []
    for line, kind in enumerate(("setup", "hold"), 3):
        label, start, end, clock, *numbers = rows[line].split()
        required, arrival, slack = map(Decimal, numbers)
        _require((label, start, end, clock) == (kind, "d", "q_reg/D", CLOCK), "path association")
        expected = required - arrival if kind == "setup" else arrival - required
        _require(expected == slack == values[0 if kind == "setup" else 4], "path slack mismatch")
        paths.append({"kind": kind, "startpoint": start, "endpoint": end, "clock": clock,
                      "requirement_ns": float(required), "arrival_ns": float(arrival),
                      "slack_ns": float(slack), "file": filename, "line": first_line + line})
    return {"timing": timing, "setup_failing": int(values[2]), "hold_failing": int(values[6]),
            "pulse_failing": int(values[10]), "paths": paths}


def _resources(rows):
    result = []
    for name, row in zip(("LUT", "FF", "BRAM", "DSP", "Clock", "IO"), rows, strict=True):
        resource, count, capacity = row.split()
        used, available = int(count), int(capacity)
        _require(name == resource and available > 0 and 0 <= used <= available, "resource limit")
        result.append({"resource": name, "used": used, "capacity": available,
                       "percent": round(100 * used / available, 3)})
    return result


def _coverage(record, rows):
    counts = record.missing_input_delays, record.missing_output_delays, record.methodology_missing_io
    _require(counts == (0, 0, 0), "unknown or missing external timing")
    endpoints = rows["check_timing"][3:]
    expected = [f"{direction} {port} {CLOCK} min max synchronous"
                for direction, port in (("input", "rst"), ("input", "d"), ("output", "q"))]
    _require(endpoints == expected and rows["check_timing"][2] == "unconstrained endpoints 0",
             "unaccounted endpoint or min/max coverage")
    _require(rows["cdc"] == ["clock domains 1 crossings 0", "reset rst synchronous active high"],
             "unknown crossing or reset")
    _require(rows["methodology"][1:] == ["other warnings 0", "waivers 0"], "unreviewed warnings")
    coverage = {"missing_inputs": counts[0], "missing_outputs": counts[1], "timing18": counts[2],
                "unconstrained": 0, "endpoints": endpoints, "cdc": rows["cdc"][0],
                "reset": rows["cdc"][1], "exceptions": "not_reported", "clock_interactions": "not_reported"}
    route = None
    if record.design_phase == "routed":
        _require(rows["clock_interaction"] == [f"{CLOCK} -> {CLOCK} timed"]
                 and rows["exceptions"] == ["applied 0 ignored 0"], "clock or exception coverage")
        coverage.update(exceptions=rows["exceptions"][0], clock_interactions=rows["clock_interaction"][0])
        total, routed, errors = (int(line.split(": ")[1]) for line in rows["route_status"])
        _require(total == routed == record.fully_routed_nets and total > 0
                 and errors == record.routing_errors == record.drc_reported_checks == 0
                 and rows["drc"][1:] == ["waivers 0"], "route completeness or DRC")
        route = {"routable": total, "routed": routed, "errors": errors, "drc": record.drc_reported_checks}
    return coverage, route


def validate(stage: str, reports: dict[str, bytes],
             original: VivadoInvestigation | None = None) -> tuple[VivadoInvestigation, dict]:
    """Reject any report outside the frozen fixture, then independently check its facts."""
    profile = recipes.profile(stage)
    expected = recipes.generate(stage)
    _require(type(reports) is dict and reports.keys() == expected.keys(), "report membership")
    # Only fixed synthetic bytes are admissible. This also bounds the reader
    # before parsing and excludes duplicate metrics, unknown zeros and junk.
    for name, raw in reports.items():
        _require(type(raw) is bytes and raw == expected[name], "synthetic report identity mismatch")
    if stage.endswith("K"):
        baseline = stage[0] + "-O"
        expected_parent, _ = validate(baseline, recipes.generate(baseline))
        _require(original == expected_parent, "wrong original")
    else:
        _require(original is None, "unexpected original parent")
    association_id = association(stage, profile)
    manifest = {name: digest(raw) for name, raw in reports.items()}
    # The legacy schema requires a digest even for not_run. Bind a public
    # exercise manifest here, never a simulated successful execution receipt.
    execution = VivadoExecution("not_run", None, digest(encode([association_id, manifest])))
    record = investigate_vivado_reports(
        profile, execution, reports,
        parent_investigation_sha256=original.investigation_sha256 if original else None,
    )
    _require(record.complete_report_set and record.design_phase == recipes.PHASES[stage]
             and record.tool_version == TOOL, "legacy reader disagrees with synthetic headers")
    rows = {}
    lines = {}
    for name in recipes.names(stage):
        header = recipes.header(stage, name)
        lines[name] = header.count("\n") + 1
        rows[name] = reports[name + ".rpt"].decode("ascii")[len(header):].splitlines()
    coverage, route = _coverage(record, rows)
    prefix = stage + "-"
    summary = {
        "phase": record.design_phase, "variant": stage[-1], "provenance": "synthetic_rehearsal",
        "execution": record.execution.status, "association_sha256": association_id,
        "investigation_sha256": record.investigation_sha256,
        "parent_investigation_sha256": record.parent_investigation_sha256,
        "validator_sha256": VALIDATOR_SHA256, "parser_sha256": record.parser_sha256,
        "project": asdict(profile), "tool_version": record.tool_version,
        "reports": [prefix + name for name in expected],
        "report_sha256": {prefix + name: value for name, value in manifest.items()},
        "coverage": coverage, "route": route, "utilization": _resources(rows["utilization"]),
        **_timing(rows["timing_summary"], dict(record.internal_timing),
                  prefix + "timing_summary.rpt", lines["timing_summary"]),
        "findings": [
            {"code": "SYNTHETIC_TIMING", "detail": "Synthetic setup and hold values only.",
             "file": prefix + "timing_summary.rpt", "line": lines["timing_summary"] + 1},
            {"code": "BOARD_IO_UNASSESSED", "detail": "Public fixture endpoints only.",
             "file": prefix + "check_timing.rpt", "line": lines["check_timing"] + 3},
            {"code": "BOARD_CDC_UNASSESSED", "detail": "No board or asynchronous safety claim.",
             "file": prefix + "cdc.rpt", "line": lines["cdc"]},
        ],
    }
    return record, summary


def compare(original: VivadoInvestigation, candidate: VivadoInvestigation) -> dict:
    result = compare_vivado_candidate(original, candidate)
    _require(original.project.recipe_sha256 == candidate.project.recipe_sha256
             and result.unchanged_requirements and result.changed_sources == ("exercise3_core.v",)
             and result.blockers == ("execution_not_completed",), "incompatible report pair")
    # Preserve v1's not_comparable status. Differences describe the report
    # double and cannot attest a tool run or estimate a real design change.
    return {**asdict(result), "scope": "synthetic_only", "timing_delta_ns": {
        key: round(value - dict(original.internal_timing)[key], 3)
        for key, value in candidate.internal_timing
    }}
