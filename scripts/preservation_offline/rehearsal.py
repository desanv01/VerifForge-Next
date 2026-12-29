"""Run only the reviewed local migration chain on private, synthetic SQLite memory."""
from contextlib import contextmanager
from hashlib import sha256
from io import StringIO
from pathlib import Path
from types import ModuleType

from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext, MigrationStep
from alembic.script import Script
from alembic.script.revision import RevisionMap
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from scripts.preservation import fixtures, pg_tools
from . import catalog7, legacy

_VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"
_CHAIN = (
    "c67f9c9f19e5", "6bf022evidence", catalog7.REVISION,
    "8u2experiments", "9u2rounds", "10u2cleanup", "11u9investigations",
    "12u2resources", "13engineeringprojects", "14u3repairjobs", "15edarepairjobs",
)
# Sorted filename, NUL, LF-normalized source, NUL. Review a changed graph before use.
MIGRATION_PIN = "2d4501c6d97afae921113b99e46451566fce5845ce08fef0d93cd929dc637acc"


def reviewed_scripts():
    digest = sha256()
    sources = []
    if any(p.is_symlink() or p.is_junction() for p in (_VERSIONS, _VERSIONS.parent)):
        raise ValueError("Linked migration directory")
    for path in sorted(_VERSIONS.glob("*.py")):
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Unexpected migration source")
        source = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(path.name.encode("ascii") + b"\0" + source + b"\0")
        sources.append((path, source))
    if digest.hexdigest() != MIGRATION_PIN:
        raise ValueError("Migration sources differ from the reviewed chain")
    # Compile only the bytes just authenticated. Import machinery can reuse stale
    # bytecode even with -B, and re-reading a path would lose the source binding.
    revisions = []
    for path, source in sources:
        module = ModuleType(path.stem)
        module.__file__ = str(path)
        exec(compile(source, str(path), "exec", dont_inherit=True), module.__dict__)
        revisions.append(Script(module, module.revision, path))
    scripts = RevisionMap(lambda: iter(revisions))
    ordered = list(reversed(list(scripts.iterate_revisions("heads", "base"))))
    if (tuple(step.revision for step in ordered) != _CHAIN or
            tuple(step.down_revision for step in ordered) != (None, *_CHAIN[:-1])):
        raise ValueError("Unexpected revision lineage")
    return scripts


def postgres_ddl(scripts):
    """Compile the three historical schema steps only. No DBAPI or server."""
    buf = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf}
    )
    with Operations.context(context):
        for revision in _CHAIN[:3]:
            scripts.get_revision(revision).module.upgrade()
    return catalog7.check_rendered_schema(buf.getvalue())


@contextmanager
def scratch():
    # Neither the application configuration nor migrations/env.py is consulted.
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA temp_store=MEMORY")
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.commit()
            yield conn
    finally:
        engine.dispose()


def _memory_only(conn):
    if (conn.dialect.name != "sqlite" or conn.engine.url.database != ":memory:"
            or conn.closed or conn.invalidated):
        raise ValueError("Expected private SQLite memory")
    db = conn.connection.driver_connection
    if (any(name not in ("main", "temp") or path
            for _, name, path in db.execute("PRAGMA database_list"))
            or db.execute("PRAGMA foreign_keys").fetchone() != (1,)
            or db.execute("PRAGMA temp_store").fetchone() != (2,)):
        raise ValueError("Only isolated SQLite memory with foreign keys is supported")


def _advance(conn, scripts, start, stop):
    """Use Alembic to apply a fixed interval and maintain its actual version marker."""
    _memory_only(conn)

    def steps(heads, context):
        if tuple(heads) != (() if start == 0 else (_CHAIN[start - 1],)):
            raise ValueError("Unexpected migration starting revision")
        for revision in _CHAIN[start:stop]:
            yield MigrationStep.upgrade_from_script(
                scripts, scripts.get_revision(revision)
            )

    context = MigrationContext.configure(conn, opts={"fn": steps})
    with Operations.context(context):
        context.run_migrations()
    if context.get_current_heads() != (_CHAIN[stop - 1],):
        raise ValueError("Migration marker differs")


def create_schema(conn, scripts):
    _advance(conn, scripts, 0, 3)
    catalog7.guard_sqlite(conn)


def _copy(source, target):
    _memory_only(source)
    _memory_only(target)
    if source is target or source.in_transaction() or target.in_transaction():
        raise ValueError("Copy requires committed state")
    source.connection.driver_connection.backup(target.connection.driver_connection)


def _upgrade_trial(trial, scripts, baseline, artifacts, members):
    # A real SQLite transaction covers all DDL, transformations and postchecks.
    _memory_only(trial)
    trial.exec_driver_sql("BEGIN")
    try:
        if legacy.audit_seven(trial) != baseline:
            raise ValueError("Starting copy differs")
        _advance(trial, scripts, 3, len(_CHAIN))
        derived = legacy.audit_upgrade(trial, baseline)
        if legacy.audit_artifacts(trial, artifacts) != members:
            raise ValueError("Post-upgrade evidence mismatch")
        trial.commit()
        return derived
    except BaseException:
        trial.rollback()
        raise


def run():
    """No arguments, input path, service, external connection or execution grant."""
    scripts = reviewed_scripts()
    ddl_digest = postgres_ddl(scripts)
    artifacts = fixtures.artifacts()
    with scratch() as source, scratch() as trial, scratch() as restored:
        source.exec_driver_sql("BEGIN")
        create_schema(source, scripts)
        legacy.seed(source)
        baseline = legacy.audit_seven(source)
        members = legacy.audit_artifacts(source, artifacts)
        source.exec_driver_sql("PRAGMA query_only=ON")
        source.commit()
        _copy(source, trial)

        derived = _upgrade_trial(trial, scripts, baseline, artifacts, members)
        _copy(trial, restored)
        restored.exec_driver_sql("PRAGMA query_only=ON")
        if (legacy.audit_upgrade(restored, baseline) != derived
                or legacy.audit_artifacts(restored, artifacts) != members
                or legacy.audit_seven(source) != baseline):
            raise ValueError("Recovery copy or original rehearsal differs")

    return {
        "execution": "completed",
        "provenance": "synthetic",
        "backend": "SQLite in memory",
        "migration_chain": list(_CHAIN[2:]),
        "migration_sources_sha256": MIGRATION_PIN,
        "target_sqlite_schema_sha256": legacy.TARGET_SCHEMA_PIN,
        "preserved_rows": {k: len(v) for k, v in baseline.items()},
        "legacy_sha256": legacy.fingerprint(baseline),
        "experiment_bindings_sha256": derived,
        "artifact_count": len(artifacts),
        "artifact_manifest_sha256": members,
        "starting_copy": "unchanged",
        "fresh_copy": "matched",
        "postgresql": {
            "revision_7_offline_ddl_sha256": ddl_digest,
            "server_tested": False,
            "image": pg_tools.ALPINE_IMAGE,
            "expected_paths": dict(pg_tools.resolve_source(pg_tools.ALPINE_IMAGE)),
            "expected_version": pg_tools.PG_VERSION,
            "executables_verified": False,
        },
        "original_revision": None,
        "physical_capture": False,
        "adoption": "deferred",
    }
