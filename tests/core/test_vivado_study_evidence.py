"""Public rehearsal transport and publication with in-memory doubles only."""
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from veriforge.core import service, vivado_store as store, vivado_transport as transport
from veriforge.vivado import functional, rehearsal


def digest(data):
    return sha256(data).hexdigest()


def observation(side):
    return dict(
        variant=side, rtl_sha256=digest(functional.rtl(side)),
        testbench_sha256=digest(transport.bench()), tool_version="Verilator 5.042 synthetic",
        samples=[dict(edge=i, rst=rst, d=d, q=d if side == "O" or not rst else 0)
                 for i, (rst, d) in enumerate(functional.VECTORS)],
    )


@pytest.fixture
def peer(monkeypatch):
    # Do not open the socket or start the simulator.
    token = object()
    send, receive = Mock(), Mock()
    monkeypatch.setattr(transport, "_connect", lambda: nullcontext(token))
    monkeypatch.setattr(transport, "_send", send)
    monkeypatch.setattr(transport, "_receive", receive)
    monkeypatch.setenv("VF_FIFO_RELEASE", "synthetic-release")
    return token, send, receive


@pytest.mark.parametrize("selection,side", [("original", "O"), ("candidate", "K")])
def test_only_side_and_release_cross_simulator_boundary(peer, selection, side):
    token, send, receive = peer
    receive.return_value = observation(side)
    assert transport.simulate(selection) == receive.return_value
    send.assert_called_once_with(token, {"variant": side, "release": "synthetic-release"}, 8192)
    assert receive.call_args.args[:2] == (token, 8192)
    bench = transport.bench().decode()
    assert bench.count("$display") == bench.count("clk=1; #1;") == 12
    for row in receive.return_value["samples"]:
        assert (f'clk=0; rst={row["rst"]}; d={row["d"]}; #5; clk=1; #1;\n'
                f'    $display("VF {row["edge"]} %b %b %b", rst, d, q);') in bench


def test_no_commands_or_unreviewed_results(peer):
    _, send, receive = peer
    for selection in ("Q", "native", "F-O", "vf_reset.sv"):
        with pytest.raises((KeyError, ValueError)):
            transport.simulate(selection)
    send.assert_not_called()
    for change in ({"tool_version": "Verilator 5.043 synthetic"}, {"tool_version": "Verilator 5.0420 synthetic"},
                   {"testbench_sha256": "0" * 64}, {"rtl_sha256": "0" * 64},
                   {"samples": []}, {"command": "unexpected"}, {"variant": "K"}):
        receive.return_value = {**observation("O"), **change}
        with pytest.raises(ValueError):
            transport.simulate("original")
    receive.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        transport.simulate("candidate")


def test_control_rejects_changed_version_and_malformed_stdout_before_return(monkeypatch):
    # Intercept both file writes and the entire process boundary. This tests the
    # frozen recipe and decoder without invoking a compiler or generating HDL on disk.
    folder = Mock()
    folder.__truediv__ = Mock(return_value=Mock())
    monkeypatch.setattr(transport, "Path", lambda _: folder)
    monkeypatch.setattr(transport.tempfile, "TemporaryDirectory", lambda **_: nullcontext("fixture"))
    command = Mock()
    monkeypatch.setattr(transport, "_command", command)
    expected = observation("K")
    output = "".join("VF {edge} {rst} {d} {q}\n".format(**row) for row in expected["samples"])
    command.side_effect = ["Verilator 5.043 synthetic"]
    with pytest.raises(RuntimeError):
        transport.run_control("K", lambda: False)
    assert command.call_count == 1
    command.reset_mock()
    command.side_effect = [expected["tool_version"], "", output]
    assert transport.run_control("K", lambda: False) == expected
    assert [call.args[0] for call in command.call_args_list] == [
        ["verilator", "--version"],
        ["verilator", "--binary", "--timing", "--top-module", "tb", "-j", "2", "vf_reset.sv", "tb.sv"],
        ["./obj_dir/Vtb"],
    ]
    assert len({call.args[3] for call in command.call_args_list}) == 1
    for bad in (output + "VF 0 1 0 0\n", output.replace("VF 0", "VF 1"), output.replace("VF 0 1", "VF 0 x")):
        command.side_effect = [expected["tool_version"], "", bad]
        with pytest.raises(ValueError):
            transport.run_control("K", lambda: False)


ORIGINAL = dict(id="original-id", study_id="study", parent_id=None, stage="original", status="completed")
CANDIDATE = dict(id="candidate-id", study_id="study", parent_id="original-id", stage="candidate", status="completed")
DECISION = dict(outcome="inconclusive", reason="No board authority")


@pytest.fixture(scope="module")
def evidence():
    files = {}
    for side in "OK":
        files.update(rehearsal.stage("F-" + side, observation(side)))
        files.update(rehearsal.stage("S-" + side))
        files.update(rehearsal.stage("R-" + side))
    return {k: v for k, v in files.items() if k[2] == "O"}, files


def test_zip_is_deterministic_flat_complete_and_bound_to_decision(evidence):
    _, files = evidence
    sealed = store._sealed(files, CANDIDATE, DECISION)
    assert sealed == store._sealed(dict(reversed(files.items())), CANDIDATE, DECISION)
    with ZipFile(BytesIO(sealed["rehearsal.zip"])) as bundle:
        assert bundle.namelist() == sorted([*files, "report.json"])
        assert all(info.external_attr >> 16 == 0o100444 for info in bundle.infolist())
        assert all(bundle.read(name) == sealed[name] for name in bundle.namelist())
        report = json.loads(bundle.read("report.json"))
        assert report["members"] == {name: digest(body) for name, body in files.items()}
        assert report["attempt_id"] == CANDIDATE["id"] and report["parent_id"] == ORIGINAL["id"]
        assert report["human_decision"] == DECISION
        assert report["eligibility"]["native"] is False


def test_refuse_wrong_stage_parent_reserved_or_unbounded_members(evidence):
    original, paired = evidence
    for raw, attempt, decision in (
        (original, CANDIDATE, None), (paired, ORIGINAL, None), (original, ORIGINAL, DECISION),
        (paired, dict(CANDIDATE, parent_id=None), None), (original, dict(ORIGINAL, parent_id="other"), None),
    ):
        with pytest.raises(service.Conflict):
            store._sealed(raw, attempt, decision)
    for name in ("../raw", "a/b", "a\\b", "REPORT.JSON", "rehearsal.zip", "f-o.JSON", "raw.", "a" * 121):
        with pytest.raises(service.Conflict):
            store._sealed({**original, name: b"x"}, ORIGINAL, None)
    for value in (b"", b"x" * (2**20 + 1), bytearray(b"mutable")):
        with pytest.raises(service.Conflict):
            store._sealed({**original, "F-O.json": value}, ORIGINAL, None)


def test_verified_rechecks_both_publications_and_parent_even_after_decision(monkeypatch, evidence):
    original, paired = evidence
    all_rows = {}
    for attempt, raw in ((ORIGINAL, original), (CANDIDATE, paired)):
        db = Mock()
        store.publish(db, attempt, raw)
        if attempt == CANDIDATE:
            store.publish(db, attempt, raw, DECISION)
        rows = all_rows[attempt["id"]] = []
        for i, call in enumerate(db.execute.call_args_list):
            values = call.args[1]
            rows.append(dict(values, id=str(i), sha256=values["digest"]))
    assert [r["name"] for r in rows if r["publication"] == 2] == ["report.json", "rehearsal.zip"]
    monkeypatch.setattr(store, "decision_for", lambda _, ident: DECISION if ident == CANDIDATE["id"] else None)
    monkeypatch.setattr(store, "rows", lambda db, query, id: all_rows[id])
    monkeypatch.setattr(store, "one", lambda db, query, id: ORIGINAL)
    for publication, decision in ((1, None), (2, DECISION)):
        raw, members, _ = store.verified(None, CANDIDATE, publication=publication)
        assert raw == paired and json.loads(members[store.REPORT])["human_decision"] == decision
    for ident, name, number in ((ORIGINAL["id"], "report.json", 1), (CANDIDATE["id"], "report.json", 1),
                                (CANDIDATE["id"], "rehearsal.zip", 2)):
        row = next(r for r in all_rows[ident] if r["name"] == name and r["publication"] == number)
        clean = row.copy()
        row["body"] += b"!"
        with pytest.raises(service.Conflict):
            store.verified(None, CANDIDATE)
        row.update(sha256=digest(row["body"]), size=len(row["body"]))
        with pytest.raises(service.Conflict):
            store.verified(None, CANDIDATE)
        row.update(clean)
    monkeypatch.setattr(store, "one", lambda db, query, id: dict(ORIGINAL, study_id="other"))
    with pytest.raises(service.Conflict):
        store.verified(None, CANDIDATE)
