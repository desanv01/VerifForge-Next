"""Public, synchronous single-bit control. No Exercise3 design or board claims."""
from hashlib import sha256
import re


# Inputs (active-high reset, data) and an independent answer key in sampling order.
# Drive during the low phase and observe after each rising edge has settled.
VECTORS = ((1, 0), (1, 1), (0, 1), (0, 0), (0, 1), (1, 1),
           (1, 0), (0, 0), (0, 1), (0, 1), (1, 0), (0, 0))
EXPECTED = (0, 0, 1, 0, 1, 0, 0, 0, 1, 1, 0, 0)


def rtl(variant: str) -> bytes:
    """Return only a fixed, public source. No interpolation of caller input."""
    if variant not in ("O", "K"):
        raise ValueError("unknown reset control")
    reset_value = "d" if variant == "O" else "1'b0"
    return f"""module vf_reset(input wire clk, input wire rst, input wire d, output reg q);
  always @(posedge clk) begin
    if (rst) q <= {reset_value};
    else q <= d;
  end
endmodule
""".encode("ascii")


def check(variant: str, functional: dict) -> dict:
    """Compare a complete trace from the trusted runner, independent of DUT code.

    The runner owns process completion and custody. A digest alone cannot attest
    a simulator invocation. Malformed or shifted samples are invalid evidence,
    whereas a well-formed differing output is a functional failure.
    """
    fields = {"variant", "rtl_sha256", "testbench_sha256", "tool_version", "samples"}
    if type(functional) is not dict or functional.keys() != fields:
        raise ValueError("complete functional evidence required")
    if functional["variant"] != variant or functional["rtl_sha256"] != sha256(rtl(variant)).hexdigest():
        raise ValueError("functional source mismatch")
    bench, tool = functional["testbench_sha256"], functional["tool_version"]
    if (type(bench) is not str or not re.fullmatch("[0-9a-f]{64}", bench)
            or type(tool) is not str or not re.fullmatch(r"Verilator [0-9]+\.[0-9]+[ -~]{0,160}", tool)):
        raise ValueError("invalid simulator or testbench identity")
    samples = functional["samples"]
    if type(samples) is not list or len(samples) != len(VECTORS):
        raise ValueError("incomplete reset trace")
    observed = []
    mismatches = []
    for edge, ((rst, data), expected, sample) in enumerate(zip(VECTORS, EXPECTED, samples, strict=True)):
        if (type(sample) is not dict or sample.keys() != {"edge", "rst", "d", "q"}
                or any(type(v) is not int for v in sample.values())
                or (sample["edge"], sample["rst"], sample["d"]) != (edge, rst, data)
                or sample["q"] not in (0, 1)):
            raise ValueError("unknown, shifted or invalid reset sample")
        observed.append({**sample, "expected": expected})
        if expected != sample["q"]:
            mismatches.append(edge)
    return {
        **functional, "samples": observed, "phase": "functional",
        "scope": "public_vf_reset_only", "verdict": "fail" if mismatches else "pass",
        "first_mismatch": mismatches[0] if mismatches else None,
        "mismatches": mismatches, "trace_file": f"F-{variant}-trace.json",
    }
