"""Windows controller policy with temporary files and synthetic installation receipts only."""
from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from daily import backup
    from daily.support import Hold
    from execution import firmware, publications, workspace
    from execution.profile import FIRMWARE, for_action
    from execution.runtime import StudyRuntime
finally:
    sys.path.remove(str(ROOT / "scripts"))


def test_study_isolation_and_read_only_restore(tmp_path):
    assert for_action("firmware-history") == FIRMWARE
    assert FIRMWARE.default.name == "Firmware MMIO studies" and FIRMWARE.port == 18010
    assert FIRMWARE.api == "veriforge.api.firmware_workbench"
    assert FIRMWARE.worker == "veriforge.core.firmware_runtime"
    assert FIRMWARE.simulator == "veriforge.core.firmware_transport"
    with patch("daily.runtime.local_path", side_effect=Path):
        ws = StudyRuntime(dict(id=uuid4().hex, root=tmp_path, phase="ready", snapshot="restored",
                               services={}, release={}), FIRMWARE)
    assert "firmware_jobs" in ws.count and "cancelling" in ws.count
    assert ws._mounts("simulator") == {"rpc": True}
    assert ws._tmpfs("simulator").endswith("exec,size=128m")
    assert ws._mounts("broker") == {"broker": True}
    assert ws._mounts("api") == {"socket": False, "control": False, "artifacts": False}
    assert ws._mounts("worker") == dict(socket=False, control=False, artifacts=True, rpc=False, broker=False)
    ws.verify_install = pytest.fail
    with pytest.raises(Hold, match="read-only"):
        ws.open(compute=True)


def test_capacity_enforced_before_write_access_but_history_stays_available(tmp_path, monkeypatch):
    with patch("daily.runtime.local_path", side_effect=Path):
        ws = StudyRuntime(dict(id=uuid4().hex, root=tmp_path, phase="ready", services={}, release={}), FIRMWARE)
    ws.verify_install = Mock()
    ws._open_session = Mock(return_value="history")
    monkeypatch.setattr(firmware, "host_memory", lambda: dict(reason=None))
    monkeypatch.setattr(firmware, "cli", lambda *args, **kw: str(2047 * 1024**2))
    monkeypatch.setattr(firmware, "shutil", SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=5120 * 1024**2)))
    with pytest.raises(Hold, match="2 GiB"):
        ws.open(compute=True)
    monkeypatch.setattr(firmware, "shutil", SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=5119 * 1024**2)))
    with pytest.raises(Hold, match="5 GiB"):
        ws.open(compute=True)
    ws._open_session.assert_not_called()
    assert ws.open(compute=False) == "history"
    assert ws._open_session.call_args.args[0] is False


def test_install_rejects_changed_compiler_controller_or_interpreter(monkeypatch):
    monkeypatch.setattr(firmware, "image_id", lambda _: "sha256:" + "1"*64)
    with pytest.raises(Hold, match="compiler"):
        firmware.toolchain()
    module = "scripts/ci_firmware_acceptance.py"
    base = dict(modules={module: "a"*64}, profile=dict(sources={"main.c": "c"*64}))
    simulator = dict(base, qualification=dict(versions=dict(interpreter="/opt/app-venv/bin/python")))
    source = {module: "a"*64, "targets/firmware/executable/main.c": "c"*64}

    def probe(*argv, **kw):
        assert argv[0:3] == ("run", "--pull", "never") and "--read-only" in argv
        assert argv[argv.index("--network") + 1] == "none"
        return json.dumps(simulator if "simulator-image" in argv else base)

    monkeypatch.setattr(firmware, "cli", probe)
    args = ("application-image", "simulator-image")
    assert firmware.inspect_install(*args, source)["simulator"] == simulator
    with pytest.raises(Hold, match="input changed"):
        firmware.inspect_install(*args, {**source, module: "b"*64})
    simulator["modules"] = {module: "b"*64}
    with pytest.raises(Hold, match="inputs differ"):
        firmware.inspect_install(*args, source)
    simulator["qualification"]["versions"]["interpreter"] = "/opt/venv/bin/python"
    with pytest.raises(Hold, match="interpreter"):
        firmware.inspect_install(*args, source)


def test_cold_publication_recovery_keeps_registered_diagnostics_and_quarantines_only_orphans(tmp_path, monkeypatch):
    monkeypatch.setattr(publications, "local_path", lambda path: path.resolve())
    key, version, orphan = str(uuid4()), str(uuid4()), str(uuid4())
    root = tmp_path / "artifacts"
    rows = []
    for name in ("report.json", "manifest.json", "export.zip", "bad-recompile/logs/simulator.stderr.log"):
        path = root / key / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(name.encode())
        rows.append([key, version, name, sha256(name.encode()).hexdigest(), len(name)])
    versions = [[key, "failed", version, *(row[3] for row in rows[:3])]]
    pending = ".pending-" + str(uuid4()) + "-scratch"
    for directory in (pending, orphan):
        (root / directory).mkdir()
        (root / directory / "partial").write_bytes(directory.encode())

    def sql(query):
        assert all(name in query for name in ("firmware_jobs", "firmware_versions", "firmware_artifacts"))
        return json.dumps(dict(versions=versions, files=rows))

    ws = SimpleNamespace(state=dict(services={"db": {}}), root=tmp_path, artifacts=root,
                         owner=uuid4().hex, sql=sql, persist=Mock())
    assert publications.reconcile_study(ws, "firmware")
    quarantine, = (tmp_path / "Quarantine").iterdir()
    assert list(root.iterdir()) == [root / key]
    for directory in (pending, orphan):
        assert (quarantine / "retained" / directory / "partial").read_bytes() == directory.encode()
    inventory = json.loads((quarantine / "inventory.json").read_bytes())
    assert inventory["workspace"] == ws.owner
    assert inventory["files"] == {f"{d}/partial": sha256(d.encode()).hexdigest() for d in (pending, orphan)}
    rows[-1][1] = str(uuid4())
    assert not publications.reconcile_study(ws, "firmware")
    assert ws.persist.call_args.kwargs["publications"]["damaged"] == [key]
    assert (root / key / "report.json").is_file()
    rows[-1][1] = version
    (root / key / "manifest.json").unlink()
    assert not publications.reconcile_study(ws, "firmware")
    assert ws.persist.call_args.kwargs["publications"]["missing"] == [key]


def test_cold_census_includes_review_and_all_firmware_tables():
    expected = {"firmware_" + name for name in ("slot", "jobs", "cases", "events", "versions", "artifacts", "reviews")}
    tables = {k: {} for k in set(backup._TABLES) | expected}

    def sql(query):
        assert all(f"FROM public.{name} " in query for name in expected)
        assert "riscv_jobs" not in query and "count(*)=34" in query
        assert "usename IN ('vf_api','vf_worker')" in query
        return json.dumps(dict(tables=tables, definitions=[], sealed=True, schema_sha256=sha256(b"[]").hexdigest()))

    ws = SimpleNamespace(profile=FIRMWARE, sql=sql)
    assert len(backup._census(ws, fifo_studies=True)["tables"]) == 34
    del tables["firmware_reviews"]
    with pytest.raises(Hold, match="invalid schema"):
        backup._census(ws, fifo_studies=True)


@pytest.mark.parametrize("field", ["simulator", "toolchain", "simulator_inputs", "versions", "image", "head"])
def test_switch_uses_current_backup_and_preserves_evidence_compatibility(tmp_path, monkeypatch, field):
    old = dict(profile="firmware", engine="local", pg="database", policy="policy", head="old",
               image="old-app", simulator="image", toolchain="compiler", simulator_inputs="pins", versions="qualification")
    new = dict(old, **{field: "changed"})
    monkeypatch.setattr(firmware, "reader_identity", lambda image: [image])
    ws = SimpleNamespace(state=dict(services={}, release=old, phase="ready"), owner=uuid4().hex, artifacts=tmp_path,
                         release=old, verify_install=Mock(), ensure_db=Mock(), persist=Mock(), stop=Mock())
    saved = dict(id=ws.owner, artifacts={}, census={"rows": 4})
    monkeypatch.setattr(workspace, "local_path", Path)
    monkeypatch.setattr(workspace, "exclusive", lambda _: nullcontext())
    monkeypatch.setattr(workspace, "select", lambda *_: ws)
    monkeypatch.setattr(workspace, "engine", lambda: "local")
    monkeypatch.setattr(workspace, "read", lambda _: new)
    monkeypatch.setattr(workspace, "snapshot_info", lambda *_: (saved, b"synthetic"))
    monkeypatch.setattr(workspace, "_census", lambda *args, **kwargs: {"rows": 4})
    command = SimpleNamespace(action="firmware-use-installed", workspace=tmp_path)
    if field == "head":
        assert workspace.run(command) == {"state": "selected", "release": "changed"}
        ws.persist.assert_called_once_with(previous=old, release=new)
    else:
        with pytest.raises(Hold, match="separate workspace"):
            workspace.run(command)
        ws.persist.assert_not_called()
        assert ws.release == old
    ws.stop.assert_called_once_with()


def test_custom_workspace_free_space_is_checked(monkeypatch, tmp_path):
    monkeypatch.setattr(firmware, "host_memory", lambda: dict(reason=None))
    monkeypatch.setattr(firmware, "cli", lambda *args, **kw: str(4096 * 1024**2))
    monkeypatch.setattr(firmware, "shutil", SimpleNamespace(disk_usage=lambda path:
                        SimpleNamespace(free=(1024 if path == tmp_path else 6000) * 1024**2)))
    assert firmware.capacity()["reason"] is None
    assert "5 GiB" in firmware.capacity(tmp_path)["reason"]


def test_schema_drift_blocks_recovery_before_admin_or_login(monkeypatch):
    controller = SimpleNamespace(profile=FIRMWARE, state={"schema": "a"*64},
                                 sql=Mock(return_value="0"), admin=Mock())
    census = Mock(return_value={"schema_sha256": "b"*64})
    monkeypatch.setattr(backup, "_census", census)
    with pytest.raises(Hold, match="schema changed"):
        StudyRuntime.seal(controller)
    census.assert_called_once_with(controller, fifo_studies=True)
    controller.admin.assert_not_called()
    assert all(" LOGIN" not in call.args[0] for call in controller.sql.call_args_list)


def test_rejected_firmware_seal_still_stops_database_and_socket(tmp_path, monkeypatch):
    from daily.runtime import Runtime

    ws = StudyRuntime.__new__(StudyRuntime)
    ws.profile = FIRMWARE
    ws.state = dict(volumes={"socket": "owned"}, services={"db": {}}, phase="ready", compute=True)
    ws.control = tmp_path
    ws.ensure_db = Mock()
    ws.persist = Mock()
    ws.seal = Mock(side_effect=Hold("schema changed"))
    stopped = Mock()
    monkeypatch.setattr(Runtime, "stop", stopped)
    with pytest.raises(Hold, match="schema changed"):
        ws.stop(cancel=True)
    ws.persist.assert_called_once_with(compute=False)
    stopped.assert_called_once_with()


@pytest.mark.parametrize("image", ["firmware:latest", "--privileged", "sha256:" + "x"*64, None])
def test_reader_probe_only_accepts_pinned_images(monkeypatch, image):
    monkeypatch.setattr(firmware, "image_id", pytest.fail)
    monkeypatch.setattr(firmware, "cli", pytest.fail)
    with pytest.raises(Hold, match="pinned firmware reader image"):
        firmware.reader_identity(image)
