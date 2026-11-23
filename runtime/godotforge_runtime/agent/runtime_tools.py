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


async def project_refs(conn, args: dict, gateway=None) -> dict:
    """AGENT.md 7.2.1: references of a file, either way, optionally transitive."""
    from .. import semantic
    index = conn.store.index
    revision = index.stored_revision()
    direction = args.get("direction", "used_by")
    if revision is None:
        return {**_epoch(conn), "indexed": False, "revision": None, "path": args["path"], "direction": direction,
                "exists": False, "total": 0, "truncated": False, "refs": []}
    found = semantic.refs(index, args["path"], direction, int(args.get("depth", 1)), int(args.get("limit", 50)))
    return {**_epoch(conn), "indexed": True, "revision": revision, **found}


async def skill_load(conn, args: dict, gateway=None) -> dict:
    """AGENT.md 7.3.3: the full text of a Skill in the project."""
    from .. import skills
    root = ((getattr(conn, "hello", None) or {}).get("project") or {}).get("root")
    found, _ = skills.discover(root)
    s = next((x for x in found if x.name == args["name"]), None)
    if s is None:
        names = "、".join(x.name for x in found) or "（没有）"
        raise ToolError("INVALID_ARGUMENT", f"没有名为 {args['name']} 的 Skill。可用的：{names}")
    return {**_epoch(conn), "name": s.name, "description": s.description, "text": s.text, "truncated": s.truncated}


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


def _collab(gateway):
    collab = getattr(gateway, "collab", None)
    if collab is None:
        raise ToolError("UNSUPPORTED_OPERATION", "只有执行模式的会话可以提出计划或向开发者提问")
    return collab


async def plan_propose(conn, args: dict, gateway=None) -> dict:
    """CP-PLAN: returns when the developer has confirmed, asked for changes, or rejected."""
    return await _collab(gateway).propose_plan(args)


async def ask_developer(conn, args: dict, gateway=None) -> dict:
    """Returns the developer's answer (no timeout)."""
    return await _collab(gateway).ask(args)


async def validate_run(conn, args: dict, gateway=None) -> dict:
    """M5: validation in a copy of the project (validation.py). The gateway has already obtained the session's
    execution authorization (CP-EXEC). Tests can only be referred to by id from the confirmed plan."""
    from ..validation import ValidationBusy, resolve_tests, validation_for
    collab = getattr(gateway, "collab", None)
    tests, unknown = resolve_tests(getattr(collab, "plan", None), args.get("tests"))
    if unknown:
        raise ToolError("INVALID_ARGUMENT", f"没有已确认的测试：{'、'.join(unknown)}。只能运行开发者确认过的计划中的测试")
    levels = args.get("levels") or (["L1", "L2", "L3", "L4"] if tests else ["L1", "L2", "L3"])
    try:
        runner = validation_for(conn)
    except ValueError as e:
        raise ToolError("UNSUPPORTED_OPERATION", str(e))
    sid = getattr(gateway, "session_id", None)
    try:
        report = await runner.run(levels, scene=args.get("scene"), tests=tests, session_id=sid)
    except ValidationBusy as e:
        raise ToolError("EDITOR_BUSY", f"{e}，请等它结束后再验证")
    conn.store.save_record("validation", report["report_id"], sid or "", report["overall_status"],
                           {"report": report, "requested_by": "model", **({"reason": str(args["reason"])[:300]} if args.get("reason") else {})})
    out = {**_epoch(conn), "report": report}
    if collab is not None:
        out["message"] = collab.validated(report)
    elif report["overall_status"] != "passed":
        out["message"] = "验证没有通过。"
    elif not report["functional_validation"]:
        out["message"] = "L1~L3 通过，但没有运行 L4 断言：总结时必须说明“未做功能验证”，不能说“已验证”。"
    return out


async def api_lookup(conn, args: dict, gateway=None) -> dict:
    """M8 (AGENT.md 7.1): the engine API of the developer's own Godot, read-only (built on first use, ~3 s)."""
    import asyncio
    from .. import api_reference
    if not api_reference.enabled():
        raise ToolError("UNSUPPORTED_OPERATION", "引擎 API 参考已关闭（GODOTFORGE_API_REFERENCE=off）")
    hello = getattr(conn, "hello", None) or {}
    query, detail = str(args["query"]), str(args.get("detail", "brief"))
    found = await asyncio.to_thread(api_reference.lookup, query, detail, str(hello.get("godot_version", "")))
    if not found["found"]:
        # 2.14: a class the reference does not know may come from an installed GDExtension or plugin, or be a
        # class_name script - the editor knows (classdb.describe, read-only)
        target = await asyncio.to_thread(api_reference.class_of_query, query)
        features = getattr(conn, "features", None)
        if target is not None and (features is None or "api_reference" in features):
            try:
                reply = await conn.request("classdb.describe", {"name": target[0]}, timeout=10.0)
                described = reply.get("result") if isinstance(reply, dict) else None
            except ToolError:
                described = None
            better = api_reference.from_editor(described or {}, target[1], detail == "full", found["engine_version"])
            if better is not None:
                found = better
    return {**_epoch(conn), **found}


HANDLERS = {"api.lookup": api_lookup, "project.index": project_index, "project.refs": project_refs, "skill.load": skill_load, "lsp.diagnostics": lsp_diagnostics,
            "plan.propose": plan_propose, "ask_developer": ask_developer, "validate.run": validate_run}


async def run(name: str, conn, args: dict, gateway=None) -> dict:
    return await HANDLERS[name](conn, args, gateway)
