"""In-process ASGI checks with synthetic launch state and no running services."""
from hashlib import sha256
import json
import time
from unittest.mock import MagicMock, Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from veriforge.api import execution_workbench, vivado_workbench
from veriforge.core import fifo_runtime, service, vivado_store as store


ORIGIN = "http://127.0.0.1:18012"
STUDY = str(uuid4())
PATH = f"/api/vivado/studies/{STUDY}"
WORKSPACE = "a" * 32
PAYLOAD = dict(workspace_id=WORKSPACE, stage="original", expected_version=0,
               attempt_id=None, request_key=str(uuid4()))


@pytest.fixture
def workbench(monkeypatch, tmp_path):
    launch = dict(profile="vivado", mode="rehearsal", port=18012, workspace_id=WORKSPACE,
                  source_workspace=WORKSPACE, generation="b" * 32, display_name="Synthetic rehearsal",
                  app_head="c" * 40, pairing_code="12345678", compute=True, restored=False,
                  expires_at=int(time.time()) + 300)
    monkeypatch.setenv("VF_FIFO_RELEASE", "sha256:" + "d" * 64)
    monkeypatch.setattr(fifo_runtime, "CONTROL", tmp_path / "session.json")
    monkeypatch.setattr(fifo_runtime, "current", lambda: launch.copy())
    monkeypatch.setattr(fifo_runtime, "readiness", lambda: dict(queue=True, worker=True, export=True, simulator=True))
    monkeypatch.setattr(execution_workbench, "_web", lambda *_: {})
    monkeypatch.setattr(vivado_workbench, "session_factory", lambda _: MagicMock())
    monkeypatch.setattr(store, "study", lambda db, workspace: dict(id=STUDY, workspace_id=workspace))
    monkeypatch.setattr(store, "describe", lambda db, root, selected=None: dict(id=STUDY, report=None))
    mutation = Mock(return_value=str(uuid4()))
    monkeypatch.setattr(store, "mutate", mutation)

    def client():
        app = vivado_workbench.create_app(engine=MagicMock())
        return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})

    return client, launch, mutation


def pair(client):
    reply = client.post("/api/runtime/pair", json={"code": "12345678"})
    assert reply.status_code == 200
    assert "HttpOnly" in reply.headers["set-cookie"] and "SameSite=strict" in reply.headers["set-cookie"]
    client.headers.update({"X-VF-Tab": reply.json()["tab_proof"], "X-CSRF-Token": reply.json()["csrf_token"]})


@pytest.mark.parametrize("action,extra", [
    ("approve", {"stage": "original"}), ("cancel", {}), ("verify", {}),
    ("decision", {"outcome": "inconclusive", "reason": "Synthetic"}),
])
def test_drain_fences_each_write_under_shared_lock_and_before_commit(workbench, monkeypatch, action, extra):
    make, _, mutate = workbench
    sessions = MagicMock()
    transaction = sessions.begin.return_value
    db = transaction.__enter__.return_value
    db.get_bind.return_value.dialect.name = "postgresql"
    monkeypatch.setattr(vivado_workbench, "session_factory", lambda _: sessions)
    drain = fifo_runtime.CONTROL.with_name("drain")
    payload = {k: v for k, v in PAYLOAD.items() if k != "stage"} | extra
    with make() as client:
        pair(client)
        drain.touch()
        assert client.post(f"{PATH}/{action}", json=payload).status_code == 409
        mutate.assert_not_called()
        db.execute.assert_called_once()
        assert str(db.execute.call_args.args[0]) == "SELECT pg_advisory_xact_lock_shared(50505)"
        drain.unlink()

        def start_drain(*args):
            assert db.execute.call_count == 2
            drain.touch()
            return str(uuid4())

        mutate.side_effect = start_drain
        assert client.post(f"{PATH}/{action}", json=payload).status_code == 409
        mutate.assert_called_once()
        assert transaction.__exit__.call_args.args[0] is service.Conflict


def test_pairing_replay_generation_and_loopback_boundaries(workbench):
    make, launch, mutate = workbench
    with make() as client:
        assert client.get(PATH).status_code == 401
        assert client.post(PATH + "/approve", json=PAYLOAD).status_code == 401
        pair(client)
        first_tab = client.headers["X-VF-Tab"]
        pair(client)
        assert client.get(PATH, headers={"X-VF-Tab": first_tab}).status_code == 401
        for bad in ({"host": "localhost:18012"}, {"origin": "http://127.0.0.1:18013"},
                    {"sec-fetch-site": "cross-site"}, {"x-csrf-token": "wrong"}):
            assert client.post(PATH + "/approve", json=PAYLOAD, headers=bad).status_code == 403
        before = client.get("/api/vivado/readiness")
        assert before.json()["ready"] and before.json()["writable"] and before.json()["blocked"]
        assert before.json()["project"]["board_revision"] is None
        assert "pairing_code" not in before.text
        assert client.get("/api/vivado/studies/other").status_code == 404
        assert client.get(PATH + "/report").status_code == 404
        assert client.get(PATH + "/events?after=-1").status_code == 422
        launch["generation"] = "e" * 32
        assert client.get(PATH).status_code == 401
        assert client.post(PATH + "/approve", json=PAYLOAD).status_code == 401
        mutate.assert_not_called()


@pytest.mark.parametrize("restored", [False, True])
def test_read_only_and_restore_refuse_every_mutation(workbench, restored):
    make, launch, mutate = workbench
    launch.update(compute=False, restored=restored, workspace_id="f" * 32 if restored else WORKSPACE)
    with make() as client:
        pair(client)
        status = client.get("/api/vivado/readiness").json()
        assert status["writable"] is status["ready"] is False
        payload = dict(PAYLOAD, workspace_id=launch["workspace_id"])
        payload.pop("stage")
        for action, extra in [("approve", {"stage": "original"}), ("cancel", {}), ("verify", {}),
                              ("decision", {"outcome": "inconclusive", "reason": "Synthetic"})]:
            assert client.post(f"{PATH}/{action}", json={**payload, **extra}).status_code == 403
        mutate.assert_not_called()


def test_fixed_actions_refuse_untyped_overrides_and_duplicate_json(workbench):
    make, _, mutate = workbench
    with make() as client:
        pair(client)
        approve = PATH + "/approve"
        for change in (dict(stage="native"), dict(command="shell"), dict(path="/input"), dict(stage=None),
                       dict(expected_version=True), dict(expected_version=-1), dict(request_key="invalid"),
                       dict(attempt_id=12), dict(workspace_id="A" * 32), dict(outcome="accept")):
            assert client.post(approve, json={**PAYLOAD, **change}).status_code == 422
        decision = dict(PAYLOAD, outcome="inconclusive", reason="Review")
        decision.pop("stage")
        for change in (dict(reason=" "), dict(reason="x" * 501), dict(reason="a\x00b"), dict(outcome="force")):
            assert client.post(PATH + "/decision", json={**decision, **change}).status_code == 422
        for raw in ('{"stage":"candidate",' + json.dumps(PAYLOAD)[1:], " " * 65537, "[]"):
            assert client.post(approve, content=raw, headers={"content-type": "application/json"}).status_code == 400
        assert client.post(approve, json=PAYLOAD, headers={"Idempotency-Key": str(uuid4())}).status_code == 422
        assert client.post(PATH + "/launch", json=PAYLOAD).status_code == 404
        mutate.assert_not_called()
        headers = {"Idempotency-Key": PAYLOAD["request_key"]}
        assert client.post(approve, json=PAYLOAD, headers=headers).status_code == 200
        mutate.assert_called_once()
        assert mutate.call_args.args[2:5] == (STUDY, "approve", PAYLOAD)
        mutate.side_effect = service.Conflict("internal state")
        error = client.post(approve, json=PAYLOAD)
        assert error.status_code == 409 and "internal state" not in error.text


@pytest.mark.parametrize("kind,name", [("files", "F-K.json"), ("exports", "rehearsal.zip")])
def test_conditional_download_rechecks_membership_before_304(workbench, monkeypatch, kind, name):
    make, _, _ = workbench
    body = b"synthetic bytes"
    download = Mock(return_value=({"name": name}, body))
    monkeypatch.setattr(store, "download", download)
    with make() as client:
        pair(client)
        path = f"{PATH}/{kind}/{uuid4()}"
        result = client.get(path)
        expected = sha256(body).hexdigest()
        assert result.content == body and result.headers["x-content-sha256"] == expected
        assert result.headers["etag"] == f'"{expected}"'
        assert result.headers["content-disposition"] == f'attachment; filename="{name}"'
        assert bool(download.call_args.kwargs.get("export")) == (kind == "exports")
        conditional = {"If-None-Match": result.headers["etag"]}
        cached = client.get(path, headers=conditional)
        assert cached.status_code == 304 and cached.content == b""
        download.side_effect = service.Conflict("changed")
        assert client.get(path, headers=conditional).status_code == 409
        assert download.call_count == 3
