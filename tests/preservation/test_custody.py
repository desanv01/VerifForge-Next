"""Offline custody checks. All archives, volumes and SQL replies here are synthetic."""

import hashlib
import io
import json
import os
import stat
import tarfile
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts.preservation import capture, census, engine, fixtures, journal, readback, workflow


CLUSTER = "7234567890123456789"
RUN = "1" * 32
ROOT = Path(__file__).resolve().parents[2]
EXPORT = "exports/replay-export/archive.zip"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(*extra, control=b"control", version=b"16\n"):
    # Build raw headers independently of the producer, including duplicate names.
    entries = [
        ("data", None), ("data/PG_VERSION", version), ("data/global", None),
        ("data/global/pg_control", control), ("files", None), ("files/proof.txt", b"proof"),
    ]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content, *attributes in [*entries, *extra]:
            item = tarfile.TarInfo(name)
            item.uid = item.gid = 70
            item.mode = 0o700 if content is None else 0o600
            item.type = tarfile.DIRTYPE if content is None else tarfile.REGTYPE
            item.size = len(content or b"")
            for key, value in (attributes[0] if attributes else {}).items():
                setattr(item, key, value)
            tar.addfile(item, io.BytesIO(content or b""))
    return buf.getvalue()


@pytest.fixture
def isolated(monkeypatch):
    # Any unplanned CLI invocation is a test failure, including on refusal paths.
    monkeypatch.setattr(engine.Engine, "call", lambda *a, **kw: pytest.fail("Unexpected engine call"))
    return engine.Engine(RUN, ROOT)


@pytest.mark.parametrize("name", [
    "files/proof.txt", "files/PROOF.txt", "/files/item", "../files/item", "files/../data/item",
    "files/./item", "files//item", "files/report:ads", "files/é", "files/a\\b", "elsewhere",
    "files/missing/item", "files/proof.txt/item", "data/postmaster.pid",
])
def test_reject_unsafe_or_dirty_member(name):
    with pytest.raises(ValueError):
        capture.inventory(archive((name, b"x")))


@pytest.mark.parametrize("attrs", [
    {"type": tarfile.SYMTYPE, "linkname": "proof.txt"},
    {"type": tarfile.LNKTYPE, "linkname": "files/proof.txt"},
    {"type": tarfile.CHRTYPE}, {"type": tarfile.FIFOTYPE},
    {"mode": 0o666}, {"mode": 0o4600}, {"uid": 0}, {"gid": 0},
    {"pax_headers": {"path": "files/proof.txt"}},
])
def test_reject_special_headers(attrs):
    with pytest.raises(ValueError):
        capture.inventory(archive(("files/other", b"", attrs)))


def test_control_and_archive_boundaries(monkeypatch):
    raw = archive()
    rows, files = capture.inventory(raw)
    assert len(rows) == 6 and files == {"proof.txt": b"proof"}
    assert rows["data/global/pg_control"]["sha256"] == sha(b"control")
    for damaged in (b"", raw[:-1], raw[:9 * 512], raw + raw, archive(version=b"15\n")):
        with pytest.raises((ValueError, tarfile.ReadError)):
            capture.inventory(damaged)
    monkeypatch.setattr(capture, "LIMIT", len(raw) - 1)
    with pytest.raises(ValueError):
        capture.inventory(raw)


def test_exclusive_commit_duplicate_metadata_and_hard_links(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    raw = b'{"pin":1,"pin":2}'
    assert capture.commit(path, raw) == sha(raw)
    with pytest.raises(FileExistsError):
        capture.commit(path, b"replace")
    assert path.read_bytes() == raw
    with pytest.raises(ValueError):
        capture.metadata(path)
    alias = tmp_path / "second"
    try:
        alias.hardlink_to(path)
    except PermissionError as exc:
        if getattr(exc, "winerror", None) != 5:
            raise
        # Windows AppContainer may deny even a hardlink in its temporary directory.
        alias = path
        original = Path.lstat
        metadata = list(path.lstat())
        metadata[stat.ST_NLINK] = 2
        monkeypatch.setattr(Path, "lstat", lambda p: os.stat_result(metadata) if p == alias else original(p))
    with pytest.raises(ValueError):
        journal.read_file(alias, len(raw))


def test_symlinked_directory_refused_before_any_write(tmp_path, monkeypatch):
    target = tmp_path / "other"
    target.mkdir()
    alias = tmp_path / "vault"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows without CreateSymbolicLink privilege. Exercise the same refusal
        # using the detection result. Linux exercises an actual directory link.
        alias = target
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == target or original(p))
    with pytest.raises((ValueError, OSError)):
        capture.commit(alias / "manifest.json", b"synthetic")
    assert not list(target.iterdir())


def test_clone_checks_its_own_bytes_before_start(isolated, monkeypatch):
    raw = archive()
    rows, files = capture.inventory(raw)
    pin = sha(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode())
    isolated.create = Mock()
    isolated.database = Mock()
    run = Mock(return_value=raw)
    monkeypatch.setattr(capture, "run", run)
    for target, digest, expected in (
        ("source", pin, files), ("c", pin, files), ("a", "0" * 64, files),
        ("b", pin, {}), ("b", pin, {**files, "extra": b"x"}), ("a", pin, {"proof.txt": b"wrong"}),
    ):
        with pytest.raises(ValueError):
            capture.restore(isolated, target, raw, digest, CLUSTER, expected)
    isolated.create.assert_not_called()
    run.assert_not_called()
    capture.restore(isolated, "a", raw, pin, CLUSTER, files)
    assert [c.args[0] for c in isolated.create.call_args_list] == ["a-db", "a-files"]
    write, verify = run.call_args_list
    assert write.kwargs["data"] == raw and write.kwargs["write"]
    assert verify.args[1] == "a" and not verify.kwargs.get("write")
    run.return_value = archive(control=b"changed")
    with pytest.raises(ValueError):
        capture.restore(isolated, "b", raw, pin, CLUSTER, files)
    isolated.database.assert_not_called()


def test_cold_observation_is_read_only_and_limited_to_selected_pair(isolated):
    isolated.check = Mock()
    isolated.text = Mock(return_value="")
    isolated.call = Mock(return_value=archive())
    with pytest.raises(ValueError):
        capture.observe(isolated, "source", "unknown", {})
    isolated.call.assert_not_called()
    expected = {"proof.txt": b"proof"}
    _, _, count = capture.observe(isolated, "source", CLUSTER, expected)
    assert count == 6
    args = isolated.call.call_args.args
    assert "--read-only" in args and args[args.index("--network") + 1] == "none"
    assert {args[i + 1] for i, flag in enumerate(args) if flag == "-v"} == {
        isolated.volume("source-db") + ":" + engine.DATA + ":ro",
        isolated.volume("source-files") + ":" + capture.FILES + ":ro",
    }
    assert CLUSTER in args
    isolated.call.return_value = archive(("files/extra", b"x"))
    with pytest.raises(ValueError):
        capture.observe(isolated, "source", CLUSTER, expected)


def test_existing_or_mounted_volume_blocks_writes(isolated):
    isolated.text = Mock(return_value="occupied")
    with pytest.raises(ValueError):
        isolated.create("a-db")
    assert isolated.text.call_count == 1
    assert isolated.text.call_args.args[:2] == ("volume", "ls")
    isolated.check = Mock()
    with pytest.raises(ValueError):
        capture.run(isolated, "a", capture.CLEAR, write=True)
    with pytest.raises(ValueError), isolated.database("b"):
        pytest.fail("Occupied mount admitted")


def test_ownership_and_volume_aliases(isolated):
    names = [isolated.volume(n) for n in ("b-db", "b-files")]
    rows = [dict(Name=name, Driver="local", Options=None, Scope="local", Labels={engine.LABEL: RUN},
                 Mountpoint=f"/var/lib/docker/volumes/{name}/_data") for name in names]
    isolated.text = Mock(return_value=json.dumps(rows))
    isolated.check(*names)
    for change in (
        {"Driver": "foreign"}, {"Options": {"type": "bind"}}, {"Labels": {engine.LABEL: "other"}},
        {"Name": names[0]}, {"Mountpoint": rows[0]["Mountpoint"]},
    ):
        isolated.text.return_value = json.dumps([rows[0], {**rows[1], **change}])
        with pytest.raises(ValueError):
            isolated.check(*names)


def test_migration_package_drift_blocks_client(isolated, monkeypatch):
    isolated.text = Mock()
    monkeypatch.setattr(engine, "migration_input", lambda *args: b"changed")
    with pytest.raises(ValueError):
        engine.Database(isolated, "1" * 64).migrate("15", guard="SELECT 1")
    isolated.text.assert_not_called()


def test_migrator_sends_only_frozen_sources_plus_guard(isolated, monkeypatch):
    socket = "f" * 64
    isolated.text = Mock(return_value=json.dumps([{"Name": socket, "Destination": engine.SOCKET}]))
    isolated.call = Mock()
    guard = "SELECT 1"

    def unpack(raw):
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            members = {item.name: tar.extractfile(item).read() for item in tar}
            assert len(members) == len(tar.getnames())
            return members

    # Drift only during guarded packaging. Both surrounding checks would pass.
    monkeypatch.setattr(engine, "migration_input", lambda base, guard="": b"other" if guard else isolated.bundle)
    engine.Database(isolated, "1" * 64).migrate("15", guard=guard)
    sent, = isolated.call.call_args_list
    assert sent.args[-1] == "15edarepairjobs"
    assert socket + ":" + engine.SOCKET + ":ro" in sent.args
    assert unpack(sent.kwargs["data"]) == {**unpack(isolated.bundle), "guard.sql": guard.encode()}


def test_withdrawal_requires_positive_evidence_from_the_database(isolated):
    db = engine.Database(isolated, "1" * 64)
    db.sql = Mock(side_effect=["withdrawn", "", "retained", RuntimeError("disconnected")])
    db.prove_withdrawal()
    query, = db.sql.call_args.args
    assert "pg_roles" in query and "SET LOCAL ROLE vf_upgrade" in query
    with pytest.raises(ValueError):
        db.prove_withdrawal()
    with pytest.raises(ValueError):
        db.prove_withdrawal()
    with pytest.raises(RuntimeError, match="disconnected"):
        db.prove_withdrawal()


def snapshot(start, revision):
    return {
        "revision": revision, "database": dict(name="veriforge", server="160013", cluster=CLUSTER,
                                               collation="C", ctype="C", oid="16384", encoding="UTF8"),
        "schema_sha256": census.SCHEMA_PINS[revision], "roles_sha256": census.ROLE_PIN,
        "tables": {k: census.summarize(v) for k, v in fixtures.expected(start, revision).items()},
        "sequences": [],
    }


@pytest.fixture
def rehearsal(isolated, tmp_path, monkeypatch):
    def prepare(start):
        flow = workflow.Workflow(tmp_path, start, "demo", isolated)
        flow.private.mkdir()
        flow.public.mkdir()
        flow.progress = Mock()
        flow.cancelled = lambda: False
        flow.engine = "mock"
        isolated.text = Mock(return_value="")
        flow.availability = Mock(return_value={"ready": True})
        monkeypatch.setattr(workflow, "engine_pin", lambda e: "mock")
        monkeypatch.setattr(workflow, "capacity", lambda e, root: {})
        return flow
    return prepare


def witnessed(files):
    # Model the SQL projection directly, without the fixture's private row encoder.
    records = []
    for ordinal, version in enumerate(("parent", "child"), 1):
        names = ["report.json", "stimulus.txt", "result.json"]
        prefix = version + "/"
        manifest = {name: sha(files[prefix + name]) for name in names}
        links = [key + "-" + version for key in ("campaign", "attempt", "experiment")]
        envelope = dict(scope="recorded_import", schema="rehearsal.v1", revision=version,
                        manifest=manifest, identity=json.loads(files[prefix + "report.json"])["identity"],
                        parent="" if ordinal == 1 else "parent", attempt=links[1])
        content = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
        for name in names:
            raw = files[prefix + name]
            key = sha(json.dumps([name, version, links[1]], separators=(",", ":")).encode())
            records.append(["rehearsal", "history", version, ordinal, sha(content), content.hex(),
                            name, key, sha(raw), len(raw), raw.hex(), *links])
    return {"sealed": True, "records": records}


@pytest.mark.parametrize("member", ["capture-receipt.json", "clean-boundary.json", "manifest.json", "physical.tar"])
def test_byte_exact_packet_required_before_clone(rehearsal, monkeypatch, member):
    flow = rehearsal("13")
    db = Mock()
    db.sql.return_value = json.dumps(witnessed(flow.art))
    flow.e.database = Mock(return_value=nullcontext(db))
    monkeypatch.setattr(census, "census", lambda sql: snapshot("13", "13"))
    monkeypatch.setattr(capture, "write_files", Mock())
    raw = archive()
    flow.cold = Mock(return_value=(raw, "1" * 64, 6))
    flow.operate("capture", flow.progress, flow.cancelled)
    assert flow.sealed() == raw
    packet = flow.private / member
    # Even whitespace-only changes to pinned metadata invalidate the byte pin.
    packet.write_bytes(packet.read_bytes() + (b"\0" * 512 if member.endswith(".tar") else b"\n"))
    restore = Mock()
    monkeypatch.setattr(capture, "restore", restore)
    with pytest.raises(ValueError):
        flow.operate("restore", flow.progress, flow.cancelled)
    restore.assert_not_called()
    assert flow.checks[-1]["match"] is False
    assert flow.done == ["capture"] and not (flow.private / "restore-completed.json").exists()


def test_out_of_order_cancel_and_changed_engine_leave_no_attempt(rehearsal, monkeypatch):
    with pytest.raises(ValueError):
        workflow.steps("head")
    flow = rehearsal("15")
    flow.capture = Mock()
    with pytest.raises(ValueError):
        flow.operate("migrate", flow.progress, flow.cancelled)
    with pytest.raises(InterruptedError):
        flow.operate("capture", flow.progress, lambda: True)
    monkeypatch.setattr(workflow, "engine_pin", lambda e: "other")
    with pytest.raises(ValueError):
        flow.operate("capture", flow.progress, lambda: False)
    flow.capture.assert_not_called()
    assert not flow.done and not list(flow.private.iterdir())


def adoption(flow):
    flow.before_b = "1" * 64
    flow.cold = Mock(return_value=(b"", flow.before_b, 6))
    flow.snapshots["b"] = snapshot(flow.revision, flow.revision)
    db = Mock()
    witness = json.dumps(witnessed(flow.art))
    db.sql.side_effect = lambda sql: witness if sql == readback.QUERY else "1798765432.456789"
    flow.e.database = Mock(return_value=nullcontext(db))
    return db


@pytest.mark.parametrize("start", ["13", "14", "15"])
def test_adoption_only_on_b_and_no_upgrade_at_15(rehearsal, start, monkeypatch):
    flow = rehearsal(start)
    db = adoption(flow)
    before, after = flow.snapshots["b"], snapshot(start, "15")
    monkeypatch.setattr(census, "census", Mock(side_effect=[before, after]))
    assert flow.steps[3] == ("verify" if start == "15" else "migrate")
    flow.adopt(start != "15")
    flow.e.database.assert_called_once_with("b", readonly=start == "15")
    if start == "15":
        db.migrate.assert_not_called()
        assert not (flow.private / "migration-submission.json").exists()
        assert not (flow.private / "migration-return.json").exists()
    else:
        assert db.migrate.call_count == 1 and db.migrate.call_args.args == ("15",)
        db.prove_withdrawal.assert_called_once_with()
        assert json.loads((flow.private / "migration-return.json").read_bytes())["outcome"] == "acknowledged"
        guard = db.migrate.call_args.kwargs["guard"]
        assert CLUSTER in guard and "1798765432.456789" in guard and census.SCHEMA_PINS[start] in guard
    receipt = json.loads((flow.private / "migration.json").read_bytes())
    assert receipt["delta"] == sorted(after["tables"].keys() - before["tables"].keys())
    assert receipt["action"] == ("no-op" if start == "15" else "upgrade")


def test_changed_storage_or_revision_prevents_submission(rehearsal, monkeypatch):
    flow = rehearsal("14")
    db = adoption(flow)
    flow.cold.return_value = (b"", "2" * 64, 6)
    with pytest.raises(ValueError):
        flow.adopt(True)
    flow.e.database.assert_not_called()
    flow.cold.return_value = (b"", flow.before_b, 6)
    monkeypatch.setattr(census, "census", Mock(return_value=snapshot("13", "13")))
    with pytest.raises(ValueError):
        flow.adopt(True)
    db.migrate.assert_not_called()
    assert not (flow.private / "migration-submission.json").exists()


def test_cancellation_after_guard_preparation_stops_submission(rehearsal, monkeypatch):
    flow = rehearsal("14")
    db = adoption(flow)
    monkeypatch.setattr(census, "census", Mock(return_value=flow.snapshots["b"]))
    flow.cancelled = lambda: db.sql.called
    with pytest.raises(InterruptedError):
        flow.adopt(True)
    db.migrate.assert_not_called()
    assert not (flow.private / "migration-submission.json").exists()


@pytest.mark.parametrize("fault", ["lost-ack", "withdrawal", "verification"])
def test_migration_acknowledgement_survives_later_failures(rehearsal, monkeypatch, fault):
    flow = rehearsal("14")
    db = adoption(flow)
    flow.done = ["capture", "restore", "clone"]
    flow.sealed = Mock()
    before = flow.snapshots["b"]
    submission, result = flow.private / "migration-submission.json", flow.private / "migration-return.json"

    def migrate(target, *, guard):
        request = json.loads(submission.read_bytes())
        assert target == "15" and request["target"] == "b" and request["source"] == "14"
        assert request["pin"] == flow.tip and request["guard"] == sha(guard.encode())
        assert not result.exists()
        if fault == "lost-ack":
            raise TimeoutError("lost-ack")

    def withdrawal():
        assert json.loads(result.read_bytes())["outcome"] == "acknowledged"
        if fault == "withdrawal":
            raise RuntimeError("withdrawal")

    db.migrate.side_effect = migrate
    db.prove_withdrawal.side_effect = withdrawal
    observed = Mock(side_effect=[before, ValueError("verification")])
    monkeypatch.setattr(census, "census", observed)
    original = flow.tip
    with pytest.raises((TimeoutError, RuntimeError, ValueError), match=fault):
        flow.operate("migrate", flow.progress, flow.cancelled)
    receipt = result.read_bytes()
    returned = json.loads(receipt)
    assert returned["outcome"] == ("unknown" if fault == "lost-ack" else "acknowledged")
    assert returned["request"] == sha(submission.read_bytes())
    assert observed.call_count == (2 if fault == "verification" else 1)
    if fault != "lost-ack":
        db.prove_withdrawal.assert_called_once_with()
    assert flow.tip == original and "migrate" not in flow.done
    assert not (flow.private / "migrate-completed.json").exists()
    # Even a direct retry cannot overwrite a started attempt or resubmit it.
    with pytest.raises(FileExistsError):
        flow.operate("migrate", flow.progress, flow.cancelled)
    assert db.migrate.call_count == 1
    assert result.read_bytes() == receipt
    assert "adopted" not in flow.snapshots and not (flow.private / "migration.json").exists()


def test_observed_wrong_membership_is_a_mismatch(monkeypatch):
    monkeypatch.setattr(capture, "run", lambda *a, **k: b"synthetic")
    monkeypatch.setattr(capture, "inventory", lambda raw: ({}, {"unexpected": b"extra"}))
    with pytest.raises(census.EvidenceMismatch):
        capture.observe(None, "a", CLUSTER, fixtures.artifacts())
    def offline(*args, **kwargs):
        raise RuntimeError("engine unavailable")
    monkeypatch.setattr(capture, "run", offline)
    with pytest.raises(RuntimeError, match="engine unavailable"):
        capture.observe(None, "a", CLUSTER, fixtures.artifacts())


def test_logical_copy_may_only_change_cluster_and_oid():
    original = snapshot("14", "15")
    observed = snapshot("14", "15")
    observed["database"].update(cluster="8234567890123456789", oid="16385")
    assert workflow.logical(original) == workflow.logical(observed)
    observed["database"]["collation"] = "other"
    assert workflow.logical(original) != workflow.logical(observed)
    assert original["database"]["cluster"] == CLUSTER


def prepare_recovery(flow, monkeypatch, fault=None):
    after = flow.snapshots["adopted"] = snapshot("15", "15")
    restored = snapshot("15", "15")
    restored["database"]["cluster"] = "8234567890123456789"

    def stopped(name):
        # B's inventory after reopening to dump differs from its pre-dump image.
        return name.encode(), sha(json.dumps({"copy": name}, separators=(",", ":")).encode()), 6

    flow.inventory = stopped("source")[1]
    flow.rollback = stopped("a")[1]
    flow.after_b = stopped("b-before-dump")[1]
    def cold(name):
        return stopped("b-before-dump" if name == "b" and not flow.e.call.called else name)

    flow.cold = Mock(side_effect=cold)
    monkeypatch.setattr(capture, "inventory", lambda raw: ({"copy": raw.decode()}, flow.art))
    monkeypatch.setattr(capture, "observe", Mock(return_value=stopped("c")))
    write = Mock()
    monkeypatch.setattr(capture, "write_files", write)
    observe = Mock(side_effect=[after, after, restored])
    monkeypatch.setattr(census, "census", observe)
    b, c = Mock(cid="b"), Mock(cid="c")

    def inspect(sql):
        if "pg_control_system" in sql:
            return CLUSTER if fault == "same-cluster" else restored["database"]["cluster"]
        if sql == readback.QUERY:
            return json.dumps(witnessed(flow.art))
        assert "pg_tables" in sql
        return "1" if fault == "occupied" else "0"

    c.sql.side_effect = inspect
    flow.e.database = Mock(side_effect=[nullcontext(b), nullcontext(c)])
    flow.e.call = Mock(return_value=b"synthetic dump")
    return write, observe, b, c


@pytest.mark.parametrize("fault", [
    "same-cluster", "occupied", "database.dump", "members.zip", "index.json", "backup-registration.json", None,
])
def test_recovery_requires_fresh_c_and_byte_exact_backup(rehearsal, monkeypatch, fault):
    flow = rehearsal("15")
    write, observe, b, c = prepare_recovery(flow, monkeypatch, fault)

    def substitute(path, limit):
        data = journal.read_file(path, limit)
        return data + b"\n" if path.name == fault else data

    monkeypatch.setattr(workflow, "read_file", substitute)
    if fault is None:
        flow.recover()
        dump, restore = flow.e.call.call_args_list
        assert dump.args[2] == "/usr/local/bin/pg_dump"
        assert restore.args[3] == "/usr/local/bin/pg_restore"
        assert {"--single-transaction", "--exit-on-error", "--schema=public"} <= set(restore.args)
        assert restore.kwargs["data"] == b"synthetic dump"
        assert observe.call_args_list == [call(b.sql), call(b.sql), call(c.sql, restored=True)]
        assert flow.summary["C catalog SHA-256"] == census.RESTORED_15
        assert flow.members == flow.art
        assert flow.backup_registration == sha((flow.private / "backup-registration.json").read_bytes())
        assert flow.backup_index == sha((flow.private / "backup/index.json").read_bytes())
        assert flow.final_b == sha(b'{"copy":"b"}') and flow.final_b != flow.after_b
        return
    with pytest.raises(ValueError):
        flow.recover()
    assert flow.e.call.call_count == 1
    dump = flow.e.call.call_args
    assert dump.args[2] == "/usr/local/bin/pg_dump"
    if fault not in {"same-cluster", "occupied"}:
        write.assert_not_called()
    else:
        assert flow.e.database.call_args_list == [call("b", readonly=True), call("c", fresh=True)]
    assert not (flow.private / "readback-c.json").exists()


def test_query_checks_every_membership_and_link():
    files = fixtures.artifacts()
    packet = witnessed(files)
    sql = Mock(return_value=json.dumps(packet))
    result = readback.independent(sql, files)
    sql.assert_called_once_with(readback.QUERY)
    assert result["sealed"] and result["distinct_keys"] == 6
    assert result["memberships"] == {name: sha(data) for name, data in files.items() if name != EXPORT}
    assert result["versions"] == {item["version"]: item["sha256"] for item in fixtures.history()}
    for index, bad in (
        (0, "other"), (3, 2), (4, "0" * 64), (7, packet["records"][1][7]), (9, 0),
        (10, "00"), (11, "campaign-child"), (12, "attempt-child"), (13, "experiment-child"),
    ):
        changed = witnessed(files)
        changed["records"][0][index] = bad
        with pytest.raises(ValueError):
            readback.independent(lambda _: json.dumps(changed), files)
    for change in ({"sealed": False}, {"records": packet["records"][1:]}):
        with pytest.raises(ValueError):
            readback.independent(lambda _: json.dumps({**packet, **change}), files)
    with pytest.raises(ValueError):
        readback.independent(sql, {**files, EXPORT: workflow.bundle({"extra": b"x"})})


@pytest.mark.parametrize("fault", ["swapped-identities", "conflicting-envelopes"])
def test_same_bytes_cannot_hide_crossed_identity_or_changed_envelope(fault):
    files = fixtures.artifacts()
    packet = witnessed(files)
    parent, child = [r for r in packet["records"] if r[6] == "stimulus.txt"]
    assert parent[10] == child[10] and parent[7] != child[7]
    if fault == "swapped-identities":
        parent[7], child[7] = child[7], parent[7]
    else:
        body = bytes.fromhex(child[5]) + b"\n"
        child[4:6] = [sha(body), body.hex()]
    with pytest.raises(ValueError):
        readback.independent(lambda _: json.dumps(packet), files)


@pytest.mark.parametrize("fault", ["extra", "missing", "changed", "crossed"])
def test_no_publication_of_changed_or_crossed_members(tmp_path, fault):
    files = fixtures.artifacts()
    rows = fixtures.history()
    if fault == "extra":
        files["unregistered.txt"] = b"extra"
    elif fault == "missing":
        del files[EXPORT]
    elif fault == "changed":
        files["child/report.json"] = files["parent/report.json"]
    else:
        # Identical bytes, two distinct registered associations.
        for row in rows:
            other = "child" if row["version"] == "parent" else "parent"
            row["artifacts"][row["artifacts"].index(row["version"] + "/stimulus.txt")] = other + "/stimulus.txt"
    folder = tmp_path / "published"
    with pytest.raises(ValueError):
        readback.publish(folder, {"provenance": "synthetic"}, {"investigations": rows}, files)
    assert not folder.exists()


@pytest.fixture
def publication(rehearsal, monkeypatch):
    flow = rehearsal("15")
    flow.done = list(flow.steps[:-1])
    flow.snapshots["source"] = snapshot("15", "15")
    flow.sealed = Mock()
    prepare_recovery(flow, monkeypatch)
    flow.recover()
    return flow


def test_partial_publication_never_registers_or_reuses_downloads(publication, monkeypatch):
    flow = publication
    folder = flow.public / "files"
    original = flow.tip

    def interrupted(path, data):
        if any(folder.iterdir()):
            raise OSError("out of space")
        return capture.commit(path, data)

    monkeypatch.setattr(readback, "commit", interrupted)
    with pytest.raises(OSError, match="out of space"):
        flow.operate("publish", flow.progress, flow.cancelled)
    staged, = folder.iterdir()
    with pytest.raises(FileExistsError):
        flow.operate("publish", flow.progress, flow.cancelled)
    assert staged.is_file() and flow.tip == original and "publish" not in flow.done
    assert (flow.private / "publish-started.json").is_file()
    assert not (flow.private / "publish-completed.json").exists()
    assert not (flow.private / "preservation.json").exists()


def test_publish_only_checked_artifacts_and_scoped_report(publication):
    flow = publication
    result = flow.operate("publish", flow.progress, flow.cancelled)
    assert flow.done == list(flow.steps)
    receipt = (flow.private / "publish-completed.json").read_bytes()
    assert sha(receipt) == flow.tip
    custody = json.loads(receipt)["custody"]
    for key in ("inventory", "rollback", "final_b", "final_c", "backup_registration", "backup_index"):
        assert custody[key] == getattr(flow, key)
    journal.check_evidence(result, published=True)
    files = flow.public / "files"
    items = result["downloads"]
    assert len(items) == 9 == len(list(files.iterdir()))
    for item in items:
        data = (files / item["id"]).read_bytes()
        assert item["sha256"] == sha(data) and item["size"] == len(data)
    names = {item["name"]: item["id"] for item in items}
    raw = (files / names["preservation.json"]).read_bytes()
    report = json.loads(raw)
    assert report["execution"] == "completed" and report["integrity"] == "match"
    assert report["provenance"] == "synthetic" and report["decision"] == "defer"
    assert report["adoption"] == "inconclusive"
    assert report["history"]["investigations"] == result["investigations"]
    for row, expected in zip(result["investigations"], fixtures.history(), strict=True):
        assert row["artifacts"] == [names[name.replace("/", "-")] for name in expected["artifacts"]]
    with zipfile.ZipFile(files / names["preservation.zip"]) as bundle:
        expected = {**fixtures.artifacts(), "preservation.json": raw}
        assert sorted(bundle.namelist()) == sorted(expected)
        for name, value in expected.items():
            assert bundle.read(name) == value


def test_cancellation_before_download_registration_leaves_no_publication(publication):
    flow = publication
    with pytest.raises(InterruptedError):
        flow.operate("publish", flow.progress, lambda: (flow.private / "comparison.json").exists())
    assert "publish" not in flow.done and not (flow.public / "files").exists()
    assert not (flow.private / "preservation.json").exists()


def test_backup_contents_use_the_exact_authenticated_index(publication, monkeypatch):
    flow = publication
    backup = flow.private / "backup"
    path = backup / "index.json"
    pinned = path.read_bytes()
    dump = b"changed after recovery"
    (backup / "database.dump").write_bytes(dump)
    altered = json.dumps({**json.loads(pinned), "database": sha(dump)}).encode()
    reads = iter((pinned, altered))

    def substitute(file, limit):
        return next(reads) if file == path else journal.read_file(file, limit)

    monkeypatch.setattr(workflow, "read_file", substitute)
    monkeypatch.setattr(capture, "read_file", substitute)
    with pytest.raises(ValueError):
        flow.publish()
    assert not (flow.public / "files").exists()


@pytest.mark.parametrize("fault", [
    "source", "a", "b", "c", "client", "backup-registration.json",
    "backup/index.json", "backup/database.dump", "backup/members.zip",
])
def test_drift_blocks_publication(publication, fault):
    flow = publication
    current = flow.cold.side_effect
    flow.cold.side_effect = lambda copy: (b"", "changed", 6) if copy == fault else current(copy)
    if fault == "c":
        capture.observe.return_value = (b"", "changed", 6)
    if fault.startswith("backup"):
        path = flow.private / fault
        path.write_bytes(path.read_bytes() + b"\n")
    flow.e.text.return_value = "owned" if fault == "client" else ""
    with pytest.raises(ValueError):
        flow.operate("publish", flow.progress, flow.cancelled)
    assert "publish" not in flow.done and not (flow.private / "publish-completed.json").exists()
    assert not (flow.public / "files").exists() and not (flow.private / "preservation.json").exists()
