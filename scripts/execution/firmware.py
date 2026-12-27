"""Offline qualification for the fixed PicoRV32 boot and MMIO profile."""
import json
import re
import shutil

from daily.support import HOME, cli, image_id, require
from .riscv import capacity as host_memory

BASE = "vf-firmware-toolchain:sealed-v1"
TOOLCHAIN = "sha256:94e9bb0b19d07d2fc8ceb9fa128be74b3dfaa029500e34e9fb0aa3cf02baf112"


def capacity(workspace=None):
    status = host_memory()
    volumes = [HOME.anchor] if workspace is None else [HOME.anchor, workspace]
    disk = min(shutil.disk_usage(path).free for path in volumes) // 1048576
    engine = int(cli("info", "--format", "{{.MemTotal}}", step="Read Docker capacity")) // 1048576
    if disk < 5120:
        status["reason"] = f"Only {disk} MiB free on the controller or workspace drive. Keep 5 GiB free for installation and recovery."
    elif engine < 2048:
        status["reason"] = f"Docker has {engine} MiB configured. The simulator needs 2 GiB."
    return status


def toolchain():
    require(image_id(BASE) == TOOLCHAIN, "Restore the reviewed offline firmware compiler image.")
    return BASE


def inspect_install(app, simulator, source):
    command = ["run", "--pull", "never", "--rm", "--network", "none", "--read-only",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "128",
               "--memory", "2g", "--cpus", "2", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=128m",
               "--entrypoint", "python"]
    common = """
import json, hashlib
from pathlib import Path
from veriforge.firmware import study, validation
from veriforge.core import firmware_transport
profile = study.profile()
receipt = dict(modules=study.modules(), profile=profile)
"""
    app_script = """
from veriforge.api import firmware_workbench
from veriforge.core import firmware_runtime, firmware_evidence, native_validator_policy as policy
from veriforge.system_investigation import native_tool_import
from importlib.metadata import version
assert native_tool_import._installed() == policy.CURRENT_HASH
receipt['validator'] = policy.CURRENT_HASH
receipt['dependencies'] = {k:version(k) for k in ('fastapi','psycopg','SQLAlchemy','rq','pydantic')}
"""
    sim_script = """
import subprocess, shutil, sys
receipt['qualification'] = firmware_transport.qualification()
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
                              limit=90, step="Verify the Firmware MMIO installation"))
    application = probe(app, app_script)
    producer = probe(simulator, sim_script)
    require(producer["qualification"]["versions"]["interpreter"] == "/opt/app-venv/bin/python",
            "Expected the sealed local firmware interpreter.")
    for field in ("modules", "profile"):
        require(application[field] == producer[field], "Firmware simulator and application inputs differ.")
    pins = dict(producer["modules"])
    for name, value in producer["profile"]["sources"].items():
        path = {"picorv32.v": "targets/riscv/upstream/picorv32.v",
                "picorv32_top.sv": "targets/riscv/picorv32_top.sv",
                "harness.py": "src/veriforge/firmware/harness.py"}.get(name, "targets/firmware/executable/" + name)
        pins[path] = value
    require(all(source.get(name) == value for name, value in pins.items()), "Installed firmware input changed.")
    return {"app": application, "simulator": producer}


def reader_identity(image):
    """Compare actual installed readers, including releases predating request-key binding."""
    require(isinstance(image, str) and re.fullmatch("sha256:[0-9a-f]{64}", image) and image_id(image) == image,
            "Restore the pinned firmware reader image before switching releases.")
    output = cli("run", "--pull", "never", "--rm", "--network", "none", "--read-only",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "32",
                 "--memory", "128m", "--cpus", "1", "--entrypoint", "python", image, "-I", "-B", "-c",
                 "from hashlib import sha256; from pathlib import Path; import json; "
                 "print(json.dumps([sha256(Path('/app/src/veriforge/core/firmware_'+n+'.py').read_bytes()).hexdigest() "
                 "for n in ('store','profile','evidence')]))",
                 limit=30, step="Verify installed firmware evidence readers")
    pins = json.loads(output)
    require(isinstance(pins, list) and len(pins) == 3 and
            all(isinstance(pin, str) and len(pin) == 64 and set(pin) <= set("0123456789abcdef") for pin in pins),
            "Invalid firmware reader receipt.")
    return pins
