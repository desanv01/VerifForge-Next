"""Revision 7 structural contract for offline evidence and synthetic rehearsal.

Derived from c67f9c9f19e5, 6bf022evidence and 7bf054adapter. No current ORM
metadata, server connection, archive reader or migration entry point is used.
"""

import re
from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

REVISION = "7bf054adapter"


@dataclass(frozen=True)
class _Column:
    name: str
    kind: str | int  # An integer denotes a VARCHAR width.
    nullable: bool = False
    default: str | None = None

    def sql_type(self, postgres: bool) -> str:
        if isinstance(self.kind, int):
            return f"character varying({self.kind})" if postgres else f"VARCHAR({self.kind})"
        if postgres:
            return self.kind
        return "DATETIME" if self.kind == "timestamp with time zone" else self.kind.upper()


@dataclass(frozen=True)
class _Table:
    columns: tuple[_Column, ...]
    primary: str = "id"
    foreign: tuple[tuple[str, str], ...] = ()  # Single columns referencing id.
    unique: tuple[str, ...] = ()
    index: str | None = None  # Only non-unique campaign_id indexes exist.


_TIME = "timestamp with time zone"
_SCHEMA = {
    "contracts": _Table((
        _Column("id", 128), _Column("data", "json"), _Column("identity", "json"),
    )),
    "projects": _Table((
        _Column("id", 128), _Column("owner", 128), _Column("data", "json"),
        _Column("contract_id", 128),
    ), foreign=(("contract_id", "contracts"),)),
    "campaigns": _Table((
        _Column("id", 36), _Column("owner", 128), _Column("project_id", 128),
        _Column("contract_id", 128), _Column("create_key", 128), _Column("request_hash", 64),
        _Column("plan", "json"), _Column("identity", "json"), _Column("execution_status", 32),
        _Column("verdict", 32, nullable=True), _Column("version", "integer"),
        _Column("event_sequence", "integer"), _Column("created_at", _TIME),
        _Column("updated_at", _TIME), _Column("adapter_id", 128, default="'rtl.fifo.v1'"),
    ), foreign=(("contract_id", "contracts"), ("project_id", "projects")),
        unique=("owner", "create_key")),
    "attempts": _Table((
        _Column("id", 36), _Column("campaign_id", 36), _Column("lease", 36),
        _Column("execution_status", 32), _Column("verdict", 32, nullable=True),
        _Column("result", "json", nullable=True), _Column("heartbeat_at", _TIME, nullable=True),
        _Column("created_at", _TIME), _Column("finished_at", _TIME, nullable=True),
    ), foreign=(("campaign_id", "campaigns"),), index="ix_attempts_campaign_id"),
    "run_events": _Table((
        _Column("id", 36), _Column("campaign_id", 36), _Column("sequence", "integer"),
        _Column("kind", 64), _Column("payload", "json"), _Column("created_at", _TIME),
    ), foreign=(("campaign_id", "campaigns"),), unique=("campaign_id", "sequence"),
        index="ix_run_events_campaign_id"),
    "dispatches": _Table((
        _Column("attempt_id", 36), _Column("sent_at", _TIME, nullable=True),
        _Column("error", 256, nullable=True),
    ), primary="attempt_id", foreign=(("attempt_id", "attempts"),)),
    "findings": _Table((
        _Column("id", 36), _Column("campaign_id", 36), _Column("attempt_id", 36),
        _Column("data", "json"),
    ), foreign=(("attempt_id", "attempts"), ("campaign_id", "campaigns")),
        unique=("attempt_id",), index="ix_findings_campaign_id"),
    "replay_links": _Table((
        _Column("campaign_id", 36), _Column("source_attempt_id", 36),
        _Column("owner", 128), _Column("request_key", 128),
    ), primary="campaign_id", foreign=(("campaign_id", "campaigns"),
                                      ("source_attempt_id", "attempts")),
        unique=("owner", "request_key")),
    "evidence_exports": _Table((
        _Column("id", 36), _Column("owner", 128), _Column("attempt_id", 36),
        _Column("request_key", 128), _Column("status", 32), _Column("lease", 36),
        _Column("sent_at", _TIME, nullable=True), _Column("started_at", _TIME, nullable=True),
        _Column("finished_at", _TIME, nullable=True), _Column("sha256", 64, nullable=True),
        _Column("size_bytes", "integer", nullable=True), _Column("error_type", 128, nullable=True),
    ), foreign=(("attempt_id", "attempts"),), unique=("owner", "request_key")),
    "alembic_version": _Table((_Column("version_num", 32),), primary="version_num"),
}
TABLES = tuple(name for name in _SCHEMA if name != "alembic_version")


def expected_postgres() -> dict:
    """Fresh canonical public-schema projection. This is a specification only.

    Preserve all marker rows, physical column order and key order. Sort foreign
    keys by local column. PK and UNIQUE include their implicit indexes. All keys
    are validated, immediate and use default actions, all indexes ordinary,
    valid, ascending btrees. Any deviation or unrepresented object must appear
    in unexpected. Evidence producers must reject duplicate mapping keys.
    """
    tables = {}
    for name, table in _SCHEMA.items():
        tables[name] = {
            "columns": [
                {"name": c.name, "type": c.sql_type(True), "nullable": c.nullable,
                 "default": c.default + "::character varying" if c.default else None}
                for c in table.columns
            ],
            "primary_key": [table.primary],
            "foreign_keys": [
                {"column": column, "table": target, "target": "id"}
                for column, target in table.foreign
            ],
            "unique": [list(table.unique)] if table.unique else [],
            "indexes": [
                {"name": table.index, "columns": ["campaign_id"], "unique": False}
            ] if table.index else [],
        }
    return {"revisions": [REVISION], "tables": tables, "sequences": [], "unexpected": []}


def _matches(value: object, expected: object) -> bool:
    # Plain JSON containers and scalar types only. In particular, 0 != false here.
    if type(value) is not type(expected):
        return False
    if isinstance(expected, dict) and isinstance(value, dict):
        return (len(value) == len(expected) and all(type(k) is str for k in value)
                and all(k in value and _matches(value[k], v) for k, v in expected.items()))
    if isinstance(expected, list) and isinstance(value, list):
        return len(value) == len(expected) and all(_matches(a, b) for a, b in zip(value, expected))
    return value == expected


def guard_postgres(evidence: object) -> None:
    """Check a supplied projection only. No extraction or source authentication."""
    if not _matches(evidence, expected_postgres()):
        raise ValueError("PostgreSQL projection differs from revision 7")


def check_rendered_schema(sql: str) -> str:
    """Match the fixed PostgreSQL dialect output, never user SQL or a live catalog.

    Alembic owns the marker separately. The first two revisions create the
    application tables, then revision 7 adds the one adapter column.
    """
    expected = []
    for name in TABLES:
        table = _SCHEMA[name]
        parts = []
        for col in table.columns:
            if col.name == "adapter_id":
                continue
            kind = col.sql_type(True).replace("character varying", "varchar").upper()
            parts.append(f"{col.name} {kind}" + ("" if col.nullable else " NOT NULL"))
        parts.append(f"PRIMARY KEY ({table.primary})")
        keys = [f"FOREIGN KEY({local}) REFERENCES {target} (id)"
                for local, target in table.foreign]
        if table.unique:
            # The second migration declares UNIQUE before its foreign keys.
            position = 0 if name in ("replay_links", "evidence_exports") else len(keys)
            keys.insert(position, f"UNIQUE ({', '.join(table.unique)})")
        expected.append(f"CREATE TABLE {name} ( {', '.join(parts + keys)} );")
        if table.index:
            expected.append(f"CREATE INDEX {table.index} ON {name} (campaign_id);")
    adapter = _SCHEMA["campaigns"].columns[-1]
    expected.append(f"ALTER TABLE campaigns ADD COLUMN {adapter.name} "
                    f"VARCHAR({adapter.kind}) DEFAULT {adapter.default} NOT NULL;")
    normalized = " ".join(sql.split())
    if normalized != " ".join(expected):
        raise ValueError("Rendered PostgreSQL revision 7 DDL differs")
    return sha256(normalized.encode("utf8")).hexdigest()


def _check_table(connection: Connection, name: str, table: _Table) -> None:
    # The SQLite inspector can infer type affinity and omit expression indexes.
    # Retain raw declared types, hidden flags, index origin and every key part.
    query = connection.exec_driver_sql
    columns = query(
        'SELECT name, type, "notnull", dflt_value, pk, hidden '
        'FROM pragma_table_xinfo(?) ORDER BY cid', (name,)
    ).all()
    if columns != [(c.name, c.sql_type(False), int(not c.nullable), c.default,
                    int(c.name == table.primary), 0) for c in table.columns]:
        raise ValueError(f"Revision 7 column or primary key mismatch in {name}")

    foreign = query(
        'SELECT "from", "table", "to", seq, on_update, on_delete, "match" '
        'FROM pragma_foreign_key_list(?) ORDER BY "from"', (name,)
    ).all()
    if foreign != [(column, target, "id", 0, "NO ACTION", "NO ACTION", "NONE")
                   for column, target in table.foreign]:
        raise ValueError(f"Revision 7 foreign key mismatch in {name}")

    indexes = query(
        "SELECT i.origin, CASE WHEN i.origin = 'c' THEN i.name END, "
        'i."unique", i.partial, x.seqno, x.name, x."desc", x.coll '
        'FROM pragma_index_list(?) i JOIN pragma_index_xinfo(i.name) x ON x."key" = 1 '
        'ORDER BY i.origin, i.name, x.seqno', (name,)
    ).all()
    expected = [("pk", None, 1, 0, 0, table.primary, 0, "BINARY")]
    if table.index:
        expected.insert(0, ("c", table.index, 0, 0, 0, "campaign_id", 0, "BINARY"))
    expected.extend(("u", None, 1, 0, i, key, 0, "BINARY") for i, key in enumerate(table.unique))
    if indexes != expected:
        raise ValueError(f"Revision 7 index or unique constraint mismatch in {name}")


# SQLite omits clauses such as FK deferral from the PRAGMA projections.
_EXTRA_CLAUSE = re.compile(
    r"\b(check|collate|conflict|deferrable|initially|match|strict|virtual|without)\b", re.I
)


def guard_sqlite(connection: Connection) -> None:
    """Reflect only the caller's synthetic in-memory SQLite rehearsal."""
    if (not isinstance(connection, Connection) or connection.dialect.name != "sqlite"
            or connection.engine.url.database not in (None, "", ":memory:")
            or connection.closed or connection.invalidated):
        raise ValueError("Expected an open in-memory SQLite connection")
    try:
        query = connection.exec_driver_sql
        if (any(name not in ("main", "temp") or path for _, name, path in query("PRAGMA database_list"))
                or query("SELECT 1 FROM temp.sqlite_schema LIMIT 1").first()):
            raise ValueError("Unexpected SQLite database or object")
        for kind, ddl in query("SELECT type, sql FROM main.sqlite_schema"):
            if kind not in ("table", "index") or (ddl and _EXTRA_CLAUSE.search(ddl)):
                raise ValueError("Unexpected SQLite object or clause")
        inspector = inspect(connection)
        if sorted(inspector.get_table_names(sqlite_include_internal=True)) != sorted(_SCHEMA):
            raise ValueError("Expected exactly the revision 7 tables")
        for name, table in _SCHEMA.items():
            _check_table(connection, name, table)
        if query("SELECT version_num FROM main.alembic_version LIMIT 2").scalars().all() != [REVISION]:
            raise ValueError("Expected exactly one revision 7 marker")
    except SQLAlchemyError as exc:
        raise ValueError("Could not reflect the revision 7 rehearsal") from exc
