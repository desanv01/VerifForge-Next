"""Installed controller checks. No Docker, tool dispatch or real workspace in these tests."""
from pathlib import Path
import sys
from types import SimpleNamespace
import hashlib
import json
from unittest.mock import Mock
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from daily.support import Hold
    from execution import publications, riscv
    from execution.workspace import _compatible_riscv
    from execution.profile import RISCV, FIFO, for_action
    from execution.runtime import StudyRuntime
finally:
    sys.path.remove(str(ROOT / "scripts"))


def test_isolated_profile_and_mounts():
    assert for_action("riscv-history") == RISCV
    with patch("daily.runtime.local_path", side_effect=Path):
        ws = StudyRuntime(dict(id="a" * 32, root=".", release={}, snapshot="test"), RISCV)
    assert ws.profile.api == "veriforge.api.riscv_workbench"
    assert ws.profile.simulator == "veriforge.core.riscv_transport"
    assert ws.profile.worker == "veriforge.core.riscv_runtime"
    assert ws._mounts("simulator") == {"rpc": True}
    assert ws._mounts("api") == {"socket": False, "control": False, "artifacts": False}
    assert ws._tmpfs("simulator").endswith("exec,size=128m")
    with pytest.raises(Hold, match="read-only"):
        ws.state["phase"] = "ready"
        ws.open(compute=True)
    ws.profile = FIFO
    assert ws._tmpfs("simulator").endswith("exec,size=512m")


def test_partial_publication_and_sealed_files(tmp_path, monkeypatch):
    monkeypatch.setattr(publications, "local_path", lambda path: path.resolve())
    root = tmp_path / "artifacts"
    key = "f993c618-d4b7-48a7-b686-eebdf67123f6"
    directory = root / key
    directory.mkdir(parents=True)
    rows = []
    for item in ("report.json", "manifest.json", "export.zip", "control/smoke.elf"):
        path = directory / item
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(item.encode())
        rows.append([key, "sealed", item, hashlib.sha256(item.encode()).hexdigest(), len(item)])
    versions = [[key, "completed", "sealed", *(row[3] for row in rows[:3])]]
    pending = root / (".pending-" + key + "-ab_0")
    pending.mkdir()
    (pending / "partial").write_bytes(b"incomplete")
    ws = SimpleNamespace(state={"services": {"db": {}}}, root=tmp_path, artifacts=root,
                         owner="1"*32, sql=lambda q: json.dumps(dict(versions=versions, files=rows)), persist=Mock())
    assert publications.reconcile_riscv(ws)
    assert not pending.exists() and next((tmp_path / "Quarantine").rglob("partial")).read_bytes() == b"incomplete"
    extra = directory / "unclaimed"
    extra.mkdir()
    assert not publications.reconcile_riscv(ws)
    extra.rmdir()
    rows[1][1] = "wrong-version"
    assert not publications.reconcile_riscv(ws)
    rows[1][1] = "sealed"
    keep = rows[:]
    rows.clear()
    assert not publications.reconcile_riscv(ws)
    assert directory.is_dir() and ws.persist.call_args.kwargs["publications"]["missing"] == [key]
    rows.extend(keep)
    assert publications.reconcile_riscv(ws)
    (directory / "report.json").write_bytes(b"REPORT.JSON")
    assert not publications.reconcile_riscv(ws)
    assert ws.persist.call_args.kwargs["publications"]["damaged"] == [key]
    assert directory.is_dir()
    (directory / "export.zip").unlink()
    assert not publications.reconcile_riscv(ws)
    assert ws.persist.call_args.kwargs["publications"]["missing"] == [key]


def test_release_switch_requires_prior_reader_compatibility():
    prior = dict(simulator_inputs="p", toolchain="t", versions={"simulator": {"qualification": "q"}})
    _compatible_riscv(prior, dict(prior, head="ui-change"))
    for field in prior:
        with pytest.raises(Hold, match="separate workspace"):
            _compatible_riscv(prior, dict(prior, **{field: "changed"}))


def test_failed_enable_does_not_leak_database(monkeypatch):
    services = {}
    with patch("daily.runtime.local_path", side_effect=Path):
        ws = StudyRuntime(dict(id="a" * 32, root=".", release={}, phase="ready", services=services), RISCV)
    ws.verify_install = Mock()
    ws.stop = Mock()
    ws.ensure_db = Mock(side_effect=lambda: services.update(db={"id": "db"}))
    ws.seal = Mock(return_value=False)
    monkeypatch.setattr(riscv, "capacity", lambda: {"reason": "pressure"})
    with pytest.raises(Hold, match="pressure"):
        ws.open(compute=True)
    ws.ensure_db.assert_not_called()
    ws.stop.assert_not_called()
    monkeypatch.setattr(riscv, "capacity", lambda: {"reason": None})
    with pytest.raises(Hold, match="damaged"):
        ws.open(compute=True)
    ws.stop.assert_called_once_with(cancel=True)


def test_successor_ci_selects_and_requires_real_cases():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    selected = ci.split("          def classify", 1)[1].split("          base =", 1)[0]
    from textwrap import dedent
    scope = {}
    exec(dedent("          def classify" + selected), scope)
    for name in ("src/veriforge/riscv/study.py", "scripts/execution/riscv.py", "infra/app/Dockerfile.riscv",
                 "src/veriforge/api/riscv_workbench.py", "apps/web/src/workbench/riscv/Workbench.tsx"):
        assert scope["classify"]([name])["riscv"]
    assert not scope["classify"](["docs/project/RISCV_STUDIES.md"])["riscv"]
    assert "uses: ./.github/workflows/riscv-acceptance.yml" in ci
    assert "guided, riscv, recovery, vivado]" in ci and "'guided', 'riscv', 'recovery', 'vivado')" in ci
