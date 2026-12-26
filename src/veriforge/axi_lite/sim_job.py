"""Trusted child entrypoint for curated AXI-Lite fixtures."""
from hashlib import sha256
import json
import os
import sys
from pathlib import Path
from cocotb_tools.runner import get_runner


def _support(build):
    """The installed, read-only image ships the five generic runtime objects.
    A standalone build continues to compile its own Verilator runtime.
    """
    directory = Path("/opt/vf-axi_lite-runtime")
    if not directory.is_dir() or Path(__file__).resolve() != Path("/app/src/veriforge/axi_lite/sim_job.py"):
        return []
    manifest = (directory / "SHA256SUMS").read_bytes()
    expected = dict(line.split()[::-1] for line in manifest.decode("ascii").splitlines())
    names = {"verilated" + suffix + ".o" for suffix in ("", "_dpi", "_vpi", "_vcd_c", "_threads")}
    if names != expected.keys():
        raise RuntimeError("Invalid Verilator support inventory")
    for name in sorted(names):
        data = (directory / name).read_bytes()
        if sha256(data).hexdigest() != expected[name]:
            raise RuntimeError("Verilator support changed")
        with (build / name).open("xb") as dest:
            dest.write(data)
    print("Verilator runtime SHA256SUMS", sha256(manifest).hexdigest(), flush=True)
    # verilated.mk makes every global object depend on the new Vtop.mk.
    # Link these as explicit inputs, leaving the generated design and
    # cocotb harness in the normal fresh build rules.
    os.environ["MAKEFLAGS"] += " VM_GLOBAL_FAST= VM_GLOBAL_SLOW="
    return ["-LDFLAGS", " ".join(str(build / name) for name in sorted(names))]


def main():
    job = json.loads(Path(sys.argv[1]).read_text())
    # Rebuild every model. These short traces cost much more to compile
    # than to execute. Pin GNU Make's Verilator C++ optimization settings
    # here so this build policy is part of the recorded job hash.
    waves = job.get("waves", False)
    flags = []
    if waves:
        os.environ["MAKEFLAGS"] = "OPT_GLOBAL=-O0 OPT_FAST=-O0 OPT_SLOW=-O0"
        flags = _support(Path(job["build"]))
    runner = get_runner("verilator")
    runner.build(sources=[job["source"]], hdl_toplevel="axil_registers", build_dir=job["build"],
                 parameters=job["parameters"], build_args=["-Wno-fatal", *flags], waves=waves)
    (Path(job["output"]) / "built.marker").write_text("build completed; verdict pending")
    runner.test(hdl_toplevel="axil_registers", test_module="veriforge.axi_lite.sim_test", build_dir=job["build"],
                test_dir=job["output"], waves=waves,
                extra_env={"VF_STIMULUS": job["stimulus"], "VF_OBSERVED": job["observed"]})


if __name__ == "__main__":
    main()
