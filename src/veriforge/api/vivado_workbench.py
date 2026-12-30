"""Installed paired Workbench. No general EDA, shell or vendor entry point."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import IntegrityError

from veriforge.core import service, vivado_runtime
from veriforge.core.database import make_engine, session_factory
from .execution_workbench import Access as ExecutionAccess
from .local_workbench import _failure
from .vivado_routes import router


class Access(ExecutionAccess):
    profile, runtime = "vivado", vivado_runtime
    label = "Vivado studies"

    def accepts_body(self, path):
        return path.startswith("/api/vivado/studies/")


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else make_engine()
    access = Access(engine, web_root)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.middleware("http")(access.dispatch)
    app.include_router(router(session_factory(engine), access))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Check the rehearsal action, request key and version.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This record is unavailable in the selected study.")

    @app.exception_handler(IntegrityError)
    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, "The rehearsal state or evidence changed. Reopen the study.")

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
