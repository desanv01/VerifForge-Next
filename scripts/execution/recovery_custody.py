"""Cold checks and separately registered private custody for Controlled recovery."""
import json
import re
import shutil
from pathlib import Path

from daily.backup import _TABLES, _census
from daily.support import Hold, digest, files, local_path, read, require, save
from guided.privacy import private_storage, reviewed
from .profile import RECOVERY
from .publications import _INVENTORY, _UUID
from .runtime import SEAL

OUTPUT = frozenset("result.json built.marker checker.py consumed.json contract.json dump.vcd environment.json "
                   "execution.log experiment.json fifo.sv job.json observed.json results.xml stimulus.json".split())


def prepare(ws, source, saved):
    private_storage(ws.profile.storage, ws.root)
    for name in ("Quarantine", "Receipts"):
        folder = ws.root / name
        if source:
            shutil.copytree(source / name, folder, symlinks=True)
            require(files(folder) == saved["custody"][name], "Restored private custody changed.")
        else:
            folder.mkdir()
        private_storage(folder)


_TABLE_NAMES = [*_TABLES, "recovery_cases", "recovery_events"]
# Compare every non-owner grant, including PUBLIC, grant options and column ACLs.
# Without memberships, ownership or privileged roles the ACLs are exhaustive.
_AUTHORITY = """
WITH study AS (
 SELECT oid, rolname, rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication
    OR rolcanlogin <> (rolname='vf_history')
    OR rolconfig IS DISTINCT FROM
       CASE WHEN rolname='vf_history' THEN ARRAY['default_transaction_read_only=on'] END
    OR EXISTS (SELECT FROM pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)
    OR NOT EXISTS (SELECT FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) g
                   WHERE d.datname=current_database() AND g.grantee=r.oid AND g.privilege_type='CONNECT')
    OR NOT EXISTS (SELECT FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) g
                   WHERE n.nspname='public' AND g.grantee=r.oid AND g.privilege_type='USAGE')
    OR NOT has_database_privilege(oid,current_database(),'CONNECT')
    OR has_database_privilege(oid,current_database(),'CONNECT WITH GRANT OPTION,CREATE,TEMPORARY')
    OR NOT has_schema_privilege(oid,'public','USAGE')
    OR has_schema_privilege(oid,'public','USAGE WITH GRANT OPTION,CREATE') AS unsafe
 FROM pg_roles r WHERE rolname IN ('vf_api','vf_worker','vf_history')
), rel AS (
 SELECT oid, relname, relacl, relowner, relkind FROM pg_class
 WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p','f','v','m','S')
), grants AS (
 SELECT relname, ''::text AS col, x.* FROM rel CROSS JOIN LATERAL aclexplode(relacl) x
 UNION ALL
 SELECT relname, attname::text, x.* FROM rel JOIN pg_attribute a ON a.attrelid=rel.oid
 CROSS JOIN LATERAL aclexplode(attacl) x WHERE attnum>0 AND NOT attisdropped
)
SELECT json_build_object(
 'workspace', (SELECT json_build_array(workspace_id,mode) FROM public.recovery_cases),
 'tables', (SELECT json_agg(relname) FROM rel WHERE relkind='r'),
 'sealed', current_user='postgres' AND current_database()='veriforge'
   AND (SELECT count(*)=3 AND NOT bool_or(unsafe) FROM study)
   AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE usename IN ('vf_api','vf_worker'))
   AND NOT EXISTS (SELECT FROM pg_db_role_setting WHERE setdatabase<>0)
   AND NOT EXISTS (SELECT FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) g
                   WHERE d.datname=current_database() AND g.grantee<>d.datdba
                     AND g.grantee NOT IN (SELECT oid FROM study))
   AND NOT EXISTS (SELECT FROM rel WHERE relowner<>'postgres'::regrole OR relkind<>'r')
   AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace
                   AND (prosecdef OR proowner<>'postgres'::regrole))
   AND NOT EXISTS (SELECT FROM grants WHERE grantor<>'postgres'::regrole),
 'grants', (SELECT json_agg(json_build_array(grantee::regrole::text,privilege_type,relname,col,is_grantable))
            FROM grants WHERE grantee<>'postgres'::regrole))
"""


def verify_identity(ws):
    require(set(ws.state["services"]) == {"db"}, "Recovery roles must be stopped.")
    raw = (ws.policy / "roles.sql").read_bytes()
    require(digest(raw) == ws.release["policy"]["roles.sql"], "Recovery database policy changed.")
    policy = raw.decode("utf-8").replace("ALL TABLES IN SCHEMA public", ", ".join(_TABLE_NAMES))
    expected = reviewed(policy)
    current = json.loads(ws.sql(_AUTHORITY))
    require(current["sealed"] is True and current["workspace"] == [ws.state["source_workspace"], ws.state["mode"]]
            and set(current["tables"]) == set(_TABLE_NAMES) and expected
            and {tuple(row) for row in current["grants"] or []} == expected,
            "Different recovery case or database authority.")
    if ws.state["snapshot"]:
        case = verify_receipts(ws, registered=True)
        _verify_publications(ws, case)


def evidence_inventory(folder, expected):
    require(isinstance(expected, list) and len(expected) == len(OUTPUT), "Incomplete checkpoint inventory.")
    known = {f["path"]: f["sha256"] for f in expected}
    require(set(known) == OUTPUT and local_path(folder) == folder and folder.is_dir()
            and {p.name for p in folder.iterdir()} == OUTPUT, "Unpublished file membership or bytes changed.")
    require(all(set(f) == {"path", "size", "sha256"} and type(f["size"]) is int and f["size"] >= 0
                and not (folder / f["path"]).is_symlink() and not (folder / f["path"]).is_junction()
                and f["size"] == (folder / f["path"]).stat().st_size for f in expected)
            and sum(f["size"] for f in expected) <= 10 * 1024**2, "Unexpected unpublished evidence size.")
    require(files(folder) == known, "Unpublished evidence changed.")
    return known


_JOURNAL = """
SELECT json_build_object('case', c, 'heartbeat', extract(epoch FROM a.heartbeat_at),
 'lease',encode(sha256(convert_to(a.lease,'UTF8')),'hex'),
 'status',a.execution_status,'unpublished', a.result IS NULL AND a.verdict IS NULL,
 'events',(SELECT coalesce(json_agg(json_build_object(
   'case_id',e.case_id,'version',e.version,'generation',e.generation,'actor',e.actor,'action',e.action,
   'request_sha256',e.request_sha256,'payload',e.payload) ORDER BY e.version),'[]') FROM recovery_events e))
FROM recovery_cases c LEFT JOIN attempts a ON a.id=c.original_id
"""
_CONTROL = "submit reserve_attempt ack_attempt seal".split()
_DRILL = ("submit arm reserve_attempt ack_attempt checkpoint intent interrupt reconcile quarantine "
          "authorize replacement reserve_attempt ack_attempt export reserve_export ack_export seal").split()
_DECISIONS = {"arm": "F1", "reconcile": "R1", "authorize": "R2"}
_HOST = {*_DECISIONS, "intent", "interrupt", "quarantine", "seal"}
_API = {"submit", "replacement", "export", "cancel"}
_STATES = {"arm": "armed", "intent": "signaling", "interrupt": "interrupted", "reconcile": "fenced",
           "quarantine": "reconciled", "authorize": "authorized", "replacement": "replacement",
           "seal": "sealed", "cancel": "cancelled"}


def _pin(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def _journal(record, owner, head, mode):
    case, events = record["case"], record["events"]
    require(case["workspace_id"] == owner and case["mode"] == mode and mode in {"control", "drill"}
            and re.fullmatch(_UUID, case["id"]) and case["version"] == len(events),
            "Recovery journal identity changed.")
    expected = _CONTROL if mode == "control" else _DRILL
    state, generation, grant = "fresh", None, None
    for i, event in enumerate(events):
        action, data = event["action"], event["payload"]
        cancelled = action == "cancel" and i + 1 == len(events) and state in {"control", "held", "armed", "replacement"}
        require(cancelled or i < len(expected) and action == expected[i], "Unexpected recovery event order.")
        actor = "host" if action in _HOST else "api" if action in _API else "worker"
        if action in {"submit", "authorize"}:
            require(generation != event["generation"], "Reused recovery generation.")
            generation = event["generation"]
        require(event["case_id"] == case["id"] and event["version"] == i + 1 and event["actor"] == actor
                and re.fullmatch("[a-f0-9]{32}", generation) and event["generation"] == generation,
                "Recovery event binding changed.")
        request = data
        if actor == "host":
            require(data["case_id"] == case["id"] and data["workspace_id"] == owner
                    and data["generation"] == generation and data["version"] == i
                    and re.fullmatch("[a-f0-9]{64}", data["receipt_sha256"])
                    and (action in {"seal", "quarantine"} or data["attempt_id"] == case["original_id"]),
                    "Recovery decision binding changed.")
            if action in {"arm", "authorize"}:
                grant = data["receipt_sha256"]
            result = {"seal": "report_sha256", "reconcile": "guards"}.get(action)
            request = {key: val for key, val in data.items() if key != result}
        elif actor == "api":
            request = dict(workspace_id=owner, case_id=case["id"], generation=generation, action=action, version=i)
            require(data["app_head"] == head and data["attempt_id"] ==
                    (case["original_id"] if action == "submit" else case["replacement_id"] or case["original_id"]),
                    "Recovery admission changed.")
            if action == "replacement":
                require(data["recovery_of"] == case["recovery_of"] == case["original_id"]
                        and case["replacement_id"] != case["original_id"], "Recovery parent changed.")
            if action == "export":
                require(data["export_id"] == case["export_id"], "Export selection changed.")
        elif action.startswith("ack_"):
            require(data == {**events[i - 1]["payload"], "acknowledged": True}
                    and events[i - 1]["payload"]["acknowledged"] is False, "Delivery acknowledgement changed.")
        elif action == "checkpoint":
            require(all(data[k] == v for k, v in events[i - 1]["payload"].items()), "Checkpoint delivery changed.")
        require(event["request_sha256"] == _pin(request), "Recovery event digest changed.")
        if action == "submit":
            state = "control" if mode == "control" else "held"
        state = _STATES.get(action, state)
    require(state == case["state"] and case["generation"] == generation and case["receipt_sha256"] == grant,
            "Recovery journal disagrees with the case.")
    return {e["action"]: e["payload"] for e in events}


def _control_pin(storage, head, root):
    require(re.fullmatch("[a-f0-9]{40}", head), "Unexpected recovery release.")
    registered = read(local_path(storage / "Control" / (head + ".json")))
    require(root is None or local_path(registered["root"]) == root, "Different registered control.")
    return registered["sha256"]


def _chain(folder, record, events, head, cluster, control_pin):
    case, original = record["case"], record["case"]["original_id"]
    actual = files(local_path(folder))
    previous = {}

    def take(name, pin=None):
        key = name + ".json"
        path = folder / key
        receipt = read(path)
        require(receipt["operation"] == name and receipt["owner"] == case["workspace_id"]
                and receipt["head"] == head and receipt["previous"] == previous
                and actual[key] == digest(path.read_bytes()) and (pin is None or actual[key] == pin),
                "Recovery receipt differs from the committed chain.")
        previous[key] = actual[key]
        return receipt["body"]

    def decision(action, lease):
        data = events[action]
        stage = _DECISIONS[action]
        prior = previous.copy()
        target = take(stage, data["receipt_sha256"])
        require(target["stage"] == stage and target["case"] == case["id"]
                and target["version"] == data["version"] and target["generation"] == data["generation"]
                and target["source_generation"] == events["arm"]["generation"]
                and target["application"] == head and target["workspace"] == case["workspace_id"]
                and target["attempt"] == original and target["cluster"] == cluster and target["lease_sha256"] == lease,
                "Different recovery decision target.")
        if stage != "F1":
            require(target["prior_receipts"] == prior and target["receipt"] == prior["F1.json"]
                    and target["checkpoint_sha256"] == events["checkpoint"]["verified_sha256"]
                    and target["job_id"] == events["checkpoint"]["job_id"], "Recovery grant changed.")
        return target

    if "arm" in events:
        lease = events["arm"]["lease_sha256"]
        target = decision("arm", lease)
        require(take("baseline")["target"] == target, "Baseline target changed.")
        # Baseline and signal-intent are transitive pins, never independent evidence.
        require("interrupt" in events, "Incomplete interruption proof. Inspect the case.")
        checkpoint = events["checkpoint"]
        observed = take("observed", events["intent"]["receipt_sha256"])
        signal = take("signal-intent")
        loss = take("loss", events["interrupt"]["receipt_sha256"])["sql"]
        require(signal["evidence"] == previous["observed.json"] and signal["worker"] == target["worker"]
                and checkpoint["ident"] == original and checkpoint["case_id"] == case["id"]
                and checkpoint["job_id"] == target["job_id"] and target["receipt"] is None
                and checkpoint["lease_sha256"] == lease and checkpoint["acknowledged"] is True
                and events["intent"]["verified_sha256"] == checkpoint["verified_sha256"]
                and len(observed) == 2 and loss["heartbeat"] == record["heartbeat"]
                and observed[0]["sql"]["heartbeat"] < observed[1]["sql"]["heartbeat"] <= loss["heartbeat"],
                "Interruption checkpoint or heartbeat changed.")
        for sql in (observed[0]["sql"], observed[1]["sql"], loss):
            require(sql["attempt_id"] == original and sql["case_id"] == case["id"] and sql["no_output"] is True
                    and sql["lease_sha256"] == lease and sql["checkpoint"] == checkpoint
                    and sql["generation"] == target["generation"] and sql["status"] == "running",
                    "Observed attempt changed.")
        for action in ("intent", "interrupt", "reconcile"):
            if action in events:
                require(events[action]["job_id"] == checkpoint["job_id"] and events[action]["lease_sha256"] == lease,
                        "Interruption job changed.")
        fenced = "reconcile" in events
        require(record["unpublished"] is True and re.fullmatch("[a-f0-9]{64}", record["lease"])
                and record["status"] == ("interrupted" if fenced else "running")
                and (record["lease"] != lease) == fenced, "Interrupted attempt changed.")
        if fenced:
            decision("reconcile", lease)
        if "authorize" in events:
            decision("authorize", record["lease"])
    if "seal" in events:
        seal = events["seal"]
        report = take("report-" + str(seal["version"]), seal["receipt_sha256"])
        require(all(report[k] == case[k] for k in ("id", "workspace_id", "original_id", "replacement_id",
                                                   "mode", "generation", "export_id", "recovery_of"))
                and report["version"] == seal["version"] and report["control"]
                and re.fullmatch("[a-f0-9]{64}", seal["report_sha256"]), "Report receipt changed.")
        if control_pin is not None:
            control = take("control", control_pin)
            require(control["control"] == {**report["control"], "report_sha256": seal["report_sha256"]}
                    and control["control"]["workspace_id"] == case["workspace_id"]
                    and control["control"]["case_id"] == case["id"] and control["control"]["attempt_id"] == original
                    and control["control"]["app_head"] == head and type(control["peak_bytes"]) is int
                    and control["peak_bytes"] > 0
                    and control["files"] == files(folder.parent / "artifacts"), "Registered control changed.")
    require(previous == actual and set(previous) == {p.name for p in folder.iterdir()},
            "Unexpected recovery receipt membership.")
    return actual


def _verify_quarantine(root, record, events):
    folder = local_path(root / "Quarantine")
    files(folder)  # Refuse junctions and linked files before reading intent or receipt bytes.
    case = record["case"]
    original = case["original_id"]
    if "interrupt" not in events:
        require(not any(folder.iterdir()), "Unexpected quarantine.")
        return
    require(re.fullmatch(_UUID, original), "Invalid original attempt.")
    source, target = local_path(root / "artifacts" / original), local_path(folder / original)
    expected = events["checkpoint"]["files"]
    saved = dict(workspace_id=case["workspace_id"], attempt_id=original, files=expected)
    names = {p.name for p in folder.iterdir()}
    if "quarantine" in events:
        data = events["quarantine"]
        require(data["files"] == expected and not source.exists()
                and names == {"intent.json", "receipt.json", original}
                and read(folder / "receipt.json") == read(folder / "intent.json") == saved
                and digest((folder / "receipt.json").read_bytes()) == data["receipt_sha256"]
                and (folder / "receipt.json").read_bytes() == (folder / "intent.json").read_bytes(),
                "Quarantine binding changed.")
    elif names:
        # Only resume the existing idempotent rename, never credit a partial move as committed.
        require(case["state"] == "fenced" and source.exists() != target.exists()
                and names in ([{"intent.json"}] if source.exists() else
                              [{"intent.json", original}, {"intent.json", original, "receipt.json"}])
                and all(read(folder / name) == saved for name in names - {original}),
                "Unsettled quarantine.")
    else:
        require(source.is_dir(), "Missing staged evidence.")
    evidence_inventory(target if target.exists() else source, expected)


def _verify_record(root, record, owner, mode, head, cluster, storage, *, registered, source):
    events = _journal(record, owner, head, mode)
    pin = None
    if mode == "control" and "seal" in events and (registered or (root / "Receipts/control.json").exists()):
        pin = _control_pin(storage, head, root if source else None)
    receipts = _chain(root / "Receipts", record, events, head, cluster, pin)
    _verify_quarantine(root, record, events)
    return {"Receipts": receipts, "Quarantine": files(root / "Quarantine")}


def verify_receipts(ws, *, registered=False):
    """Check SQL independently of decision helper responses, including on a restored cluster."""
    try:
        record = json.loads(ws.sql(_JOURNAL))
        state = ws.state
        restored = bool(state["snapshot"])
        saved = read(local_path(Path(state["snapshot"]) / "manifest.json")) if restored else None
        require(not restored or saved["recovery"] == record, "Restored recovery journal changed.")
        custody = _verify_record(ws.root, record, state["source_workspace"], state["mode"], ws.release["head"],
                                 saved["cluster"] if restored else state["cluster"], ws.profile.storage,
                                 registered=registered or restored, source=not restored)
        require(not restored or saved["custody"] == custody, "Restored custody changed.")
        return {**record["case"], "journal": record, "custody": custody}
    except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
        raise Hold("Missing or invalid recovery receipt. Inspect this case.") from exc


def quarantine(ws, attempt, expected):
    """Idempotent custody step. Never promote the staged runner result."""
    require(re.fullmatch(_UUID, attempt) and set(ws.state["services"]) == {"db"},
            "Quarantine requires the stopped worker and exact attempt.")
    fence(ws)
    require(ws.sql(f"SELECT count(*) FROM attempts a JOIN recovery_cases c ON c.original_id=a.id "
                   f"WHERE a.id='{attempt}' AND c.state='fenced' AND a.execution_status='interrupted' "
                   "AND a.result IS NULL AND a.verdict IS NULL") == "1", "Lease has not been fenced.")
    source = local_path(ws.artifacts / attempt)
    folder = local_path(ws.root / "Quarantine")
    target = local_path(folder / attempt)
    intent, receipt = folder / "intent.json", folder / "receipt.json"
    record = dict(workspace_id=ws.owner, attempt_id=attempt, files=expected)
    require(source.exists() != target.exists(), "Quarantine location is ambiguous.")
    if intent.exists():
        require(read(intent) == record, "Unmatched prior custody intent.")
    else:
        require(source.is_dir() and not any(folder.iterdir()), "Unexpected custody contents.")
        evidence_inventory(source, expected)
        save(intent, record)
    if source.exists():
        require(not receipt.exists(), "Source appeared after quarantine.")
        evidence_inventory(source, expected)
        source.rename(target)
    evidence_inventory(target, expected)
    if not receipt.exists():
        save(receipt, record)
    require(read(receipt) == record, "Quarantine receipt changed.")
    return digest(receipt.read_bytes())


def fence(ws):
    require(set(ws.state["services"]) == {"db"}, "Stop the recovery roles before fencing.")
    ws.sql(SEAL)
    require(ws.sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('vf_worker','vf_api')") == "0",
            "Study writers are still connected.")


def seal(ws, *, interrupted=False):
    fence(ws)
    verify_identity(ws)
    case = verify_receipts(ws)
    require((case["state"] == "interrupted" if interrupted else
             case["state"] in {"fresh", "cancelled", "reconciled", "sealed"})
            and ws.sql(ws.count) == ("1" if interrupted else "0"),
            "Unfinished attempt. Inspect this case before continuing.")
    require(_census(ws, fifo_studies=True)["schema_sha256"] == ws.state["schema"],
            "Recovery schema fingerprint differs.")
    _verify_publications(ws, case)
    return True


def _verify_publications(ws, case):
    require(local_path(ws.artifacts) == ws.root / "artifacts", "Unexpected recovery storage.")
    current = json.loads(ws.sql(_INVENTORY.replace("axi_lite.published", "fifo.published")))
    sealed = case["state"] == "sealed"
    selected = case["original_id"] if case["mode"] == "control" else case["replacement_id"]
    exported = sealed and case["mode"] == "drill"
    require(set(current["attempts"]) == ({selected} if sealed else set())
            and set(current["exports"]) == ({case["export_id"]} if exported else set()),
            "Unexpected publication or export.")
    publications = json.loads(ws.sql("""
        SELECT json_build_object(
          'events',(SELECT coalesce(json_agg(e.payload),'[]') FROM run_events e WHERE kind='fifo.published'),
          'exports',(SELECT coalesce(json_agg(attempt_id),'[]') FROM evidence_exports))
    """))
    require(len(publications["events"]) == int(sealed)
            and publications["exports"] == ([selected] if exported else []), "Publication linkage changed.")
    pinned = {}
    directories = set()
    if case["state"] == "interrupted":
        # History only, before R1. Unpublished bytes must match the same checkpoint as the loss proof.
        checkpoint = next(e["payload"] for e in case["journal"]["events"] if e["action"] == "checkpoint")
        directories.add(case["original_id"])
        pinned.update({case["original_id"] + "/" + f["path"]: f["sha256"] for f in checkpoint["files"]})
    for key, value in current["attempts"].items():
        event = publications["events"][0]
        require(re.fullmatch(_UUID, key) and event["attempt_id"] == key
                and re.fullmatch("attempt-[a-f0-9]{32}", value["attempt_id"])
                and event["runner_attempt_id"] == value["attempt_id"] and event["result_sha256"] == _pin(value),
                "Invalid publication.")
        refs = {r["path"]: r["sha256"] for r in value["artifacts"]}
        require(set(refs) == OUTPUT - {"result.json"} and len(value["artifacts"]) == 13
                and all(type(r["size_bytes"]) is int and
                        local_path(ws.artifacts / key / r["path"]).stat().st_size == r["size_bytes"]
                        for r in value["artifacts"]),
                "Invalid result inventory.")
        refs["result.json"] = digest(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False).encode())
        directories.add(key)
        pinned.update({key + "/" + name: sha for name, sha in refs.items()})
    for key, (lease, pin) in current["exports"].items():
        require(all(re.fullmatch(_UUID, x) for x in (key, lease)), "Invalid export identity.")
        directories.update({"exports", "exports/" + key})
        pinned[f"exports/{key}/{lease}.zip"] = pin
    actual = files(ws.artifacts)
    actual.pop(".fifo-ready", None)
    require(actual == pinned and directories == {p.relative_to(ws.artifacts).as_posix()
                                                for p in ws.artifacts.rglob("*") if p.is_dir()},
            "Recovery evidence is missing, unpublished or changed. Inspect the case.")


def backup(ws, path):
    require(not ws.state["snapshot"], "History-only restores cannot become new sources.")
    case = verify_receipts(ws, registered=True)
    require(case["state"] in ("fresh", "sealed", "cancelled") and case["workspace_id"] == ws.owner,
            "An unsettled case cannot be backed up as complete.")
    private_storage(path.parent, path, path / "database.dump")
    custody = case["custody"]
    for name, inventory in custody.items():
        source = local_path(ws.root / name)
        shutil.copytree(source, path / name, symlinks=True)
        require(files(source) == files(path / name) == inventory, "Custody changed during backup.")
    return dict(custody=custody, mode=ws.state["mode"], source_workspace=ws.owner, recovery=case["journal"])


def verify_backup(path, saved):
    private_storage(path.parent, path, path / "database.dump")
    require(saved["mode"] in {"control", "drill"} and saved["id"] == saved["source_workspace"]
            and saved["release"]["profile"] == "recovery"
            and {p.name for p in path.iterdir()} == {"Receipts", "Quarantine", "artifacts",
                                                     "manifest.json", "database.dump"}
            and saved["recovery"]["case"]["state"] in {"fresh", "sealed", "cancelled"}
            and set(saved["custody"]) == {"Quarantine", "Receipts"}, "Invalid recovery backup.")
    custody = _verify_record(path, saved["recovery"], saved["id"], saved["mode"], saved["release"]["head"],
                             saved["cluster"], RECOVERY.storage, registered=True, source=False)
    require(saved["custody"] == custody, "Private backup custody changed.")
