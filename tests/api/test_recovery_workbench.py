"""Paired loopback contract using TestClient only. No service or real launch."""
from contextlib import contextmanager
import json
import time
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.api.test_execution_workbench import ORIGIN
from tests.core.test_recovery_store import study
from veriforge.api.recovery_workbench import create_app
from veriforge.core import recovery_store as store
from veriforge.core.database import Attempt, Campaign, Dispatch


def observe(study, **changes):
    roles = {name: dict(id=f"{i:012x}", status="running", cpu_percent=0.1, memory_bytes=4096,
                       processes=[dict(pid=100 + i, ppid=1, name=name)])
             for i, name in enumerate(("db", "api", "broker", "worker", "simulator"))}
    observation = dict(workspace_id=study.launch["workspace_id"], generation=study.launch["generation"],
                       ready=True, checked_at=time.time(), reason=None, roles=roles, versions={"app": "synthetic"},
                       broker=dict(queued=0, started=0, workers=1, failed=0, finished=0),
                       disk_free_bytes=12 * 2**30, memory_available_bytes=4 * 2**30)
    study.control.with_name("observer.json").write_text(json.dumps({**observation, **changes}))
    return observation


class Desk:
    def __init__(self, study, client):
        self.study, self.client = study, client
        self.path = "/api/recovery/cases/" + study.id
        self.binding = {k: study.launch[k] for k in ("workspace_id", "generation")}

    def pair(self):
        response = self.client.post("/api/runtime/pair", json={"code": self.study.launch["pairing_code"]})
        assert response.status_code == 200
        data = response.json()
        self.client.headers.update({"X-VF-Tab": data["tab_proof"], "X-CSRF-Token": data["csrf_token"]})

    def view(self):
        response = self.client.get(self.path)
        assert response.status_code == 200, response.text
        return response.json()

    def decide(self, action, version, *, key=None, status=200, headers=None, **changes):
        response = self.client.post(self.path + "/" + action,
                                    headers={"Idempotency-Key": key or str(uuid4()), **(headers or {})},
                                    json={**self.binding, "version": version, **changes})
        assert response.status_code == status, response.text
        return response.json()


def refresh_health(study):
    health = dict(queue=True, worker=True, simulator=True, export=True, timestamp=time.time(),
                  release="sha256:" + "c" * 64, generation=study.launch["generation"])
    study.control.with_name("health").write_text(json.dumps(health))


@contextmanager
def paired(study):
    root = study.control.parent
    (root / "assets").mkdir(exist_ok=True)
    (root / "index.html").write_bytes(b"<html><head></head></html>")
    refresh_health(study)
    observe(study)
    app = create_app(study.engine, web_root=root, artifact_root=study.root)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        desk = Desk(study, client)
        assert 'name="veriforge-profile" content="recovery"' in client.get("/").text
        assert client.get("/api/recovery/readiness").status_code == 401
        desk.pair()
        yield desk


def test_only_paired_case_decisions_are_exposed(study):
    with paired(study) as desk:
        client = desk.client
        readiness = client.get("/api/recovery/readiness").json()
        assert readiness["case_id"] == study.id and all(readiness["health"].values())
        assert study.launch["pairing_code"] not in json.dumps(readiness)
        first = desk.view()
        assert first["actions"] == ["submit"] and first["state"] == "fresh"
        assert first["preview"]["id"] == "fifo_reset_bug" and len(first["preview"]["stimulus"]) == 18
        assert first["events"] == [] and first["outcome"] == "inconclusive"
        assert client.get("/api/recovery/cases/" + str(uuid4())).status_code == 404
        assert client.get(desk.path + "/events?after=-1").status_code == 422
        assert client.get(desk.path + "/report").status_code == 409
        assert client.get(desk.path + "/quarantine").status_code == 404
        for path in ("/api/projects", "/api/campaigns", "/api/investigations", "/api/attempts"):
            assert client.get(path).status_code == 404
        for action in ("arm", "intent", "interrupt", "reconcile", "quarantine", "authorize", "seal"):
            desk.decide(action, 0, status=404)
        desk.decide("submit", 0, headers={"Origin": "http://localhost"}, status=403)
        desk.decide("submit", 0, headers={"X-CSRF-Token": "wrong"}, status=403)
        old = dict(client.headers)
        desk.pair()
        desk.decide("submit", 0, headers={"X-VF-Tab": old["x-vf-tab"]}, status=401)
        desk.decide("submit", 0, headers={"X-CSRF-Token": old["x-csrf-token"]}, status=403)
        body = dict(**desk.binding, version=0)
        for headers in ([], [("Idempotency-Key", "one"), ("Idempotency-Key", "two")]):
            assert client.post(desk.path + "/submit", json=body, headers=headers).status_code == 422
        for invalid in (True, -1, "0", 0.0):
            desk.decide("submit", invalid, status=422)
        desk.decide("submit", 0, status=422, plan=first["preview"]["plan"])
        desk.decide("submit", 0, status=409, workspace_id=uuid4().hex)
        desk.decide("submit", 0, status=409, generation=uuid4().hex)
        assert desk.view()["version"] == 0
        study.control.write_bytes(b"{}")
        assert client.get(desk.path).status_code == 401
        assert client.get("/api/runtime/status").json()["state"] == "withdrawn"


def test_unready_admission_is_atomic_and_does_not_spend_the_key(study):
    with paired(study) as desk:
        observer = study.control.with_name("observer.json")
        observer.unlink()
        assert desk.client.get("/api/recovery/readiness").json()["observed"] is None
        desk.decide("submit", 0, key="same", status=503)
        for changes in (dict(checked_at=time.time() - 31), dict(checked_at=time.time() + 60),
                        dict(workspace_id=uuid4().hex), dict(generation=uuid4().hex),
                        dict(ready=False), dict(roles=None), dict(broker=None)):
            observe(study, **changes)
            desk.decide("submit", 0, key="same", status=503)
        observe(study)
        drain = study.control.with_name("drain")
        drain.touch()
        desk.decide("submit", 0, key="same", status=409)
        drain.unlink()
        health = study.control.with_name("health")
        original = json.loads(health.read_text())
        for role in ("worker", "queue", "simulator"):
            health.write_text(json.dumps({**original, role: False}))
            desk.decide("submit", 0, key="same", status=503)
        with study.sessions() as session:
            for table in (Campaign, Attempt, Dispatch, store.RecoveryEvent):
                assert session.scalar(select(table)) is None
        health.write_text(json.dumps({**original, "timestamp": time.time()}))
        assert desk.decide("submit", 0, key="same")["version"] == 1


def test_ready_bit_cannot_replace_host_telemetry(study):
    with paired(study) as desk:
        sample = observe(study)
        roles = sample["roles"]
        mutations = [
            dict(roles={k: v for k, v in roles.items() if k != "db"}),
            dict(versions={}), dict(disk_free_bytes=8 * 2**30 - 1), dict(memory_available_bytes=2**30 - 1),
        ]
        for field, value in (("processes", []), ("id", roles["api"]["id"]), ("status", "paused"),
                             ("cpu_percent", -0.1), ("memory_bytes", 0), ("id", "not-an-id")):
            mutations.append(dict(roles={**roles, "worker": {**roles["worker"], field: value}}))
        for field, value in (("queued", 1), ("started", 1), ("failed", 1), ("workers", 2),
                             ("workers", True), ("finished", -1), ("finished", 1)):
            mutations.append(dict(broker={**sample["broker"], field: value}))
        for changes in mutations:
            observe(study, **changes)
            desk.decide("submit", 0, status=503)
        assert desk.view()["events"] == []


def test_queued_cancel_replays_receipts_without_reopening_or_publishing(study):
    with paired(study) as desk:
        receipt = desk.decide("submit", 0, key="original")
        assert receipt == {"action": "submit", "case_id": study.id, "version": 1}
        queued = desk.view()
        assert queued["actions"] == ["cancel"] and queued["state"] == "held"
        attempt = queued["original"]["attempts"][0]
        assert attempt["execution_status"] == "queued" and attempt["result"] is None
        for action in ("export", "replacement", "submit"):
            desk.decide(action, 1, status=409)
        desk.decide("submit", 1, key="original", status=409)
        desk.decide("cancel", 1, key="original", status=409)
        desk.decide("cancel", 0, status=409)
        observe(study, ready=False)
        cancelled = desk.decide("cancel", 1, key="withdraw")
        assert desk.decide("cancel", 1, key="withdraw") == cancelled
        assert desk.decide("submit", 0, key="original") == receipt
        state = desk.view()
        assert state["actions"] == [] and state["state"] == "cancelled"
        assert state["original"]["verdict"] is None and not state["original"]["publication"]
        assert state["original"]["execution_status"] == "cancelled"
        assert [e["action"] for e in state["events"]] == ["submit", "cancel"]
        assert desk.client.get(desk.path + "/events?after=1").json() == {"items": state["events"][1:]}
        assert '"lease"' not in json.dumps(state)
        with study.sessions() as session:
            assert session.scalars(select(Dispatch)).one().sent_at is None
            assert session.scalars(select(Attempt)).one().id == attempt["id"]


def test_history_and_restored_profiles_cannot_mutate_even_a_fresh_case(study):
    for restored in (False, True):
        study.reopen(compute=False, generation=uuid4().hex, restored=restored,
                     workspace_id=uuid4().hex if restored else study.workspace)
        with paired(study) as desk:
            assert desk.view()["actions"] == []
            assert not any(desk.client.get("/api/recovery/readiness").json()["health"].values())
            for action in ("submit", "cancel", "replacement", "export"):
                desk.decide(action, 0, status=403)
    assert study.inspect()["state"] == "fresh"
