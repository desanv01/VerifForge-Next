"""Host-only custody checks. SQL replies, publications and loss are synthetic."""
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from daily.support import Hold, digest, files, save
    from execution import recovery_custody as custody, recovery_decisions as decisions
finally:
    sys.path.pop(0)


def pin(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for module in (custody, decisions):
        monkeypatch.setattr(module, "local_path", Path)
    monkeypatch.setattr(custody, "private_storage", lambda *args: None)
    monkeypatch.setattr(custody, "_census", lambda *args, **kw: {"schema_sha256": "schema"})
    policy = custody.RECOVERY.policy
    profile = SimpleNamespace(storage=tmp_path / "registry")
    monkeypatch.setattr(custody, "RECOVERY", profile)
    owner = uuid4().hex
    root = tmp_path / "original"
    for name in ("Receipts", "Quarantine", "artifacts"):
        (root / name).mkdir(parents=True)
    state = dict(snapshot=None, services={"db": {}}, source_workspace=owner, cluster="db1",
                 mode="drill", schema="schema")
    case = dict(workspace_id=owner, id=str(uuid4()), mode="drill", original_id=None, replacement_id=None,
                generation=None, version=0, receipt_sha256=None, state="fresh", recovery_of=None, export_id=None)
    obj = SimpleNamespace(root=root, owner=owner, state=state, profile=profile, policy=policy,
                          release=dict(head="1" * 40, policy=files(policy), profile="recovery"),
                          artifacts=root / "artifacts", count="active", case=case,
                          journal=dict(case=case, events=[]), publications=dict(events=[], exports=[]),
                          inventory=dict(attempts={}, exports={}))
    sql = (policy / "roles.sql").read_text().replace("ALL TABLES IN SCHEMA public", ", ".join(custody._TABLE_NAMES))
    obj.authority = dict(workspace=[owner, "drill"], sealed=True, grants=list(custody.reviewed(sql)),
                         tables=custody._TABLE_NAMES)

    def query(sql):
        if sql == custody._AUTHORITY:
            return json.dumps(obj.authority)
        if sql == custody._JOURNAL:
            return json.dumps(obj.journal)
        if "json_object_agg" in sql and "fifo.published" in sql:
            return json.dumps(obj.inventory)
        if "json_agg(e.payload)" in sql:
            return json.dumps(obj.publications)
        if sql == "active":
            return "1" if case["state"] == "interrupted" else "0"
        if sql == custody.SEAL or "pg_stat_activity" in sql:
            return "0"
        if "c.state='fenced'" in sql:
            return "1"
        pytest.fail("Unexpected SQL in offline test")

    obj.sql = query
    return obj


def add(ws, action, actor, state, **payload):
    case = ws.case
    common = dict(workspace_id=ws.owner, case_id=case["id"], generation=case["generation"], version=case["version"])
    if actor == "api":
        payload.update(app_head=ws.release["head"], attempt_id=case["replacement_id"] or case["original_id"])
        request = dict(**common, action=action)
    elif actor == "host":
        payload.update(common, expires_at=1000)
        request = {k: v for k, v in payload.items() if k not in ("report_sha256", "guards")}
        if action in {"arm", "authorize"}:
            case["receipt_sha256"] = payload["receipt_sha256"]
    else:
        request = payload
    case.update(state=state, version=case["version"] + 1)
    ws.journal["events"].append(dict(case_id=case["id"], version=case["version"], generation=case["generation"],
                                     actor=actor, action=action, payload=payload, request_sha256=pin(request)))


def submit(ws):
    ws.case.update(original_id=str(uuid4()), generation=uuid4().hex)
    add(ws, "submit", "api", "held" if ws.case["mode"] == "drill" else "control")


def delivery(ws, kind="attempt"):
    for prefix in ("reserve_", "ack_"):
        add(ws, prefix + kind, "worker", ws.case["state"], acknowledged=prefix == "ack_")


def drill(ws, until="sealed"):
    submit(ws)
    case = ws.case
    original, job = case["original_id"], str(uuid4())
    old = "a" * 64
    keys = dict(attempt_id=original, lease_sha256=old)
    target = dict(stage="F1", workspace=ws.owner, case=case["id"], version=1, generation=case["generation"],
                  source_generation=case["generation"], application=ws.release["head"], attempt=original,
                  lease_sha256=old, receipt=None, cluster="db1", worker="worker", job_id=job)
    first = decisions.receipt(ws, "F1", target)
    decisions.receipt(ws, "baseline", dict(target=target))
    add(ws, "arm", "host", "armed", receipt_sha256=first, **keys)
    delivery(ws)
    stage = ws.artifacts / original
    stage.mkdir()
    inventory = []
    for name in sorted(custody.OUTPUT):
        raw = name.encode()
        (stage / name).write_bytes(raw)
        inventory.append(dict(path=name, size=len(raw), sha256=digest(raw)))
    cp = dict(case_id=case["id"], ident=original, job_id=job, lease_sha256=old, acknowledged=True,
              files=inventory, verified_sha256="b" * 64)
    add(ws, "checkpoint", "worker", "armed", **cp)
    sql = dict(case_id=case["id"], generation=case["generation"], checkpoint=cp, status="running",
               no_output=True, **keys)
    observed = decisions.receipt(ws, "observed", [dict(sql=dict(sql, heartbeat=i)) for i in (1, 2)])
    keys.update(job_id=job)
    add(ws, "intent", "host", "signaling", receipt_sha256=observed, verified_sha256=cp["verified_sha256"], **keys)
    decisions.receipt(ws, "signal-intent", dict(evidence=observed, worker="worker"))
    loss = decisions.receipt(ws, "loss", dict(sql=dict(sql, heartbeat=3)))
    add(ws, "interrupt", "host", "interrupted", receipt_sha256=loss, **keys)
    ws.journal.update(heartbeat=3, lease=old, unpublished=True, status="running")
    if until == "interrupted":
        return
    assert custody.verify_receipts(ws)["state"] == "interrupted"
    target.update(stage="R1", version=case["version"], receipt=first, prior_receipts=files(ws.root / "Receipts"),
                  checkpoint_sha256=cp["verified_sha256"])
    r1 = decisions.receipt(ws, "R1", target)
    add(ws, "reconcile", "host", "fenced", receipt_sha256=r1, guards=dict(claim=True, heartbeat=True, finalize=True),
        **keys)
    ws.journal.update(status="interrupted", lease="c" * 64)
    if until == "fenced":
        return
    receipt = custody.quarantine(ws, original, inventory)
    add(ws, "quarantine", "host", "reconciled", receipt_sha256=receipt, files=inventory)
    assert custody.verify_receipts(ws)["state"] == "reconciled"
    if until == "reconciled":
        return
    case.update(generation=uuid4().hex)
    target.update(stage="R2", version=case["version"], generation=case["generation"], lease_sha256="c" * 64,
                  prior_receipts=files(ws.root / "Receipts"))
    r2 = decisions.receipt(ws, "R2", target)
    add(ws, "authorize", "host", "authorized", attempt_id=original, receipt_sha256=r2)
    case.update(replacement_id=str(uuid4()), recovery_of=original)
    add(ws, "replacement", "api", "replacement", recovery_of=original)
    delivery(ws)
    case["export_id"] = str(uuid4())
    add(ws, "export", "api", "replacement", export_id=case["export_id"])
    delivery(ws, "export")
    publish(ws)


def publish(ws):
    case = ws.case
    key = case["replacement_id"] or case["original_id"]
    folder = ws.artifacts / key
    folder.mkdir()
    refs = []
    for name in sorted(custody.OUTPUT - {"result.json"}):
        raw = name.encode()
        (folder / name).write_bytes(raw)
        refs.append(dict(path=name, size_bytes=len(raw), sha256=digest(raw)))
    value = dict(attempt_id="attempt-" + uuid4().hex, artifacts=refs)
    (folder / "result.json").write_bytes(json.dumps(value, indent=2).encode())
    ws.inventory["attempts"][key] = value
    ws.publications["events"].append(dict(attempt_id=key, runner_attempt_id=value["attempt_id"],
                                          result_sha256=pin(value)))
    if case["export_id"]:
        export = ws.artifacts / "exports" / case["export_id"]
        export.mkdir(parents=True)
        lease = str(uuid4())
        (export / (lease + ".zip")).write_bytes(b"synthetic")
        ws.inventory["exports"][case["export_id"]] = [lease, digest(b"synthetic")]
        ws.publications["exports"].append(key)
    assert custody.verify_receipts(ws)["state"] == case["state"]
    control = dict(attempt_id=key, workspace_id=ws.owner, case_id=case["id"], app_head=ws.release["head"])
    receipt = decisions.receipt(ws, "report-" + str(case["version"]), dict(case, control=control))
    add(ws, "seal", "host", "sealed", receipt_sha256=receipt, report_sha256="e" * 64)
    assert custody.seal(ws)
    if case["mode"] == "control":
        control.update(report_sha256="e" * 64)
        registered = decisions.receipt(ws, "control", dict(control=control, files=files(ws.artifacts), peak_bytes=1))
        save(ws.profile.storage / "Control" / (ws.release["head"] + ".json"),
             dict(root=str(ws.root), sha256=registered))


def snapshot(ws):
    path = ws.root.parent / "backup"
    shutil.copytree(ws.artifacts, path / "artifacts")
    (path / "database.dump").write_bytes(b"synthetic")
    saved = dict(custody.backup(ws, path), id=ws.owner, release=ws.release, cluster=ws.state["cluster"])
    save(path / "manifest.json", saved)
    custody.verify_backup(path, saved)
    return path, saved


def test_exact_effective_authority(ws):
    custody.verify_identity(ws)
    assert "m.member=r.oid OR m.roleid=r.oid" in custody._AUTHORITY
    assert "aclexplode(attacl)" in custody._AUTHORITY
    grants = ws.authority["grants"]
    assert ("vf_worker", "UPDATE", "attempts", "heartbeat_at", False) in grants
    assert ("vf_api", "UPDATE", "attempts", "lease", False) in grants
    for grant in [("vf_history", "UPDATE", "attempts", "lease", False),
                  ("vf_api", "UPDATE", "attempts", "result", False),
                  ("vf_worker", "UPDATE", "attempts", "", False),
                  ("vf_worker", "INSERT", "findings", "", True),
                  ("PUBLIC", "SELECT", "attempts", "", False)]:
        ws.authority["grants"] = grants + [grant]
        with pytest.raises(Hold):
            custody.verify_identity(ws)
    ws.authority["grants"] = grants[1:]
    with pytest.raises(Hold):
        custody.verify_identity(ws)
    ws.authority.update(sealed=False, grants=grants)
    with pytest.raises(Hold):
        custody.verify_identity(ws)


@pytest.mark.parametrize("name", ["F1", "baseline", "observed", "signal-intent", "loss", "R1", "R2", "report-16"])
def test_changed_receipt_refuses_backup(ws, name):
    drill(ws)
    path = ws.root / "Receipts" / (name + ".json")
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(Hold):
        custody.backup(ws, ws.root.parent / "backup")
    path.unlink()
    with pytest.raises(Hold):
        custody.verify_receipts(ws)


def test_interrupted_readback_requires_original_staged_bytes(ws):
    drill(ws, "interrupted")
    with pytest.raises(Hold):
        custody.seal(ws)
    assert custody.seal(ws, interrupted=True)
    (ws.artifacts / ws.case["original_id"] / "result.json").write_bytes(b"damaged")
    with pytest.raises(Hold):
        custody.seal(ws, interrupted=True)


def test_refuse_event_reorder_wrong_actor_or_unregistered_receipt(ws):
    drill(ws, "interrupted")
    events = ws.journal["events"]
    events[1], events[2] = events[2], events[1]
    with pytest.raises(Hold):
        custody.verify_receipts(ws)
    events[1], events[2] = events[2], events[1]
    events[-1]["actor"] = "worker"
    with pytest.raises(Hold):
        custody.verify_receipts(ws)
    events[-1]["actor"] = "host"
    decisions.receipt(ws, "extra", {})
    with pytest.raises(Hold):
        custody.verify_receipts(ws)


def test_quarantine_resume_and_sql_pin(ws):
    drill(ws, "fenced")
    original = ws.case["original_id"]
    inventory = ws.journal["events"][4]["payload"]["files"]
    folder = ws.root / "Quarantine"
    save(folder / "intent.json", dict(workspace_id=ws.owner, attempt_id=original, files=inventory))
    custody.verify_receipts(ws)
    (ws.artifacts / original).rename(folder / original)
    custody.verify_receipts(ws)
    receipt = custody.quarantine(ws, original, inventory)
    assert receipt == custody.quarantine(ws, original, inventory)
    add(ws, "quarantine", "host", "reconciled", receipt_sha256=receipt, files=inventory)
    custody.verify_receipts(ws)
    event = ws.journal["events"][-1]
    event["payload"]["receipt_sha256"] = "0" * 64
    event["request_sha256"] = pin(event["payload"])
    with pytest.raises(Hold):
        custody.verify_receipts(ws)


@pytest.mark.parametrize("mode", ["fresh", "control", "drill"])
def test_backup_and_separate_restored_custody(ws, mode):
    if mode == "control":
        ws.case["mode"] = ws.state["mode"] = ws.authority["workspace"][1] = "control"
        submit(ws)
        delivery(ws)
        publish(ws)
    elif mode == "drill":
        drill(ws)
    backup, saved = snapshot(ws)
    ws.root = backup.parent / "restored"
    ws.owner = uuid4().hex
    ws.state.update(snapshot=str(backup), cluster="db2")
    ws.artifacts = ws.root / "artifacts"
    ws.root.mkdir()
    custody.prepare(ws, backup, saved)
    shutil.copytree(backup / "artifacts", ws.artifacts)
    custody.verify_identity(ws)
    assert custody.seal(ws)
    if mode == "control":
        save(ws.profile.storage / "Control" / (ws.release["head"] + ".json"), dict(sha256="0" * 64))
        with pytest.raises(Hold):
            custody.verify_identity(ws)
        with pytest.raises(Hold):
            custody.verify_backup(backup, saved)
    elif mode == "drill":
        (ws.root / "Receipts" / "loss.json").unlink()
        with pytest.raises(Hold):
            custody.verify_identity(ws)
        (backup / "Quarantine" / ws.case["original_id"] / "dump.vcd").unlink()
        with pytest.raises(Hold):
            custody.verify_backup(backup, saved)
    else:
        (backup / "extra").mkdir()
        with pytest.raises(Hold):
            custody.verify_backup(backup, saved)


def test_wire_bytes_and_published_runner_are_distinct_from_attempt_id(ws):
    drill(ws)
    key = ws.case["replacement_id"]
    runner = ws.publications["events"][0]
    runner["runner_attempt_id"] = key
    with pytest.raises(Hold):
        custody.seal(ws)
    runner["runner_attempt_id"] = ws.inventory["attempts"][key]["attempt_id"]
    path = ws.artifacts / key / "result.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(Hold):
        custody.seal(ws)
