"""Offline recovery checks. In-process HTTP, SQLite, scripted responses and synthetic pins only."""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from scripts import check_guided_fifo as audit
from tests.api.conftest import db
from tests.api import test_guided_workbench as harness
from tests.api.test_guided_workbench import desk
from tests.test_check_guided_fifo import synthetic_vcd
from veriforge.core import database, fifo_execution, guided_store


def snapshot(session):
    """Equivalent projection for the SQLite fixture. The installed observer uses audit.SQL."""
    data = {}
    for name in audit.TABLES:
        metadata = guided_store.metadata if name.startswith("guided_") else database.Base.metadata
        data[name] = [dict(r) for r in session.execute(select(metadata.tables[name])).mappings()]
    for row in data["guided_calls"]:
        row.pop("owner_hash")
    return data


def execute(desk, run, *, export):
    with desk.sessions.begin() as session:
        session.get(database.Dispatch, run["attempt_id"]).sent_at = datetime.now(timezone.utc)
    desk.execute(run)
    if export:
        response = desk.client.post(f"/api/attempts/{run['attempt_id']}/exports", json={},
                                    headers={"Idempotency-Key": str(uuid4())})
        assert response.status_code == 202
        key = response.json()["id"]
        with desk.sessions.begin() as session:
            session.get(database.EvidenceExport, key).sent_at = datetime.now(timezone.utc)
        assert fifo_execution.execute_export(key, sessions=desk.sessions, root=desk.root) == {"accepted": True}


def test_readback_matches_separate_snapshot_and_refuses_substitution(desk, monkeypatch):
    def pins(rows, observed):
        return synthetic_vcd(rows, observed, int(not observed[3]["empty"]))

    monkeypatch.setattr(harness, "_wave", pins)
    monkeypatch.setattr(harness, "QUESTION", audit.QUESTION)
    desk.create()  # Unrelated declined draft has no grant and no execution.
    inv = desk.settle(desk.grant(desk.create()))
    first, = inv["proposals"]
    launched = desk.send("run", revision=inv["revision"], proposal_id=first["id"], plan_sha256=first["plan_sha256"])
    original, = launched["runs"]
    execute(desk, original, export=True)
    feedback = desk.send("feedback", revision=launched["revision"], attempt_id=original["attempt_id"])
    second = desk.settle(desk.grant(feedback))
    child = desk.send("replay", revision=second["revision"], attempt_id=original["attempt_id"],
                      plan_sha256=first["plan_sha256"])["runs"][-1]
    execute(desk, child, export=True)
    control = desk.create("fifo_correct")
    manual = desk.send("revisions", revision=1, seed=1, parent_id=None, operations=first["operations"])
    selected, = manual["proposals"]
    passed = desk.send("run", revision=manual["revision"], proposal_id=selected["id"],
                       plan_sha256=selected["plan_sha256"])
    execute(desk, passed["runs"][0], export=False)
    with desk.sessions() as session:
        sql = snapshot(session)
    bodies = {}

    def download(path):
        response = desk.client.get("/api/" + path, follow_redirects=False)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert int(response.headers["content-length"]) == len(response.content)
        if path.endswith(("/download", "/report", "/samples.csv")):
            assert response.headers["x-content-sha256"] == audit.sha(response.content)
        bodies[path] = response.content
        return response.content

    def verify(data=sql, get=bodies.__getitem__, *, mode="rehearsal", evidence=desk.root):
        return audit.verify(data, get, inv["id"], control["id"], mode=mode, evidence=evidence)

    proof = verify(get=download)
    assert proof["disk_checked"] and proof["control"]["runs"][0]["verdict"] == "pass_within_scope"
    runs = proof["investigation"]["runs"]
    assert [r["first_difference"]["cycle"] for r in runs] == [3, 3]
    assert runs[1]["parent_attempt_id"] == original["attempt_id"]
    assert verify(evidence=None) == dict(proof, disk_checked=False)
    with pytest.raises(ValueError, match="slot"):
        verify(mode="live")

    for table, key, value in (
        ("guided_investigations", "release_id", "wrong"),
        ("guided_investigations", "app_release", "9" * 40),
        ("guided_calls", "feedback_id", None),
        ("guided_calls", "response_sha256", "0" * 64),
        ("guided_proposals", "call_id", first["call_id"]),
        ("guided_proposals", "operations", first["operations"]),
        ("guided_feedback", "attempt_id", child["attempt_id"]),
        ("guided_runs", "proposal_id", second["proposals"][1]["id"]),
        ("experiments", "plan_hash", "f" * 64),
        ("dispatches", "sent_at", None),
        ("replay_links", "source_attempt_id", child["attempt_id"]),
        ("evidence_exports", "sha256", "1" * 64),
    ):
        altered = deepcopy(sql)
        target = altered[table]
        if table == "guided_investigations":
            row = audit.one(target, id=inv["id"])
        elif table in ("guided_calls", "guided_proposals"):
            row = audit.one(target, round=2)
        else:
            row = target[0]
        row[key] = value
        with pytest.raises(ValueError):
            verify(altered)
    altered = deepcopy(sql)
    altered["attempts"].append(altered["attempts"][0])
    with pytest.raises(ValueError, match="unexpected execution"):
        verify(altered)

    report = f"guided/investigations/{inv['id']}/report"
    changed = audit.parse(bodies[report])
    changed["investigation"]["calls"][0]["receipt"] = {}
    for name, bad in (
        (report, audit.encode(changed)), (report, bodies[report] + b"\n"),
        (f"attempts/{original['attempt_id']}/samples.csv", b"cycle\n0\n"),
        (f"exports/{runs[1]['exports'][0]['id']}/download", bodies[f"exports/{runs[0]['exports'][0]['id']}/download"]),
    ):
        with pytest.raises(ValueError):
            verify(get={**bodies, name: bad}.__getitem__)
    path = desk.root / original["attempt_id"] / "dump.vcd"
    path.write_bytes(path.read_bytes()[:-5])
    with pytest.raises(ValueError, match="disk"):
        verify()
