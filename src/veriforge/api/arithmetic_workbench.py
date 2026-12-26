"""Paired arithmetic-only loopback application. No general router or planner."""
import re

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from veriforge.core import arithmetic_execution, arithmetic_runtime, artifacts, repair_jobs, service
from veriforge.core.database import session_factory

from .arithmetic_routes import router
from .execution_workbench import Access
from .local_workbench import _failure


class ArithmeticAccess(Access):
    profile, runtime, execution = "arithmetic", arithmetic_runtime, arithmetic_execution
    label = "Arithmetic studies"

    def accepts_body(self, path):
        return super().accepts_body(path) or re.fullmatch(
            r"/api/(attempts/[a-f0-9-]{36}/repairs|repairs/[a-f0-9-]{36}/decision)", path)


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else arithmetic_runtime.application_engine()
    access = ArithmeticAccess(engine, web_root)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.middleware("http")(access.dispatch)
    app.include_router(router(session_factory(engine), access, artifacts.storage_root(artifact_root)))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Use the reviewed multiplier configuration and request fields.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This selection is unavailable in Arithmetic studies.")

    @app.exception_handler(repair_jobs.RepairDisabled)
    async def disabled(request, error):
        return _failure(503, "Check execution readiness and remaining session time in the launcher.")

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, str(error))

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
