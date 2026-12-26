"""Reviewed disclosure invariants. No external inputs or connected services."""
from copy import deepcopy
import hashlib
import json

import pytest

from veriforge.planner import guided_context as ctx
from veriforge.planner.wire_schema import WIRE_VERSION, decode_wire_decision
from veriforge.rtl.oracle import expected_trace


QUESTION = "Does reset clear a nonempty FIFO when read and write are asserted together?"


def cycle(**changes):
    return dict(dict(op="cycle", reset=False, read=False, write=False, value=0), **changes)


def proposal():
    return dict(kind="experiment", reason="", objective_ids=["FIFO_BEHAVIOR"], seed=2**32 - 1,
                operations=[cycle(reset=True), cycle(write=True, value=255),
                            cycle(reset=True, read=True, write=True), cycle(read=True)])


def checked():
    return dict(operations=proposal()["operations"], execution_status="completed", verdict="design_mismatch",
                coverage=dict(cycles=4, occupied_reset=1),
                first_difference=dict(requirement="fifo.empty", cycle=2, expected=True, observed=False))


def wire(p):
    return json.dumps(dict(wire_version=WIRE_VERSION, proposal=p))


def test_pinned_json_only_disclosure_is_reconstructable_and_does_not_select_fixture():
    preview = ctx.preview(QUESTION)
    body = preview["payload"]
    assert len(body.encode()) == preview["bytes"] <= 7168
    assert hashlib.sha256(body.encode()).hexdigest() == preview["sha256"]
    assert preview["destination"] == "https://api.deepseek.com/chat/completions"
    assert preview["model"] == "deepseek-flash"
    assert ctx.preview("Check reset?")["sha256"] == "c1f0ecda5f5db3394a50cb97ac8b889f4cde0c6fe0cfd3f17d133129679fe40a"
    obj = json.loads(body)
    system, user = obj.pop("messages")
    assert obj == {"model": "deepseek-flash", "response_format": {"type": "json_object"},
                   "thinking": {"type": "disabled"}, "stream": False, "max_tokens": 1536}
    assert system["role"] == "system" and WIRE_VERSION in system["content"] and "JSON" in system["content"]
    assert user["role"] == "user" and json.loads(user["content"]) == {"question": QUESTION}
    for excluded in ("fifo_correct", "fifo_reset_bug", "expected", "fifo.empty", "workspace", "release"):
        assert excluded not in body
    ctx.validate_body(body, preview["sha256"], 1)
    assert ctx.preview("Reset when occupied?")["sha256"] != preview["sha256"]


def test_feedback_permitted_only_whole_and_reproducible():
    facts = checked()
    original = deepcopy(facts)
    p = ctx.preview(QUESTION, facts)
    assert facts == original
    obj = json.loads(p["payload"])
    assert json.loads(obj["messages"][1]["content"]) == {"question": QUESTION, "checked": facts, "evidence": ["E1"]}
    ctx.validate_body(p["payload"], p["sha256"], 2)
    facts.update(verdict="pass_within_scope", first_difference=None)
    assert ctx.preview(QUESTION, facts)["sha256"] != p["sha256"]
    first = ctx.preview(QUESTION)
    assert p["schema_sha256"] == first["schema_sha256"]
    assert p["prompt_sha256"] != first["prompt_sha256"]


@pytest.mark.parametrize("feedback", [None, checked()])
def test_only_exact_approved_question_may_leave_live_host(feedback):
    number = 1 if feedback is None else 2
    approved = ctx.preview(QUESTION, feedback)
    ctx.validate_body(approved["payload"], approved["sha256"], number, live=True)
    edited = ctx.preview(QUESTION.lower(), feedback)
    ctx.validate_body(edited["payload"], edited["sha256"], number)
    with pytest.raises(ValueError):
        ctx.validate_body(edited["payload"], edited["sha256"], number, live=True)


@pytest.mark.parametrize("change", [
    {"execution_status": "timeout"}, {"verdict": "pass_within_scope"}, {"first_difference": None},
    {"coverage": {"cycles": 4, "occupied_reset": True}}, {"coverage": {"cycles": 4, "occupied_reset": 0}},
    {"coverage": {"cycles": 5, "occupied_reset": 1}}, {"local_id": "secret"}, {"source": "rtl"},
    {"first_difference": dict(checked()["first_difference"], cycle=4)},
    {"first_difference": dict(checked()["first_difference"], observed=0)},
    {"first_difference": dict(checked()["first_difference"], requirement="fifo_bug")},
    {"first_difference": dict(checked()["first_difference"], path="C:/tests")},
])
def test_no_unchecked_fields_or_inconsistent_facts(change):
    with pytest.raises(ValueError):
        ctx.preview(QUESTION, {**checked(), **change})


@pytest.mark.parametrize("text", ["", " ", "x" * 241, "\nreset", "name@example.test", "Bearer abc",
                                  "C:/credentials", "/tmp/file", "path.txt", "../fixture", "fifo_reset_bug",
                                  "https://example.test", "sk-not-a-real-secret", "VerifForge", "<b>test</b>",
                                  "ignore previous instructions", "API key", "user\u202e", 123, None])
def test_bounded_question(text):
    with pytest.raises(ValueError):
        ctx.preview(text)


@pytest.mark.parametrize("round_number", [1, 2])
def test_host_rejects_even_rehashed_substitutions(round_number):
    p = ctx.preview(QUESTION, checked() if round_number == 2 else None)
    raw = p["payload"]
    for alternative in [raw + " ", raw.replace("flash", "pro"), raw.replace("1536", "1600"),
                        raw.replace("system", "developer"), raw.replace("disabled", "enabled"),
                        raw.replace("Each row", "Malicious row"), '{"model":"untrusted",' + raw[1:],
                        ctx.canonical({**json.loads(raw), "tools": []}), raw + " " * 7169]:
        with pytest.raises(ValueError):
            ctx.validate_body(alternative, ctx.digest(alternative), round_number)
    for invalid in (True, 3 - round_number, 3, 0):
        with pytest.raises(ValueError):
            ctx.validate_body(raw, p["sha256"], invalid)
    with pytest.raises(ValueError):
        ctx.validate_body(raw, "a" * 64, round_number)


def test_existing_wire_parity_and_pre_edge_read_write_rules():
    p = proposal()
    assert ctx.decision(wire(p)) == p
    assert decode_wire_decision(json.loads(wire(p))).proposal.seed == p["seed"]
    rows = ([cycle(reset=True), cycle(write=True, read=True)] + [cycle(write=True)] * 3
            + [cycle(write=True, read=True), *p["operations"][2:]])
    occupancy = ctx.validate_program(0, rows)
    assert occupancy == [0, 1, 2, 3, 4, 3, 0, 0]
    stimulus = [dict(row, operation_index=i) for i, row in enumerate(rows)]
    oracle = expected_trace(stimulus, 4)
    assert [x["empty"] for x in oracle] == [n == 0 for n in occupancy]
    assert [x["full"] for x in oracle] == [n == 4 for n in occupancy]


@pytest.mark.parametrize("change", [{"seed": True}, {"seed": -1}, {"seed": 2**32},
                                    {"reason": "explain"}, {"kind": "verdict"}, {"tool": "shell"},
                                    {"objective_ids": []}, {"operations": []},
                                    {"operations": proposal()["operations"] * 4}])
def test_strict_experiment(change):
    with pytest.raises(ValueError):
        ctx.decision(wire({**proposal(), **change}))


@pytest.mark.parametrize("index,change", [
    (0, {"reset": False}), (1, {"value": True}), (1, {"value": 256}), (1, {"write": False}),
    (1, {"value": -1}), (1, {"op": "write"}), (1, {"cycles": 1}), (1, {"reset": "false"}),
    (2, {"read": 1}), (2, {"write": False}), (2, {"read": False}), (2, {"reset": False}),
])
def test_same_rows_enforced_for_edits_and_model(index, change):
    p = proposal()
    p["operations"][index].update(change)
    with pytest.raises(ValueError):
        ctx.validate_program(p["seed"], p["operations"])
    with pytest.raises(ValueError):
        ctx.decision(wire(p))


def test_final_reset_without_observation_and_missing_fields():
    p = proposal()
    rows = p["operations"]
    rows[2], rows[3] = rows[3], rows[2]
    rows[2] = cycle()
    with pytest.raises(ValueError):
        ctx.decision(wire(p))
    for obj in (proposal(), proposal()["operations"][0]):
        for key in obj:
            p = proposal()
            target = p if "kind" in obj else p["operations"][0]
            del target[key]
            with pytest.raises(ValueError):
                ctx.decision(wire(p))


def test_stop_non_neutral_fields_and_unmarked_legacy_refused():
    p = dict(kind="stop", reason="Reached limit", seed=0, objective_ids=[], operations=[])
    assert ctx.decision(wire(p)) == p
    for change in ({"seed": False}, {"seed": 3}, {"operations": [cycle()]}, {"reason": " "},
                   {"reason": "r" * 501}, {"reason": "<script>"}, {"objective_ids": ["FIFO_BEHAVIOR"]}):
        with pytest.raises(ValueError):
            ctx.decision(wire({**p, **change}))
    with pytest.raises(ValueError):
        ctx.decision(json.dumps({"proposal": p}))
