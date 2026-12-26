"""Isolated Guided FIFO Workbench. Browser authority never includes provider completion."""
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from veriforge.core import guided_store, service
from veriforge.core.database import make_engine, session_factory
from .execution_workbench import Access
from .guided_routes import router
from .local_workbench import _failure


class GuidedAccess(Access):
    profile = "guided"
    label = "Guided FIFO studies"

    def accepts_body(self, path):
        return path.startswith("/api/guided/investigations")

    def capabilities(self):
        caps, reason = super().capabilities()
        caps["worker"] = "disabled"
        if caps["queue"] != "disabled":
            try:
                worker = self.runtime.readiness().get("worker")
            except (OSError, ValueError, RuntimeError):
                worker = False
            caps["worker"] = "ready" if worker else "unavailable"
        return caps, reason

    def probe(self):
        guided_store.app_release()
        with session_factory(self.engine)() as session:
            guided_store.mode(session)


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else make_engine()
    access = GuidedAccess(engine, web_root)
    access.probe()
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    app.middleware("http")(access.dispatch)
    app.include_router(router(session_factory(engine), access, artifact_root))

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Check the question, approval fields and occupied-reset cycle requirements.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This selection is unavailable in Guided FIFO studies.")

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, str(error))

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
