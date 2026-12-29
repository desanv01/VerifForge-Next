"""Fixed revision 7 witness, with no package import or file input from operators."""
import io
import json
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5
import zipfile

from scripts.preservation import census, fixtures
from scripts.preservation.journal import unique
from . import catalog7

_STAMP = "2026-01-01 00:00:00.000000"
_EXPORT = "exports/replay-export/archive.zip"
# Ordered sqlite_schema projection for the frozen rehearsal chain. This pin
# includes generated indexes and immutable history triggers, excluding rootpages.
TARGET_SCHEMA_PIN = "78930200f09515e163c6a49d2af54254c3055ea6d6577b49378ac642f2b1f8a8"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return sha256(canonical(value).encode()).hexdigest()


def _decode(value):
    return json.loads(value, object_pairs_hook=unique)


def _records():
    # The original rows are synthetic and independent of the current ORM.
    # Two campaigns share an experiment wire ID. Their durable IDs must not collide.
    files = fixtures.artifacts()
    for family in ("fifo", "arithmetic"):
        contract = {"study": "rehearsal", "depth": 4} if family == "fifo" else {
            "study": family, "parameters": {"width": 4}
        }
        yield "contracts", (family, canonical(contract), canonical({"contract_hash": fingerprint(contract)}))
        yield "projects", (family, "local", canonical({"synthetic": True}), family)

    for name in ("parent", "child", "arithmetic"):
        campaign = "campaign-" + name
        if name == "arithmetic":
            family = name
            plan = {"experiment_id": "other", "parameters": {"width": 8}}
            identity = {"contract_hash": fingerprint({"study": family, "parameters": plan["parameters"]})}
            result = {"provenance": "synthetic", "execution_status": "completed", "design_verdict": "pass"}
            attempts = ["a-first", "a-repeat"]
        else:
            family = "fifo"
            report = _decode(files[name + "/report.json"])
            plan, identity = report["plan"], report["identity"]
            result = _decode(files[name + "/result.json"])
            attempts = [result["attempt"]]
        yield "campaigns", (
            campaign, "local", family, family, name, fingerprint(plan), canonical(plan),
            canonical(identity), "completed", result["design_verdict"], 2, 1, _STAMP, _STAMP,
            f"rtl.{family}.v1",
        )
        for attempt in attempts:
            yield "attempts", (attempt, campaign, attempt, "completed", result["design_verdict"],
                               canonical(result), None, _STAMP, _STAMP)
            yield "dispatches", (attempt, _STAMP, None)
        yield "run_events", ("event-" + name, campaign, 1, "completed", canonical(result), _STAMP)
        if name != "arithmetic":
            yield "findings", ("finding-" + name, campaign, attempts[0],
                               canonical({"signature": result["failure_signature"]}))
    yield "replay_links", ("campaign-child", "attempt-parent", "local", "replay")
    data = files[_EXPORT]
    yield "evidence_exports", (
        "replay-export", "local", "attempt-child", "export", "completed", "archive",
        _STAMP, _STAMP, _STAMP, sha256(data).hexdigest(), len(data), None,
    )


def seed(conn):
    for name, row in _records():
        fields = ",".join("?" for _ in row)
        conn.exec_driver_sql(f"INSERT INTO {name} VALUES ({fields})", row)


def snapshot(conn):
    """Compare every original column, retaining raw JSON text, NULLs and multiplicity."""
    tables = catalog7.expected_postgres()["tables"]
    result = {}
    for name in catalog7.TABLES:
        fields = ",".join('"' + c["name"] + '"' for c in tables[name]["columns"])
        rows = conn.exec_driver_sql(f"SELECT {fields} FROM {name} ORDER BY 1")
        result[name] = [tuple(row) for row in rows]
    return result


def audit_original_columns(conn, original):
    if conn.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise ValueError("Broken foreign key")
    if snapshot(conn) != original:
        raise ValueError("Legacy records changed")
    if conn.exec_driver_sql("PRAGMA integrity_check").scalars().all() != ["ok"]:
        raise ValueError("SQLite integrity check failed")


def audit_seven(conn):
    """Admit this fixture only. A matching catalog alone is insufficient."""
    catalog7.guard_sqlite(conn)
    expected = {name: [] for name in catalog7.TABLES}
    for name, row in _records():
        expected[name].append(row)
    for rows in expected.values():
        rows.sort(key=lambda row: row[0])
    audit_original_columns(conn, expected)
    return expected


def audit_artifacts(conn, files):
    if files != fixtures.artifacts():
        raise ValueError("Synthetic artifact membership or bytes differ")
    query = conn.exec_driver_sql
    if query("SELECT campaign_id, source_attempt_id FROM replay_links").all() != [
        ("campaign-child", "attempt-parent")
    ]:
        raise ValueError("Broken replay lineage")
    for version in ("parent", "child"):
        report = _decode(files[version + "/report.json"])
        result = files[version + "/result.json"]
        stimulus = files[version + "/stimulus.txt"]
        link = query(
            "SELECT a.id, a.result, c.plan, c.identity FROM campaigns c "
            "JOIN attempts a ON a.campaign_id=c.id WHERE c.id=?", ("campaign-" + version,)
        ).one()
        if (report["source_attempt"] != (None if version == "parent" else "attempt-parent")
                or link.id != "attempt-" + version or link.result.encode() != result
                or link.plan != canonical(report["plan"]) or link.identity != canonical(report["identity"])
                or sha256(result).hexdigest() != report["result_sha256"]
                or sha256(stimulus).hexdigest() != report["plan"]["stimulus_sha256"]):
            raise ValueError("Synthetic evidence link differs")
    data = files[_EXPORT]
    if query("SELECT attempt_id, size_bytes, sha256 FROM evidence_exports").all() != [
        ("attempt-child", len(data), sha256(data).hexdigest())
    ]:
        raise ValueError("Wrong export identity")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if (sorted(archive.namelist()) != ["report.json", "result.json", "stimulus.txt"]
                or any(archive.read(n) != files["child/" + n] for n in archive.namelist())):
            raise ValueError("Export members differ")
    return fingerprint({k: sha256(v).hexdigest() for k, v in files.items()})


def audit_upgrade(conn, before):
    """Independently reconstruct the only allowed additions to the old rows."""
    query = conn.exec_driver_sql
    audit_original_columns(conn, before)
    tables = set(query("SELECT name FROM sqlite_schema WHERE type='table'").scalars())
    if (tables != set(census.TABLES["15"])
            or query("SELECT version_num FROM alembic_version").scalars().all() != [census.REVISIONS["15"]]):
        raise ValueError("Unexpected target tables or revision")
    objects = [tuple(row) for row in query(
        "SELECT type, name, tbl_name, sql FROM main.sqlite_schema ORDER BY type, name"
    )]
    if (fingerprint(objects) != TARGET_SCHEMA_PIN
            or query("SELECT 1 FROM temp.sqlite_schema LIMIT 1").first()):
        raise ValueError("Target SQLite schema differs")
    populated = set(catalog7.TABLES) | {
        "alembic_version", "experiments", "attempt_experiments", "planner_runtime_slots"
    }
    if any(query(f"SELECT 1 FROM {table} LIMIT 1").first() for table in tables - populated):
        raise ValueError("Unexpected new history")
    if query("SELECT * FROM planner_runtime_slots").all() != [
        ("local_planner_provider", 0, "idle", None, None, None, None, None, "1970-01-01 00:00:00.000000")
    ]:
        raise ValueError("Unexpected runtime state")
    if (query("SELECT DISTINCT kind FROM projects").scalars().all() != ["rtl_fixture"]
            or query("SELECT DISTINCT completion_policy FROM campaigns").scalars().all() != ["single"]):
        raise ValueError("Project kind or completion policy differs")

    contracts = {row[0]: _decode(row[1]) for row in before["contracts"]}
    replays = {row[0] for row in before["replay_links"]}
    bindings = []
    experiments = []
    for row in before["campaigns"]:
        campaign, contract, plan, identity = row[0], contracts[row[3]], _decode(row[6]), _decode(row[7])
        snapshot_data = dict(contract)
        if "parameters" in plan:
            snapshot_data["parameters"] = plan["parameters"]
        if fingerprint(snapshot_data) != identity["contract_hash"]:
            raise ValueError("Missing contract provenance")
        experiment = str(uuid5(NAMESPACE_URL, "veriforge:legacy-experiment:" + campaign))
        experiments.append((experiment, campaign, row[14], 1, "initial", plan["experiment_id"],
                            "replay" if campaign in replays else "manual", plan, fingerprint(plan),
                            identity, snapshot_data, row[12]))
        bindings.extend((a[0], campaign, experiment) for a in before["attempts"] if a[1] == campaign)
    actual = []
    for row in query("SELECT * FROM experiments ORDER BY campaign_id"):
        actual.append((*row[:7], _decode(row[7]), row[8], _decode(row[9]), _decode(row[10]), row[11]))
    if (canonical(actual) != canonical(experiments) or
            query("SELECT * FROM attempt_experiments ORDER BY attempt_id").all() != sorted(bindings)):
        raise ValueError("Experiment provenance or attempt bindings differ")
    return fingerprint([actual, sorted(bindings)])
