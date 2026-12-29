"""Only synthetic SQLite memory and simulated tool observations, no daemon."""
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from scripts.preservation import capture, census, engine, fixtures, pg_tools, workflow
from scripts.preservation_offline import __main__ as cli, catalog7, legacy, rehearsal


@pytest.fixture(autouse=True)
def no_external_execution(monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected process, network or container operation")
    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(engine.Engine, "call", blocked)


@pytest.fixture
def scripts():
    return rehearsal.reviewed_scripts()


@pytest.fixture
def trial(scripts):
    with rehearsal.scratch() as db:
        db.exec_driver_sql("BEGIN")
        rehearsal.create_schema(db, scripts)
        legacy.seed(db)
        db.commit()
        yield db


def test_complete_offline_chain():
    report = rehearsal.run()
    assert report == rehearsal.run()
    assert report["provenance"] == "synthetic" and report["execution"] == "completed"
    assert report["migration_chain"] == [
        "7bf054adapter", "8u2experiments", "9u2rounds", "10u2cleanup", "11u9investigations",
        "12u2resources", "13engineeringprojects", "14u3repairjobs", "15edarepairjobs",
    ]
    assert report["preserved_rows"] == {
        "contracts": 2, "projects": 2, "campaigns": 3, "attempts": 4, "run_events": 3,
        "dispatches": 4, "findings": 2, "replay_links": 1, "evidence_exports": 1,
    }
    assert report["artifact_count"] == 7
    assert report["legacy_sha256"] == "f5dcd2ac6d5bbdae9aeff50f3d806835f0906a3ca06cc556293217898f389f3e"
    assert report["artifact_manifest_sha256"] == "f4604f69b361714fc203d04db26b034b12ceca1083c1b657047b13ad903c00aa"
    assert report["experiment_bindings_sha256"] == "d666e8943ee44879b2790ede87297cfce6b9bf11ffa440b466b84a39be697fcb"
    assert report["starting_copy"] == "unchanged" and report["fresh_copy"] == "matched"
    pg = report["postgresql"]
    assert pg["revision_7_offline_ddl_sha256"] == "fa8c973235ffc877ac2461bf8710909aa6d12eb52f84f3a7ad5e6886fecdb51d"
    assert pg["executables_verified"] is pg["server_tested"] is False
    assert report["original_revision"] is None and report["physical_capture"] is False
    assert report["adoption"] == "deferred"


def test_cli_and_installed_scope(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["offline", "--source"])
    assert cli.main() == 2
    assert set(census.REVISIONS) == {"13", "14", "15"}
    for value in ("7", "7bf054adapter", "8", "12"):
        with pytest.raises(ValueError, match="Unsupported revision"):
            workflow.steps(value)


def test_migration_source_is_read_once(monkeypatch):
    reads = set()
    read = Path.read_bytes

    def once(path):
        if path.parent == rehearsal._VERSIONS:
            assert path not in reads
            reads.add(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", once)
    scripts = rehearsal.reviewed_scripts()
    assert len(reads) == 11
    for path in reads:
        script = next(s for s in scripts.iterate_revisions("heads", "base") if Path(s.path) == path)
        assert script.module.__loader__ is None


def test_changed_bytes_rejected_before_compilation(monkeypatch):
    monkeypatch.setattr(Path, "read_bytes", lambda p: b"raise AssertionError('never execute')")
    with pytest.raises(ValueError, match="reviewed chain"):
        rehearsal.reviewed_scripts()


def test_wrong_postgres_ddl(scripts, monkeypatch):
    first = scripts.get_revision("7bf054adapter").module
    monkeypatch.setattr(first, "upgrade", lambda: None)
    with pytest.raises(ValueError, match="DDL differs"):
        rehearsal.postgres_ddl(scripts)


@pytest.mark.parametrize("change", [
    "DELETE FROM alembic_version",
    "INSERT INTO alembic_version VALUES ('15edarepairjobs')",
    "UPDATE alembic_version SET version_num='7'",
    "ALTER TABLE contracts ADD COLUMN extra TEXT",
    "DROP INDEX ix_attempts_campaign_id",
    "CREATE INDEX internal_idx ON projects(owner)",
    "CREATE TABLE unknown(item TEXT)",
    "CREATE TEMP TABLE shadow(item TEXT)",
    "CREATE TRIGGER hidden AFTER INSERT ON projects BEGIN SELECT 1; END",
    "CREATE VIEW hidden AS SELECT id FROM projects",
])
def test_seven_rejects_ambiguous_schema(trial, change):
    trial.exec_driver_sql(change)
    with pytest.raises(ValueError):
        catalog7.guard_sqlite(trial)


@pytest.mark.parametrize("change", [
    "UPDATE replay_links SET source_attempt_id='attempt-child'",
    "UPDATE evidence_exports SET size_bytes=size_bytes+1",
    "DELETE FROM findings",
    "UPDATE campaigns SET plan=plan||' '",
    "UPDATE attempts SET result=NULL",
])
def test_matching_schema_is_insufficient(trial, change):
    trial.exec_driver_sql(change)
    catalog7.guard_sqlite(trial)
    with pytest.raises(ValueError, match="Legacy records changed"):
        legacy.audit_seven(trial)


@pytest.mark.parametrize("action", ["add", "remove", "change", "wrong-parent", "bad-zip"])
def test_evidence_and_parent_are_independent(trial, action):
    files = fixtures.artifacts()
    if action == "add":
        files["extra"] = b""
    if action == "remove":
        del files["child/stimulus.txt"]
    if action == "change":
        files["child/report.json"] = files["parent/report.json"]
    if action == "wrong-parent":
        trial.exec_driver_sql("UPDATE replay_links SET source_attempt_id='a-first'")
    if action == "bad-zip":
        files["exports/replay-export/archive.zip"] += b"x"
    with pytest.raises(ValueError):
        legacy.audit_artifacts(trial, files)


@pytest.mark.parametrize("column,reason", [
    ("plan", "valid executable experiment ID"), ("identity", "contract snapshot differs"),
])
def test_real_backfill_guard_rejects_missing_provenance(trial, scripts, column, reason):
    trial.exec_driver_sql("BEGIN")
    trial.exec_driver_sql(f"UPDATE campaigns SET {column}='{{}}' WHERE id='campaign-arithmetic'")
    with pytest.raises(ValueError, match=reason):
        rehearsal._advance(trial, scripts, 3, 4)
    catalog7.guard_sqlite(trial)
    trial.rollback()
    legacy.audit_seven(trial)


@pytest.mark.parametrize("fault", ["midway", "postcheck", "cancel", "driver-interrupt"])
def test_failed_upgrade_never_publishes(trial, scripts, fault, monkeypatch):
    baseline = legacy.audit_seven(trial)
    files = fixtures.artifacts()
    members = legacy.audit_artifacts(trial, files)
    trial.exec_driver_sql("PRAGMA query_only=ON")
    trial.commit()

    def interrupt(conn, cursor, sql, params, ctx, many):
        if "CREATE TABLE planner_states" in sql:
            assert cursor.connection.execute("SELECT count(*) FROM experiments").fetchone() == (3,)
            raise (KeyboardInterrupt if fault == "driver-interrupt" else RuntimeError)("interrupted")

    def cancel(db, before):
        assert db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "15edarepairjobs"
        raise KeyboardInterrupt("interrupted")

    with rehearsal.scratch() as clone:
        rehearsal._copy(trial, clone)
        if fault == "postcheck":
            members = "invalid"
        elif fault == "cancel":
            monkeypatch.setattr(legacy, "audit_upgrade", cancel)
        else:
            event.listen(clone, "before_cursor_execute", interrupt)
        expected = {"midway": RuntimeError, "postcheck": ValueError}.get(fault, KeyboardInterrupt)
        with pytest.raises(expected, match="interrupted|Post-upgrade evidence mismatch"):
            rehearsal._upgrade_trial(clone, scripts, baseline, files, members)
        assert not clone.in_transaction()
        if fault == "driver-interrupt":
            # SQLAlchemy drops the SQLite connection on a driver interrupt.
            # Its private memory disappears. Do not reconnect or infer rollback.
            assert clone.invalidated
            with pytest.raises(ValueError, match="Expected private SQLite memory"):
                rehearsal._copy(trial, clone)
        else:
            assert legacy.audit_seven(clone) == baseline
    assert legacy.audit_seven(trial) == baseline


@pytest.mark.parametrize("fault", ["float", "duplicate", "trigger", "index", "missing-binding"])
def test_final_drift_rejected(trial, scripts, fault):
    before = legacy.audit_seven(trial)
    rehearsal._advance(trial, scripts, 3, len(rehearsal._CHAIN))
    query = trial.exec_driver_sql
    if fault in ("float", "duplicate"):
        saved = query("SELECT sql FROM sqlite_schema WHERE name='immutable_experiments_update'").scalar_one()
        query("DROP TRIGGER immutable_experiments_update")
        width = '"width":8.0' if fault == "float" else '"width":0,"width":8'
        plan = '{"experiment_id":"other","parameters":{' + width + '}}'
        query("UPDATE experiments SET plan=? WHERE campaign_id='campaign-arithmetic'", (plan,))
        query(saved)
    elif fault == "missing-binding":
        saved = query("SELECT sql FROM sqlite_schema WHERE name='immutable_attempt_experiments_delete'").scalar_one()
        query("DROP TRIGGER immutable_attempt_experiments_delete")
        query("DELETE FROM attempt_experiments WHERE attempt_id='a-repeat'")
        query(saved)
    elif fault == "trigger":
        query("DROP TRIGGER immutable_experiments_delete")
    else:
        query("DROP INDEX ix_attempts_campaign_id")
    reason = {"duplicate": "Repeated key", "float": "provenance", "missing-binding": "bindings"}
    with pytest.raises(ValueError, match=reason.get(fault, "schema differs")):
        legacy.audit_upgrade(trial, before)


def test_memory_only_and_immutable_rehearsal(trial):
    trial.exec_driver_sql("PRAGMA query_only=ON")
    trial.commit()
    with rehearsal.scratch() as db:
        rehearsal._copy(trial, db)
        db.exec_driver_sql("PRAGMA foreign_keys=OFF")
        db.commit()
        with pytest.raises(ValueError, match="foreign keys"):
            rehearsal._copy(trial, db)
        with pytest.raises(ValueError, match="committed"):
            rehearsal._copy(trial, trial)


def test_frozen_immutability(trial, scripts):
    rehearsal._advance(trial, scripts, 3, len(rehearsal._CHAIN))
    for table in ("experiments", "attempt_experiments"):
        with pytest.raises(IntegrityError):
            trial.exec_driver_sql(f"DELETE FROM {table}")


def test_runtime_paths_without_commands():
    assert engine.PG == pg_tools.ALPINE_IMAGE
    assert "/usr/local/bin/initdb " in engine.INIT
    assert "exec /usr/local/bin/postgres " in engine.START
    assert capture.COLD.count("/usr/local/bin/pg_controldata data") == 1
    dummy = Mock()
    engine.Database(dummy, "fake").sql("SELECT 1")
    assert dummy.text.call_args.args[3] == "/usr/local/bin/psql"


@pytest.mark.parametrize("host,case", [
    ("nt", "fixed"), ("nt", "different"), ("posix", "resolved"), ("posix", "different")
])
def test_image_identity_precedes_tool_check(monkeypatch, host, case):
    monkeypatch.setattr(workflow, "os", SimpleNamespace(name=host))
    platform_id = "sha256:" + "b" * 64
    selected = engine.PG if case == "fixed" else platform_id

    def observed(*args):
        if args[0] == "context":
            return "npipe:////./pipe/dockerDesktopLinuxEngine"
        if args[0] == "info":
            return "fixture linux x86_64"
        if args[2] == "postgres@" + engine.PG:
            return platform_id if case == "resolved" else engine.PG
        assert args[:4] == ("image", "inspect", selected, engine.TOOLS)
        return selected + "\n" + engine.TOOLS

    fake = SimpleNamespace(pg=selected, tools=engine.TOOLS, text=observed)
    if case == "different":
        with pytest.raises(ValueError, match="image does not match"):
            workflow.engine_pin(fake)
    else:
        assert workflow.engine_pin(fake)


@pytest.mark.parametrize("fault", ["none", "missing", "duplicate", "prefix", "wrong", "extra"])
def test_capacity_uses_exact_binary_versions(monkeypatch, fault):
    monkeypatch.setattr(workflow.shutil, "disk_usage", lambda _: SimpleNamespace(free=10*workflow.GIB))
    monkeypatch.setattr(workflow, "host_free", lambda: 4*workflow.GIB)
    lines = [f"{tool} (PostgreSQL) 16.13" for tool in pg_tools.ALPINE_TOOLS]
    if fault == "missing":
        lines.pop()
    if fault == "duplicate":
        lines[2] = lines[1]
    if fault == "prefix":
        lines[0] += "0"
    if fault == "wrong":
        lines[-1] = "psql (PostgreSQL) 16.14"
    if fault == "extra":
        lines.append("unknown")
    output = "disk 1 1 10000000 0% /\nMemAvailable: 3000000 kB\n" + "\n".join(lines)
    simulated = SimpleNamespace(flags=[], pg=engine.PG, text=Mock(return_value=output))
    if fault == "none":
        assert workflow.capacity(simulated, None)["tools"] == lines
    else:
        with pytest.raises(ValueError, match="capacity or tools"):
            workflow.capacity(simulated, None)
    script = simulated.text.call_args.args[-1]
    for path in pg_tools.ALPINE_TOOLS.values():
        assert f"test -x {path}\n{path} --version" in script
    assert pg_tools.DEBIAN_BIN not in script
