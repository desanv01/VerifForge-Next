"""The reviewed AXI-Lite studies release. No registry or DB imports in the simulator."""
from __future__ import annotations

from pathlib import Path

from veriforge.axi_lite import AxiLiteExperiment, reviewed_contract, runner
from veriforge.contracts import canonical_hash
from veriforge.rtl.runner import digest, encoded

ORIGINAL = "axil_strobe_bug"
CANDIDATE = "axil_registers_correct"
ADAPTER = "rtl.axi_lite.v1"
MAX_BYTES = 4 * 1024 * 1024
SOURCE = runner.ROOT / "targets/axi_lite/registers.sv"
RTL_HASH = "07f980801f8dbc1fc1a361cd7d84e8147e36c9426990d926ad80c3371085aba9"
CHECKER_HASH = "e5e79ca257a56ce14ee98ff71d58bd991cb188ada0b87132c3022af1b149b060"
CONTRACT_HASH = "6e2511a28604b4492580d0b2b88512f8dace18c75e17bb82833ed52785dff903"
SUITE_HASH = "f4a2497105c9f1e88b1cc51196942d7e519989f822a82f63cfc7034b773911c0"
HARNESS = {
    "contracts_hash": "67c6d17e047be8fad4b8caf7fdb41949d206440e1eb6188c7233b94942dc45eb",
    "sim_test_hash": "6f52009d7cf9eb28d3bd9dcacf50a78bdc88a59d38c59b48b17b2cbe78c0c9f4",
    "sim_job_hash": "2391f8ac1c20590a11b6a40254f2f86e2b493b7f73ab8f6779be5f01261150f6",
    "runner_hash": "e1a26db5ff98384ebce692527587ad4932bd94f018b71825af69d3130cb3eb66",
}
SOURCE_HASHES = {
    ORIGINAL: "8bb7323614ad7aee879150885eccdcb792fc2f74dbf5de4d584493a8a77d222b",
    CANDIDATE: "7089968dd17cb16274b3f43b61e4c05dccc57060af51df78de51ffcf58bcfbc9",
}
PLAN_HASHES = (
    "a9549965bf3c0edadde2c93aa887c433d20697eaf8fc15875446edd6bb455ccf",
    "95fb4b9161524777a48c62714184bd7872916fe881c080a6d22524a6406c2f37",
    "db2a7659ee3d72a2d3fad9f7a567b5c2d8e235a065014d8d7c5f7d9906aa5547",
    "32b85c55514b87bf4a42f96dc5a67d6d1ba0157a4b69fd8004e0a72a3b820084",
    "915f7599eaf7d48f7bbe83d4af9f2b5037093793b391c9d3c3f4670a97331777",
    "13dfd5a8ce588de574c76d7ae22825c3607ead653a54b78ecb00033e3a874492",
    "4599294cc0ee9fa1f5d3b54cd695472cb652f2a617b3f06548bf2d9208aa8c46",
)
W_HASH = "e856b08dc9e1fe4d309dabe097d6752aa3bc4cd2d1ded4a79a7f17c03d21ce54"
STIMULUS_HASHES = (
    W_HASH, W_HASH,
    "fe4b778f8080d27f3df5084b635171300c077301580c2ebf303995c0c3889dfb",
    "a4e1f952a7c8488cf279c052af4b920536fb3d8d37db4a9a307c3b94c1a51698",
    "87f13f14b16d2af40810e53030150245a9502dc2d1734fba9d0e55982d234894",
    "43043689379773a6a58f25d2a106eab8c2fc3d9b1929b0f905769b79c5d7f45e",
    "ca208d2e4319f80fc7ad1206b643bfe11f5b11af05b22daf9e5a9f83bba9fd2a",
)


def harness_identity():
    directory = Path(runner.__file__).parent
    return {key: digest((directory / (key.removesuffix("_hash") + ".py")).read_bytes()) for key in HARNESS}


def expand(experiment):
    return [row.model_dump(mode="json") for row in experiment.cycles]


def validate_plan(plan) -> AxiLiteExperiment:
    """Allow only the complete canonical wire form of one of the seven reviewed plans."""
    raw = plan.model_dump(mode="json") if isinstance(plan, AxiLiteExperiment) else plan
    experiment = AxiLiteExperiment.model_validate(raw)
    plan_hash = canonical_hash(experiment)
    if plan_hash not in PLAN_HASHES or encoded(raw) != encoded(experiment.model_dump(mode="json")):
        raise ValueError("Expected an exact reviewed AXI-Lite plan")
    contract = reviewed_contract()
    source_hash = digest(encoded({"source": digest(SOURCE.read_bytes()),
                                  "variant": runner.FIXTURES[experiment.fixture_id],
                                  "parameters": experiment.parameters.model_dump()}))
    if (harness_identity() != HARNESS or contract.checker.sha256 != CHECKER_HASH or canonical_hash(contract) != CONTRACT_HASH
            or source_hash != SOURCE_HASHES[experiment.fixture_id]
            or digest(encoded(expand(experiment))) != STIMULUS_HASHES[PLAN_HASHES.index(plan_hash)]):
        raise ValueError("Installed registers, checker, contract or stimulus differs from the reviewed profile")
    return experiment


def preset(project_id=ORIGINAL):
    if project_id not in (ORIGINAL, CANDIDATE):
        raise ValueError("Only the original and reviewed reference are available")
    plan = runner.witness_experiment("strobe", project_id)
    return validate_plan(plan.model_copy(update={
        "experiment_id": "ci-application-strobe",
        "budget": plan.budget.model_copy(update={"wall_time_seconds": 120.0, "max_artifact_bytes": MAX_BYTES}),
    }))


def suite():
    from veriforge.evidence import build_family_validation_suite

    reviewed = build_family_validation_suite(preset())
    if canonical_hash(reviewed) != SUITE_HASH:
        raise ValueError("The installed AXI-Lite validation suite changed")
    return reviewed


def seven_plans():
    plans = (preset(), *(validate_plan({**case.experiment.model_dump(mode="json"), "fixture_id": CANDIDATE})
                         for case in suite().cases))
    if tuple(map(canonical_hash, plans)) != PLAN_HASHES:
        raise ValueError("The ordered AXI-Lite cases changed")
    return plans


def preview(plan):
    from veriforge.adapters import get_adapter
    from veriforge.evidence.families import stimulus_identity

    experiment = validate_plan(plan)
    adapter = get_adapter(ADAPTER)
    identity = adapter.expected_identity(experiment)
    source = SOURCE.read_bytes()
    fixture = adapter.fixture_source(experiment.fixture_id)
    stimulus = expand(experiment)
    raw = encoded(stimulus)
    if (identity != dict(experiment_hash=canonical_hash(experiment), checker_hash=CHECKER_HASH,
                         contract_hash=CONTRACT_HASH, source_hash=SOURCE_HASHES[experiment.fixture_id])
            or digest(source) != RTL_HASH or fixture["source_file_hash"] != RTL_HASH
            or fixture["variant"] != runner.FIXTURES[experiment.fixture_id]):
        raise ValueError("Installed AXI-Lite adapter differs from reviewed inputs")
    return {"plan": experiment.model_dump(mode="json"), "identity": identity, "source": source.decode(),
            "plan_hash": identity["experiment_hash"], "cycle_count": experiment.cycle_count,
            "stimulus": stimulus,
            "stimulus_sha256": digest(raw), "stimulus_size": len(raw), "sample_count": len(stimulus),
            "canonical_sha256": digest(raw), "applied_cycles_sha256": stimulus_identity(experiment),
            **fixture, **harness_identity()}
