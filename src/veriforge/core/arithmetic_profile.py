"""The reviewed arithmetic studies release. No registry or DB imports in the simulator."""
from __future__ import annotations

from pathlib import Path

from veriforge.arithmetic import ArithmeticExperiment, directed_experiment, oracle, reviewed_contract, runner
from veriforge.contracts import canonical_hash
from veriforge.rtl.runner import digest, encoded

ORIGINAL = "multiplier_data_bug"
CANDIDATE = "multiplier_correct"
ADAPTER = "rtl.arithmetic.v1"
MAX_BYTES = 10 * 1024 * 1024
SOURCE = runner.ROOT / "targets/arithmetic/multiplier.sv"
RTL_HASH = "5501b6cd0106d9028451bb298ea89c78547ca8207985fc2e4ce2b92a14ec559a"
CHECKER_HASH = "7e927b441b5d4ab9e4262d114f7372bf508b04d5a02cdc189c3694ed56dd628e"
CONTRACT_HASH = "c0d4141269fec5a2c191fc50339caaf99a9341cd68277abc24d0738317ced003"
SUITE_HASH = "429071fa673c32fbb9cf7701688cfeda2ba7b108ab55a10b4a3a92c1c55beec7"
SOURCE_HASHES = {
    ORIGINAL: "d5a2e5426cccf79dbbf9d847a60535a3d130e003f11d079b2a36293bd62a9fb3",
    CANDIDATE: "9a26cbb691e692540fa9d403b8bbd86cb72e2d66c0a0de0e8e62da82610c2ba2",
}
PLAN_HASHES = (
    "81844c989952096c3fb88a2cd449d6eb8ce1ca4bd442501a05c238cbf7f4c110",
    "548a7b2d099c92693974656392b7bb57273c4b9a3ef894d2b87f5d24f2420b6c",
    "ad64de83c4c359ee4d6587b994c0e90bd72dff8c6a5f05d4c74c69dce2f605af",
    "b1fac4db6f8a97537153b5e3819a375dd49095ba806071012a66097fb9e65372",
    "d9fac869da49938564392b22e1522960e6fef0a050f36a444cdd9bcdf8bbde0a",
    "f3bd4c5fb4865147291d12d3a7dffed3e3f423adec8a117df2572059232622ff",
)
W_HASH = "1929fcd55d3cfe563f1eade388686b1d4bdf3bd9767f32fd18c15746858ab317"
STIMULUS_HASHES = (
    W_HASH, W_HASH,
    "2e5e4e5309b00f290698a6454f42698ed0c459e09d655ef4d0caa1cf7d282bac",
    "1a5f0dac24b2f920a74694cee97ef99f677f52cddc33ee6cef12bc1f0a577e3b",
    "6fdf8b56c12970c51fecdc6d0caa2edee8b3a2ae7742c237950ac1b413a752f9",
    "d6032392ccea0786bf237eaa84271a25899456f02a1085f0c36bab3aecc86596",
)


def harness_identity():
    directory = Path(runner.__file__).parent
    return {key: digest((directory / name).read_bytes()) for key, name in (
        ("runner_hash", "runner.py"), ("driver_hash", "sim_test.py"), ("job_hash", "sim_job.py"))}


def validate_plan(plan) -> ArithmeticExperiment:
    """Allow only the complete canonical wire form of one of the six reviewed plans."""
    raw = plan.model_dump(mode="json") if isinstance(plan, ArithmeticExperiment) else plan
    experiment = ArithmeticExperiment.model_validate(raw)
    plan_hash = canonical_hash(experiment)
    if plan_hash not in PLAN_HASHES or encoded(raw) != encoded(experiment.model_dump(mode="json")):
        raise ValueError("Expected an exact reviewed arithmetic plan")
    contract = reviewed_contract()
    source_hash = digest(encoded({"source": digest(SOURCE.read_bytes()),
                                  "variant": runner.FIXTURES[experiment.fixture_id],
                                  "parameters": experiment.parameters.model_dump()}))
    if (contract.checker.sha256 != CHECKER_HASH or canonical_hash(contract) != CONTRACT_HASH
            or source_hash != SOURCE_HASHES[experiment.fixture_id]
            or digest(encoded(oracle.expand(experiment))) != STIMULUS_HASHES[PLAN_HASHES.index(plan_hash)]):
        raise ValueError("Installed multiplier, checker, contract or stimulus differs from the reviewed profile")
    return experiment


def preset(project_id=ORIGINAL):
    if project_id not in (ORIGINAL, CANDIDATE):
        raise ValueError("Only the original and reviewed reference are available")
    return validate_plan(directed_experiment(project_id))


def suite():
    from veriforge.evidence import build_family_validation_suite

    reviewed = build_family_validation_suite(preset())
    if canonical_hash(reviewed) != SUITE_HASH:
        raise ValueError("The installed arithmetic validation suite changed")
    return reviewed


def six_plans():
    plans = (preset(), *(validate_plan({**case.experiment.model_dump(mode="json"), "fixture_id": CANDIDATE})
                         for case in suite().cases))
    if tuple(map(canonical_hash, plans)) != PLAN_HASHES:
        raise ValueError("The ordered arithmetic cases changed")
    return plans


def preview(plan):
    from veriforge.adapters import get_adapter
    from veriforge.evidence.families import stimulus_identity

    experiment = validate_plan(plan)
    adapter = get_adapter(ADAPTER)
    identity = adapter.expected_identity(experiment)
    source = SOURCE.read_bytes()
    fixture = adapter.fixture_source(experiment.fixture_id)
    stimulus = oracle.expand(experiment)
    raw = encoded(stimulus)
    if (identity != dict(experiment_hash=canonical_hash(experiment), checker_hash=CHECKER_HASH,
                         contract_hash=CONTRACT_HASH, source_hash=SOURCE_HASHES[experiment.fixture_id])
            or digest(source) != RTL_HASH or fixture["source_file_hash"] != RTL_HASH
            or fixture["variant"] != runner.FIXTURES[experiment.fixture_id]):
        raise ValueError("Installed arithmetic adapter differs from reviewed inputs")
    return {"plan": experiment.model_dump(mode="json"), "identity": identity, "source": source.decode(),
            "plan_hash": identity["experiment_hash"], "cycle_count": experiment.cycle_count,
            "stimulus": stimulus, "expected": oracle.expected_trace(stimulus, experiment.parameters.latency),
            "stimulus_sha256": digest(raw), "stimulus_size": len(raw), "sample_count": len(stimulus),
            "canonical_sha256": digest(raw), "applied_cycles_sha256": stimulus_identity(experiment),
            **fixture, **harness_identity()}
