"""Offline FIFO profile checks with synthetic pins and an in-memory queue."""
import asyncio
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from veriforge.contracts import EvidenceIdentity
from veriforge.core import fifo_evidence, fifo_execution, fifo_runtime
from veriforge.evidence import workflow
from veriforge.rtl import runner, sim_test


def test_custom_sequence_drives_exact_saved_bytes(tmp_path, monkeypatch):
    plan = fifo_evidence.preset("fifo_correct").model_dump(mode="json")
    plan["operations"] = [
        {"op": "reset"}, {"op": "write", "value": 10},
        {"op": "cycle", "read": True, "write": True, "value": 20},
        *({"op": "write", "value": n} for n in (30, 40, 50, 60)),
        *({"op": "read"} for _ in range(5)), {"op": "idle", "cycles": 2},
    ]
    preview = fifo_evidence.preview(plan)
    stimulus = preview["stimulus"]
    raw = json.dumps(stimulus, indent=2).encode()
    digest = sha256(raw).hexdigest()
    assert digest != preview["canonical_sha256"]
    experiment = fifo_evidence.validate_plan(plan)
    assert runner.stimulus_for(experiment, raw) == (raw, stimulus)
    for altered in (raw.replace(b'"reset": true', b'"reset": 1', 1),
                    raw.replace(b'"reset": true', b'"reset": true, "reset": true', 1)):
        with pytest.raises(ValueError):
            runner.stimulus_for(experiment, altered)

    source, output = tmp_path / "stimulus.json", tmp_path / "observed.json"
    source.write_bytes(raw)
    monkeypatch.setenv("VF_STIMULUS", str(source))
    monkeypatch.setenv("VF_STIMULUS_SHA256", digest)
    monkeypatch.setenv("VF_SAMPLE_COUNT", "14")
    monkeypatch.setenv("VF_OBSERVED", str(output))
    pins = "clk reset wr_en rd_en wr_data rd_data empty full".split()
    dut = SimpleNamespace(**{pin: SimpleNamespace() for pin in pins})
    # Hand-derived post-edge samples for the custom case. No HDL is running.
    data = [0, 0, 10, 10, 10, 10, 10, 20, 30, 40, 50, 50, 50, 50]
    driven = []

    async def tick(delay, *, unit):
        if dut.clk.value:
            i = len(driven)
            driven.append((dut.reset.value, dut.wr_en.value, dut.rd_en.value, dut.wr_data.value))
            dut.rd_data.value, dut.empty.value, dut.full.value = data[i], i == 0 or i >= 10, i in (5, 6)

    monkeypatch.setattr(sim_test, "Timer", tick)
    asyncio.run(sim_test.observe.func(dut))
    assert driven == [(s["reset"], s["write"], s["read"], s["value"]) for s in stimulus]
    assert json.loads((tmp_path / "consumed.json").read_bytes()) == {
        "stimulus_sha256": digest, "stimulus_size": len(raw), "sample_count": 14,
    }
    identity = EvidenceIdentity(**preview["identity"], environment_hash="0" * 64)
    trace, failure = runner.check_observations(experiment, stimulus, json.loads(output.read_bytes()), identity)
    assert failure is None and [row.observed_data for row in trace] == data
    assert trace[2].read_accepted and trace[2].write_accepted and not trace[6].write_accepted
    assert trace[-1].operation_index == trace[-2].operation_index == 12
    source.write_bytes(runner.encoded(stimulus))
    with pytest.raises(ValueError, match="stimulus bytes"):
        asyncio.run(sim_test.observe.func(dut))
    assert len(driven) == 14


def test_malformed_tail_invalidates_earlier_design_mismatch():
    experiment = fifo_evidence.preset("fifo_reset_bug")
    preview = fifo_evidence.preview(experiment)
    identity = EvidenceIdentity(**preview["identity"], environment_hash="0" * 64)
    observed = [{k: row[k] for k in ("cycle", "empty", "full", "data")} for row in preview["expected"]]
    observed[14]["empty"] = False
    _, failure = runner.check_observations(experiment, preview["stimulus"], observed, identity)
    assert (failure.failure_class, failure.first_cycle) == ("fifo.empty", 14)
    for tail in ([], [observed[-2]], [{"data": 123}], [dict(observed[-1], data=256)],
                 [dict(observed[-1], data=False)], [dict(observed[-1], empty=1)],
                 [dict(observed[-1], full=0)], [dict(observed[-1], cycle=17.0)]):
        with pytest.raises(ValueError):
            runner.check_observations(experiment, preview["stimulus"], observed[:-1] + tail, identity)


def test_dispatch_and_delivery_recheck_job_and_control(tmp_path, monkeypatch):
    control = tmp_path / "session.json"
    raw = json.dumps({"compute": True, "expires_at": 200, "generation": "one"}).encode()
    control.write_bytes(raw)
    monkeypatch.setattr(fifo_runtime, "CONTROL", control)
    monkeypatch.setattr(fifo_runtime, "time", SimpleNamespace(time=lambda: 100))
    monkeypatch.setenv("VF_SESSION_SHA256", sha256(raw).hexdigest())
    execute = Mock(return_value={"accepted": True})
    monkeypatch.setattr(fifo_execution, "execute_attempt", execute)
    queue = Mock()
    dispatcher = fifo_runtime.Dispatcher(queue)
    key = str(uuid4())
    dispatcher.enqueue(key)
    queue.enqueue.assert_called_once_with(fifo_runtime.TARGET, "attempt", key,
                                          job_timeout=165, result_ttl=0, failure_ttl=60)
    assert fifo_runtime.deliver("attempt", key) == {"accepted": True}
    for kind, ident in (("planner", key), ("attempt", key.replace("-", ""))):
        with pytest.raises(RuntimeError):
            dispatcher.send(kind, ident)
        assert fifo_runtime.deliver(kind, ident) == {"accepted": False}
    control.write_bytes(raw.replace(b"one", b"two"))
    with pytest.raises(RuntimeError):
        dispatcher.enqueue(key)
    assert fifo_runtime.deliver("attempt", key) == {"accepted": False}
    queue.enqueue.assert_called_once()
    execute.assert_called_once()


def test_archive_reader_refuses_changed_inventory_crc_and_excess_bytes(monkeypatch):
    files = {name: b"fixture" for name in workflow.FIFO_MEMBERS}
    archive = workflow.fifo_archive(files)
    assert workflow.read_fifo_archive(archive) == files
    for damaged in (archive.replace(b"fixture", b"damaged", 1), archive + b"trailer",
                    archive.replace(b"manifest.json", b"../other.json")):
        with pytest.raises(ValueError):
            workflow.read_fifo_archive(damaged)
    monkeypatch.setattr(workflow, "FIFO_ZIP_LIMIT", len(archive) - 1)
    with pytest.raises(ValueError, match="length"):
        workflow.read_fifo_archive(archive)
