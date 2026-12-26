"""Bounded private receipts and public, typed projections. No network capability."""
import base64
import hashlib
import re

from .guided_context import MODEL, WIRE_VERSION, canonical, decision, digest, parse, validate_program
from .usage import measure

ENTITY_LIMIT = 256 * 1024
SERVING_MODEL = "DeepSeek-V4.1-Flash-1214"
_HASH = re.compile("[a-f0-9]{64}")
_IDENTIFIER = re.compile("[A-Za-z0-9_.:-]{1,128}")
_TRANSPORT_ERRORS = ("timeout", "cancelled", "transport_failure", "truncated", "response_too_large",
                     "sensitive_entity", "uninspectable_entity", "unsupported_encoding")
_RAW_SECRET = re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{8,}|bearer\s+\S+|authorization\s*:|set-cookie\s*:)")
_PRIVATE_FIELDS = frozenset(("reasoning", "reasoning_content", "chain_of_thought",
                             "authorization", "api_key", "cookie", "set-cookie", "access_token"))


def _sensitive(obj, secret: str | None) -> bool:
    pending = [obj]
    while pending:
        item = pending.pop()
        if type(item) is list:
            pending.extend(item)
        elif type(item) is dict:
            for key, value in item.items():
                if key.lower() in _PRIVATE_FIELDS and value not in (None, ""):
                    return True
                pending.extend((key, value))
        elif type(item) is str:
            if (secret and secret in item) or _RAW_SECRET.search(item):
                return True
            # Assistant content is a second JSON document. Inspect its decoded
            # strings before custody too, including credentials in escaped strings.
            if item.lstrip().startswith(("{", "[")):
                try:
                    pending.append(parse(item))
                except ValueError:
                    if any(name in item.lower() for name in _PRIVATE_FIELDS):
                        return True
    return False


def capture(request_sha256: str, entity: bytes, http_status: int | None, *, complete: bool,
            mode: str, reason: str = "", secret: str | None = None) -> dict:
    """Only an intact, inspectable, non-sensitive entity may cross the private pipe.

    Hash the exact captured bytes before inspection. A malformed or partial reply
    could hide credentials or private reasoning. Keep digest and reason only then.
    """
    receipt = dict(http_status=http_status, bytes=len(entity), sha256=hashlib.sha256(entity).hexdigest(),
                   complete=complete, reason=reason, mode=mode, request_sha256=request_sha256,
                   entity_b64=None)
    if len(entity) > ENTITY_LIMIT:
        receipt.update(reason="response_too_large", complete=False)
    elif not complete:
        receipt["reason"] = reason or "truncated"
    elif not reason:
        try:
            obj = parse(entity.decode("utf-8"))
            if _sensitive(obj, secret):
                receipt["reason"] = "sensitive_entity"
            else:
                receipt["entity_b64"] = base64.b64encode(entity).decode("ascii")
        except (ValueError, RecursionError):
            receipt["reason"] = "uninspectable_entity"
    return receipt


def _entity(receipt: dict):
    if type(receipt) is not dict or receipt.keys() != {
        "http_status", "bytes", "sha256", "complete", "reason", "mode", "request_sha256", "entity_b64"
    }:
        raise ValueError("invalid_receipt")
    status, reason, data = receipt["http_status"], receipt["reason"], receipt["entity_b64"]
    if (receipt["mode"] not in ("live", "rehearsal") or type(receipt["complete"]) is not bool
            or type(receipt["bytes"]) is not int or not 0 <= receipt["bytes"] <= ENTITY_LIMIT + 1
            or any(type(receipt[k]) is not str or not _HASH.fullmatch(receipt[k])
                   for k in ("request_sha256", "sha256"))
            or (status is not None and (type(status) is not int or not 100 <= status <= 599))):
        raise ValueError("invalid_receipt")
    if data is None:
        if reason not in _TRANSPORT_ERRORS:
            raise ValueError("invalid_receipt")
        return None
    if (status is None or reason != "" or not receipt["complete"]
            or type(data) is not str or len(data) > 4 * ((ENTITY_LIMIT + 2) // 3)):
        raise ValueError("invalid_receipt")
    entity = base64.b64decode(data, validate=True)
    if receipt != capture(receipt["request_sha256"], entity, status, complete=True, mode=receipt["mode"]):
        raise ValueError("invalid_receipt")
    return parse(entity.decode("utf-8"))


def _http_reason(status):
    if status in (400, 422):
        return "input_error"
    if status in (401, 403):
        return "access_denied"
    if status == 402:
        return "insufficient_balance"
    if status == 429:
        return "rate_limited"
    if status is not None and 500 <= status <= 599:
        return "service_failure"
    if status is not None and 300 <= status <= 399:
        return "redirect_refused"
    return "http_error"


def _identity(obj):
    identity = {}
    for k in ("id", "model", "system_fingerprint"):
        value = obj.get(k)
        identity[k] = value if type(value) is str and _IDENTIFIER.fullmatch(value) else None
    created = obj.get("created")
    identity["created"] = created if type(created) is int and 0 < created <= 2**32 else None
    return identity


def _proposal(obj: dict, identity: dict, rehearsal: bool) -> dict:
    if identity["model"] not in (MODEL, SERVING_MODEL):
        raise ValueError("unexpected_model")
    if (not identity["id"] or not identity["created"]
            or identity["id"].startswith("rehearsal-") != rehearsal
            or (obj.get("system_fingerprint") is not None and not identity["system_fingerprint"])):
        raise ValueError("invalid_identity")
    if obj.get("object") != "chat.completion" or "error" in obj:
        raise ValueError("invalid_completion")
    choices = obj.get("choices")
    if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
        raise ValueError("invalid_choices")
    choice = choices[0]
    if type(choice.get("index")) is not int or choice["index"] != 0:
        raise ValueError("invalid_choice_index")
    if choice.get("finish_reason") == "length":
        raise ValueError("truncated")
    if choice.get("finish_reason") != "stop":
        raise ValueError("unsuccessful_finish")
    message = choice.get("message")
    if type(message) is not dict or message.get("role") != "assistant":
        raise ValueError("invalid_message")
    if message.get("refusal") is not None:
        raise ValueError("refusal")
    if (message.keys() - {"role", "content", "refusal", "reasoning_content", "tool_calls"}
            or message.get("tool_calls") not in (None, [])):
        raise ValueError("unsupported_message")
    return decision(message.get("content"))


def _reset_occupancies(rows: list[dict]) -> set[int]:
    """Only occupied simultaneous resets with a subsequent observation count."""
    after = validate_program(0, rows)
    return {before for before, row in zip(after, rows[1:-1])
            if before and row["reset"] and row["read"] and row["write"]}


def decode(receipt: dict, previous: list[dict] | None = None) -> dict:
    """Caller must first fence request, release, mode and expected rehearsal bytes."""
    obj = _entity(receipt)
    body = obj if type(obj) is dict else {}
    identity = _identity(body)
    choices = body.get("choices")
    has_output = receipt["http_status"] == 200 and type(choices) is list and any(
        type(c) is dict and type(c.get("message")) is dict and c["message"].get("content")
        for c in choices)
    usage = measure(body.get("usage"), identity["created"], has_output=has_output)
    result = dict(status="rejected", reason="", proposal=None, usage=usage, identity=identity)
    if not receipt["complete"] or receipt["http_status"] is None:
        result.update(status="unknown", reason=receipt["reason"])
    elif receipt["http_status"] != 200:
        result.update(reason=_http_reason(receipt["http_status"]))
    elif receipt["reason"]:
        result.update(reason=receipt["reason"])
    else:
        prior = _reset_occupancies(previous) if previous is not None else set()
        try:
            p = _proposal(body, identity, receipt["mode"] == "rehearsal")
        except ValueError as error:
            result.update(reason=str(error))
        else:
            if not usage["known"]:
                result.update(status="unknown", reason="usage_unknown")
            elif usage["overrun"]:
                result.update(reason="usage_overrun")
            elif p["kind"] == "stop":
                result.update(status="stop", proposal=p, reason=p["reason"])
            elif p["operations"] == previous:
                result.update(status="repeated", proposal=p, reason="same_stimulus")
            elif prior and _reset_occupancies(p["operations"]) <= prior:
                result.update(status="repeated", proposal=p, reason="same_reset_occupancy")
            else:
                result.update(status="accepted", proposal=p)
    return result


def rehearsal_receipt(body: str) -> dict:
    """Fixed synthetic input exclusively for installations with rehearsal authority."""
    followup = "checked" in parse(parse(body)["messages"][1]["content"])

    def row(reset=False, write=False, read=False, value=0):
        return dict(op="cycle", reset=reset, write=write, read=read, value=value)

    rows = [row(reset=True), row(write=True, value=42)]
    rows.append(row(write=True, value=73) if followup else row())
    rows.extend([row(True, True, True, 99), row(), row(read=True)])
    proposal = dict(kind="experiment", reason="", objective_ids=["FIFO_BEHAVIOR"],
                    seed=2 if followup else 1, operations=rows)
    content = canonical(dict(wire_version=WIRE_VERSION, proposal=proposal))
    message = dict(role="assistant", content=content)
    envelope = dict(model=MODEL, id="rehearsal-" + digest(body), created=1798329600,
                    system_fingerprint="rehearsal", object="chat.completion",
                    choices=[dict(index=0, message=message, finish_reason="stop")],
                    usage=dict(prompt_tokens=600, completion_tokens=250, total_tokens=850,
                               prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=600))
    return capture(digest(body), canonical(envelope).encode(), 200, complete=True, mode="rehearsal")
