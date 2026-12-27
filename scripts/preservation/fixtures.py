"""Fixed, synthetic rehearsal histories. Never accept caller-supplied rows or files."""

import hashlib
import io
import json
import struct
import zipfile
from datetime import UTC, datetime

from . import census

_AT = datetime(2026, 12, 1, tzinfo=UTC)
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
_DEADLINE = datetime(2026, 12, 2, tzinfo=UTC)
_VERSIONS = ("parent", "child")
_EXPORT = "exports/replay-export/archive.zip"
_STIMULUS = b"Rehearsal only\nreset 1\nreset 0\nwrite 42\nread\n"


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else _json(value)).hexdigest()


_CONTRACT = {"study": "rehearsal", "depth": 4}
_IDENTITY = {
    "contract_hash": _digest(_CONTRACT),
    "source_hash": _digest(b"synthetic source"),
    "checker_hash": _digest(b"synthetic checker"),
}
_PLAN = {"experiment_id": "synthetic", "stimulus_sha256": _digest(_STIMULUS)}
_POLICY = {"rehearsal": True, "execution": False}


def _result(version):
    return {
        "provenance": "synthetic", "attempt": "attempt-" + version,
        "execution_status": "completed", "design_verdict": "design_mismatch",
        "failure_signature": "rehearsal-read-42",
    }


def _files(version):
    result = _json(_result(version))
    report = {
        "version": version, "identity": _IDENTITY, "plan": _PLAN, "result_sha256": _digest(result),
        "source_attempt": "attempt-parent" if version == "child" else None,
        "provenance": "synthetic",
    }
    return {"stimulus.txt": _STIMULUS, "result.json": result, "report.json": _json(report)}


def artifacts() -> dict[str, bytes]:
    files = {f"{v}/{name}": data for v in _VERSIONS for name, data in _files(v).items()}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in _files("child").items():
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, data)
    files[_EXPORT] = buf.getvalue()
    return files


def _manifest(version):
    return {key: _digest(body) for key, body in _files(version).items()}


def _envelope(version):
    return _json({
        "scope": "recorded_import", "schema": "rehearsal.v1", "revision": version,
        "manifest": _manifest(version), "identity": _IDENTITY, "attempt": "attempt-" + version,
        "parent": "parent" if version == "child" else "",
    })


def history():
    """Display allowlist for fully matched rehearsals only."""
    return [
        {
            "id": "history", "project": "rehearsal", "version": version,
            "sha256": _digest(_envelope(version)), "parent": "" if version == "parent" else "parent",
            "artifacts": [f"{version}/{name}" for name in _files(version)]
                         + ([_EXPORT] if version == "child" else []),
        }
        for version in _VERSIONS
    ]


# Column order and native SQL types from migrations/versions. Empty values are
# typed too. Use a separate witness encoder below instead of SELECTing expected
# rows from the database after inserting them.
_TYPES = {
    "alembic_version": "v",
    "contracts": "vjj",
    "projects": "vvjvv",
    "campaigns": "vvvvvv jj vvii tt vv",
    "attempts": "vvvvv j ttt",
    "dispatches": "vtv",
    "run_events": "vvivjt",
    "findings": "vvvj",
    "experiments": "vvvi vvv jvjj t",
    "attempt_experiments": "vvv",
    "replay_links": "vvvv",
    "evidence_exports": "vvvvvv ttt viv",
    "investigations": "vvvvvt",
    "investigation_versions": "vvvi vvvvvv x vvt",
    "investigation_artifacts": "vvvvvvv ivvx",
    "investigation_execution_links": "vvvvvvvvx",
    "planner_states": "vjjj vvv tt v iiii vvt",
    "planner_feedback": "vvvvjt",
    "planner_rounds": "vvii vvtt vv",
    "planner_intents": "vvivvt",
    "planner_model_calls": "vvxvvij tt vjvv",
    "planner_reservations": "vvvvv iivv",
    "planner_cleanup": "vvivvv tvttv",
    "planner_runtime_slots": "vlvvvvttt",
    "repair_jobs": "vvvvvv jjv vjv jjvi t vvvv iiii vjv tt",
    "repair_cases": "vvivvj vvvvvv jvb",
    "eda_repair_jobs": "vvvvvvv vvvvv jvv bvbjtt",
}


def _investigation(revision):
    # Keep the original creation revision distinguishable after migration,
    # even if a quarantined result or a whole repair family goes missing.
    request = {"source_schema": census.REVISIONS[revision], "policy": _POLICY}
    return ("history", "local", "rehearsal", "history-" + revision, _digest(request), _AT)


def _rows(revision):
    yield "contracts", ("contract", _CONTRACT, _IDENTITY)
    yield "projects", ("rehearsal", "local", {"synthetic": True}, "contract", "rtl_fixture")
    yield "investigations", _investigation(revision)
    for ordinal, version in enumerate(_VERSIONS, 1):
        campaign, attempt, experiment = (prefix + "-" + version for prefix in ("campaign", "attempt", "experiment"))
        result = _result(version)
        yield "campaigns", (
            campaign, "local", "rehearsal", "contract", version, _digest(_PLAN), _PLAN, _IDENTITY,
            "completed", "design_mismatch", 2, 1, _AT, _AT, "rtl.fifo.v1", "single",
        )
        yield "attempts", (attempt, campaign, version, "completed", "design_mismatch", result, _AT, _AT, _AT)
        yield "dispatches", (attempt, _AT, None)
        yield "run_events", ("event-" + version, campaign, 1, "completed", result, _AT)
        yield "findings", ("finding-" + version, campaign, attempt, {"signature": result["failure_signature"]})
        yield "experiments", (
            experiment, campaign, "rtl.fifo.v1", 1, "initial", "synthetic",
            "planner" if ordinal == 1 else "replay", _PLAN, _digest(_PLAN), _IDENTITY, _CONTRACT, _AT,
        )
        yield "attempt_experiments", (attempt, campaign, experiment)
        envelope = _envelope(version)
        yield "investigation_versions", (
            version, "history", "rehearsal", ordinal, version, "rehearsal.v1", version,
            _IDENTITY["source_hash"], _digest(_manifest(version)), _digest(envelope), envelope,
            "recorded_import", "not_run", _AT,
        )
        for name, data in _files(version).items():
            media = "text/plain" if name.endswith(".txt") else "application/json"
            yield "investigation_artifacts", (
                version + "-" + name, version, name, version, attempt, _digest([name, version, attempt]),
                _digest(data), len(data), media, name.split(".")[0], data,
            )
        context = _json({"attempt": attempt, "campaign": campaign,
                         "experiment": experiment, "result_hash": _digest(result)})
        yield "investigation_execution_links", (
            "link-" + version, version, "rehearsal", campaign, attempt, experiment,
            _digest(result), _digest(context), context,
        )

    yield "replay_links", ("campaign-child", "attempt-parent", "local", "replay")
    export = artifacts()[_EXPORT]
    yield "evidence_exports", (
        "replay-export", "local", "attempt-child", "export", "completed", "archive", _AT, _AT, _AT,
        _digest(export), len(export), None,
    )
    yield from _planner()
    if revision in ("14", "15"):
        yield from _repair()
    if revision == "15":
        yield from _quarantine()


def _planner():
    # Synthetic opaque bytes, including NUL and non-text. No model requests.
    body = b"synthetic\x00\xff"
    campaign = "campaign-parent"
    yield "planner_states", (
        campaign, _POLICY, _IDENTITY, None, "synthetic", "mock_planner", "1", _AT, _DEADLINE,
        "settled", 1, 0, 0, 0, None, "finished", None,
    )
    yield "planner_feedback", ("attempt-parent", campaign, "experiment-parent", _digest(_result("parent")), {}, _AT)
    yield "planner_rounds", ("round", campaign, 1, 1, "lease", "accepted", _AT, _AT, _digest(_PLAN), "experiment-parent")
    yield "planner_intents", ("intent", campaign, 1, "model", "round", _AT)
    yield "planner_model_calls", (
        "round", "synthetic", body, _digest(body), _digest(_POLICY), 1, {}, _AT, _DEADLINE,
        "accepted", {"tokens": 0}, "synthetic", "0",
    )
    yield "planner_reservations", ("reservation", campaign, "initial", "round", None, 1, 0, "0", "1")
    yield "planner_cleanup", (
        "round", campaign, 1, "lease", _digest(body), "synthetic", _AT, "settled",
        None, _AT, "cooperative_tasks_settled",
    )


def _repair():
    original, child = (_result(version) for version in _VERSIONS)
    report = {"case": "reproduction", "result_hash": _digest(child), "synthetic": True}
    yield "repair_jobs", (
        "repair", "local", "repair", _digest(_PLAN), "reduction", "attempt-parent",
        _PLAN, original, _digest(original), None, None, None, _IDENTITY, _POLICY, _digest(_POLICY),
        1, _DEADLINE, "completed", "budget", None, "reproduction", 2, 0, 0, 2, "settled",
        report, _digest(report), _AT, _AT,
    )
    yield "repair_cases", (
        "reproduction", "repair", 1, "reproduce", "Rehearsal", _PLAN, _digest(_PLAN),
        "campaign-child", "experiment-child", "attempt-child", "child", "completed", child, _digest(child), False,
    )


def _quarantine():
    baseline, candidate = (_digest(_envelope(version)) for version in _VERSIONS)
    configuration = _digest(_IDENTITY)
    ticket = {"native_job_id": "synthetic", "configuration_hash": configuration,
              "baseline_hash": baseline, "candidate_plan_sha256": _digest(_PLAN), "blockers": []}
    completion = {"ticket_hash": _digest(ticket), "configuration_hash": configuration,
                  "retained": True, "settled": True, "native_result_sha256": _digest(_result("child")),
                  "execution_status": "completed", "design_verdict": "not_evaluated"}
    yield "eda_repair_jobs", (
        "eda-review", "local", "eda", _digest([baseline, candidate]), "rehearsal", "parent", "child",
        baseline, candidate, "vivado", configuration, _digest(_POLICY), ticket, _digest(ticket),
        "quarantined", False, "settled", False, completion, _DEADLINE, _AT,
    )


def _typed(table, row):
    return zip(_TYPES[table].replace(" ", ""), row, strict=True)


def _literal(kind, value):
    if value is None:
        return "NULL"
    if kind == "x":
        return f"decode('{value.hex()}','hex')"
    if kind == "j":
        value = _json(value).decode("ascii")
    return "'" + str(value).replace("'", "''") + "'"


def seed(sql: census.Sql, revision: str) -> None:
    """Insert only constant rows into a fresh reviewed rehearsal database."""
    if revision not in census.REVISIONS:
        raise ValueError("Unsupported rehearsal revision")
    statements = ["BEGIN;", "SET LOCAL standard_conforming_strings = on;", "SET LOCAL search_path = pg_catalog, public;"]
    fresh = " AND ".join(f"NOT EXISTS (SELECT FROM public.{table})" for table in census.TABLES[revision]
                         if table not in {"alembic_version", "planner_runtime_slots"})
    statements.append(f"""
        DO $fixture$ BEGIN
            IF (SELECT count(*)=1 AND min(version_num)='{census.REVISIONS[revision]}'
                FROM public.alembic_version) IS NOT TRUE OR NOT ({fresh}) THEN
                RAISE EXCEPTION 'Rehearsal requires an empty database of the specified revision';
            END IF;
        END $fixture$;""")
    for table, row in _rows(revision):
        values = ", ".join(_literal(kind, value) for kind, value in _typed(table, row))
        statements.append(f"INSERT INTO public.{table} VALUES ({values});")
    sql("\n".join([*statements, "COMMIT;"]))


# PostgreSQL binary composite: count, then (type OID, byte length, bytes) for
# each field. A SQL NULL has length -1 and no bytes. These are built-in types.
_OIDS = {"v": 1043, "j": 114, "i": 23, "l": 20, "t": 1184, "x": 17, "b": 16}


def _wire(kind, value):
    if kind == "v":
        return value.encode("utf-8")
    if kind == "j":
        return _json(value)
    if kind == "t":
        return struct.pack("!q", (value - _EPOCH).days * 86_400_000_000)
    if kind == "x":
        return value
    return struct.pack({"i": "!i", "l": "!q", "b": "!?"}[kind], value)


def _witness(table, row):
    buf = bytearray(struct.pack("!i", len(row)))
    for kind, value in _typed(table, row):
        raw = b"" if value is None else _wire(kind, value)
        buf.extend(struct.pack("!ii", _OIDS[kind], -1 if value is None else len(raw)))
        buf.extend(raw)
    return {"key": row[0], "sha256": hashlib.sha256(buf).hexdigest()}


def origin(snapshot: dict) -> str:
    """Recover the creation revision by exact witness, never by table occupancy."""
    census.check(snapshot)
    records = snapshot["tables"]["investigations"]["records"]
    for revision in census.REVISIONS:
        if records == [_witness("investigations", _investigation(revision))]:
            return revision
    raise ValueError("Unrecognized rehearsal origin")


def expected(start: str, current: str) -> dict:
    if start not in census.REVISIONS or (current != start and current != "15"):
        raise ValueError("Unsupported rehearsal route")
    tables = {name: [] for name in census.TABLES[current]}
    for table, row in _rows(start):
        tables[table].append(_witness(table, row))
    # Alembic and migration 12 own these two rows.
    tables["alembic_version"].append(_witness("alembic_version", (census.REVISIONS[current],)))
    slot = ("local_planner_provider", 0, "idle", None, None, None, None, None, datetime(1970, 1, 1, tzinfo=UTC))
    tables["planner_runtime_slots"].append(_witness("planner_runtime_slots", slot))
    return {name: sorted(rows, key=lambda item: item["key"]) for name, rows in tables.items()}


def validate(snapshot: dict, *, start: str | None = None) -> None:
    """Match every observed record, including opaque columns, to the fixed witness."""
    census.check(snapshot)
    revision = snapshot["revision"]
    for name, rows in expected(start or revision, revision).items():
        if snapshot["tables"][name]["records"] != rows:
            raise census.EvidenceMismatch(f"Rehearsal record mismatch in {name}")
