"""Optional PR38 STATUS export route, installed explicitly by the trusted host."""
from fastapi import Request, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from veriforge.core import local_status_investigations as status
from veriforge.core import service
from veriforge.core.export_policy import ExportApproval, accepts_empty_request
from veriforge.core.status_portable_export import build_owned_zip

PATH = "/api/investigations/{investigation_id}/versions/{version_id}/export"
_NOT_FOUND = "STATUS investigation version"
_HELD = "Portable STATUS evidence is unavailable or changed"


def attach_status_export(app, *, approval=None, still_approved=None):
    """Omitting approval registers no endpoint. Bind once before app startup."""
    if approval is None and still_approved is None:
        return app
    if (type(approval) is not ExportApproval or not callable(still_approved)
            or app.middleware_stack is not None or getattr(app.state, "_status_export_attached", False)
            or not getattr(app.state, "_local_status_attached", False)):
        raise ValueError("Explicit scoped STATUS startup and export approval required")
    sessions = app.state.sessions

    def read_zip(investigation_id, version_id):
        if not status.local_status_review_available():
            raise service.NotFound(_NOT_FOUND)
        try:
            approval.check_current(still_approved)
            with sessions() as session, session.begin():
                conn = session.connection()
                if conn.dialect.name != "postgresql":
                    raise service.Conflict(_HELD)
                conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                conn.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
                conn.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
                conn.exec_driver_sql("SET LOCAL idle_in_transaction_session_timeout = '5s'")
                raw, digest = build_owned_zip(session, investigation_id, version_id,
                                             approval=approval, still_approved=still_approved)
            approval.check_current(still_approved)
            if not status.local_status_review_available():
                raise service.Conflict(_HELD)
        except (ValueError, SQLAlchemyError):
            raise service.Conflict(_HELD) from None
        return Response(raw, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="status-{digest}.zip"',
            "X-Content-SHA256": digest,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        })

    async def status_zip(investigation_id: str, version_id: str, request: Request):
        if not await accepts_empty_request(approval, investigation_id, version_id, request.scope, request.receive):
            raise service.NotFound(_NOT_FOUND)
        return await run_in_threadpool(read_zip, investigation_id, version_id)

    app.add_api_route(PATH, status_zip, methods=["GET"], include_in_schema=False)
    app.state._status_export_attached = True
    return app
