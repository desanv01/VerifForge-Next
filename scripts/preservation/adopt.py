"""Admission checks for one separately authorized rehearsal migration."""

import re

from . import census, fixtures


def guard(sql: census.Sql, revision: str) -> None:
    """Read-only preflight. A verified 15 must never invoke the migrator."""
    if revision not in census.REVISIONS:
        raise ValueError("Unsupported source revision")
    snapshot = census.census(sql)
    if snapshot["revision"] != revision:
        raise ValueError("Source revision changed")
    fixtures.validate(snapshot)


def transaction_guard_sql(revision: str, *, database: dict, epoch: str) -> str:
    """One statement for the *same transaction* as the subsequent upgrade.

    The controller supplies the verified B cluster identity and current server
    start time. All identifiers and witness bytes come from the reviewed vectors.
    """
    if revision not in ("13", "14"):
        raise ValueError("Migration requires a verified 13 or 14")
    if type(epoch) is not str or not re.fullmatch(r"[0-9]{1,12}\.[0-9]{6}", epoch):
        raise ValueError("Invalid database epoch")
    predicate = census.predicate(revision, database)
    locks = ", ".join("public." + name for name in census.TABLES[revision])
    checks = []
    for name, records in fixtures.expected(revision, revision).items():
        pins = ",".join("'" + pin + "'" for pin in sorted(r["sha256"] for r in records))
        checks.append(f"""
        IF ARRAY(SELECT encode(sha256(record_send(t)),'hex') COLLATE "C" FROM public.{name} t
                 ORDER BY 1 LIMIT {len(records) + 1}) IS DISTINCT FROM ARRAY[{pins}]::text[] THEN
            RAISE EXCEPTION 'Changed {name} before upgrade';
        END IF;
        """)
    return f"""
    DO $preservation$
    DECLARE previous_path text := current_setting('search_path');
    BEGIN
        PERFORM set_config('search_path','pg_catalog',true);
        LOCK TABLE {locks} IN ACCESS EXCLUSIVE MODE NOWAIT;
        IF extract(epoch FROM pg_postmaster_start_time())::text <> '{epoch}' OR NOT EXISTS (
            SELECT FROM ({census._CATALOG}) AS observed(doc) WHERE {predicate}
        ) THEN
            RAISE EXCEPTION 'Unverified migration target';
        END IF;
        {''.join(checks)}
        PERFORM set_config('search_path',previous_path,true);
    END
    $preservation$;
    """
