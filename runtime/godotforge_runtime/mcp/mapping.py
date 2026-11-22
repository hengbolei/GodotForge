"""Registry tools -> MCP tools (MCP.md 5).

Which tools: the model-visible tools of ask mode (access "read") or suggest mode (access "suggest"), limited to what
the connected editor supports, plus the MCP-only changes.* tools (registry "agent_tools") with access "suggest".
Names: "." -> "_". Input schemas: the same self-contained copy the built-in agent's model gets."""

from __future__ import annotations

import json

from .. import schemas

NOTE = "（GodotForge：Godot 4 编辑器中正在打开的工程）"
MAX_TEXT = 200_000   # one tool result as text; longer results are cut (the agent can read in parts)


def mcp_name(name: str) -> str:
    return name.replace(".", "_")


def mode_for(access: str) -> str:
    return "suggest" if access == "suggest" else "ask"


def tool_defs(access: str, features: set[str] | None) -> tuple[list[dict], dict[str, str]]:
    """(MCP tool definitions, MCP name -> registry name)."""
    from .. import api_reference
    reg = schemas.registry()
    mode = mode_for(access)
    defs: list[dict] = []
    names: dict[str, str] = {}
    for t in schemas.tool_manifest(mcp_name, mode, features=features):
        fn = t["function"]
        name = next(n for n in schemas.model_tools(mode, features) if mcp_name(n) == fn["name"])
        if name == "api.lookup" and not api_reference.enabled():
            continue
        read_only = "ask" in reg["tools"][name].get("modes", [])
        annotations = {"readOnlyHint": True} if read_only else {"readOnlyHint": False, "destructiveHint": False}
        if not read_only:   # an edit tool only proposes: say so where the agent decides what to call
            desc = fn["description"] + "（只加入待提交的修改组，不会改动工程；用 changes_submit 交给开发者审查）"
        else:
            desc = fn["description"]
        defs.append({"name": fn["name"], "description": desc + NOTE, "inputSchema": _object(fn["parameters"]),
                     "annotations": annotations})
        names[fn["name"]] = name
    if access == "suggest":
        _, docs, _ = schemas._load()
        for name, spec in reg.get("agent_tools", {}).items():
            if name.startswith("$"):
                continue
            uri = schemas.BASE_URI + spec["args"]
            params = schemas.compact(schemas.inline(docs[uri], uri))
            annotations = {"readOnlyHint": bool(spec.get("read_only"))}
            if not spec.get("read_only"):
                annotations.update(destructiveHint=False, openWorldHint=False)
            defs.append({"name": mcp_name(name), "description": spec["description"] + NOTE, "inputSchema": _object(params),
                         "annotations": annotations})
            names[mcp_name(name)] = name
    return defs, names


def _object(params: dict) -> dict:
    """MCP wants an object schema at the top; drop the JSON Schema bookkeeping the model copy may still carry."""
    out = {k: v for k, v in params.items() if k not in ("$schema", "$id", "title")}
    out.setdefault("type", "object")
    out.setdefault("properties", {})
    return out


def result(out: dict) -> dict:
    """A tool outcome (the content the built-in agent's model would get) -> agent.call result."""
    if isinstance(out, dict) and "error" in out:
        text = f"{out['error']}：{out.get('message', '')}"
        extra = {k: v for k, v in out.items() if k not in ("error", "message")}
        if extra:
            text += "\n" + json.dumps(extra, ensure_ascii=False)
        return {"content": [{"type": "text", "text": text[:MAX_TEXT]}], "is_error": True}
    text = json.dumps(out, ensure_ascii=False)
    res = {"content": [{"type": "text", "text": text[:MAX_TEXT]}], "is_error": False}
    if isinstance(out, dict) and len(text) <= MAX_TEXT:
        res["structured"] = out
    return res
