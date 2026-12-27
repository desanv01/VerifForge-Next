"""Closed PostgreSQL 16 rehearsal profile. No SQL identifiers come from an archive."""

import hashlib
import json
import re
from collections.abc import Callable

Sql = Callable[[str], str]

REVISIONS = {
    "13": "13engineeringprojects",
    "14": "14u3repairjobs",
    "15": "15edarepairjobs",
}

# Includes the Alembic table. None of these schemas uses a sequence. Even a
# never-called, unowned sequence changes the pinned relation set and is refused.
_BASE = """
alembic_version contracts projects campaigns attempts run_events dispatches
findings replay_links evidence_exports experiments attempt_experiments
planner_states planner_feedback planner_rounds planner_intents planner_model_calls
planner_reservations planner_cleanup investigations investigation_versions
investigation_artifacts investigation_execution_links planner_runtime_slots
""".split()
_REPAIRS = ["repair_jobs", "repair_cases"]
TABLES = {
    "13": tuple(_BASE),
    "14": (*_BASE, *_REPAIRS),
    "15": (*_BASE, *_REPAIRS, "eda_repair_jobs"),
}

_BEGIN = """
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path = pg_catalog;
SET LOCAL timezone = 'UTC';
SET LOCAL datestyle = 'ISO, YMD';
SET LOCAL client_encoding = 'UTF8';
SET LOCAL bytea_output = 'hex';
SET LOCAL statement_timeout = '20s';
SET LOCAL lock_timeout = '2s';
SET LOCAL idle_in_transaction_session_timeout = '30s';
"""

# Use logical object names throughout. PostgreSQL generates FK trigger names
# with OID suffixes, so compare their constraint, function, mode and cardinality
# instead. Never select password verifiers, connection strings or raw settings.
_CATALOG = """
WITH relations AS (
    SELECT * FROM pg_class WHERE relnamespace = 'public'::regnamespace
), objects AS (
    SELECT jsonb_build_array('namespace', nspname, pg_get_userbyid(nspowner), nspacl) AS item
      FROM pg_namespace WHERE nspname NOT IN ('pg_catalog','information_schema','pg_toast')
      AND nspname !~ '^pg_(toast_)?temp_[0-9]+$'
    UNION ALL
    SELECT jsonb_build_array('extension', extname, extversion, extnamespace::regnamespace,
        pg_get_userbyid(extowner), extrelocatable) FROM pg_extension
    UNION ALL
    SELECT jsonb_build_array('relation', relname, relkind, relpersistence, relrowsecurity,
        relforcerowsecurity, relispartition, relreplident, reloptions, pg_get_userbyid(relowner),
        relacl, reltablespace, relam, relhasrules) FROM relations
    UNION ALL
    SELECT jsonb_build_array('column', r.relname, a.attnum, a.attname,
        format_type(a.atttypid,a.atttypmod), a.attnotnull, a.attisdropped, a.attidentity,
        a.attgenerated, a.attcollation::regcollation, a.attacl, a.attoptions,
        pg_get_expr(d.adbin,d.adrelid))
      FROM relations r JOIN pg_attribute a ON a.attrelid=r.oid
      LEFT JOIN pg_attrdef d ON d.adrelid=r.oid AND d.adnum=a.attnum WHERE a.attnum>0
    UNION ALL
    SELECT jsonb_build_array('type', typname, typtype, typcategory, typacl, pg_get_userbyid(typowner))
      FROM pg_type WHERE typnamespace='public'::regnamespace
    UNION ALL
    SELECT jsonb_build_array('constraint', conrelid::regclass, conname, contype, convalidated,
        condeferrable, condeferred, pg_get_constraintdef(oid))
      FROM pg_constraint WHERE connamespace='public'::regnamespace
    UNION ALL
    SELECT jsonb_build_array('index', pg_get_indexdef(indexrelid), indisvalid, indisready,
        indislive, indisprimary, indisunique, indisreplident, indisclustered)
      FROM pg_index WHERE indrelid IN (SELECT oid FROM relations)
    UNION ALL
    SELECT jsonb_build_array('trigger', t.tgrelid::regclass, t.tgenabled, t.tgisinternal,
        t.tgtype, t.tgfoid::regprocedure, t.tgdeferrable, t.tginitdeferred,
        c.conrelid::regclass, c.conname, CASE WHEN NOT t.tgisinternal THEN pg_get_triggerdef(t.oid) END)
      FROM pg_trigger t LEFT JOIN pg_constraint c ON t.tgconstraint=c.oid
      WHERE t.tgrelid IN (SELECT oid FROM relations)
    UNION ALL
    SELECT jsonb_build_array('function', pg_get_functiondef(oid), pg_get_userbyid(proowner), proacl)
      FROM pg_proc WHERE pronamespace='public'::regnamespace
    UNION ALL
    SELECT jsonb_build_array('unexpected', (SELECT count(*) FROM pg_event_trigger),
        (SELECT count(*) FROM pg_policy), (SELECT count(*) FROM pg_foreign_server),
        (SELECT count(*) FROM pg_publication), (SELECT count(*) FROM pg_subscription),
        (SELECT count(*) FROM pg_operator WHERE oprnamespace='public'::regnamespace),
        (SELECT count(*) FROM pg_collation WHERE collnamespace='public'::regnamespace),
        (SELECT count(*) FROM pg_largeobject_metadata), (SELECT count(*) FROM pg_sequence),
        (SELECT count(*) FROM pg_default_acl), (SELECT count(*) FROM pg_prepared_xacts),
        (SELECT count(*) FROM pg_replication_slots),
        (SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')))
), access AS (
    SELECT jsonb_build_array('role', rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb,
        rolcanlogin, rolreplication, rolconnlimit, rolvaliduntil, rolbypassrls) AS item FROM pg_roles
    UNION ALL
    SELECT jsonb_build_array('membership', pg_get_userbyid(roleid), pg_get_userbyid(member),
        pg_get_userbyid(grantor), admin_option, inherit_option, set_option) FROM pg_auth_members
    UNION ALL
    SELECT jsonb_build_array('settings', pg_get_userbyid(setrole), d.datname,
        encode(sha256(convert_to(setconfig::text,'UTF8')),'hex'))
      FROM pg_db_role_setting LEFT JOIN pg_database d ON d.oid=setdatabase
    UNION ALL
    SELECT jsonb_build_array('database', datname, pg_get_userbyid(datdba), datacl, datallowconn,
        datistemplate, datconnlimit, pg_encoding_to_char(encoding), datcollate, datctype,
        datlocprovider, daticulocale, datcollversion) FROM pg_database
)
SELECT json_build_object(
    'schema', (SELECT jsonb_agg(item ORDER BY item::text COLLATE "C") FROM objects),
    'roles', (SELECT jsonb_agg(item ORDER BY item::text COLLATE "C") FROM access),
    'database', (SELECT json_build_object('name', datname, 'oid', oid,
        'cluster', (pg_control_system()).system_identifier::text,
        'server', current_setting('server_version_num'), 'encoding', pg_encoding_to_char(encoding),
        'collation', datcollate, 'ctype', datctype) FROM pg_database WHERE datname=current_database())
)
"""

CATALOG_QUERY = _BEGIN + _CATALOG + ";\nCOMMIT;\n"


def fingerprint(value: object) -> str:
    # Reviewed definitions are arrays of arrays of scalars. Use PostgreSQL's
    # jsonb array spacing for the in-transaction recheck before reading rows.
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode("utf8")).hexdigest()


def inspect_catalog(sql: Sql) -> dict:
    """Observe definitions without reading any application relation."""
    return json.loads(sql(CATALOG_QUERY))


# Trusted empty databases created independently from migrations/versions.
# Changing a grant or migration requires a new reviewed reference profile.
SCHEMA_PINS = {
    "13": "9817814fdb2e0472099f3e025862703401edc6a79c2921494599003f1458dfc3",
    "14": "60f521695f24c26670499c787579576c86d2bcaa6f8a6070ffbd97b65dc68ad3",
    "15": "df44a5118c6ef2a1770f7d8a5c7e3fc96eb620c98599a561ce823239ccc036a2",
}
ROLE_PIN = "4c9c82c2617fe79f1cd8e2b26eb91f2b74bee0c32d4a6dbf9a0d616d4d3a7391"

_KEYS = {
    "alembic_version": "version_num",
    "dispatches": "attempt_id",
    "replay_links": "campaign_id",
    "attempt_experiments": "attempt_id",
    "planner_states": "campaign_id",
    "planner_feedback": "attempt_id",
    "planner_model_calls": "round_id",
    "planner_cleanup": "round_id",
    "planner_runtime_slots": "resource",
}
_PIN = re.compile("[0-9a-f]{64}")
_MAX_ROWS = 1024


class EvidenceMismatch(ValueError):
    """Observed catalog or history differs from the admitted witness."""


def require_match(condition, message):
    if not condition:
        raise EvidenceMismatch(message)


_require = require_match


def _database(db):
    _require(isinstance(db, dict) and set(db) == {
        "name", "cluster", "server", "encoding", "collation", "ctype", "oid",
    } and db["name"] == "veriforge" and db["encoding"] == "UTF8"
        and db["collation"] == db["ctype"] == "C"
        and type(db["oid"]) is str and re.fullmatch("[1-9][0-9]{0,9}", db["oid"])
        and isinstance(db["cluster"], str) and re.fullmatch("[1-9][0-9]{0,19}", db["cluster"])
        and isinstance(db["server"], str) and re.fullmatch("16[0-9]{4}", db["server"]),
        "Unexpected PostgreSQL database identity")


def _identify(observed):
    _database(observed["database"])
    role_pin = fingerprint(observed["roles"])
    _require(role_pin == ROLE_PIN, "Unrecognized ownership or privileges")
    schema_pin = fingerprint(observed["schema"])
    matches = [revision for revision, pin in SCHEMA_PINS.items() if pin == schema_pin]
    _require(len(matches) == 1, "Unrecognized PostgreSQL catalog")
    return matches[0]


# Only fresh C may have the alternative deparse of the 13 literal enum checks.
# Revoking the upgrade role materializes the 27 implicit owner-only ACLs.
# This alternative exact catalog is admissible only on migrated B.
MIGRATED_15 = "228e24c8298fc01e34ef04125b2ba6303b07083b0b1a427da55bc7ad7cfe4812"
RESTORED_15 = "a7a00453d5f4e40890bc1cc946433ca8179de1c77099f2716b062e57db1758ef"


def predicate(revision, database, *, restored=False, migrated=False):
    _database(database)
    return f"""
        encode(sha256(convert_to((doc->'schema')::text,'UTF8')),'hex') = '{RESTORED_15 if restored else MIGRATED_15 if migrated else SCHEMA_PINS[revision]}'
        AND encode(sha256(convert_to((doc->'roles')::text,'UTF8')),'hex') = '{ROLE_PIN}'
        AND (doc->'database')::jsonb = '{json.dumps(database)}'::jsonb
        AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE backend_type='client backend'
                        AND pid<>pg_backend_pid())
    """


def _query(revision, observed, *, restored=False, migrated=False):
    # Only verified fixed table names are admitted. Recheck both pins and the
    # cluster on the actual repeatable-read session. ON_ERROR_STOP halts psql
    # before touching application tables if the two observations differ.
    checks = f"""
    SELECT 1 / CASE WHEN
        {predicate(revision, observed["database"], restored=restored, migrated=migrated)}
        THEN 1 ELSE 0 END FROM ({_CATALOG}) AS observed(doc);
    """
    parts = []
    for name in TABLES[revision]:
        key = _KEYS.get(name, "id")
        # A bounded rehearsal, never a prefix comparison. Hash binary composite
        # fields in PostgreSQL so no model text or raw blobs leave the server.
        parts.append(f"""
            SELECT '{name}' AS name, coalesce(json_agg(
                json_build_object('key', k, 'sha256', h) ORDER BY k COLLATE "C"),'[]') AS records
            FROM (SELECT t.{key} AS k, encode(sha256(record_send(t)),'hex') AS h
                  FROM public.{name} t LIMIT {_MAX_ROWS + 1}) AS bounded
        """)
    rows = " UNION ALL ".join(parts)
    return _BEGIN + checks + f"SELECT json_object_agg(name, records) FROM ({rows}) AS history;\nCOMMIT;\n"


def summarize(records):
    _require(type(records) is list and len(records) <= _MAX_ROWS, "Unsupported table size")
    hashes = []
    previous = None
    for row in records:
        _require(type(row) is dict and set(row) == {"key", "sha256"}
                 and type(row["key"]) is str and 0 < len(row["key"]) <= 128
                 and (previous is None or previous < row["key"])
                 and type(row["sha256"]) is str and _PIN.fullmatch(row["sha256"]),
                 "Missing, duplicate or unordered record identity")
        hashes.append(row["sha256"])
        previous = row["key"]
    pin = hashlib.sha256("".join(sorted(hashes)).encode("ascii")).hexdigest()
    return {"rows": len(records), "sha256": pin, "records": records}


def check(snapshot: dict) -> None:
    """Revalidate a stored observation before diffing or displaying it."""
    _require(type(snapshot) is dict and set(snapshot) == {
        "revision", "database", "roles_sha256", "schema_sha256", "sequences", "tables",
    }, "Incomplete census")
    _database(snapshot["database"])
    revision = snapshot["revision"]
    _require(type(revision) is str and revision in REVISIONS
             and snapshot["schema_sha256"] == SCHEMA_PINS[revision]
             and snapshot["roles_sha256"] == ROLE_PIN
             and _PIN.fullmatch(ROLE_PIN) and _PIN.fullmatch(SCHEMA_PINS[revision])
             and snapshot["sequences"] == [], "Unsupported schema or privileges")
    tables = snapshot["tables"]
    _require(type(tables) is dict and set(tables) == set(TABLES[revision]), "Wrong table inventory")
    for name, table in tables.items():
        _require(type(table) is dict and type(table.get("rows")) is int
                 and table == summarize(table.get("records")), f"Incomplete table witness in {name}")
    keys = [r["key"] for r in tables["alembic_version"]["records"]]
    _require(keys == [REVISIONS[revision]], "Migration version differs from catalog")


def census(sql: Sql, *, restored=False, migrated=False) -> dict:
    """Read a bounded history with the trusted catalog and role profile."""
    observed = inspect_catalog(sql)
    if restored or migrated:
        _require(not (restored and migrated), "Ambiguous catalog")
        _database(observed["database"])
        _require(fingerprint(observed["schema"]) == (RESTORED_15 if restored else MIGRATED_15)
                 and fingerprint(observed["roles"]) == ROLE_PIN, "Unexpected logical restore catalog")
        revision = "15"
    else:
        revision = _identify(observed)
    passed, _, serialized = sql(_query(revision, observed, restored=restored, migrated=migrated)).strip().partition("\n")
    _require(passed.strip() == "1", "Catalog or session changed")
    tables = json.loads(serialized)
    snapshot = {
        "revision": revision,
        "database": observed["database"],
        "schema_sha256": SCHEMA_PINS[revision],
        "roles_sha256": fingerprint(observed["roles"]),
        "sequences": [],
        "tables": {name: summarize(records) for name, records in tables.items()},
    }
    check(snapshot)
    return snapshot
