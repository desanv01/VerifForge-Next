"""Detect replacement and metadata drift independently on each file API."""
import os
from types import SimpleNamespace

import pytest

from veriforge.core.local_status_investigations import hash_local_status_source


def test_handle_change_during_read_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "reader.py"
    path.write_bytes(b"# test file")
    observed = os.fstat
    calls = 0

    def changed(handle):
        nonlocal calls
        calls += 1
        stat = observed(handle)
        if calls != 2:
            return stat
        fields = {name:getattr(stat,name) for name in dir(stat) if name.startswith("st_")}
        fields["st_ctime_ns"] += 1
        return SimpleNamespace(**fields)

    monkeypatch.setattr(os,"fstat",changed)
    with pytest.raises(ValueError, match="source file changed"):
        hash_local_status_source(path)
    assert calls == 2
