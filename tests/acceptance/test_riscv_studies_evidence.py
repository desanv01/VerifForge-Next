"""Exercise the live application path with synthetic envelopes around archived traces.

Only the producer is simulated. Neither this fixture nor its receipts represent a live run.
"""
from io import BytesIO
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest

from tests.acceptance.test_riscv_recovery import CASES, JOBS, canonical, sha, workspace
from tests.riscv.test_study import TOOLS, synthetic
from veriforge.core import riscv_store as store


@pytest.fixture
def installed(workspace, monkeypatch):
    monkeypatch.setenv("VF_RISCV_TOOLS_SHA256", sha(canonical(TOOLS)))
    return workspace


def produce(case, *, cancel_event, control, **context):
    assert not cancel_event.is_set()
    return synthetic(case, context, control)


def audit_bytes(archive, cases):
    """Walk raw producer bytes independently of the product trace parser and comparator."""
    for name, summary in zip(CASES, (item["summary"] for item in cases), strict=True):
        capture = json.loads(archive.read(name + "/dut/rvfi.json"))
        events = capture["events"]
        mutant = name == "mutant"
        assert [e["rvfi_order"] for e in events] == list(range(14 if mutant else 17))
        assert [e["cycle"] for e in events] == [
            11, 14, 17, 20, 23, 26, 29, 34, 39,
            *([44, 47, 50, 53, 58] if mutant else [42, 45, 48, 51, 56, 59, 62, 67])]
        assert capture["cycles"] == events[-1]["cycle"] + 1 == summary["cycles"]
        assert not any(e["rvfi_trap"] or e["rvfi_intr"] for e in events)
        assert [(e["rvfi_mem_addr"], e["rvfi_mem_wmask"], e["rvfi_mem_wdata"])
                for e in events if e["rvfi_mem_wmask"]] == [
                    (0x80000100, 15, 3 if mutant else 2), (0x8000ff00, 15, 3 if mutant else 1)]
        commits = [line.split() for line in archive.read(name + "/reference/commit.log").decode().splitlines()]
        assert commits[17:] == [["core", "0:", "3", "0x80000048", "(0x0000006f)"]] * 239
        assert len(events) == summary["retired_count"] and summary["reference_count"] == 17
        for order, event in enumerate(events):
            commit = commits[order]
            assert int(commit[3], 16) == event["rvfi_pc_rdata"]
            assert int(commit[4][1:-1], 16) == event["rvfi_insn"]
            if event["rvfi_rd_addr"]:
                assert commit[5] == f"x{event['rvfi_rd_addr']}"
                if int(commit[6], 16) != event["rvfi_rd_wdata"]:
                    assert mutant and order == 1
                    assert event["rvfi_pc_rdata"] == 0x80000004 and event["rvfi_insn"] == 0xef010113
                    assert summary["first_divergence"] == dict(
                        order=order, cycle=event["cycle"], expected=int(commit[6], 16),
                        observed=event["rvfi_rd_wdata"], field="rd_value", requirement_id="RISCV_ARCH_RETIREMENT")
                    assert summary["compared_count"] == 2 and summary["verdict"] == "design_mismatch"
                    break
        else:
            assert not mutant and summary["first_divergence"] is None
            assert summary["compared_count"] == 17 and summary["verdict"] == "pass_within_scope"
    control, _, compiled, saved = [item["summary"] for item in cases]
    assert control["identity"] == compiled["identity"]
    changed = {k for k, v in control["identity"].items() if saved["identity"][k] != v}
    assert changed == {"environment_hash"}
    assert saved["replay"] == compiled["replay"] == "exact"
    for case in CASES[2:]:
        for suffix in ("smoke.o", "smoke.elf", "smoke.bin", "dut/rvfi.json", "reference/commit.log",
                       "retirement.json", "comparison.json", "disassembly.json"):
            assert archive.read(case + "/" + suffix) == archive.read("control/" + suffix)
        environment = json.loads(archive.read(case + "/study-environment.json"))
        assert environment["control_origin_sha256"] == sha(archive.read("control/local-origin.json"))
        assert environment["control_version_sha256"] == sha(archive.read("control/study-environment.json"))
        native = json.loads(archive.read(case + "/environment.json"))
        for key in ("assembly_command", "compiler_command"):
            assert bool(native[key]) == (case == "control-replay")
    proof = json.loads(archive.read("control-saved-replay/saved-program.json"))
    assert proof["original_attempt_id"] == control["native_attempt_id"]
    assert proof["original_result_sha256"] == sha(archive.read("control/result.json"))
    assert proof["original_run_identity"] is None


def test_four_case_sql_report_archive_and_history_projection(installed):
    job, _ = installed.approve()
    assert installed.execute(job, produce) == {"accepted": True}
    key = job["id"]
    path = JOBS + "/" + key
    snapshot = installed.snapshot()
    row, = snapshot["riscv_jobs"]
    version, = snapshot["riscv_versions"]
    assert row["id"] == version["job_id"] == key
    assert row["lease"] is row["heartbeat_at"] is None and row["finished_at"] is not None
    assert row["sent_at"] and row["status"] == "completed" and row["outcome"] == "accepted"
    slots = sorted(snapshot["riscv_cases"], key=lambda s: s["ordinal"])
    assert tuple(s["name"] for s in slots) == CASES
    assert len({s["summary"]["native_attempt_id"] for s in slots}) == 4
    assert len({s[k] for s in slots for k in ("attempt_id", "campaign_id")}) == 8
    assert [s["parent_attempt_id"] for s in slots] == [None, None, slots[0]["attempt_id"], slots[0]["attempt_id"]]
    records = snapshot["riscv_artifacts"]
    assert {r["version_id"] for r in records} == {version["id"]}
    assert {r["job_id"] for r in records} == {key}
    index = {r["path"]: r for r in records}
    assert len(index) == len(records)
    report = installed.client.get(path + "/report")
    assert report.status_code == 200 and canonical(report.json()) == report.content
    assert sha(report.content) == index["report.json"]["sha256"] == version["report_sha256"]
    cases = report.json()["cases"]
    for item, slot in zip(cases, slots, strict=True):
        assert item["case"] == slot["name"] and slot["job_id"] == key
        for field in ("attempt_id", "parent_attempt_id", "campaign_id", "summary", "status"):
            assert item[field] == slot[field]
    history = installed.open(compute=False, workspace_id=uuid4().hex)
    assert installed.client.get(path + "/report", headers={"If-None-Match": "*"}).status_code == 401
    export = history.get(path + "/export")
    assert export.status_code == 200 and sha(export.content) == version["export_sha256"]
    assert export.content == (installed.root / key / "export.zip").read_bytes()
    with ZipFile(BytesIO(export.content)) as archive:
        assert sorted(archive.namelist()) == sorted(index.keys() - {"export.zip"})
        assert archive.read("report.json") == report.content
        assert sha(archive.read("manifest.json")) == version["manifest_sha256"]
        for name in archive.namelist():
            raw = archive.read(name)
            assert raw == (installed.root / key / name).read_bytes()
            assert sha(raw) == index[name]["sha256"] and len(raw) == index[name]["size"]
        audit_bytes(archive, cases)
    projection = history.get(path + "/cases/mutant/projection?order=1&radius=0").json()
    assert projection["job_id"] == key and projection["attempt_id"] == slots[1]["attempt_id"]
    assert projection["report_sha256"] == version["report_sha256"]
    assert projection["registers"]["reference"][2]["value"] == 0x8000fef0
    assert projection["registers"]["observed"][2]["value"] == 0x8000fef1
    assert projection["first_divergence"] == cases[1]["summary"]["first_divergence"]
    assert installed.snapshot() == snapshot


def test_architectural_agreement_does_not_make_a_byte_different_replay_exact(installed):
    job, _ = installed.approve()
    dispatched = []

    def changed(case, **kwargs):
        dispatched.append(case)
        files = produce(case, **kwargs)
        if case == "control-replay":
            # Re-seal the native inventory and local envelope. The decoded RVFI,
            # architecture, cycles, checker and all program bytes are unchanged.
            files["dut/rvfi.json"] += b"\n"
            result = json.loads(files["result.json"])
            ref, = (r for r in result["artifacts"] if r["path"] == "dut/rvfi.json")
            ref.update(size_bytes=ref["size_bytes"] + 1, sha256=sha(files["dut/rvfi.json"]))
            result["usage"]["artifact_bytes"] += 1
            files["result.json"] = json.dumps(result, indent=2).encode()
            envelope = json.loads(files["study-environment.json"])
            for name in ("dut/rvfi.json", "result.json"):
                envelope["artifacts"][name] = sha(files[name])
            files["study-environment.json"] = canonical(envelope)
        return files

    assert installed.execute(job, changed) == {"accepted": False}
    assert tuple(dispatched) == CASES[:3]
    view = installed.client.get(JOBS + "/" + job["id"]).json()
    assert (view["status"], view["outcome"], view["integrity"]) == ("failed", "rejected", "verified")
    assert [c["status"] for c in view["cases"]] == ["completed", "completed", "failed", "skipped"]
    summary = view["cases"][2]["summary"]
    assert summary["execution_status"] == "completed" and summary["verdict"] == "pass_within_scope"
    assert summary["replay"] != "exact" and not summary["accepted"]
    assert summary["identity"] == view["cases"][0]["summary"]["identity"]
    assert not any(r["case"] == "control-saved-replay" for r in view["artifacts"])


def test_tamper_denies_previously_cached_download_even_after_rehash(installed):
    job, _ = installed.approve()
    assert installed.execute(job, produce) == {"accepted": True}
    key = job["id"]
    path = JOBS + "/" + key
    before = installed.snapshot()
    version, = before["riscv_versions"]
    files = {r["path"]: r for r in before["riscv_artifacts"]}
    artifact = path + "/artifacts/" + files["control/smoke.elf"]["id"] + "/download"
    original = installed.client.get(artifact)
    assert original.status_code == 200 and sha(original.content) == files["control/smoke.elf"]["sha256"]
    etag = {"If-None-Match": original.headers["etag"]}
    with installed.sessions.begin() as db:
        db.execute(store.artifacts.update().where(store.artifacts.c.path == "control-replay/smoke.elf")
                   .values(version_id=str(uuid4())))
    assert installed.client.get(artifact, headers=etag).status_code == 409
    with installed.sessions.begin() as db:
        db.execute(store.artifacts.update().values(version_id=version["id"]))
    assert installed.snapshot() == before
    bundle = installed.root / key / "export.zip"
    with ZipFile(bundle, "a") as archive:
        archive.writestr("../wrong-attempt", b"not part of this job")
    forged = bundle.read_bytes()
    # Outer size, digest and version pointers now agree. The sealed member set does not.
    with installed.sessions.begin() as db:
        db.execute(store.artifacts.update().where(store.artifacts.c.path == "export.zip")
                   .values(size=len(forged), sha256=sha(forged)))
        db.execute(store.versions.update().values(export_sha256=sha(forged)))
    export = installed.client.get(path + "/export", headers={"If-None-Match": f'"{sha(forged)}"'})
    assert export.status_code == 409
    view = installed.client.get(path).json()
    assert view["integrity"] == "damaged" and view["outcome"] == "inconclusive"
    assert not view["artifacts"] and all(c["summary"] is None for c in view["cases"])
