"""Real Linux arithmetic smoke. CI allowance is independent of installed repair limits."""
import json
from pathlib import Path
import sys
import tempfile

from veriforge.arithmetic import oracle
from veriforge.arithmetic.runner import directed_experiment, run_experiment
from veriforge.contracts import AttemptResult


SIGNATURES = {
    "multiplier_data_bug": ("arithmetic.product", "f76b6e4e6e04da30ade43b83f613130e86924a126b96ea513d6a67bab0710af1"),
    "multiplier_latency_bug": ("arithmetic.valid", "298b01b9da5d68d0376ccf9c4e5e92db313ec7a5504864a2befa1544b2134933"),
}


def main():
    for fixture, expected in (
        ("multiplier_correct", None),
        ("multiplier_data_bug", ("ARITH_PRODUCT", 6, "65025", "1")),
        ("multiplier_latency_bug", ("ARITH_LATENCY", 2, "False", "True")),
    ):
        experiment = directed_experiment(fixture)
        plan = experiment.model_copy(update={
            "budget": experiment.budget.model_copy(update={"wall_time_seconds": 120.0})})
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            result = run_experiment(plan, folder)
            print(fixture, result.execution_status, result.verdict, result.usage, flush=True)
            if (result.execution_status != "completed" or result.usage.cycles != 15 or not result.identity
                    or result.verdict != ("design_mismatch" if expected else "pass_within_scope")
                    or result != AttemptResult.model_validate_json((folder / "result.json").read_bytes())):
                raise SystemExit("Missing or unexpected real simulator result")
            if "--installed" in sys.argv:
                log = (folder / "execution.log").read_text()
                if ("Verilator runtime SHA256SUMS" not in log or "verilated.cpp" in log
                        or not all(token in log for token in ("Vtop__ALL.cpp", "verilator.cpp", " -o multiplier"))):
                    raise SystemExit("Expected fixed runtime, fresh model and link")
            stimulus = json.loads((folder / "stimulus.json").read_bytes())
            observed = json.loads((folder / "observed.json").read_bytes())
            diff = oracle.compare(oracle.expected_trace(stimulus), observed)
            actual = None if not diff else (diff["requirement"], diff["cycle"],
                                             str(diff["expected"]), str(diff["observed"]))
            sig = result.failure_signature
            signature = None if not sig else (sig.requirement_id, sig.first_cycle, sig.expected, sig.observed)
            if (stimulus != oracle.expand(plan) or actual != expected or signature != expected
                    or (sig and (sig.failure_class, sig.signature_hash) != SIGNATURES[fixture])
                    or not (folder / "dump.vcd").stat().st_size):
                raise SystemExit("Arithmetic witness, signature or waveform disagrees")


if __name__ == "__main__":
    main()
