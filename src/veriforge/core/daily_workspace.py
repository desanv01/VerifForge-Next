"""One explicit recorded STATUS setup and independent daily PostgreSQL readback.

The launcher owns the durable creation intent, cluster identity and role switch.
After an interrupted admission it must inspect as the reader first. Only an
explicitly proved empty target is eligible for a deliberate setup retry.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.pool import NullPool

from veriforge.system_investigation import local_status_records as local, records
from . import database as db
from .engineering_catalog import EngineeringProjectSpec, create_engineering_project
from .investigations import persist_investigation
from .local_status_investigations import hash_local_status_source, local_status_review_lifetime

PROJECT_ID = "offline-in-memory-n9-test"
REVISION = "f7b91b702d9fc477b85b5448709b49d3e8cbb287"
REVIEW_SHA256 = "ca8b0405354f643c084fa54f2491849a772682628281887a55536ecf21efcfd9"
FRAME_SHA256 = "bd3cef6f02ffb1e36be2149021517df2ae10e46690acf23c3e7a7a3a769f2ed5"
VERSION_SHA256 = "5215828490528719d781d3edf101cd9fb14966d5b9fd5ab6d1294f4dfdc8b37b"
SCHEMA = "15edarepairjobs"
WRITER, READER = "vf_writer", "vf_reader"
PARENT = "status.candidate.firmware.bin"
REPLAY = "status.candidate-replay.firmware.bin"
COHORT = dict(projects=1, investigations=1, investigation_versions=1, investigation_artifacts=114)


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _workspace_id():
    value = os.environ.get("VF_WORKSPACE_ID", "")
    _require(re.fullmatch("[0-9a-f]{32}", value), "Expected logical workspace ID")
    return value


def admission_key(workspace_id):
    return "daily-status-v1-" + _hash([workspace_id, PROJECT_ID, REVISION, REVIEW_SHA256, FRAME_SHA256])


@dataclass(frozen=True)
class Packet:
    review: bytes
    artifacts: tuple[records.ArtifactBytes, ...]


def _read(name, size):
    path = Path("/packet") / name
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_size == size and path.resolve(strict=True) == path
             and os.statvfs(path).f_flag & os.ST_RDONLY, "Expected sealed STATUS packet")
    with path.open("rb") as stream:
        return stream.read(size + 1)


def _decode(review, frame):
    _require(sha256(review).hexdigest() == REVIEW_SHA256 and sha256(frame).hexdigest() == FRAME_SHA256,
             "Unapproved STATUS packet")
    host = local.LocalStatusHostReview.model_validate_json(review)
    _require((host.project_id, host.revision_id) == (PROJECT_ID, REVISION)
             and hash_local_status_source(local.__file__) == host.installed_validator_sha256,
             "STATUS validator or project differs")
    cursor = 4 + struct.unpack_from("!I", frame)[0]
    artifacts = {}
    for item in json.loads(frame[4:cursor]):
        ref = local.EvidenceReference.model_validate(item["reference"])
        end = cursor + item["size_bytes"]
        _require(cursor <= end <= len(frame) and ref.revision_id == REVISION
                 and ref.artifact_id not in artifacts, "Invalid STATUS association")
        # ArtifactBytes verifies the actual body against the referenced digest.
        artifacts[ref.artifact_id] = records.ArtifactBytes(reference=ref, data=frame[cursor:end])
        cursor = end
    _require(cursor == len(frame) and len(artifacts) == 114
             and artifacts["status.local-report"].reference == host.report_ref, "Incomplete STATUS frame")
    return Packet(review, tuple(artifacts.values()))


def load_packet():
    return _decode(_read("LOCAL-REVIEW.json", 3295), _read("LOCAL-ARTIFACTS.frame", 739371))


def workspace_engine(actor):
    url = f"postgresql+psycopg://{actor}@/veriforge?host=/socket"
    _require(actor in (READER, WRITER) and os.environ.get("DATABASE_URL") == url
             and not any(k.startswith("PG") for k in os.environ), "Expected explicit daily peer")
    return create_engine(url, hide_parameters=True, poolclass=NullPool, connect_args={
        "connect_timeout": 5, "options": "-c search_path=public -c timezone=UTC "
                                        "-c statement_timeout=5000 -c lock_timeout=2000"})


def _begin(conn, actor):
    reader = actor == READER
    mode = "READ ONLY" if reader else "READ WRITE"
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ " + mode)
    identity = conn.exec_driver_sql("""
        SELECT current_database(), current_user, session_user, current_schema(),
               current_setting('transaction_read_only'), current_setting('default_transaction_read_only'),
               inet_client_addr() IS NULL AND inet_server_addr() IS NULL AND NOT pg_is_in_recovery()
               AND current_setting('listen_addresses') = '' AND current_setting('server_version_num')::int / 10000 = 16,
               ARRAY(SELECT version_num::text FROM public.alembic_version LIMIT 2)
    """).one()
    ro = "on" if reader else "off"
    _require(tuple(identity) == ("veriforge", actor, actor, "public", ro, ro, True, [SCHEMA]),
             "Unexpected daily peer, database or schema")
    roles = dict(conn.exec_driver_sql("""
        SELECT rolname, rolcanlogin FROM pg_roles r WHERE rolname IN ('vf_reader','vf_writer')
          AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
    """).all())
    _require(roles == {READER: reader, WRITER: not reader}, "Unexpected role phase")
    if reader:
        safe = conn.exec_driver_sql("""
            SELECT NOT has_database_privilege(current_database(),'CREATE,TEMPORARY')
                AND NOT has_schema_privilege('public','CREATE')
                AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE usename='vf_writer')
                AND NOT EXISTS (
                    SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r'
                    AND (has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                         OR has_any_column_privilege(oid,'INSERT,UPDATE,REFERENCES')))
        """).scalar_one()
        _require(safe, "Unsafe reader privileges or active writer")
    _schema(conn)


def _schema(conn):
    tables = set(conn.exec_driver_sql("""
        SELECT tablename FROM pg_tables WHERE schemaname='public' AND NOT rowsecurity
    """).scalars())
    _require(tables == set(db.Base.metadata.tables) | {"alembic_version"}, "Unexpected table inventory")
    guarded = set(COHORT) | {"investigation_execution_links"}
    triggers = set(conn.exec_driver_sql("""
        SELECT t.relname, g.tgname, p.proname, g.tgtype FROM pg_trigger g
          JOIN pg_class t ON t.oid=g.tgrelid JOIN pg_proc p ON p.oid=g.tgfoid
          WHERE t.relnamespace='public'::regnamespace AND p.pronamespace='public'::regnamespace
            AND NOT g.tgisinternal AND g.tgenabled='O'
    """))
    # Row-level BEFORE UPDATE OR DELETE (27) and BEFORE INSERT (7).
    expected = {(name, "immutable_" + name, "veriforge_investigation_immutable", 27)
                for name in guarded - {"projects"}}
    expected.add(("projects", "project_kind_guard", "veriforge_project_kind_guard", 27))
    expected.add(("investigation_artifacts", "investigation_artifact_quota", "veriforge_investigation_quota", 7))
    _require(expected <= triggers, "Missing immutable history or quota guard")
    constraints = dict(conn.exec_driver_sql("""
        SELECT t.relname, count(*) FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
        WHERE t.relnamespace='public'::regnamespace AND c.convalidated AND c.contype IN ('c','p','f','u')
        GROUP BY t.relname
    """).all())
    for name in guarded:
        _require(constraints.get(name) == len(db.Base.metadata.tables[name].constraints),
                 "Unexpected investigation constraints")


def _populated(conn):
    counts = {name: conn.exec_driver_sql(f"SELECT count(*) FROM public.{name}").scalar_one()
              for name in db.Base.metadata.tables}
    expected = dict.fromkeys(counts, 0)
    expected["planner_runtime_slots"] = 1
    seed = conn.exec_driver_sql("SELECT to_jsonb(s) FROM public.planner_runtime_slots s").scalar_one()
    _require(seed == dict(resource="local_planner_provider", state="idle", fence=0, acquired_at=None,
                          incarnation=None, active_round_id=None, campaign_id=None, owner_lost_at=None,
                          changed_at="1970-01-01T00:00:00+00:00"), "Unexpected planner state")
    _require(counts in (expected, expected | COHORT), "Partial admission or unexpected activity")
    return counts != expected


def _artifact_census(rows, packet, envelope, version_id):
    expected = {item.reference.artifact_id: item for item in packet.artifacts}
    metadata = {item.reference.artifact_id: item for item in envelope.artifacts}
    observed = {}
    ids = set()
    for row in rows:
        row = dict(row)
        data = row.pop("data")
        name = row["artifact_id"]
        _require(name in expected and name in metadata and name not in observed and row["id"] not in ids
                 and str(UUID(row["id"])) == row["id"], "Unexpected artifact identity")
        ref = expected[name].reference
        identity = [name, ref.revision_id, ref.attempt_id]
        _require(row["version_id"] == version_id and row["identity_key"] == _hash(identity)
                 and row["native_revision_id"] == ref.revision_id and row["native_attempt_id"] == ref.attempt_id
                 and row["sha256"] == ref.sha256 == sha256(data).hexdigest() and data == expected[name].data
                 and row["size_bytes"] == len(data) == metadata[name].size_bytes and metadata[name].reference == ref
                 and row["media_type"] == "application/octet-stream" and row["role"] == ",".join(metadata[name].roles),
                 "Stored association or bytes differ")
        observed[name] = row
        ids.add(row["id"])
    _require(len(observed) == len(metadata) == len(expected) == 114, "Missing association")
    parent, replay = observed[PARENT], observed[REPLAY]
    _require(parent["native_attempt_id"] != replay["native_attempt_id"]
             and parent["role"] == replay["role"] == "local_program"
             and parent["sha256"] == replay["sha256"] and parent["size_bytes"] == replay["size_bytes"] == 248,
             "Unexpected restored program pair")
    return dict(artifact_count=len(observed), artifacts_sha256=_hash(observed),
                replay_id=replay["id"], parent_id=parent["id"], replay_attempt_id=replay["native_attempt_id"],
                parent_attempt_id=parent["native_attempt_id"], replay_sha256=replay["sha256"],
                replay_bytes=replay["size_bytes"])


def _manifest(conn, packet, workspace_id):
    # Core selects read the actual stored bytes, bypassing the writer's ORM identity map.
    project = conn.execute(select(db.Project)).mappings().one()
    investigation = conn.execute(select(db.Investigation)).mappings().one()
    version = conn.execute(select(db.InvestigationVersion)).mappings().one()
    _require(project == dict(id=PROJECT_ID, owner="local", kind="engineering_recorded", contract_id=None,
                             data=dict(id=PROJECT_ID, name="Firmware STATUS", domains=["firmware"], description="")),
             "Recorded project differs")
    key = admission_key(workspace_id)
    _require(investigation["owner"] == "local" and investigation["project_id"] == version["project_id"] == PROJECT_ID
             and investigation["create_key"] == version["admission_key"] == key
             and investigation["id"] == version["investigation_id"] != version["id"]
             and all(str(UUID(row["id"])) == row["id"] for row in (investigation, version))
             and investigation["created_at"] == version["created_at"]
             and investigation["request_hash"] == version["content_hash"] == VERSION_SHA256
             and sha256(version["content"]).hexdigest() == VERSION_SHA256, "Recorded version differs")
    envelope = local.decode_local_status(version["content"])
    _require(version["manifest_hash"] == envelope.report_ref.sha256
             and version["revision_hash"] == envelope.project_revision_ref.sha256
             and version["revision_id"] == envelope.revision_id == REVISION
             and version["schema_version"] == envelope.schema_version and version["ordinal"] == 1
             and version["scope"] == "recorded_import" and version["execution_status"] == "not_run"
             and envelope.host_review_sha256 == sha256(packet.review).hexdigest() == REVIEW_SHA256,
             "Stored STATUS envelope differs")
    rows = conn.execute(select(db.InvestigationArtifact)).mappings()
    return dict(workspace_id=workspace_id, schema_version=SCHEMA, project_id=PROJECT_ID, revision_id=REVISION,
                admission_key=key, investigation_id=investigation["id"], version_id=version["id"],
                created_at=version["created_at"].isoformat(), version_sha256=version["content_hash"],
                review_sha256=REVIEW_SHA256, frame_sha256=FRAME_SHA256, execution_status=version["execution_status"],
                **_artifact_census(rows, packet, envelope, version["id"]))


def admit_workspace(engine, packet):
    workspace_id = _workspace_id()
    with db.session_factory(engine).begin() as session:
        conn = session.connection()
        _begin(conn, WRITER)
        if not _populated(conn):
            report = next(a.data for a in packet.artifacts if a.reference.artifact_id == "status.local-report")
            with local_status_review_lifetime(packet.review, reviewed_sha256=REVIEW_SHA256) as lease:
                create_engineering_project(session, EngineeringProjectSpec(
                    project_id=PROJECT_ID, name="Firmware STATUS", domains=("firmware",)))
                persist_investigation(session, local.LocalStatusReport.model_validate_json(report), packet.artifacts,
                                      authority=lease.review.authority, idempotency_key=admission_key(workspace_id),
                                      at=datetime.now(timezone.utc).replace(microsecond=0))
            _require(_populated(conn), "Missing admission")
        return _manifest(conn, packet, workspace_id)


def inspect_workspace(engine, packet):
    with engine.begin() as conn:
        _begin(conn, READER)
        _require(_populated(conn), "Missing admission")
        return _manifest(conn, packet, _workspace_id())


def inspect_empty(engine):
    with engine.begin() as conn:
        _begin(conn, READER)
        _require(not _populated(conn), "Expected empty workspace")
        return dict(workspace_id=_workspace_id(), empty=True, schema_version=SCHEMA, artifact_count=0)


def main():
    try:
        mode, = sys.argv[1:]
        _require(mode in ("admit", "inspect", "empty"), "Unknown workspace mode")
        engine = workspace_engine(WRITER if mode == "admit" else READER)
        try:
            if mode == "empty":
                result = inspect_empty(engine)
            else:
                result = (admit_workspace if mode == "admit" else inspect_workspace)(engine, load_packet())
        finally:
            engine.dispose()
    except Exception as error:
        # Never print a DSN, SQL parameters, packet contents or driver diagnostic.
        raise SystemExit(f"Daily workspace verification failed ({type(error).__name__})") from None
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
