"""Check the private storage boundary and the installed PostgreSQL grants."""
import json
import os
import re
from pathlib import Path

from daily.support import invoke, local_path, require


def private_storage(*paths):
    """Fail closed on redirected folders, foreign owners or inherited read grants."""
    directories = [str(local_path(p)) for p in paths]
    command = r"""
$ErrorActionPreference = 'Stop'
$self = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$owners = @($self, 'S-1-5-18', 'S-1-5-32-544')
foreach ($p in ($env:VF_PRIVATE_PATHS | ConvertFrom-Json)) {
    $acl = Get-Acl -LiteralPath $p
    if ($owners -notcontains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) {exit 1}
    $rules = $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
    if (-not $rules.Count) {exit 1}
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -eq 'Allow' -and $owners -notcontains $rule.IdentityReference.Value) {exit 1}
    }
}
"""
    shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    invoke([str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
           env={"VF_PRIVATE_PATHS": json.dumps(directories)},
           step="Verify private Guided storage is limited to this account, SYSTEM and administrators")


# Direct grants on tables and columns, including grants to PUBLIC. No inherited
# memberships, ownership, privileged roles or publicly writable schemas.
GRANTS = """
WITH study AS (
 SELECT oid,rolname,rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
     OR EXISTS (SELECT FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)
     OR NOT has_database_privilege(oid,current_database(),'CONNECT')
     OR has_database_privilege(oid,current_database(),'CREATE,TEMPORARY')
     OR NOT has_schema_privilege(oid,'public','USAGE') OR has_schema_privilege(oid,'public','CREATE') AS unsafe
 FROM pg_roles r WHERE rolname IN ('vf_api','vf_history','vf_guided','vf_worker')
), rel AS (
 SELECT oid,relname,relacl,relowner FROM pg_class
 WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p','f','v','m')
), grants AS (
 SELECT relname, '' AS col, x.* FROM rel CROSS JOIN LATERAL aclexplode(relacl) x
 UNION ALL
 SELECT relname, attname, x.* FROM rel JOIN pg_attribute a ON a.attrelid=rel.oid
 CROSS JOIN LATERAL aclexplode(attacl) x WHERE attnum>0 AND NOT attisdropped
)
SELECT json_build_object(
 'sealed', (SELECT count(*)=4 AND NOT bool_or(unsafe) FROM study)
           AND NOT EXISTS (SELECT FROM rel WHERE relowner<>'postgres'::regrole)
           AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace AND prosecdef),
 'grants', (SELECT json_agg(json_build_array(grantee::regrole::text,privilege_type,relname,col,is_grantable))
            FROM grants WHERE grantee<>'postgres'::regrole))
"""


def _names(value):
    return [s.strip() for s in value.split(",")]


def reviewed(sql):
    """Expand the closed grammar of the release-pinned role file, independent of pg_restore."""
    result = set()
    for statement in sql.split(";"):
        if not re.search(r"\bGRANT\b", statement, re.I):
            continue
        match = re.fullmatch(r"GRANT (SELECT|INSERT|UPDATE)(?: \(([\w, ]+)\))? ON ([\w, ]+) TO ([\w, ]+)",
                             " ".join(statement.split()))
        if not match:
            require(statement.strip().startswith(("GRANT CONNECT ON DATABASE ", "GRANT USAGE ON SCHEMA ")),
                    "Unexpected Guided role policy.")
            continue
        action, columns, tables, users = match.groups()
        result.update((role, action, table, column, False) for role in _names(users)
                      for table in _names(tables) for column in _names(columns or ""))
    return result


def verify_roles(ws):
    observed = json.loads(ws.sql(GRANTS))
    expected = reviewed((ws.policy / "roles.sql").read_text(encoding="utf-8"))
    require(observed["sealed"] is True and expected and
            {tuple(row) for row in observed["grants"] or []} == expected,
            "Guided database grants changed. Keep the workspace sealed and inspect its installation.")
