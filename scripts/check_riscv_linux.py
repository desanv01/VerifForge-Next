"""Four fresh native cases inside the installed, offline Linux simulator."""
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from veriforge.core.riscv_transport import produce, qualification
from veriforge.riscv import study, validation
from veriforge.rtl.runner import encoded, digest


def main():
    if not __debug__ or os.getuid() == 0 or os.environ.get("VF_RISCV_CI") != "installed":
        raise RuntimeError("Run only in the isolated Linux acceptance image")
    destination = Path("/output")
    release = os.environ["VF_RISCV_RELEASE"]
    started = time.monotonic()
    deadline = started + 480
    context = dict(workspace_id=uuid4().hex, job_id=str(uuid4()), release=release)
    tools = qualification()
    os.environ["VF_RISCV_TOOLS_SHA256"] = digest(encoded(tools))
    control = None
    reports = {}
    for case in study.CASES:
        start = time.monotonic()
        if deadline - start < 150:
            raise TimeoutError("Insufficient budget for next case")
        fields = dict(context, attempt_id=str(uuid4()), control=control)
        cancel = threading.Event()
        timer = threading.Timer(min(180, deadline - start), cancel.set)
        timer.start()
        try:
            files = produce(case, tools=tools, cancel_event=cancel, **fields)
            result = validation.verify_case(files, case, **fields)
            if not result["accepted"] or cancel.is_set() or time.monotonic() >= min(deadline, start + 180):
                raise RuntimeError("Unqualified case: " + case)
        finally:
            timer.cancel()
            timer.join()
        if case == "control":
            control = files
        for name, data in files.items():
            path = destination / case / name
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as stream:
                stream.write(data)
        reports[case] = result
        print(case, result["verdict"], result["compared_count"], result["first_divergence"], flush=True)
    summary = dict(schema_version="riscv.linux-studies.v1", **context, tools=tools, cases=reports,
                   seconds=time.monotonic()-started)
    (destination / "study.json").write_bytes(encoded(summary))


if __name__ == "__main__":
    main()
