"""Paired local RISC-V studies. No import, uploaded code, generic jobs or planner routes."""
from __future__ import annotations

import re
import time

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from veriforge.core import riscv_evidence as evidence, riscv_profile as profile
from veriforge.core import riscv_runtime as runtime, riscv_store as store, service
from veriforge.core.database import session_factory
from veriforge.riscv import validation
from veriforge.rtl.runner import digest, encoded
from .execution_routes import _key
from .execution_workbench import Access
from .local_workbench import _failure

BASE = "/api/riscv"


class StudyAccess(Access):
    profile, runtime, execution = "riscv", runtime, profile
    label = "RISC-V studies"

    def accepts_body(self, path):
        return path in {BASE + "/jobs", BASE + "/preview"} or re.fullmatch(
            BASE + r"/jobs/[a-f0-9-]{36}/cancel", path)

    def probe(self):
        profile.app_release()
        with session_factory(self.engine)() as db:
            store.verify_role(db, "vf_api" if self.launch["compute"] else "vf_history")
            source = store.workspace(db)
            if self.launch["compute"] and source != self.launch["workspace_id"]:
                raise RuntimeError("Wrong RISC-V workspace")

    def capabilities(self):
        caps, reason = super().capabilities()
        capacity = self.launch["capacity"]
        if capacity["reason"] or capacity["available_mib"] < capacity["required_mib"]:
            reason = capacity["reason"] or "Insufficient memory at launch."
            if self.launch["compute"]:
                caps["simulation"] = "unavailable"
        elif not self.launch["compute"]:
            reason = "History is read-only. Previously sealed reports and downloads remain available."
        elif self.deadline <= time.monotonic() + runtime.TIMEOUT:
            caps["simulation"] = "unavailable"
            reason = "Reopen the workspace for enough time to run four cases."
        return caps, reason


def _response(request, raw, filename=None):
    """Conditionals apply to the fully authenticated, freshly revalidated bytes."""
    sha = digest(raw)
    headers = {"ETag": f'"{sha}"', "X-Content-SHA256": sha}
    if request.headers.get("if-match") not in (None, "*", headers["ETag"]):
        raise HTTPException(412, "The selected version differs.")
    if request.headers.get("if-none-match") in ("*", headers["ETag"]):
        return Response(status_code=304, headers=headers)
    mime = "application/json"
    if filename:
        headers["Content-Disposition"] = f'attachment; filename="{filename.replace("/", "__")}"'
        if filename.endswith(".zip"):
            mime = "application/zip"
        elif not filename.endswith(".json"):
            mime = "application/octet-stream"
    return Response(raw, media_type=mime, headers=headers)


def create_app(engine=None, *, web_root="/app/web", artifact_root=None):
    engine = engine if engine is not None else runtime.application_engine()
    access = StudyAccess(engine, web_root)
    access.probe()
    sessions = session_factory(engine)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def paired(request, call_next):
        async def scoped(req):
            allowed = {"order", "radius"} if req.url.path.endswith("/projection") else set()
            if any(k not in allowed or len(req.query_params.getlist(k)) != 1 for k in req.query_params):
                return _failure(422, "Unsupported query or version selector.")
            return await call_next(req)
        return await access.dispatch(request, scoped)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return _failure(422, "Check the study selection, revision and approval fields.")

    @app.exception_handler(service.NotFound)
    async def missing(request, error):
        return _failure(404, "This selection is unavailable in RISC-V studies.")

    @app.exception_handler(service.Conflict)
    async def conflict(request, error):
        return _failure(409, str(error))

    def permitted(request):
        if not access.current() or not access.authenticated(request):
            raise HTTPException(401, "Pair this tab again.")
        if not profile.active(access.launch):
            raise HTTPException(403, "History is read-only.")

    def ready():
        caps, reason = access.capabilities()
        if caps["simulation"] != "ready":
            raise HTTPException(503, reason or "Check RISC-V readiness in the launcher.")

    def describe(db, *, preview=False):
        body = profile.reviewed(access.launch, store.count(db))
        if preview:
            body["preview_sha256"] = digest(encoded(body))
        caps, reason = access.capabilities()
        if store.active_id(db):
            reason = "Wait for the active four-case job to settle."
        return dict(**body, source_workspace_id=store.workspace(db), capacity=access.launch["capacity"],
                    ready=caps["simulation"] == "ready" and reason is None, reason=reason)

    @app.get(BASE + "/profile")
    def study_profile():
        with sessions() as db:
            store.stable(db)
            return describe(db)

    @app.post(BASE + "/preview")
    def preview(request: Request):
        permitted(request)
        _key(request)
        body = request.state.payload
        if set(body) != {"revision"} or type(body["revision"]) is not int:
            raise ValueError("Invalid preview")
        with sessions() as db:
            store.stable(db)
            result = describe(db, preview=True)
        if result["revision"] != body["revision"]:
            raise service.Conflict("Review the current study profile.")
        if not result["ready"]:
            raise HTTPException(503, result["reason"])
        return result

    def change(request, target=None):
        permitted(request)
        try:
            with sessions.begin() as db:
                key = store.authorize(db, access.launch, target, request.state.payload, _key(request), ready)
                permitted(request)
        except IntegrityError:
            raise service.Conflict("This request conflicts with an existing study.") from None
        with sessions() as db:
            store.stable(db)
            return evidence.read(db, key, artifact_root)[0]

    @app.post(BASE + "/jobs", status_code=201)
    def create(request: Request):
        return change(request)

    @app.post(BASE + "/jobs/{key}/cancel")
    def cancel(key: str, request: Request):
        return change(request, key)

    @app.get(BASE + "/jobs")
    def history(request: Request):
        with sessions() as db:
            store.stable(db)
            keys = db.scalars(select(store.jobs.c.id).order_by(store.jobs.c.ordinal.desc())).all()
            items = [evidence.read(db, key, artifact_root)[0] for key in keys]
            return _response(request, encoded(dict(revision=len(keys), items=items)))

    @app.get(BASE + "/jobs/{key}")
    def detail(key: str, request: Request):
        with sessions() as db:
            store.stable(db)
            return _response(request, encoded(evidence.read(db, key, artifact_root)[0]))

    @app.get(BASE + "/jobs/{key}/events")
    def events(key: str, request: Request):
        with sessions() as db:
            store.stable(db)
            store.get(db, key)
            return _response(request, encoded(dict(items=store.timeline(db, key))))

    def checked(key):
        with sessions() as db:
            store.stable(db)
            return evidence.read(db, key, artifact_root, required=True)

    @app.get(BASE + "/jobs/{key}/cases/{case}/projection")
    def projection(key: str, case: str, request: Request,
                   order: int | None = Query(None, ge=0, le=255), radius: int = Query(5, ge=0, le=16)):
        if case not in profile.CASES:
            raise service.NotFound(case)
        view, data = checked(key)
        item = view["cases"][profile.CASES.index(case)]
        files = evidence.files_for(data, case)
        if "retirement.json" not in files or "disassembly.json" not in files:
            raise service.Conflict("No verified retirement comparison is available for this case.")
        result = validation.projection(files, order=order, radius=radius)
        result.update(job_id=key, attempt_id=item["attempt_id"], report_sha256=digest(data["report.json"]))
        return _response(request, encoded(result))

    @app.get(BASE + "/jobs/{key}/report")
    def report(key: str, request: Request):
        return _response(request, checked(key)[1]["report.json"], "report.json")

    @app.get(BASE + "/jobs/{key}/export")
    def export(key: str, request: Request):
        return _response(request, checked(key)[1]["export.zip"], "export.zip")

    @app.get(BASE + "/jobs/{key}/artifacts/{artifact_id}/download")
    def artifact(key: str, artifact_id: str, request: Request):
        view, data = checked(key)
        for record in view["artifacts"]:
            if record["id"] == artifact_id:
                return _response(request, data[record["path"]], record["path"])
        raise service.NotFound(artifact_id)

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(), host="0.0.0.0", port=8000, access_log=False, proxy_headers=False)
