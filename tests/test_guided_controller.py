"""Offline assertions for the Windows authority outside PostgreSQL."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from daily import backup
    from daily.support import Hold
    from execution.profile import FIFO, GUIDED
    from execution.runtime import StudyRuntime
    from guided import bridge
finally:
    sys.path.remove(str(SCRIPTS))


def grant(number):
    return dict(workspace="one", investigation="investigation", release="release", round=number,
                call=str(number), sha256=f"{number}" * 64)


def test_invocation_is_create_only_even_when_the_database_is_restored(tmp_path):
    first = grant(1)
    second = grant(2)
    bridge._reserve(tmp_path, first)
    with pytest.raises(Hold):
        bridge._reserve(tmp_path, first)
    with pytest.raises(Hold):
        bridge._reserve(tmp_path, second)
    bridge._create(tmp_path / "accepted.json", first)
    for k in ("release", "investigation", "workspace"):
        with pytest.raises(Hold):
            bridge._reserve(tmp_path, {**second, k: "substitution"})
    with pytest.raises(Hold):
        bridge._reserve(tmp_path, {**second, "call": "1"})
    bridge._reserve(tmp_path, second)
    for item in (first, second, grant(3)):
        with pytest.raises(Hold):
            bridge._reserve(tmp_path, item)


def test_corrupt_or_interrupted_ledger_is_a_hold(tmp_path):
    (tmp_path / "1.json").write_bytes(b"{")
    with pytest.raises(Hold):
        bridge._reserve(tmp_path, grant(1))
    with pytest.raises(ValueError):
        bridge._reserve(tmp_path, grant(2))


def test_restored_guided_workspace_has_no_execution_or_spending_authority(tmp_path):
    with patch("daily.runtime.local_path", side_effect=Path):
        ws = StudyRuntime(dict(id="a" * 32, root=tmp_path, mode="live", snapshot="backup",
                               phase="ready", release={}, compute=True), GUIDED)
    with pytest.raises(Hold, match="read-only"):
        ws.open(True)
    with pytest.raises(Hold, match="original"):
        bridge.process(ws)
    assert FIFO.worker == GUIDED.worker and FIFO.simulator == GUIDED.simulator
    assert GUIDED.api != FIFO.api and GUIDED.storage != FIFO.storage
    assert "guided_calls" in ws.count


def test_live_noninteractive_refusal_precedes_any_workspace_or_network_access():
    ws = SimpleNamespace(profile=GUIDED, state=dict(compute=True, snapshot=None, mode="live"))
    with pytest.raises(Hold, match="interactive"):
        bridge.process(ws, True)


def test_census_requires_the_extended_schema_and_all_three_sealed_writers():
    class Done(Exception):
        pass

    def inspect(sql):
        assert "count(*)=3 AND NOT bool_or(rolcanlogin)" in sql
        assert sql.count("('vf_api','vf_worker','vf_guided')") == 2
        assert len(backup._TABLES) == 27 and len(backup._GUIDED_TABLES) == 7
        assert all(("FROM public." + t + " r") in sql for t in backup._TABLES + backup._GUIDED_TABLES)
        raise Done

    with pytest.raises(Done):
        backup._census(SimpleNamespace(profile=GUIDED, sql=inspect), fifo_studies=True)


def test_no_direct_credential_or_opaque_parameters_in_owner_bridge():
    from inspect import signature
    assert list(signature(bridge.process).parameters) == ["ws", "machine"]
    assert set(bridge.sender_pins(SCRIPTS.parent)) == set(bridge.SOURCES)
