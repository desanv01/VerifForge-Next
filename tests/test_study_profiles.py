"""Check routing and profile separation without launching any services."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from scripts import veriforge as launcher
    from execution import workspace
    from execution.profile import ARITHMETIC, FIFO
    from execution.runtime import StudyRuntime
finally:
    sys.path.remove(str(Path(__file__).resolve().parents[1]))
    sys.path.remove(str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.mark.parametrize("profile", (ARITHMETIC, FIFO))
def test_workspace_menu_and_default(profile):
    actions = []
    with patch.object(launcher, "display", side_effect=lambda x: actions.append((x.action, x.workspace))), \
            patch("builtins.input", side_effect=["1", "2", "y", "4", "b"]):
        launcher.study_menu(SimpleNamespace(), profile)
    assert actions == [(profile.slug + "-" + name, profile.default) for name in ("history", "enable", "stop")]
    assert all(action in launcher.STUDY_ACTIONS for action, _ in actions)


def test_disjoint_storage_and_control(tmp_path):
    with patch("daily.runtime.local_path", side_effect=Path):
        state = dict(id="a" * 32, root=tmp_path, release={})
        old, new = (StudyRuntime(state, profile) for profile in (FIFO, ARITHMETIC))
    assert old.prefix != new.prefix and old.control != new.control
    assert "repair_jobs" in new.count and "repair_jobs" not in old.count
    assert old.profile.installed != new.profile.installed
    assert old.profile.worker != new.profile.worker
    assert old.profile.release_env != new.profile.release_env
    assert old.profile.port != new.profile.port


@pytest.mark.parametrize("profile", (FIFO, ARITHMETIC))
def test_cross_profile_marker_rejected(tmp_path, profile):
    other = ARITHMETIC if profile == FIFO else FIFO
    marker = {"id": "b" * 32, "format": other.slug + ".v1"}
    with patch.object(workspace, "read", return_value=marker), pytest.raises(launcher.Hold):
        workspace.select(tmp_path, profile)

@pytest.mark.parametrize("marker", ["workspace.json", "arithmetic.json", "fifo.json"])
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
