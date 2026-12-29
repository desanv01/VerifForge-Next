"""Dedicated paired loopback Workbench with no general FIFO execution routes."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from veriforge.core import recovery_runtime, service
from veriforge.core.database import make_engine, session_factory
from .execution_workbench import Access as ExecutionAccess
from .local_workbench import _failure
from .recovery_routes import router


class Access(ExecutionAccess):
    profile, runtime = "recovery", recovery_runtime
    label = "Controlled recovery"

    def accepts_body(self, path):
        return path.startswith("/api/recovery/cases/")


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else make_engine()
    access = Access(engine, web_root)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.middleware("http")(access.dispatch)
    app.include_router(router(session_factory(engine), access, artifact_root))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Check the recovery action, target and version.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This record is unavailable in the selected case.")

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, "Recovery state or evidence changed. Inspect the saved case.")

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
