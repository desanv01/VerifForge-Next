"""Simulator-only cycle evidence for the fixed native driver.

Wrap just the clock writes in sim_test.collect. Capture the same settled values
that the driver sees, before issuing its rising edge and after its 5 ns wait.
There is no concurrent sampling coroutine or extra simulator delta cycle.
"""
import json
import os
from pathlib import Path
import sys

from .executable import FirmwarePreparation
from .sim_job import build_recipe, validate_snapshot

ROOT = Path("/tmp/firmware-snapshot")


class _Monitor:
    def __init__(self, dut):
        self.dut = dut
        self.rows = []
        self.clk = self  # collect writes only clk.value; other handles pass through

    def __getattr__(self, name):
        return getattr(self.dut, name)

    def after_edge(self):
        self.rows[-1]["retired"] = bool(int(self.dut.rvfi_valid.value))

    def set_clock(self, high):
        if high:
            dut = self.dut
            valid = bool(int(dut.mem_valid.value))
            request = None
            if valid:
                request = dict(address=int(dut.mem_addr.value), instruction=bool(int(dut.mem_instr.value)),
                               write_strobes=int(dut.mem_wstrb.value), write_data=int(dut.mem_wdata.value))
            self.rows.append(dict(cycle=len(self.rows), resetn=bool(int(dut.resetn.value)), valid=valid,
                                  ready=bool(int(dut.mem_ready.value)), request=request,
                                  read_data=int(dut.mem_rdata.value) if valid else None))
        elif self.rows:
            self.after_edge()
        self.dut.clk.value = high

    value = property(fset=set_clock)


def main():
    from cocotb_tools.runner import get_runner

    if sys.argv[1:] != [str(ROOT)]:
        raise ValueError("Expected one fixed snapshot")
    plan, identities = validate_snapshot(ROOT)
    runner = get_runner("verilator")
    runner.build(**build_recipe(ROOT))
    job = dict(preparation=plan.model_dump(mode="json"), binary=str(ROOT / "firmware.bin"),
               trace=str(ROOT / "observation.json"))
    (ROOT / "simulation-job.json").write_text(json.dumps(job, indent=2))
    (ROOT / "execution-identities.json").write_text(json.dumps(identities, indent=2))
    runner.test(hdl_toplevel="firmware_top", test_module="veriforge.firmware.monitor",
                build_dir=ROOT / "build", test_dir=ROOT,
                extra_env={"VF_FIRMWARE_JOB": str(ROOT / "simulation-job.json")})


if __name__ == "__main__":
    main()
elif os.environ.get("VF_FIRMWARE_JOB") == str(ROOT / "simulation-job.json"):
    import cocotb
    from .sim_test import collect

    @cocotb.test()
    async def observe(dut):
        job = json.loads((ROOT / "simulation-job.json").read_bytes())
        monitor = _Monitor(dut)
        result = await collect(monitor, (ROOT / "firmware.bin").read_bytes(),
                               FirmwarePreparation.model_validate(job["preparation"]))
        monitor.after_edge()
        (ROOT / "observation.json").write_text(result.model_dump_json(indent=2))
        (ROOT / "cycles.json").write_text(json.dumps(dict(
            schema_version="firmware.cycles.v1", samples=monitor.rows), separators=(",", ":")))
