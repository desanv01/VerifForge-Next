"""Offline public reset and report doubles. No simulator or native execution."""
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import pytest

from veriforge.vivado import authority, functional, recipes, rehearsal, validation
from veriforge.vivado.readiness import EXERCISE3_HASHES


# Freeze stimulus separately from the implementation. Derive q from the public
# reset rule, never from the DUT or the production checker's answer key.
INPUTS = ("10", "11", "01", "00", "01", "11", "10", "00", "01", "01", "10", "00")
SYNTH = {"check_timing", "timing_summary", "clocks", "cdc", "methodology", "utilization"}
ROUTE = SYNTH | {"clock_interaction", "route_status", "drc", "exceptions"}


def digest(raw):
    return sha256(raw).hexdigest()


def trace(side):
    samples = []
    for i, bits in enumerate(INPUTS):
        rst, d = map(int, bits)
        q = d if side == "O" else d & (1 - rst)
        samples.append(dict(edge=i, rst=rst, d=d, q=q))
    return dict(variant=side, samples=samples, rtl_sha256=digest(functional.rtl(side)),
                testbench_sha256="a" * 64, tool_version="Verilator 5.042 synthetic")


@pytest.fixture(scope="module")
def paired():
    files = {}
    for side in "OK":
        files.update(rehearsal.stage("F-" + side, trace(side)))
        files.update(rehearsal.stage("S-" + side))
        files.update(rehearsal.stage("R-" + side))
    return files


def test_public_authority_is_separate_from_historical_pins():
    info = authority.project()
    requirements = json.loads(authority.REQUIREMENTS)
    assert info["board_revision"] is requirements["board_authority"] is None
    assert info["tool_scope"] == "synthetic_header_only"
    assert info["xdc_scope"] == "synthetic_marker_only"
    assert info["functional_top"] == requirements["functional_top"] == "vf_reset"
    assert info["checker_sha256"] == digest(Path(functional.__file__).read_bytes())
    assert info["requirements_sha256"] == digest(authority.REQUIREMENTS)
    assert info["diff_sha256"] == digest(info["diff"].encode())
    assert info["original_sha256"] != info["candidate_sha256"]
    assert functional.rtl("O").replace(b"if (rst) q <= d;", b"if (rst) q <= 1'b0;") == functional.rtl("K")
    assert requirements["vectors"] == [list(map(int, pair)) for pair in INPUTS]
    assert requirements["expected"] == [s["q"] for s in trace("K")["samples"]]
    for side, key in (("O", "original_sha256"), ("K", "candidate_sha256")):
        profile = recipes.profile("R-" + side)
        assert profile.functional_specification_sha256 == info["requirements_sha256"]
        assert profile.sources[0].sha256 == info[key] == digest(functional.rtl(side))
        assert profile.sources[2].sha256 == info["xdc_sha256"] == digest(authority.CONSTRAINTS)
        assert all(src.sha256 != EXERCISE3_HASHES[src.name] for src in profile.sources)
    for invalid in ("original", "Exercise3", "X", ""):
        with pytest.raises(ValueError):
            functional.rtl(invalid)


@pytest.mark.parametrize("field,value", [
    ("edge", True), ("edge", 2), ("edge", 1.0), ("rst", 0), ("d", 0),
    ("q", False), ("q", "x"), ("q", "z"), ("q", 2), ("q", None), ("expected", 1),
])
def test_malformed_sample_is_invalid_evidence(field, value):
    observation = trace("K")
    observation["samples"][1][field] = value
    with pytest.raises(ValueError):
        functional.check("K", observation)


def test_missing_duplicate_shifted_reordered_and_extra_samples():
    observation = trace("K")
    rows = observation["samples"]
    for invalid in (rows[1:], rows + [rows[-1]], [rows[0], *rows[:-1]], rows[1:] + rows[:1],
                    [dict(row, edge=row["edge"] + 1) for row in rows],
                    [dict(row, edge=i) for i, row in enumerate(rows[1:] + rows[:1])]):
        with pytest.raises(ValueError):
            rehearsal.stage("F-K", dict(observation, samples=invalid))


@pytest.mark.parametrize("field,value", [
    ("variant", "O"), ("rtl_sha256", "f" * 64), ("testbench_sha256", "a" * 63),
    ("tool_version", "unknown"), ("tool_version", "Verilator 5.042\nextra"), ("verdict", "pass"),
])
def test_wrong_or_extra_trace_identity(field, value):
    with pytest.raises(ValueError):
        rehearsal.stage("F-K", {**trace("K"), field: value})


def test_public_control_witness_does_not_qualify_native_repair(paired):
    original = {name: raw for name, raw in paired.items() if name[2] == "O"}
    assert len(original) == 20 and len(paired) == 40
    baseline = rehearsal.report(original)
    assert baseline["public_control"] == {"original_witness": True, "candidate_verified": False}
    assert baseline["comparison"] == {}
    result = rehearsal.report(paired)
    assert result == rehearsal.report(dict(reversed(paired.items())))
    assert result["members"] == {name: digest(raw) for name, raw in paired.items()}
    assert result["provenance"] == "synthetic_rehearsal"
    assert result["public_control"] == {"original_witness": True, "candidate_verified": True}
    control, candidate = (result["stages"]["F-" + side] for side in "OK")
    assert (control["verdict"], control["first_mismatch"], control["mismatches"]) == ("fail", 1, [1, 5])
    assert (candidate["verdict"], candidate["first_mismatch"], candidate["mismatches"]) == ("pass", None, [])
    gate = result["eligibility"]
    assert gate["native"] is False and gate["board"] == "unassessed"
    assert gate["disposition"] == "inconclusive" and gate["human_decision"] is None
    assert {"historical_capture_not_native_authority", "independent_function_reset_and_cdc_authority_missing",
            "device_and_license_unverified", "current_stage_grants_absent"} <= set(gate["blockers"])


@pytest.mark.parametrize("side,edge", [("K", 1), ("K", 11), ("O", 5)])
def test_valid_adverse_observation_withholds_control_acceptance(paired, side, edge):
    evidence = trace(side)
    evidence["samples"][edge]["q"] ^= 1
    result = rehearsal.report({**paired, **rehearsal.stage("F-" + side, evidence)})
    assert result["public_control"]["candidate_verified"] is False
    assert result["eligibility"]["disposition"] == "inconclusive"
    if side == "K":
        assert result["stages"]["F-K"]["mismatches"] == [edge]
    else:
        assert result["public_control"]["original_witness"] is False


@pytest.mark.parametrize("prefix,phase,reports", [("S", "synthesis", SYNTH), ("R", "routed", ROUTE)])
def test_like_stage_metrics_and_lineage_from_raw_bytes(paired, prefix, phase, reports):
    result = rehearsal.report(paired)
    before, after = (result["stages"][prefix + "-" + side] for side in "OK")
    comparison = result["comparison"][phase]
    assert before["parent_investigation_sha256"] is None
    assert after["parent_investigation_sha256"] == before["investigation_sha256"] == comparison["baseline_sha256"]
    assert comparison["candidate_sha256"] == after["investigation_sha256"]
    assert comparison["status"] == "not_comparable" and comparison["scope"] == "synthetic_only"
    assert comparison["blockers"] == ["execution_not_completed"]
    assert comparison["changed_sources"] == ["exercise3_core.v"] and comparison["unchanged_requirements"]
    assert comparison["timing_delta_ns"] == dict(wns_ns=-.125, whs_ns=-.025, wpws_ns=0,
                                                  tns_ns=0, ths_ns=0, tpws_ns=0)
    for stage, side in ((before, "O"), (after, "K")):
        tag = f"{prefix}-{side}"
        assert stage["execution"] == "not_run" and stage["phase"] == phase
        expected = {f"{tag}-{name}.rpt" for name in reports}
        assert set(stage["reports"]) == expected
        assert stage["report_sha256"] == {name: digest(paired[name]) for name in expected}
        for name in expected:
            first = paired[name].decode().splitlines()[0].split(" | ")
            assert first == ["SYNTHETIC REPORT DOUBLE", result["project"]["profile"], tag,
                             stage["association_sha256"]]
        rows = paired[f"{tag}-timing_summary.rpt"].decode().splitlines()
        header = next(i for i, row in enumerate(rows) if row.startswith("WNS("))
        values = dict(zip(rows[header].split(), map(Decimal, rows[header + 1].split()), strict=True))
        assert len(values) == 12
        for metric, value in stage["timing"].items():
            assert Decimal(str(value)) == values[metric.removesuffix("_ns").upper() + "(ns)"]
        assert len(stage["timing"]) == 6
        for kind in ("Setup", "Hold", "Pulse"):
            assert values[kind + "Total"] == 1 and values[kind + "Fail"] == stage[kind.lower() + "_failing"] == 0
        assert [p["kind"] for p in stage["paths"]] == ["setup", "hold"]
        for path in stage["paths"]:
            source = paired[path["file"]].decode().splitlines()[path["line"] - 1].split()
            assert source[:4] == [path[k] for k in ("kind", "startpoint", "endpoint", "clock")]
            requirement, arrival, slack = map(Decimal, source[4:])
            assert slack == (requirement - arrival if path["kind"] == "setup" else arrival - requirement)
            assert float(slack) == path["slack_ns"]
        nets = 9 if side == "O" else 10
        assert stage["route"] == (dict(routable=nets, routed=nets, errors=0, drc=0) if prefix == "R" else None)
        assert len(stage["coverage"]["endpoints"]) == 3
        assert stage["coverage"]["timing18"] == 0
        for resource in stage["utilization"]:
            assert resource["percent"] == 100 * resource["used"] / resource["capacity"]


@pytest.mark.parametrize("name,old,new", [
    ("timing_summary", b"WNS(ns)", b"UNKNOWN(ns)"),
    ("timing_summary", b"TNS(ns) ", b""),
    ("timing_summary", b"WHS(ns)", b"WHS(ns) WHS(ns)"),
    ("timing_summary", b"1.750", b"-0.010"),
    ("timing_summary", b"0.175", b"N/A"),
    ("timing_summary", b"setup d q_reg/D", b""),
    ("timing_summary", b"Build 6511674", b"Build 6511675"),
    ("timing_summary", b"Routed", b"Synthesized"),
    ("timing_summary", b"xc7a200tsbg484-1", b"wrong_part"),
    ("methodology", b"TIMING-18", b"UNKNOWN"),
    ("check_timing", b"input rst", b"input d"),
    ("check_timing", b"min max", b"max"),
    ("cdc", b"crossings 0", b"crossings 1"),
    ("exceptions", b"ignored 0", b"ignored 1"),
    ("route_status", b"routable nets.... : 9", b"routable nets.... : 10"),
    ("drc", b"Checks found: 0", b"Checks found: 1"),
    ("utilization", b"FF 1 200", b"FF 201 200"),
])
def test_reject_unknown_missing_duplicate_and_adverse_report_facts(name, old, new):
    reports = recipes.generate("R-O")
    key = name + ".rpt"
    assert old in reports[key]
    reports[key] = reports[key].replace(old, new)
    with pytest.raises(ValueError):
        validation.validate("R-O", reports)


def test_wrong_stage_parent_and_wrong_side_cannot_be_joined():
    original, _ = validation.validate("R-O", recipes.generate("R-O"))
    synthesis, _ = validation.validate("S-O", recipes.generate("S-O"))
    candidate = recipes.generate("R-K")
    for parent in (None, synthesis, replace(original, project=recipes.profile("R-K")),
                   replace(original, investigation_sha256="f" * 64),
                   replace(original, complete_report_set=False), replace(original, tool_version="unrelated")):
        with pytest.raises(ValueError):
            validation.validate("R-K", candidate, parent)
    for tampered in (recipes.generate("R-O"), recipes.generate("S-K")):
        with pytest.raises(ValueError):
            validation.validate("R-K", tampered, original)
    for stage in ("H", "Q", "S-X", "R", "F-O", "native"):
        with pytest.raises(ValueError):
            rehearsal.stage(stage)
    with pytest.raises(ValueError):
        rehearsal.stage("S-O", trace("O"))


def test_reread_requires_exact_canonical_membership_and_lineage(paired):
    trace_key = "F-K-trace.json"
    raw = paired[trace_key]
    summary = json.loads(paired["R-K.json"])
    summary["parent_investigation_sha256"] = json.loads(paired["S-O.json"])["investigation_sha256"]
    altered = [
        {"../extra": b"x"}, {trace_key: b" " + raw}, {trace_key: b'{"variant":"K",' + raw[1:]},
        {trace_key: b"[" * 65537}, {trace_key: b"\xff"}, {"F-K.json": paired["F-O.json"]},
        {"R-K.json": json.dumps(summary, sort_keys=True, separators=(",", ":")).encode()},
        {"R-K-clocks.rpt": paired["S-K-clocks.rpt"]},
        rehearsal.stage("F-K", dict(trace("K"), testbench_sha256="f" * 64)),
        rehearsal.stage("F-K", dict(trace("K"), tool_version="Verilator 5.042 another build")),
    ]
    for replacement in altered:
        with pytest.raises(ValueError):
            rehearsal.report({**paired, **replacement})
    for name in paired:
        with pytest.raises(ValueError):
            rehearsal.report({k: v for k, v in paired.items() if k != name})
