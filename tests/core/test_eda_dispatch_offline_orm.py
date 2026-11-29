"""Ephemeral SQLite ORM coverage; this cannot establish PostgreSQL lock behavior."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from veriforge.contracts import canonical_hash
from veriforge.core import eda_repair_jobs as jobs, eda_repair_runtime as runtime
from veriforge.core.eda_repair_models import EdaRepairJob


NOW = datetime(2026, 11, 29, 12)
POLICY = jobs.EdaRepairPolicy(enabled=True, runtime_identity="a"*64)
CONFIG = "b"*64


class Resolver:
    def __init__(self):
        self.granted = set()
        self.read = []

    def __call__(self, *args):
        pytest.fail("dispatch or malformed tickets reached the native driver")

    def verify_vivado_grant(self, session, old, new, ticket):
        self.read.append(ticket.native_job_id)
        return ticket.native_job_id in self.granted


@pytest.fixture
def installed(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    EdaRepairJob.__table__.create(engine)
    sessions = sessionmaker(engine)
    resolver = Resolver()
    monkeypatch.setattr(runtime, "require_eda_schema", lambda sessions: None)
    # SQLite drops timezone metadata. Use a fixed, matching test-only clock.
    monkeypatch.setattr(jobs, "utc", lambda at=None: NOW if at is None else at)
    monkeypatch.setattr(jobs, "versions", lambda *args: (
        SimpleNamespace(content_hash="1"*64), SimpleNamespace(content_hash="2"*64)))
    app = runtime.EdaRepairRuntime(sessions, resolver, lambda: POLICY, lambda: "RUNNING")
    runtime.install_runtime(app)
    try:
        yield sessions, resolver, app
    finally:
        runtime.install_runtime(None)
        engine.dispose()


def add(session, identity, *, domain="vivado", malformed=False, created=NOW):
    ticket = jobs.EdaTicket(native_job_id="native-"+identity, configuration_hash=CONFIG,
                            baseline_hash="c"*64, candidate_plan_sha256="d"*64)
    raw = ticket.model_dump(mode="json")
    if malformed:
        raw["candidate_plan_sha256"] = "retained-invalid-value"
    session.add(EdaRepairJob(id=identity, owner="local", create_key=identity,
                            request_hash="e"*64, project_id="project",
                            original_version_id="old", candidate_version_id="new",
                            original_hash="1"*64, candidate_hash="2"*64, domain=domain,
                            configuration_hash=CONFIG, policy_hash=canonical_hash(POLICY),
                            ticket=raw, ticket_hash=canonical_hash(ticket), status="queued",
                            dispatch_pending=True, cancel_requested=False,
                            deadline_at=NOW+timedelta(minutes=1), created_at=created))


def test_bounded_sweep_advances_past_denied_batch_across_domains(installed):
    sessions, resolver, _ = installed
    with sessions.begin() as session:
        for identity in ("01", "02", "03", "05"):
            add(session, identity)
        add(session, "04", domain="kicad")
    resolver.granted.add("native-05")
    sent = []
    queue = SimpleNamespace(enqueue=lambda target, identity, **options: sent.append(identity))

    assert runtime.dispatch_ready(queue, limit=3) == {"examined": 3, "sent": 0, "failed": 0}
    with sessions.begin() as session:
        add(session, "06", domain="kicad", created=NOW+timedelta(seconds=1))
    assert runtime.dispatch_ready(queue, limit=3) == {"examined": 2, "sent": 2, "failed": 0}
    assert sent == ["04", "05"]

    resolver.granted.add("native-01")
    assert runtime.dispatch_ready(queue, limit=3) == {"examined": 3, "sent": 1, "failed": 0}
    assert runtime.dispatch_ready(queue, limit=3) == {"examined": 1, "sent": 1, "failed": 0}
    assert sent == ["04", "05", "01", "06"]


@pytest.mark.parametrize("entry", ("dispatch", "worker", "cancel"))
def test_malformed_vivado_ticket_quarantines_preserving_raw_history(installed, entry):
    sessions, resolver, app = installed
    with sessions.begin() as session:
        add(session, "malformed", malformed=True)

    raw_query = text("SELECT CAST(ticket AS TEXT), ticket_hash FROM eda_repair_jobs WHERE id = :id")
    with sessions() as session:
        before = tuple(session.execute(raw_query, {"id": "malformed"}).one())
    status = app.status("malformed")
    assert status["status"] == "queued" and status["blockers"] == []
    assert "retained-invalid-value" not in str(status)

    if entry == "dispatch":
        queue = SimpleNamespace(enqueue=lambda *a, **kw: pytest.fail("malformed ticket enqueued"))
        assert not runtime.dispatch_one("malformed", queue)
    elif entry == "worker":
        assert runtime.run_eda_job("malformed")["status"] == "quarantined"
    else:
        assert app.cancel("malformed")["status"] == "quarantined"

    assert app.status("malformed")["status"] == "quarantined"
    assert app.cancel("malformed")["cancel_requested"] is True
    with sessions() as session:
        job = session.get(EdaRepairJob, "malformed")
        assert job.status == "quarantined" and job.cancel_requested and not job.dispatch_pending
        assert job.claim_token is None and job.result is None
        assert tuple(session.execute(raw_query, {"id": "malformed"}).one()) == before
    assert resolver.read == []
