"""Operational data never enters these tests."""
import hashlib
import io
import json
from uuid import uuid4
import zipfile

import pytest

from scripts.preservation.archive_projection import project
from scripts.preservation.historical import Historical


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def sample():
    bodies = {"sample/top.sv": b"module a; endmodule\n", "sample/result.json": b"{}"}
    row = dict(id="campaign", version="campaign", project="saved", parent="", adapter="rtl.fifo.v1",
               sha256=sha(b"plan"), execution="completed", verdict="design_mismatch", attempt="saved",
               experiment=str(uuid4()), events=12, findings=1)
    witness = {k: ("campaign", len(v), sha(v)) for k, v in bodies.items()}
    return dict(workspace="a"*32, campaigns=[(row, bodies)],
                tables=[dict(name="campaigns", rows=1, sha256=sha(b"rows"))],
                checks=[dict(name="Programs", expected="1", observed="1", match=True)],
                unmatched=[(6, sha(b"absent"))], witness=witness)


def test_private_projection(tmp_path):
    data = sample()
    manifest, files = project(**data)
    assert (manifest, files) == project(**data)
    (tmp_path / "archive.json").write_bytes(manifest)
    (tmp_path / "files").mkdir()
    for key, body in files.items():
        (tmp_path / "files" / key).write_bytes(body)
    view = Historical(tmp_path, sha(manifest), "b"*40)
    e = view.public()["evidence"]
    assert len(e["quarantine"]) == 1 and len(e["investigations"]) == 1
    assert len(e["downloads"]) == 4
    members = {item["name"]: view.download(item) for item in e["downloads"]}
    assert members.pop("01-02-top.sv.txt") == data["campaigns"][0][1]["sample/top.sv"]
    report = json.loads(members["verification.json"])
    assert len(report["evidence"]["downloads"]) == 2
    assert report["evidence"]["investigations"] == e["investigations"]
    assert b"sample/" not in manifest and b"absent" not in b"".join(files.values())
    with zipfile.ZipFile(io.BytesIO(members["evidence.zip"])) as archive:
        assert archive.testzip() is None
        assert {k: archive.read(k) for k in archive.namelist()} == {
            f["name"]: files[f["id"]] for f in e["downloads"][:-1]
        }


@pytest.mark.parametrize("change", ["swap", "missing", "altered", "extra", "duplicate", "check"])
def test_reconcile(change):
    data = sample()
    members = data["campaigns"][0][1]
    if change == "swap":
        data["campaigns"][0][0].update(id="other", version="other")
    if change == "missing":
        members.pop("sample/top.sv")
    if change == "altered":
        members["sample/top.sv"] = b"x" * len(members["sample/top.sv"])
    if change == "extra":
        members["new"] = b"unexpected"
    if change == "duplicate":
        data["campaigns"] *= 2
    if change == "check":
        data["checks"][0]["match"] = False
    with pytest.raises(ValueError):
        project(**data)
