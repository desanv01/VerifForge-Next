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
    def release_env(self):
        return f"VF_{self.slug.upper()}_RELEASE="

    @property
    def worker(self):
        return f"veriforge.core.{self.slug}_runtime"

    @property
    def simulator(self):
        return f"veriforge.core.{self.slug}_transport"


FIFO = Profile("fifo", "FIFO", ROOT / "infra/app/execution", "veriforge.api.execution_workbench", 18005)
ARITHMETIC = Profile("arithmetic", "Arithmetic", ROOT / "infra/app/arithmetic",
                     "veriforge.api.arithmetic_workbench", 18006)
