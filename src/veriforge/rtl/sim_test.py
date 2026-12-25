"""Trusted observation-only driver. Verdict is computed outside the simulator."""
import hashlib
import json
import os
from pathlib import Path
import cocotb
from cocotb.triggers import Timer


@cocotb.test()
async def observe(dut):
    raw = Path(os.environ["VF_STIMULUS"]).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != os.environ["VF_STIMULUS_SHA256"]:
        raise ValueError("stimulus bytes changed before consumption")
    stimulus = json.loads(raw.decode("utf-8"))
    if len(stimulus) != int(os.environ["VF_SAMPLE_COUNT"]):
        raise ValueError("unexpected stimulus length")
    observed = []
    for cycle, inputs in enumerate(stimulus):
        dut.clk.value = 0
        dut.reset.value = int(inputs["reset"])
        dut.wr_en.value = int(inputs["write"])
        dut.rd_en.value = int(inputs["read"])
        dut.wr_data.value = inputs["value"]
        await Timer(5, unit="ns")
        dut.clk.value = 1
        await Timer(5, unit="ns")
        observed.append({"cycle": cycle, "data": int(dut.rd_data.value),
                         "empty": bool(dut.empty.value), "full": bool(dut.full.value)})
    output = Path(os.environ["VF_OBSERVED"])
    output.write_text(json.dumps(observed, indent=2))
    output.with_name("consumed.json").write_text(json.dumps({
        "stimulus_sha256": digest, "stimulus_size": len(raw), "sample_count": len(observed)
    }, sort_keys=True, separators=(",", ":")))
