"""Inside the installed simulator, execute only the fixed A/B firmware matrix."""
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from veriforge.core.firmware_transport import produce, qualification
from veriforge.firmware import study, validation
from veriforge.rtl.runner import digest, encoded


def main():
    if os.environ.get("VF_FIRMWARE_CI") != "installed" or not __debug__:
        raise RuntimeError("Use the hosted firmware controller")
    image = os.environ["VF_FIRMWARE_RELEASE"]
    tools = qualification()
    os.environ["VF_FIRMWARE_TOOLS_SHA256"] = digest(encoded(tools))
    workspace = uuid4().hex
    cases, parents = [], {}
    out = Path("/output")
    for number, case in enumerate(study.CASES):
        if number in (0, 2):
            job = str(uuid4())
            deadline = time.monotonic() + (420 if number == 0 else 960)
        ctx = dict(workspace_id=workspace, job_id=job, release=image, attempt_id=str(uuid4()),
                   parent=parents.get(study.PARENTS[case]))
        expires = min(deadline, time.monotonic() + 180)
        cancel = threading.Event()
        timer = threading.Timer(max(0, expires-time.monotonic()), cancel.set)
        timer.start()
        try:
            files = produce(case, **ctx, cancel_event=cancel, tools=tools)
            result = validation.verify_case(files, case, **ctx)
            validation.projection(files)
            if not result["accepted"] or time.monotonic() >= expires:
                raise RuntimeError(f"Unqualified firmware case {case}")
        finally:
            timer.cancel()
            timer.join()
        for name, data in files.items():
            path = out / case / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
        if case in ("bad", "candidate"):
            parents[case] = files
        cases.append(dict(**result, job_id=job))
        print(case, result["verdict"], result["replay"], result["cycles"], flush=True)
    (out / "study.json").write_bytes(encoded(dict(image=image, workspace_id=workspace, cases=cases)))


if __name__ == "__main__":
    main()
