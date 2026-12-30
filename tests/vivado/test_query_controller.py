"""Offline Q1 boundaries and Windows containment with inert Python children."""
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import sys
from time import time
from uuid import uuid4

import pytest

from scripts.vivado import query


def test_no_default_grant_no_filesystem_effect(monkeypatch):
    monkeypatch.setattr(query, "_private_claim", lambda _: pytest.fail("claim reached"))
    key = str(uuid4())
    with pytest.raises(query._Stop, match="no_current_grant"):
        query.run(key, current=lambda: None)
    now = int(time())
    release = query.release_sha256()
    sample = query.Grant(key, now, now + 120, release, "1" * 64)
    for changes in ({"expires_at": now}, {"issued_at": now + 300}, {"expires_at": now + 1000},
                    {"grant_id": "../other"}, {"isolation_sha256": ""}, {"release_sha256": "2" * 64}):
        with pytest.raises(query._Stop):
            query._authorize(key, replace(sample, **changes), release)


def test_fixed_query_and_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("XILINXD_LICENSE_FILE", "absent")
    monkeypatch.setenv("LM_LICENSE_FILE", "absent")
    monkeypatch.setenv("TEST_SECRET", "absent")
    env = query._environment(tmp_path)
    assert "absent" not in env.values()
    assert env["HOME"] == str(tmp_path / "home")
    assert query._ARGV[6:] == ("-mode", "batch", "-source", "recipe.tcl",
                              "-log", "vivado.log", "-journal", "vivado.jou")
    assert sha256(query._recipe()).hexdigest() == "3e8f46cf77453a4e203554fc76eb355c0370ec7c12bfbafa784d35eb83b8017e"
    assert query._recipe().count(b"get_parts") == 1


def test_parse_exact_markers_only():
    data = (b"  **** SW Build 6511674 on date\n  **** IP Build 6504888 on date\n"
            b"  **** SharedData Build 6501428 on date\nVF_VERSION 2026.1\n"
            b"VF_PART xc7a200tsbg484-1 1\nVF_PART xc7a100tcsg324-1 1\nVF_PART xc7a35tcpg236-1 0\n")
    assert query._observations(data)["counts"]["xc7a200tsbg484-1"] == 1
    for broken in (data + data, data + b"VF_VERSION 2026.1", data.replace(b"6511674", b"6511675"),
                   data.replace(b"484-1 1", b"484-1 0"), data.replace(b"236-1", b"other"),
                   data.replace(b"VF_PART", b"VF_OTHER")):
        with pytest.raises(query._Stop):
            query._observations(broken)


@pytest.mark.parametrize("name,category", [("cache", "cache"), ("tmp", "scratch"), ("other", "output")])
def test_storage_limits(tmp_path, monkeypatch, name, category):
    monkeypatch.setitem(query._LIMITS, category, 8)
    (tmp_path / name).mkdir()
    fixture = tmp_path / name / "example"
    fixture.write_bytes(b"12345678")
    assert query._usage(tmp_path, 0)[category] == 8
    fixture.write_bytes(b"123456789")
    with pytest.raises(query._Stop, match=category + "_limit"):
        query._usage(tmp_path, 0)


windows = pytest.mark.skipif(os.name != "nt", reason="Windows Job Object required")


@windows
def test_claim_is_exclusive_and_kept(tmp_path):
    claim = tmp_path / str(uuid4())
    query._create_private_directory(claim)
    query._write(claim / "receipt.json", b"private inert receipt")
    with pytest.raises(query._Stop, match="claim_unavailable"):
        query._create_private_directory(claim)
    assert (claim / "receipt.json").read_bytes() == b"private inert receipt"


@windows
def test_pin_local_fixture(tmp_path):
    data = b"public inert control"
    example = tmp_path / "control"
    example.write_bytes(data)
    with query._pin(example, sha256(data).hexdigest()):
        with pytest.raises(PermissionError):
            example.write_bytes(b"changed")
    assert example.read_bytes() == data


@windows
@pytest.mark.parametrize("case", [
    "complete", "timeout", "overflow", "withdrawal", "revoke_live", "launcher_only",
    "wrong_path", "wrong_file", "nonzero", "duplicate", "missed_helper",
    "wrong_creation", "lost_membership",
])
def test_inert_owned_tree(tmp_path, monkeypatch, case):
    work = tmp_path / "public"
    work.mkdir()
    # The launcher exits before its child does. Only the unnamed Job should
    # determine when it is safe to finish. Never invoke a shell or vendor.
    body = {
        "timeout": "import time;time.sleep(15)",
        "duplicate": "import time;time.sleep(4)",
        "overflow": "import time;print('x'*4096,flush=True);time.sleep(.25)",
        "withdrawal": "open('unexpected','w').close()",
        "revoke_live": "import time;open('ready','w').close();time.sleep(15)",
        "nonzero": "import time;time.sleep(.3);raise SystemExit(7)",
    }.get(case, "import time,sys;time.sleep(.3);print('ok');print('diag',file=sys.stderr)")
    launcher = ("import subprocess,sys;subprocess.Popen([sys.executable,'-I','-B','-S','-c',"
                + repr(body) + "],stdout=sys.stdout,stderr=sys.stderr,creationflags=subprocess.DETACHED_PROCESS)")
    if case == "launcher_only":
        launcher = "print('ok')"
    if case == "duplicate":
        launcher = launcher + ";" + launcher
    if case == "missed_helper":
        # Simulate a third process exiting between membership observations.
        monkeypatch.setattr(query._LauncherApi, "accounting", lambda self, job:
                            {"total": 3, "active": 0, "terminated": 0})
    if case in ("wrong_creation", "lost_membership"):
        capture = query._LauncherApi.capture_member

        def changed(api, job, pid):
            handle, record = capture(api, job, pid)
            if case == "wrong_creation":
                record["creation_identity"] = (pid, record["creation_identity"][1] + 1)
            else:
                monkeypatch.setattr(api, "in_job", lambda owner, member: False)
            return handle, record

        monkeypatch.setattr(query._LauncherApi, "capture_member", changed)
    child = Path(sys._base_executable).resolve(strict=True)
    monkeypatch.setattr(query, "_EXE", child if case != "wrong_path" else tmp_path / "other.exe")
    monkeypatch.setattr(query, "_EXE_HASH", sha256(child.read_bytes()).hexdigest())
    monkeypatch.setattr(query, "_ARGV", (str(child), "-I", "-B", "-S", "-c", launcher))
    monkeypatch.setattr(query, "_LIVE_SECONDS", 2 if case == "timeout" else 8)
    monkeypatch.setattr(query, "_PIPE_CAP", 1024)
    result = {}

    def current():
        assert (tmp_path / "suspended.json").is_file()
        if case == "withdrawal":
            raise query._Stop("withdrawn")
        if case == "revoke_live" and (work / "ready").exists():
            raise query._Stop("withdrawn")

    with query._pin(child, query._EXE_HASH) as pinned:
        if case == "wrong_file":
            pinned = work.stat()
        if case == "complete":
            out = query._execute(tmp_path, work, current, result, exe_identity=pinned)
            assert out.strip() == b"ok"
            assert (tmp_path / "stderr.bin").read_bytes().strip() == b"diag"
            image = result["executable"]
            assert image["in_job"] and image["pid"] == image["creation_identity"][0]
            assert image["pid"] != result["cleanup"]["pid"] and image["exit_code"] == 0
            assert image["creation_identity"][1] >= result["cleanup"]["creation_identity"][1]
            assert Path(image["image"]) == child and image["sha256"] == query._EXE_HASH
            assert result["job_accounting"] == {"total": 2, "active": 0, "terminated": 0}
        else:
            error = {"timeout": "timeout", "overflow": "pipe_limit",
                     "withdrawal": "withdrawn", "revoke_live": "withdrawn",
                     "launcher_only": "missing_descendant", "wrong_path": "descendant_path",
                     "wrong_file": "descendant_replaced", "nonzero": "descendant_exit",
                     "wrong_creation": "descendant_identity", "lost_membership": "descendant_membership",
                     "duplicate": "ambiguous_descendants|descendant_identity",
                     "missed_helper": "ambiguous_descendants"}
            with pytest.raises(query._Stop, match=error[case]):
                query._execute(tmp_path, work, current, result, exe_identity=pinned)
            if case == "nonzero":
                assert result["exit_code"] == 0 and result["executable"]["exit_code"] == 7
    if case == "wrong_path":
        denied = result["unapproved_child"]
        assert denied["name"] == child.name
        assert len(denied["path_sha256"]) == 64 and "image" not in denied
    cleanup = result["cleanup"]
    assert cleanup["job_assignment_completed"] and not cleanup["errors"]
    assert cleanup["final_member_pids"] == [] and not (work / "unexpected").exists()
    if case != "withdrawal":
        assert result["pipes_drained"] and result["pipes_closed"] and result["cleanup_in_budget"]
        assert result["stdout"]["size"] + result["stderr"]["size"] <= 1024
    if case in ("complete", "timeout"):
        assert len(cleanup["observed_member_pids"]) >= 2


def test_redirected_profile_never_bypasses_container_check(monkeypatch):
    profile = Path("AC") / ("#!sandbox.{" + str(uuid4()) + "}")
    def refuse():
        raise query._Stop("not_isolated")
    monkeypatch.setattr(query, "_container_without_network", refuse)
    with pytest.raises(query._Stop, match="not_isolated"):
        query._storage(profile)
    with pytest.raises(query._Stop, match="unsupported_profile"):
        query._storage(profile.with_name("#!sandbox.invalid"))


@windows
def test_fixed_storage_for_isolated_profile(monkeypatch, tmp_path):
    profile = tmp_path / "AC" / ("#!sandbox.{" + str(uuid4()) + "}")
    checked = []
    monkeypatch.setattr(query, "_container_without_network", lambda: checked.append(True))
    owner = tmp_path / "scripts" / "vivado" / "query.py"
    owner.parent.mkdir(parents=True)
    owner.write_text("inert")
    monkeypatch.setattr(query, "__file__", str(owner))
    folder = tmp_path / ".coordination"
    folder.mkdir()
    if "!" not in str(tmp_path):
        assert query._storage(profile) == folder
    else:
        with pytest.raises(query._Stop, match="unsupported_profile"):
            query._storage(profile)
    assert checked == [True]


def test_early_child_denial_retains_diagnostic(monkeypatch, tmp_path):
    def rejected(*args):
        error = query._Stop("descendant_path")
        error.rejected_image = {"name": "fixture.exe", "path_sha256": "1" * 64}
        error.cleanup_receipt = {"final_member_pids": []}
        raise error

    monkeypatch.setattr(query, "_Tree", rejected)
    receipt = {}
    with pytest.raises(query._Stop, match="descendant_path"):
        query._execute(tmp_path, tmp_path, lambda: None, receipt, exe_identity=None)
    assert receipt["unapproved_child"]["name"] == "fixture.exe"
    assert receipt["cleanup"]["final_member_pids"] == []
