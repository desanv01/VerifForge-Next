"""Explicit operator composition for one approved local STATUS review."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import re

from veriforge.core import local_status_investigations as store


_FILES = (
    "api/investigations.py",
    "core/investigation_projection.py",
    "core/investigations.py",
    "core/local_status_investigations.py",
    "system_investigation/local_status_records.py",
)


@dataclass(frozen=True)
class LocalStatusStartupBinding:
    """Main supplies independently approved pins and exact review bytes."""

    source_root: Path
    source_sha256: tuple[tuple[str, str], ...]
    review_bytes: bytes
    review_sha256: str

    def __post_init__(self):
        def valid_sha(value):
            return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None

        if (not isinstance(self.source_root, Path) or not self.source_root.is_absolute()
                or type(self.source_sha256) is not tuple
                or any(type(row) is not tuple or len(row) != 2 or not valid_sha(row[1])
                       for row in self.source_sha256)
                or tuple(row[0] for row in self.source_sha256) != _FILES):
            raise ValueError("Exact approved local STATUS source pins required")
        if (not valid_sha(self.review_sha256) or type(self.review_bytes) is not bytes
                or not 0 < len(self.review_bytes) <= store.records.MAX_ENVELOPE_BYTES
                or sha256(self.review_bytes).hexdigest() != self.review_sha256):
            raise ValueError("Exact approved local STATUS review bytes required")


def _verify_sources(binding):
    for relative, expected in binding.source_sha256:
        path = binding.source_root / relative
        name = "veriforge." + relative.removesuffix(".py").replace("/", ".")
        if store.hash_local_status_source(path) != expected:
            raise ValueError("Reviewed local STATUS source differs")
        module = import_module(name)
        if Path(module.__file__) != path:
            raise ValueError("Local STATUS source was loaded from a different path")


class _LocalStatusRequests:
    def __init__(self, app, *, get_lease):
        self.app = app
        self.get_lease = get_lease

    async def __call__(self, scope, receive, send):
        lease = self.get_lease()
        if lease is None or scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with store.use_local_status_review(lease):
            await self.app(scope, receive, send)


def attach_local_status(app, *, binding=None):
    """Attach before the app starts. No binding leaves its lifecycle untouched."""
    if binding is None:
        return app
    if type(binding) is not LocalStatusStartupBinding:
        raise ValueError("Explicit local STATUS startup binding required")
    if getattr(app.state, "_local_status_attached", False) or app.middleware_stack is not None:
        raise ValueError("Local STATUS startup must be attached once before serving")
    original = app.router.lifespan_context
    lease = None

    @asynccontextmanager
    async def lifespan(current_app):
        nonlocal lease
        _verify_sources(binding)
        with store.local_status_review_lifetime(binding.review_bytes, reviewed_sha256=binding.review_sha256) as owned:
            try:
                async with original(current_app) as state:
                    lease = owned
                    try:
                        yield state
                    finally:
                        lease = None
            finally:
                lease = None

    app.add_middleware(_LocalStatusRequests, get_lease=lambda: lease)
    app.router.lifespan_context = lifespan
    app.state._local_status_attached = True
    return app
