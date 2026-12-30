"""Launcher boundary for the isolated public study. Never starts a vendor process."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil

from daily.backup import _census
from daily.support import digest, require
from .profile import VIVADO
from .riscv import capacity as memory

TOOL = Path("C:/AMDDesignTools/2026.1/Vivado")


def capacity(root):
    values = memory()
    values["disk_free_bytes"] = shutil.disk_usage(root).free
    if values["disk_free_bytes"] < 4 * 1024**3:
        values["reason"] = "Free at least 4 GiB for the rehearsal, or open history."
    return values


def _file(path):
    return path.is_file() and not path.is_symlink() and not path.is_junction()


def _local_review():
    """A locally pinned summary is display-only. No private file lookup or native capability."""
    folder = VIVADO.storage / "Reviews"
    try:
        pin = folder / "capture.sha256"
        record = folder / "capture.json"
        if not _file(pin) or not _file(record) or pin.stat().st_size != 64 or record.stat().st_size > 65536:
            return False
        raw = record.read_bytes()
        if digest(raw) != pin.read_text("ascii"):
            return False
        data = json.loads(raw)
        return (set(data) == {"synthesis", "routed"} and all(
            side["stage"] == name and side["verified"] is True
            and re.fullmatch("[a-f0-9]{64}", side["receipt"])
            and len(side["reports"]) == (6 if name == "synthesis" else 10)
            and all(re.fullmatch("[a-f0-9]{64}", value) for value in side["reports"].values())
            for name, side in data.items()))
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return False


def _query_status():
    """A denial-only local summary never grants a capability or qualifies a tool."""
    folder = VIVADO.storage / "Reviews"
    record, pin = folder / "query.json", folder / "query.sha256"
    try:
        if not record.exists() and not pin.exists():
            return "unverified"
        if (_file(record) and _file(pin) and pin.stat().st_size == 64
                and record.stat().st_size <= 1024 and not folder.is_symlink() and not folder.is_junction()):
            raw = record.read_bytes()
            data = json.loads(raw)
            if (digest(raw) == pin.read_text("ascii") and set(data) == {"outcome", "reason", "receipt"}
                    and data["outcome"] == "held" and data["reason"] == "descendant_path"
                    and re.fullmatch("[0-9a-f]{64}", data["receipt"])):
                return "held_image"
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return "unverified"


def discovery():
    return dict(launcher=_file(TOOL / "bin/vivado.bat"),
                executable=_file(TOOL / "bin/unwrapped/win64.o/vivado.exe"),
                package=_file(TOOL / "data/parts/xilinx/artix7/public/bsdl/xc7a200t_sbg484.bsd"),
                history="local_summary" if _local_review() else "summary_only", query=_query_status())


def verify_identity(ws):
    source = ws.state["source_workspace"]
    require(re.fullmatch("[0-9a-f]{32}", source)
            and bool(ws.state["snapshot"]) == (ws.owner != source)
            and ws.sql("SELECT workspace_id FROM vivado_studies WHERE profile='public-rehearsal-v1'") == source,
            "Check the study and snapshot identities.")
    require(ws.sql("""SELECT count(*)=3 AND bool_and(NOT (rolsuper OR rolcreaterole OR rolcreatedb
                  OR rolreplication OR rolbypassrls)) AND bool_and(rolcanlogin=(rolname='vf_history'))
                  AND NOT EXISTS(SELECT FROM pg_auth_members m JOIN pg_roles u ON u.oid=m.member
                               WHERE u.rolname IN ('vf_api','vf_worker','vf_history'))
                  AND NOT EXISTS(SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND c.relkind='r' AND
                    (has_table_privilege('vf_history',c.oid,'DELETE,TRUNCATE,TRIGGER,REFERENCES')
                     OR has_any_column_privilege('vf_history',c.oid,'INSERT,UPDATE')
                     OR NOT has_table_privilege('vf_history',c.oid,'SELECT')))
                  AND NOT EXISTS(SELECT FROM campaigns) AND NOT EXISTS(SELECT FROM eda_repair_jobs)
                  AND NOT EXISTS(SELECT FROM vivado_files
                                 WHERE octet_length(body)<>size OR encode(sha256(body),'hex')<>sha256)
                  FROM pg_roles WHERE rolname IN ('vf_api','vf_worker','vf_history')""") == "t",
            "Refusing unexpected writer, role or evidence state.")


def seal(ws):
    require(not any(role in ws.state["services"] for role in ("api", "worker", "broker", "simulator"))
            and not set(ws.state["volumes"]).intersection({"broker", "rpc"}),
            "Close every rehearsal role before sealing.")
    ws.sql("ALTER ROLE vf_api NOLOGIN; ALTER ROLE vf_worker NOLOGIN;")
    verify_identity(ws)
    require(_census(ws, fifo_studies=True)["schema_sha256"] == ws.state["schema"],
            "Rehearsal schema changed. Retain the workspace.")
    if ws.sql(ws.count) != "0":
        generation = ws.state.get("generation")
        require(not ws.state["snapshot"] and re.fullmatch("[0-9a-f]{32}", generation or ""),
                "Unsettled work has an unknown owner.")
        # This path never requeues an interrupted run. Both named channels have retired.
        ws.helper("Fence interrupted public rehearsal", "70:70", [
            ws._mount("socket", False) + ["-e", "VERIFORGE_DATABASE_URL=postgresql+psycopg://postgres@/veriforge?host=/socket"],
            "/opt/app-venv/bin/python", "-c",
            "from veriforge.core import database,vivado_store as store\n"
            "with database.session_factory(database.make_engine()).begin() as db:\n"
            f"    store.recover(db,'{ws.owner}','{generation}')"], app=True)
    require(ws.sql(ws.count) == "0", "Public study requires reconciliation.")
    return True
