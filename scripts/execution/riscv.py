"""Verify the installed RV32I toolchain without fetching, building or executing project input."""
import ctypes
import json

from daily.support import cli, image_id, require

# A release pins an exact, independently inventoried tool image. Never select the latest tag.
BASE = "vf-riscv-toolchain:sealed-v1"
TOOLCHAIN = "sha256:b9cc766eac3be3599a872ec3e1fc9e70ea1355392fbd9fdb3384c2617b6de5b8"
SPIKE_SHA256 = "703d2b592ece86a46120a759249cacc4dcf2115be57fe57f5d7a457f24087e87"


def capacity():
    # The local compiler can run with fewer concurrent tasks. Only stop at actual memory pressure.
    values = (ctypes.c_ulonglong * 8)()
    values[0] = 64
    require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(values)), "Unable to read Windows memory.")
    mib = values[2] // 1048576
    reserve = 1024
    return {"available_mib": mib, "required_mib": reserve,
            "reason": None if mib >= reserve else
            f"Only {mib} MiB available. Windows is low on memory. Open history or retry later."}


def toolchain():
    require(TOOLCHAIN and image_id(BASE) == TOOLCHAIN,
            "Install the reviewed offline Spike tool image. An ordinary RTL image cannot run RV32I.")
    return BASE


def inspect_install(app, simulator, source):
    command = ["run", "--pull", "never", "--rm", "--network", "none", "--read-only",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "128",
               "--memory", "2g", "--cpus", "2", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=128m",
               "--entrypoint", "python"]
    common = """
import json, hashlib
from pathlib import Path
from veriforge.riscv import study, validation
from veriforge.core import riscv_transport
profile = study.profile()
receipt = dict(modules=study.modules(), profile=profile)
"""
    app_script = """
from veriforge.api import riscv_workbench
from veriforge.core import riscv_runtime, riscv_evidence, native_validator_policy as policy
from veriforge.system_investigation import native_tool_import
from importlib.metadata import version
assert native_tool_import._installed() == policy.CURRENT_HASH
receipt['validator'] = policy.CURRENT_HASH
receipt['dependencies'] = {k:version(k) for k in ('fastapi','psycopg','SQLAlchemy','rq','pydantic')}
"""
    sim_script = """
import subprocess, shutil, sys
receipt['qualification'] = riscv_transport.qualification()
receipt['abi'] = sys.implementation.cache_tag
bins = set(Path(shutil.which(n)).resolve(strict=True) for n in study.BINARIES)
gcc = 'riscv64-unknown-elf-gcc'
for key in ('as','ld','cc1','collect2'):
    name = subprocess.check_output([gcc, '-print-prog-name='+key], text=True).strip()
    bins.add(Path(shutil.which(name) or name).resolve(strict=True))
bins.update([Path(sys.executable).resolve(), Path(shutil.which('verilator_bin')).resolve()])
libs = set()
for path in bins:
    with path.open('rb') as f:
        if f.read(4) != b'\\x7fELF':
            continue
    output = subprocess.check_output(['ldd',str(path)], text=True, stderr=subprocess.STDOUT)
    if 'not found' in output:
        raise ValueError('Unresolved runtime library')
    for line in output.splitlines():
        item = line.strip().split(' => ')[-1].split(' (')[0]
        if item.startswith('/'):
            libs.add(Path(item).resolve(strict=True))
def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
receipt['binaries'] = {str(p):sha(p) for p in sorted(bins)}
receipt['libraries'] = {str(p):sha(p) for p in sorted(libs)}
"""
    def probe(image, script):
        return json.loads(cli(*command, image, "-B", "-c", common + script + "\nprint(json.dumps(receipt))",
                              limit=90, step="Verify the RISC-V installation"))
    application = probe(app, app_script)
    producer = probe(simulator, sim_script)
    require(producer["qualification"]["binary_hashes"]["spike"] == SPIKE_SHA256,
            "The installed Spike executable differs from the sealed build.")
    for field in ("modules", "profile"):
        require(application[field] == producer[field], "RISC-V simulator and application inputs differ.")
    for prefix, values in (("src/veriforge/", producer["modules"]), ("targets/riscv/", producer["profile"]["sources"])):
        require(all(source[prefix + name] == pin for name, pin in values.items()), "Installed RISC-V source changed.")
    return {"app": application, "simulator": producer}
