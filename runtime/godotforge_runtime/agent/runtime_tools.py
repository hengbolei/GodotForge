"""Tools executed inside the Runtime (registry "executor": "runtime"), never sent to the editor.

A handler gets the connection, the arguments and the session's ToolGateway (for suggest mode's
proposals). It returns the result, or raises ToolError for an error the model should see."""

from __future__ import annotations

from ..ipc.connection import ToolError
from .suggest import read_full
from .verify import diagnose


def _epoch(conn) -> dict:
    return {"new_epoch": int(getattr(conn, "epoch", 0) or 0)}


async def project_index(conn, args: dict, gateway=None) -> dict:
    index = conn.store.index
    revision = index.stored_revision()
    if revision is None:
        return {**_epoch(conn), "indexed": False, "revision": None, "total": 0, "truncated": False, "files": []}
    found = index.query(path_prefix=args.get("path_prefix"), extension=args.get("extension"),
                        references=args.get("references"), limit=int(args.get("limit", 50)))
    return {**_epoch(conn), "indexed": True, "revision": revision, **found}


async def lsp_diagnostics(conn, args: dict, gateway=None) -> dict:
    path = args["path"]
    proposals = getattr(gateway, "proposals", None)
    if proposals is not None and path in proposals.touched:
        text, source = proposals.virtual[path], "proposal"
    else:
        text, source = await read_full(conn, path), "editor"
        if text is None:
            raise ToolError("INVALID_ARGUMENT", f"脚本不存在：{path}")
    found = await diagnose(conn, path, text)
    out = {**_epoch(conn), "path": path, "source": source, **found}
    if not found["available"]:
        out["message"] = f"没有检查：{found['message']}"
    return out


HANDLERS = {"project.index": project_index, "lsp.diagnostics": lsp_diagnostics}


async def run(name: str, conn, args: dict, gateway=None) -> dict:
    return await HANDLERS[name](conn, args, gateway)
