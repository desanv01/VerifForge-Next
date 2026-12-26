"""Synthetic completions exclusively. No paid response or key in fixtures."""
import base64
from copy import deepcopy
import hashlib
import json

import pytest

from veriforge.planner import flash, guided_context as ctx


REQUEST = ctx.preview("Does reset clear the FIFO?")


def envelope():
    fixture = flash.rehearsal_receipt(REQUEST["payload"])
    obj = json.loads(base64.b64decode(fixture["entity_b64"]))
    obj.update(id="offline-123", system_fingerprint="fp_synthetic")
    return obj


def capture(raw, status=200, **options):
    return flash.capture(REQUEST["sha256"], raw, status, mode="live", complete=True, **options)


def receipt(obj):
    return capture(json.dumps(obj).encode())


def test_keepalives_and_exact_private_custody_are_separate_from_projection():
    raw = b"\r\n   \n" + json.dumps(envelope()).encode()
    private = capture(raw)
    assert private["complete"] and private["bytes"] == len(raw)
    assert base64.b64decode(private["entity_b64"]) == raw
    assert private["sha256"] == hashlib.sha256(raw).hexdigest()
    public = flash.decode(private)
    assert public["status"] == "accepted" and public["usage"]["known"]
    assert public["identity"] == dict(model=ctx.MODEL, id="offline-123", system_fingerprint="fp_synthetic",
                                      created=1798329600)
    assert "entity_b64" not in public and "content" not in public


@pytest.mark.parametrize("field,value,reason", [
    ("model", "substitute", "unexpected_model"), ("id", "", "invalid_identity"),
    ("system_fingerprint", "<img>", "invalid_identity"), ("created", True, "invalid_identity"),
    ("object", "chat.completion.chunk", "invalid_completion"), ("choices", [], "invalid_choices"),
    ("error", {}, "invalid_completion"),
])
def test_completion_identity_and_choice_hold(field, value, reason):
    obj = envelope()
    obj[field] = value
    result = flash.decode(receipt(obj))
    assert result["reason"] == reason and result["status"] == "rejected"
    assert not result["proposal"] and result["usage"]["known"]


def test_returned_serving_revision_preserved_distinct_from_requested_alias():
    obj = envelope()
    obj["model"] = flash.SERVING_MODEL
    result = flash.decode(receipt(obj))
    assert result["identity"]["model"] == flash.SERVING_MODEL != REQUEST["model"]
    assert result["status"] == "accepted"


@pytest.mark.parametrize("change", [
    {"role": "system"}, {"content": None}, {"content": ""}, {"content": "  \n "},
    {"content": '{"proposal":{}}'}, {"content": '{"wire_version":1,"wire_version":1}'},
    {"content": '{"a":NaN}'}, {"content": '{"a":Infinity}'}, {"content": '{"a":1e999}'},
    {"content": '{"text":"\\ud800"}'}, {"content": "[ " * 1500 + " ]" * 1500},
    {"refusal": "decline"}, {"tool_calls": ["bad"]}, {"function_call": {}},
])
def test_invalid_decision_cannot_authorize_anything(change):
    obj = envelope()
    obj["choices"][0]["message"].update(change)
    result = flash.decode(receipt(obj))
    assert result["status"] == "rejected" and result["proposal"] is None
    assert result["usage"]["known"]


@pytest.mark.parametrize("change", [{"index": False}, {"index": 1}, {"finish_reason": "length"},
                                    {"finish_reason": None}, {"finish_reason": "tool_calls"}])
def test_truncated_or_multiple_choices_rejected(change):
    obj = envelope()
    obj["choices"][0].update(change)
    assert flash.decode(receipt(obj))["status"] == "rejected"
    obj = envelope()
    obj["choices"] *= 2
    assert flash.decode(receipt(obj))["status"] == "rejected"


def test_stop_is_valid_but_never_an_experiment():
    obj = envelope()
    stop = dict(kind="stop", reason="No change available", seed=0, objective_ids=[], operations=[])
    obj["choices"][0]["message"]["content"] = ctx.canonical(dict(wire_version=ctx.WIRE_VERSION, proposal=stop))
    result = flash.decode(receipt(obj))
    assert result["status"] == "stop" and result["reason"] == stop["reason"]
    assert result["proposal"] == stop


def test_seed_only_is_not_a_new_stimulus_and_rehearsal_is_never_live():
    private = flash.rehearsal_receipt(REQUEST["payload"])
    first = flash.decode(private)["proposal"]["operations"]
    assert flash.decode(dict(private, mode="live"))["status"] == "rejected"
    obj = envelope()
    msg = obj["choices"][0]["message"]
    content = ctx.parse(msg["content"])
    content["proposal"]["seed"] += 1
    msg["content"] = ctx.canonical(content)
    assert flash.decode(receipt(obj), first)["status"] == "repeated"
    second = ctx.preview("Does reset clear the FIFO?", dict(
        operations=first, first_difference=None, coverage=dict(occupied_reset=1, cycles=len(first)),
        execution_status="completed", verdict="pass_within_scope"))
    result = flash.decode(flash.rehearsal_receipt(second["payload"]), first)
    assert result["status"] == "accepted" and result["proposal"]["operations"] != first


def test_missing_or_excess_usage_denied_but_counted():
    obj = envelope()
    del obj["usage"]
    assert flash.decode(receipt(obj))["status"] == "unknown"
    obj = envelope()
    obj["usage"].update(completion_tokens=1537, total_tokens=2137)
    result = flash.decode(receipt(obj))
    assert result["status"] == "rejected" and result["usage"]["overrun"]


@pytest.mark.parametrize("index", range(6))
def test_values_only_never_establish_a_new_reset_occupancy(index):
    obj = envelope()
    msg = obj["choices"][0]["message"]
    content = ctx.parse(msg["content"])
    previous = deepcopy(content["proposal"]["operations"])
    content["proposal"]["operations"][index]["value"] += 1
    msg["content"] = ctx.canonical(content)
    result = flash.decode(receipt(obj), previous)
    assert result["status"] == "repeated" and result["reason"] == "same_reset_occupancy"
    assert result["proposal"] == content["proposal"]


def test_new_occupancy_needs_a_subsequent_observation():
    obj = envelope()
    msg = obj["choices"][0]["message"]
    content = ctx.parse(msg["content"])
    operations = content["proposal"]["operations"]
    previous = deepcopy(operations)
    operations.extend([operations[1], operations[1], operations[3]])
    msg["content"] = ctx.canonical(content)
    assert flash.decode(receipt(obj), previous)["status"] == "repeated"
    operations.append(operations[2])
    msg["content"] = ctx.canonical(content)
    assert flash.decode(receipt(obj), previous)["status"] == "accepted"


def test_nonempty_success_and_zero_output_usage_is_unknown_but_http_error_can_have_zero():
    obj = envelope()
    obj["usage"].update(completion_tokens=0, total_tokens=obj["usage"]["prompt_tokens"])
    result = flash.decode(receipt(obj))
    assert result["status"] == "unknown" and result["reason"] == "usage_unknown"
    assert result["proposal"] is None and not result["usage"]["known"]
    assert result["usage"]["completion_tokens"] == 0 and result["usage"]["peak_usd"] is None
    result = flash.decode(capture(json.dumps({"usage": obj["usage"], "error": "bad"}).encode(), 400))
    assert result["usage"]["known"] and result["reason"] == "input_error"


@pytest.mark.parametrize("status,reason", [
    (400, "input_error"), (422, "input_error"), (401, "access_denied"), (403, "access_denied"),
    (402, "insufficient_balance"), (429, "rate_limited"), (503, "service_failure"),
    (302, "redirect_refused"), (418, "http_error"),
])
def test_http_fault_is_not_a_completion(status, reason):
    result = flash.decode(capture(b"not json", status))
    assert result["status"] == "rejected" and result["reason"] == reason
    assert not result["usage"]["known"]


@pytest.mark.parametrize("raw", [
    b'{"reasoning_content":"internal only"}', b'{"reason\\u0069ng":"internal only"}',
    b'{"msg":"Authorization: private"}', b'{"id":"synthetic\\u005fprivate"}',
    b'{"error":"Bearer synthetic_token"}', b'{"error":"sk-dummysynthetic"}',
    b'{"choices":[],"choices":[]}', b'{"msg":NaN}', b'{"msg":-Infinity}', b'\xff', b'',
])
def test_sensitive_or_ambiguous_entity_excluded_before_custody(raw):
    private = capture(raw, secret="synthetic_private")
    assert private["entity_b64"] is None and private["sha256"] == hashlib.sha256(raw).hexdigest()
    assert flash.decode(private)["status"] == "rejected"


@pytest.mark.parametrize("nested", ['{"text":"synthetic\\u005fprivate"}',
                                    '{"reasoning_content":"excluded"}'])
def test_embedded_json_has_same_exclusions(nested):
    raw = json.dumps({"content": nested}).encode()
    assert capture(raw, secret="synthetic_private")["reason"] == "sensitive_entity"


def test_response_bound_and_truncation():
    raw = json.dumps(envelope()).encode().ljust(flash.ENTITY_LIMIT)
    assert flash.decode(capture(raw))["status"] == "accepted"
    overflow = capture(raw + b" ")
    assert overflow["entity_b64"] is None and flash.decode(overflow)["reason"] == "response_too_large"
    interrupted = flash.capture(REQUEST["sha256"], raw[:20], 200, complete=False, mode="live")
    assert interrupted["entity_b64"] is None and flash.decode(interrupted)["status"] == "unknown"


@pytest.mark.parametrize("change", [
    dict(bytes=True), dict(sha256="1" * 64), dict(entity_b64="!"), dict(entity_b64=None),
    dict(extra=True), dict(complete=1), dict(complete=False), dict(reason="tampered"),
    dict(mode="mock"), dict(request_sha256="invalid"), dict(http_status=1),
])
def test_no_forged_receipt_fields(change):
    private = receipt(deepcopy(envelope()))
    with pytest.raises(ValueError):
        flash.decode({**private, **change})
