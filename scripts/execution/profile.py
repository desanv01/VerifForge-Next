"""Closed set of launcher-owned profiles. Never infer executable names from workspace data."""
from dataclasses import dataclass
from pathlib import Path

from daily.support import HOME, ROOT


@dataclass(frozen=True)
class Profile:
    slug: str
    label: str
    policy: Path
    api: str
    port: int

    @property
    def default(self):
        return HOME / "Workspaces" / (self.label + " studies")

    @property
    def storage(self):
        return HOME / self.label

    @property
    def installed(self):
        return self.storage / "installed.json"

    @property
    def adapter(self):
        return "fifo" if self.slug in ("guided", "recovery", "vivado") else self.slug

    @property
    def release_env(self):
        return f"VF_{self.adapter.upper()}_RELEASE="

    @property
    def worker(self):
        return f"veriforge.core.{self.slug if self.slug in ('recovery', 'vivado') else self.adapter}_runtime"

    @property
    def simulator(self):
        return f"veriforge.core.{self.slug if self.slug == 'vivado' else self.adapter}_transport"


FIFO = Profile("fifo", "FIFO", ROOT / "infra/app/execution", "veriforge.api.execution_workbench", 18005)
ARITHMETIC = Profile("arithmetic", "Arithmetic", ROOT / "infra/app/arithmetic",
                     "veriforge.api.arithmetic_workbench", 18006)
AXI_LITE = Profile("axi_lite", "AXI-Lite", ROOT / "infra/app/axi_lite",
                   "veriforge.api.axi_lite_workbench", 18007)
GUIDED = Profile("guided", "Guided FIFO", ROOT / "infra/app/guided",
                 "veriforge.api.guided_workbench", 18008)
RISCV = Profile("riscv", "RISC-V", ROOT / "infra/app/riscv",
                "veriforge.api.riscv_workbench", 18009)
FIRMWARE = Profile("firmware", "Firmware MMIO", ROOT / "infra/app/firmware",
                   "veriforge.api.firmware_workbench", 18010)
RECOVERY = Profile("recovery", "Recovery", ROOT / "infra/app/recovery",
                   "veriforge.api.recovery_workbench", 18011)
VIVADO = Profile("vivado", "Vivado", ROOT / "infra/app/vivado", "veriforge.api.vivado_workbench", 18012)
PROFILES = (FIFO, ARITHMETIC, AXI_LITE, GUIDED, RISCV, FIRMWARE, RECOVERY, VIVADO)
MARKERS = ("workspace.json", *(p.slug + ".json" for p in PROFILES))


def for_action(action):
    prefix, sep, operation = action.partition("-")
    for profile in PROFILES:
        if prefix == profile.slug and sep and operation:
            return profile
    raise ValueError("Unknown study action.")
