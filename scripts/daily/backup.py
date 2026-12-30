"""Registered daily snapshots and verification on a separately owned, fresh cluster."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil

from .recordings import enrolled, fifo, verify_profile
from .support import HOME, digest, docker, files, local_path, read, require, save


_CONNECTION = ("--no-password", "--host=/socket", "--port=5432", "--username=postgres",
               "--dbname=veriforge", "--no-owner", "--no-acl")
_TABLES = """alembic_version projects investigations investigation_versions investigation_artifacts
investigation_execution_links contracts campaigns attempts experiments attempt_experiments dispatches
run_events findings replay_links evidence_exports planner_states planner_feedback planner_rounds
planner_intents planner_model_calls planner_reservations planner_cleanup planner_runtime_slots
repair_jobs repair_cases eda_repair_jobs""".split()

# Only fixed schema-15 names are interpolated. No table, command or SQL comes
# from the archive manifest. Digest ordered row hashes to retain multiplicity.
_GUIDED_TABLES = """guided_investigations guided_calls guided_proposals guided_runs
guided_feedback guided_events guided_slot""".split()
_FIRMWARE_TABLES = """firmware_slot firmware_jobs firmware_cases firmware_events firmware_versions
firmware_artifacts firmware_reviews""".split()
_RISCV_TABLES = """riscv_slot riscv_jobs riscv_cases riscv_events riscv_versions riscv_artifacts""".split()


def _rows(tables):
    return " UNION ALL ".join(f"""
    SELECT '{table}' AS name, count(*) AS n,
           encode(sha256(convert_to(coalesce(string_agg(h, '' ORDER BY h), ''),'UTF8')),'hex') AS pin
    FROM (SELECT encode(sha256(convert_to(to_jsonb(r)::text,'UTF8')),'hex') AS h FROM public.{table} r) s
""" for table in tables)


_ROWS = _rows(_TABLES)

# Compare logical definitions, independent of physical relation OIDs, heap order
# and cluster-local ACLs. The new cluster gets its own grants after restoration.
_CENSUS = """
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL timezone='UTC';
SET LOCAL search_path=pg_catalog;
SET LOCAL bytea_output='hex';
SET LOCAL statement_timeout='10s';
WITH relations AS (
    SELECT oid, relname, relkind, relowner FROM pg_class WHERE relnamespace='public'::regnamespace
), definitions AS (
    SELECT jsonb_build_array('relation',relname,relkind,pg_get_userbyid(relowner)) AS item FROM relations
    UNION ALL
    SELECT jsonb_build_array('column',r.relname,a.attname,format_type(a.atttypid,a.atttypmod),
                             a.attnotnull,pg_get_expr(d.adbin,d.adrelid))
      FROM relations r JOIN pg_attribute a ON a.attrelid=r.oid
      LEFT JOIN pg_attrdef d ON d.adrelid=r.oid AND d.adnum=a.attnum
      WHERE r.relkind='r' AND a.attnum>0 AND NOT a.attisdropped
    UNION ALL
    SELECT jsonb_build_array('constraint',r.relname,c.conname,c.convalidated,pg_get_constraintdef(c.oid))
      FROM relations r JOIN pg_constraint c ON c.conrelid=r.oid
    UNION ALL
    SELECT jsonb_build_array('index',pg_get_indexdef(oid)) FROM relations WHERE relkind='i'
    UNION ALL
    SELECT jsonb_build_array('trigger',t.tgenabled,pg_get_triggerdef(t.oid))
      FROM relations r JOIN pg_trigger t ON t.tgrelid=r.oid WHERE NOT t.tgisinternal
    UNION ALL
    SELECT jsonb_build_array('function',pg_get_functiondef(oid)) FROM pg_proc
      WHERE pronamespace='public'::regnamespace
), contents AS (""" + _ROWS + """)
SELECT jsonb_build_object(
    'schema_sha256', (SELECT encode(sha256(convert_to(jsonb_agg(item ORDER BY item)::text,'UTF8')),'hex')
                      FROM definitions),
    'definitions', (SELECT jsonb_agg(item ORDER BY item) FROM definitions),
    'tables', (SELECT jsonb_object_agg(name,jsonb_build_object('rows',n,'sha256',pin)) FROM contents),
    'sealed', (SELECT NOT rolcanlogin FROM pg_roles WHERE rolname='vf_writer')
        AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE usename='vf_writer')
        AND NOT EXISTS (SELECT FROM pg_constraint WHERE connamespace='public'::regnamespace AND NOT convalidated)
        AND NOT EXISTS (SELECT FROM pg_trigger t JOIN relations r ON t.tgrelid=r.oid WHERE t.tgenabled='D')
);
COMMIT;
"""


_ENUM_VALUE = r"\('[a-z_]+'::character varying\)::text"
_ENUM_ARRAY = re.compile(r" = ANY \(ARRAY\[(" + _ENUM_VALUE + r"(?:, " + _ENUM_VALUE + r")*)\]\)")


def _canonical_check(expression):
    # PG16 may deparse a restored varchar[]::text[] check as element-wise
    # text coercions. Only this literal-only ANY form is interchangeable.
    def normalize(match):
        items = [v[1:-7] for v in match[1].split(", ")]  # strip '(' and ')::text'
        return " = ANY ((ARRAY[" + ", ".join(items) + "])::text[])"
    return _ENUM_ARRAY.sub(normalize, expression)


def _canonical_recovery_index(definition):
    # PG16 pg_dump expands this one varchar[] cast to four element casts.
    # Pin the complete definition, including uniqueness, keys and literal order.
    prefix = ("CREATE UNIQUE INDEX recovery_one_publication ON public.run_events "
              "USING btree (campaign_id, kind) WHERE ((kind)::text = ANY (")
    values = ("fifo.published", "attempt.interrupted", "fifo.admitted", "fifo.export.requested")
    literals = [f"'{value}'::character varying" for value in values]
    elements = ", ".join(f"({literal})::text" for literal in literals)
    if definition == prefix + "ARRAY[" + elements + "]))":
        return prefix + "(ARRAY[" + ", ".join(literals) + "])::text[]))"
    return definition


def _census(ws, *, fifo_studies=False):
    sql = _CENSUS
    tables = _TABLES
    if fifo_studies:
        sql = sql.replace("NOT rolcanlogin FROM pg_roles WHERE rolname='vf_writer'",
                          "count(*)=2 AND NOT bool_or(rolcanlogin) FROM pg_roles WHERE rolname IN ('vf_api','vf_worker')")
        sql = sql.replace("usename='vf_writer'", "usename IN ('vf_api','vf_worker')")
        if getattr(getattr(ws, "profile", None), "slug", None) == "guided":
            tables = _TABLES + _GUIDED_TABLES
            sql = (sql.replace(_ROWS, _rows(tables))
                   .replace("count(*)=2 AND NOT bool_or", "count(*)=3 AND NOT bool_or")
                   .replace("('vf_api','vf_worker')", "('vf_api','vf_worker','vf_guided')"))
            sql = sql.replace("'sealed',", """'sealed',
                (SELECT count(*)=34 FROM pg_class WHERE relnamespace='public'::regnamespace
                    AND relkind IN ('r','p','f')) AND""")
        family = getattr(getattr(ws, "profile", None), "slug", None)
        if family in ("riscv", "firmware", "recovery", "vivado"):
            tables = _TABLES + {"riscv": _RISCV_TABLES, "firmware": _FIRMWARE_TABLES,
                                "recovery": ["recovery_cases", "recovery_events"],
                                "vivado": ["vivado_studies", "vivado_grants", "vivado_attempts",
                                           "vivado_events", "vivado_requests", "vivado_decisions",
                                           "vivado_files"]}[family]
            sql = sql.replace(_ROWS, _rows(tables)).replace("'sealed',", f"""'sealed',
                (SELECT count(*)={len(tables)} FROM pg_class WHERE relnamespace='public'::regnamespace
                    AND relkind IN ('r','p','f')) AND""")
    census = json.loads(ws.sql(sql))
    definitions = census.pop("definitions")
    # Require an exact round trip before normalizing the narrow PG16 rendering.
    def fingerprint():
        return digest(json.dumps(definitions, ensure_ascii=False).encode())
    require(fingerprint() == census["schema_sha256"], "Unexpected schema encoding.")
    for item in definitions:
        if item[0] == "constraint" and item[4].startswith("CHECK ("):
            item[4] = _canonical_check(item[4])
        elif fifo_studies and family == "recovery" and item[0] == "index":
            item[1] = _canonical_recovery_index(item[1])
    census["schema_sha256"] = fingerprint()
    require(census["sealed"] is True and set(census["tables"]) == set(tables),
            "Unsettled writer or invalid schema. Check workspace recovery.")
    return census


def _storage(root, empty, fifo_sha256=None):
    for folder in (root / "packet", root / "artifacts"):
        require(local_path(folder) == folder and folder.is_dir(), "Missing or linked backup storage.")
    verify_profile(root / "packet", empty, fifo_sha256)
    return {"packet": files(root / "packet"), "artifacts": files(root / "artifacts")}


def _registry(path):
    folder = HOME / "BackupRegistry"
    require(local_path(folder) == folder, "Unexpected backup registry location.")
    return folder / (path.name + ".json")


def _verified_dump(path, manifest):
    dump = path / "database.dump"
    require(local_path(dump) == dump and dump.is_file() and dump.stat().st_nlink == 1
            and dump.stat().st_size == manifest["dump_bytes"],
            "Backup file missing or truncated.")
    raw = dump.read_bytes()
    require(raw.startswith(b"PGDMP") and digest(raw) == manifest["dump_sha256"], "Backup digest mismatch.")
    return raw


def load_backup(path):
    """Only a backup recorded independently on this installation may reach pg_restore."""
    path = local_path(path)
    require(path.parent == HOME / "Backups" and re.fullmatch("[0-9a-f]{32}", path.name)
            and path.is_dir(), "Select a registered local backup.")
    pointer = read(_registry(path))
    header = path / "manifest.json"
    require({p.name for p in path.iterdir()} == {"packet", "artifacts", "database.dump", "manifest.json"}
            and local_path(header) == header and header.is_file() and header.stat().st_nlink == 1
            and header.stat().st_size <= 1_048_576,
            "Invalid backup manifest.")
    raw = header.read_bytes()
    require(Path(pointer["path"]) == path and pointer["sha256"] == digest(raw),
            "Unregistered or modified backup.")
    manifest = fifo.decode(raw)
    pin = enrolled(manifest)
    expected = {"format", "snapshot", "created_at", "dump_bytes", "dump_sha256", "packet", "artifacts",
                "id", "data_id", "cluster", "oid", "release", "baseline", "empty", "census"}
    if pin:
        expected.add("fifo")
    require(set(manifest) == expected and manifest["snapshot"] == path.name
            and manifest["format"] == ("veriforge.daily.v2" if pin else "veriforge.daily.v1")
            and pointer.get("fifo_sha256") == pin,
            "Unsupported backup format or identity.")
    _verified_dump(path, manifest)
    require(_storage(path, manifest["empty"], pin) == {k: manifest[k] for k in ("packet", "artifacts")},
            "Backup evidence changed.")
    return manifest


def _reader(ws, baseline):
    observed = ws.client("empty" if ws.state["empty"] else "inspect")
    require(observed == baseline, "Independent reader found a different investigation or evidence.")


def backup(ws):
    """Run under the launcher's exclusive workspace lock. Do not archive session files."""
    ws.verify_install()
    server = ws.ensure_db()
    state = ws.state
    _reader(ws, state["baseline"])
    pin = enrolled(state)
    storage = _storage(ws.root, state["empty"], pin)
    before = _census(ws)
    path = HOME / "Backups" / secrets.token_hex(16)
    require(local_path(path) == path and not _registry(path).exists(), "Unexpected backup location.")
    path.mkdir(parents=True, exist_ok=False)
    raw = docker("exec", "--user", "70:70", server, "pg_dump", *_CONNECTION,
                 "--format=custom", "--schema=public", "--no-security-labels", "--no-comments",
                 step="Create private daily snapshot", limit=120)
    require(raw.startswith(b"PGDMP"), "Invalid PostgreSQL archive.")
    with (path / "database.dump").open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    for name in storage:
        shutil.copytree(ws.root / name, path / name, symlinks=True)
    require(_storage(path, state["empty"], pin) == storage == _storage(ws.root, state["empty"], pin)
            and ws.ensure_db() == server and _census(ws) == before, "Workspace changed during backup.")
    manifest = {key: state[key] for key in ("id", "data_id", "cluster", "oid", "release", "baseline", "empty")}
    if pin:
        manifest["fifo"] = state["fifo"]
    manifest.update(storage, format="veriforge.daily.v2" if pin else "veriforge.daily.v1", snapshot=path.name, census=before,
                    created_at=datetime.now(timezone.utc).isoformat(), dump_bytes=len(raw), dump_sha256=digest(raw))
    _verified_dump(path, manifest)
    header = path / "manifest.json"
    save(header, manifest)
    encoded = header.read_bytes()
    require(json.loads(encoded) == manifest, "Backup manifest write failed.")
    pointer = {"path": str(path), "sha256": digest(encoded)}
    if pin:
        pointer["fifo_sha256"] = pin
    save(_registry(path), pointer)
    require(load_backup(path) == manifest, "Backup recheck failed.")
    return path


def _clone(ws, path, manifest):
    require(load_backup(path) == manifest, "Backup changed during verification.")
    require(ws.state["id"] != manifest["id"] and ws.state["cluster"] != manifest["cluster"]
            and ws.state["data_id"] == manifest["data_id"] and ws.state["empty"] == manifest["empty"]
            and enrolled(ws.state) == enrolled(manifest)
            and ws.state["release"] == manifest["release"],
            "Restore requires a separate fresh workspace and matching installation.")
    return ws.ensure_db()


def restore_db(ws, path, manifest):
    """A single transaction on a freshly created veriforge DB. No clean, replace or role restore."""
    server = _clone(ws, path, manifest)
    fresh = ws.sql("""
        SELECT current_database()='veriforge' AND current_user='postgres'
          AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
          AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace)
          AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname IN ('vf_reader','vf_writer'))
          AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
                          AND pid<>pg_backend_pid() AND backend_type='client backend')
    """)
    require(fresh == "t", "Restore requires a new empty database with no active clients.")
    raw = _verified_dump(local_path(path), manifest)
    docker("exec", "-i", "--user", "70:70", server, "pg_restore", *_CONNECTION,
           "--single-transaction", "--exit-on-error", "--schema=public",
           data=raw, step="Restore registered backup to isolated clone", limit=120)


def verify_clone(ws, path, manifest):
    """Called after the controller independently recreates and seals the clone roles."""
    _clone(ws, path, manifest)
    ws.verify_install()
    require(_storage(ws.root, manifest["empty"], enrolled(manifest)) == {k: manifest[k] for k in ("packet", "artifacts")}
            and _census(ws) == manifest["census"], "Restored files, table content or schema differ.")
    _reader(ws, manifest["baseline"])
