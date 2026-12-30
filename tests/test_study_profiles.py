"""Check routing and profile separation without launching any services."""
from pathlib import Path
import sys
import json
import hashlib
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from scripts import veriforge as launcher
    from execution import workspace, vivado_host
    from execution.profile import ARITHMETIC, AXI_LITE, FIFO, GUIDED, RISCV, FIRMWARE, VIVADO, MARKERS, PROFILES, for_action
    from execution.runtime import StudyRuntime
finally:
    sys.path.remove(str(Path(__file__).resolve().parents[1]))
    sys.path.remove(str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.mark.parametrize("profile", PROFILES)
def test_workspace_menu_and_default(profile):
    actions = []
    with patch.object(launcher, "display", side_effect=lambda x: actions.append((x.action, x.workspace))), \
            patch("builtins.input", side_effect=["1", "2", "y", "4", "b"]):
        launcher.study_menu(SimpleNamespace(), profile)
    assert actions == [(profile.slug + "-" + name, profile.default) for name in ("history", "enable", "stop")]
    assert all(action in launcher.STUDY_ACTIONS for action, _ in actions)
    assert all(for_action(action) is profile for action, _ in actions)


def test_explicit_top_level_profile_selection():
    assert launcher.STUDY_MENU == {"a": ARITHMETIC, "f": FIFO, "x": AXI_LITE, "g": GUIDED, "i": RISCV, "m": FIRMWARE, "d": VIVADO}
    assert for_action("riscv-restore") == RISCV
    assert for_action("axi_lite-restore") == AXI_LITE
    with pytest.raises(ValueError):
        for_action("unknown-history")
    assert len(set(launcher.STUDY_ACTIONS)) == 13 * (len(PROFILES) - 1) + 1 + len(launcher.RECOVERY_ACTIONS)
    assert for_action("recovery-arm") == launcher.RECOVERY
    assert not {"recovery-recover", "recovery-cancel-stop", "recovery-use-installed"} & set(launcher.STUDY_ACTIONS)
    assert for_action("guided-provider") == GUIDED


@pytest.mark.parametrize("profile", (ARITHMETIC, AXI_LITE))
def test_disjoint_storage_and_control(tmp_path, profile):
    with patch("daily.runtime.local_path", side_effect=Path):
        state = dict(id="a" * 32, root=tmp_path, release={})
        old, new = (StudyRuntime(state, p) for p in (FIFO, profile))
    assert old.prefix != new.prefix and old.control != new.control
    assert "repair_jobs" in new.count and "repair_jobs" not in old.count
    assert old.profile.installed != new.profile.installed
    assert old.profile.worker != new.profile.worker
    assert old.profile.release_env != new.profile.release_env
    assert old.profile.port != new.profile.port


@pytest.mark.parametrize("profile,other", [(a, b) for a in PROFILES for b in PROFILES if a != b])
def test_cross_profile_marker_rejected(tmp_path, profile, other):
    marker = {"id": "b" * 32, "format": other.slug + ".v1"}
    with patch.object(workspace, "read", return_value=marker), pytest.raises(launcher.Hold):
        workspace.select(tmp_path, profile)

@pytest.mark.parametrize("marker", MARKERS)
@pytest.mark.parametrize("profile", PROFILES)
def test_studies_cannot_nest(tmp_path, marker, profile):
    (tmp_path / marker).write_text("{}")
    with pytest.raises(launcher.Hold, match="Nested workspace"):
        workspace.create(tmp_path / "child", "no engine", profile=profile)


@pytest.mark.parametrize("marker", MARKERS)
def test_recorded_workspace_cannot_nest_in_studies(tmp_path, marker):
    from daily.workspace import register
    (tmp_path / marker).write_text("{}")
    with pytest.raises(launcher.Hold, match="separate folder"):
        register(tmp_path / "child", "no engine")


def test_worker_monotonic_health_is_independent_of_shared_readback(monkeypatch):
    import time
    from veriforge.core import arithmetic_runtime as runtime
    t = time.monotonic()
    ready = dict(worker=True, queue=True, simulator=True, export=True)
    monkeypatch.setattr(runtime, "current", lambda: {"compute": True})
    monkeypatch.setattr(runtime, "_worker_deadline", t + 100)
    monkeypatch.setattr(runtime, "_worker_probe", (t, ready))
    assert runtime.readiness() == ready
    monkeypatch.setattr(runtime, "_worker_probe", (t - 8, ready))
    assert not any(runtime.readiness().values())


def test_sealed_ledger_preserves_unpublished_bytes_outside_snapshots(tmp_path):
    from execution.publications import reconcile
    root = tmp_path / "artifacts"
    published, orphan, export, lease = [str(uuid4()) for _ in range(4)]
    sha = hashlib.sha256(b"fixture").hexdigest()
    result = {"artifacts": [{"path": "output", "sha256": sha}]}
    ledger = {"attempts": {published: result}, "exports": {export: [lease, sha]}}
    state = {"services": {"db": {}}}
    ws = SimpleNamespace(root=tmp_path, artifacts=root, state=state, owner=str(uuid4()),
                         sql=lambda _: json.dumps(ledger), persist=state.update)
    for sub in (published, orphan, f".pending-{uuid4()}-test", "exports/" + export):
        (root / sub).mkdir(parents=True)
        (root / sub / "output").write_bytes(b"fixture")
    wire = json.dumps(result, indent=2).encode()
    (root / published / "result.json").write_bytes(wire)
    archive = root / "exports" / export / (lease + ".zip")
    archive.write_bytes(b"fixture")
    with patch("execution.publications.local_path", side_effect=Path):
        state["services"]["worker"] = {}
        with pytest.raises(launcher.Hold):
            reconcile(ws)
        del state["services"]["worker"]
        assert reconcile(ws) and reconcile(ws)
        assert state["publications"] == {"missing": [], "damaged": [], "quarantines": 1}
        receipt, = (tmp_path / "Quarantine").glob("*/inventory.json")
        assert len(json.loads(receipt.read_text())["files"]) == 3
        assert not (root / orphan).exists() and archive.read_bytes() == b"fixture"
        (root / published / "result.json").write_bytes(wire + b" ")
        assert not reconcile(ws) and state["publications"]["damaged"] == [published]
        (root / published / "result.json").write_bytes(wire)
        extra = root / published / "unlisted"
        extra.mkdir()
        assert not reconcile(ws) and state["publications"]["damaged"] == [published]
        extra.rmdir()
        assert reconcile(ws)
        archive.write_bytes(b"changed")
        (root / published / "output").unlink()
        assert not reconcile(ws)
        assert state["publications"]["damaged"] == [export]
        assert state["publications"]["missing"] == [published]
        assert (root / published / "result.json").is_file()


def test_query_summary_can_only_add_a_hold(tmp_path, monkeypatch):
    monkeypatch.setattr(vivado_host, "VIVADO", SimpleNamespace(storage=tmp_path))
    folder = tmp_path / "Reviews"
    folder.mkdir()
    assert vivado_host._query_status() == "unverified"
    for outcome in ("held", "completed"):
        raw = json.dumps(dict(outcome=outcome, reason="descendant_path", receipt="e"*64)).encode()
        (folder / "query.json").write_bytes(raw)
        (folder / "query.sha256").write_text(hashlib.sha256(raw).hexdigest(), encoding="ascii")
        assert vivado_host._query_status() == ("held_image" if outcome == "held" else "unverified")
        (folder / "query.json").write_bytes(raw + b" ")
        assert vivado_host._query_status() == "unverified"
