"""Independent checks of the retained traces. These observations contain no fresh timing samples."""
import json
from pathlib import Path

import pytest

from veriforge.firmware import study, validation
from veriforge.firmware.harness import HarnessOutput, check_observation

SAVED = Path(__file__).resolve().parents[2] / "docs/evidence/firmware/2026-10-30"

# Bus sequence, cycle, retirement order, word offset, strobes, raw data, source line.
CONTROL = ((15, 53, 12, 0, 15, 0x11223344, 13), (17, 58, 13, 0, 0, 0x11223344, 14))
BAD = CONTROL + ((31, 95, 22, 8, 15, 0x55667788, 15), (37, 115, 27, 4, 0, 0, 8))
RESTORED = CONTROL + (
    (29, 90, 21, 4, 15, 0x55667788, 15), (34, 107, 25, 4, 0, 0x55667788, 8),
    (41, 130, 31, 8, 15, 0xAABBCCDD, 18), (45, 141, 34, 8, 2, 0x11111111, 19),
    (47, 146, 35, 8, 0, 0xAABB11DD, 20),
    (55, 169, 42, 12, 15, 0x13579BDF, 21), (58, 177, 44, 12, 0, 0x13579BDF, 22),
)


@pytest.mark.parametrize("name", ["control", "bad", "candidate", "bad-replay", "candidate-replay"])
def test_raw_bus_retirement_and_byte_effects_match_projected_rows(name):
    bad = name.startswith("bad")
    case = SAVED / name
    capture = json.loads((case / "observation.json").read_bytes())
    image = (case / "firmware.bin").read_bytes()
    words = {0x80000000 + i: int.from_bytes(image[i:i+4], "little") for i in range(0, len(image), 4)}
    bus, rvfi = capture["transfers"], capture["events"]
    assert capture["termination"] == "completion_store_retired"
    assert (len(bus), len(rvfi), capture["cycles"]) == ((54, 39, 166) if bad else (72, 55, 218))
    assert [t["sequence"] for t in bus] == list(range(len(bus)))
    assert [r["rvfi_order"] for r in rvfi] == list(range(len(rvfi)))
    assert (bus[0]["cycle"], rvfi[0]["cycle"], rvfi[0]["rvfi_pc_rdata"]) == (7, 11, 0x80000000)
    assert all(words[r["rvfi_pc_rdata"]] == r["rvfi_insn"] for r in rvfi)
    assert (bus[-1]["address"], bus[-1]["write_strobes"], bus[-1]["write_data"]) == (0x8000FF00, 15, 2 if bad else 1)
    assert bus[-1]["cycle"] + 1 == rvfi[-1]["cycle"] == capture["cycles"] - 1
    third = rvfi[22 if bad else 21]
    assert (third["rvfi_pc_rdata"], third["rvfi_insn"]) == (
        (0x800000A0, 0x00942423) if bad else (0x80000098, 0x0087A223))
    projected = validation.transactions(HarnessOutput.model_validate(capture), image, words)
    peripheral = [t for t in bus if 0x40000000 <= t["address"] < 0x40000010]
    memory = bytearray(16)
    for i, (spec, t, row) in enumerate(zip(BAD if bad else RESTORED, peripheral, projected, strict=True)):
        seq, cycle, order, offset, strobes, value, line = spec
        address = 0x40000000 + offset
        assert (t["sequence"], t["cycle"], t["address"], t["write_strobes"]) == (seq, cycle, address, strobes)
        assert not t["instruction"] and t["write_data" if strobes else "read_data"] == value
        r = rvfi[order]
        assert (r["cycle"], r["rvfi_mem_addr"], r["rvfi_mem_wmask"]) == (cycle+1, address, strobes)
        assert r["rvfi_mem_rmask"] == (0 if strobes else 15)
        assert r["rvfi_mem_wdata" if strobes else "rvfi_mem_rdata"] == value
        before = int.from_bytes(memory[offset:offset+4], "little")
        assert t["read_data"] == before
        for lane, byte in enumerate(value.to_bytes(4, "little")):
            if strobes & (1 << lane):
                memory[offset + lane] = byte
        assert (row["model_before"], row["model_after"]) == (before, int.from_bytes(memory[offset:offset+4], "little"))
        assert (row["mmio_sequence"], row["order"], row["retirement_cycle"]) == (i, order, cycle+1)
        assert row["source"] == ("independent_probe.S" if i == 3 else "main.c") and row["line"] == line
        assert row["effective_address"] == address + int(strobes == 2)
        assert row["width_bits"] == (8 if strobes == 2 else 32)
        assert row["expected_address"] == 0x40000000 + RESTORED[i][3]
        assert row["expected_data"] == (0x1100 if i == 5 else RESTORED[i][5])
    assert memory[4:12] == bytes.fromhex("0000000088776655" if bad else "88776655dd11bbaa")


@pytest.mark.parametrize("fault", ["wrong-data", "wrong-lane", "reordered"])
def test_consistent_bus_and_retirement_can_still_violate_the_contract(fault):
    raw = json.loads((SAVED / "control/observation.json").read_bytes())
    bus, events = raw["transfers"], raw["events"]
    if fault == "wrong-data":
        bus[29]["write_data"] = events[21]["rvfi_mem_wdata"] = 0x55667789
    elif fault == "wrong-lane":
        bus[45]["write_strobes"] = events[34]["rvfi_mem_wmask"] = 4
    else:
        for field, rvfi_field in (("address", "rvfi_mem_addr"), ("write_data", "rvfi_mem_wdata")):
            bus[41][field], bus[55][field] = bus[55][field], bus[41][field]
            events[31][rvfi_field], events[42][rvfi_field] = events[42][rvfi_field], events[31][rvfi_field]
    result = check_observation(HarnessOutput.model_validate(raw), study.plan("control"))
    assert result.execution_status == "completed" and result.verdict == "design_mismatch"
    assert result.first_mmio_sequence == {"wrong-data": 2, "wrong-lane": 5, "reordered": 4}[fault]
