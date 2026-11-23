"""M9 (A9-1, docs/design/MCP.md): MCP access for external agents - the bridge, the agent channel, suggest-mode
sessions, isolation from the control plane, egress and audit. Mock Editor + in-process Runtime; the editor's
traffic is checked against schemas/v2 by the harness."""

from __future__ import annotations

import asyncio
import io
import json

from websockets.asyncio.client import connect

from godotforge_runtime import schemas
from godotforge_runtime.config import project_dir
from godotforge_runtime.mcp import bridge as bridge_mod
from godotforge_runtime.mcp import endpoint, mapping
from test_sessions import PLAYER_GD, env, run  # noqa: F401  (env is a fixture)

UI = {"kind": "ui", "widget": "settings", "action": "mcp"}
CLIENT = {"name": "test-client", "version": "1.0"}


class Out(io.RawIOBase):
    """The bridge's stdout: one JSON message per line."""

    def __init__(self):
        self.lines: list[dict] = []
        self._buf = b""

    def writable(self):
        return True

    def write(self, b):
        self._buf += bytes(b)
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            self.lines.append(json.loads(line.decode("utf-8")))
        return len(b)


class Client:
    """An MCP client talking to the bridge (in-process: handle() is what the stdio loop calls per line)."""

    def __init__(self, project: str):
        self.out = Out()
        self.bridge = bridge_mod.Bridge(project, self.out)
        self.n = 0

    async def rpc(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        await self.bridge.handle({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        msg = self.out.lines[-1]
        assert msg["id"] == self.n
        return msg

    async def init(self, version: str = "2025-06-18") -> dict:
        r = await self.rpc("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": CLIENT})
        await self.bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return r["result"]

    async def call(self, name: str, args: dict | None = None) -> dict:
        return (await self.rpc("tools/call", {"name": name, "arguments": args or {}}))["result"]

    async def close(self):
        await self.bridge.link.close()


async def enable(ed, access: str = "suggest") -> dict:
    r = await ed.request("policy.update", {"mcp": {"access": access}, "origin": UI})
    assert "result" in r, r
    return r["result"]


def text(res: dict) -> str:
    return "\n".join(p["text"] for p in res["content"] if p["type"] == "text")


def audit_lines(env) -> list[dict]:
    d = project_dir("C:/mock/project") / "audit"
    return [json.loads(l) for f in sorted(d.glob("*.jsonl")) for l in f.read_text(encoding="utf-8").splitlines()]


# ---- the mapping ---------------------------------------------------------------------------------------
def test_tool_names_schemas_and_annotations():
    for access in ("read", "suggest"):
        defs, names = mapping.tool_defs(access, None)
        assert len({d["name"] for d in defs}) == len(defs), "no two registry names map to the same MCP name"
        for d in defs:
            assert schemas.errors("agent/agent.tools.result.json", {"tools": [d]}) == []
            assert d["inputSchema"]["type"] == "object" and "$ref" not in json.dumps(d["inputSchema"])
            assert "GodotForge" in d["description"]
    read, _ = mapping.tool_defs("read", None)
    suggest, names = mapping.tool_defs("suggest", None)
    assert {"scene_inspect", "script_read", "api_lookup"} <= {d["name"] for d in read}
    assert not {"script_edit", "changes_submit"} & {d["name"] for d in read}, "read access has no edit tools"
    assert {"script_edit", "node_add", "changes_submit", "changes_status", "changes_preview"} <= set(names)
    excluded = {"plan.propose", "ask_developer", "validate.run", "game.run", "game.stop", "runtime.set_temp", "runtime.inject_input"}
    assert not excluded & set(names.values()), "execute-only tools are not mapped"
    assert not any(n.startswith("debug.") for n in names.values())
    edit = next(d for d in suggest if d["name"] == "script_edit")
    assert edit["annotations"] == {"readOnlyHint": False, "destructiveHint": False} and "changes_submit" in edit["description"]
    assert next(d for d in suggest if d["name"] == "script_read")["annotations"] == {"readOnlyHint": True}
    controls = {n for n, s in schemas.registry()["methods"].items() if s.get("control_plane")}
    assert not {mapping.mcp_name(c) for c in controls} & set(names), "no control-plane method is a tool"


# ---- a suggest-mode task end to end --------------------------------------------------------------------
def test_an_external_agent_completes_a_suggest_task(env):
    async def body(ed, fake):
        pol = await enable(ed)
        assert pol["mcp"]["access"] == "suggest" and pol["mcp"]["available"] and pol["mcp"]["clients"] == []
        cfg = pol["mcp"]["client_config"]
        assert cfg["args"][-3:] == ["mcp", "--project", "C:/mock/project"] and cfg["args"][0].endswith("run.py")
        ep = endpoint.read("C:/mock/project")
        assert ep is not None and ep["token"] != json.loads((env / "runtime" / "test.json").read_text())["token"], \
            "the MCP token is not the editor's"

        c = Client("C:/mock/project")
        info = await c.init()
        assert info["protocolVersion"] == "2025-06-18" and info["capabilities"] == {"tools": {"listChanged": False}}
        tools = (await c.rpc("tools/list"))["result"]["tools"]
        assert {"script_read", "script_edit", "changes_submit"} <= {t["name"] for t in tools}

        r = await c.call("script_read", {"path": "res://player.gd"})
        assert not r["isError"] and "velocity = Vector2.ZERO" in text(r) and "structuredContent" in r
        r = await c.call("script_edit", {"path": "res://player.gd", "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": ""})
        assert not r["isError"] and r["structuredContent"]["proposed"] is True
        assert ed.scripts["res://player.gd"] == PLAYER_GD and ed.groups_received == [], "nothing changes before review"
        prev = (await c.call("changes_preview"))["structuredContent"]
        assert len(prev["items"]) == 1 and "-\tvelocity = Vector2.ZERO" in prev["items"][0]["diff"]

        sub = await c.call("changes_submit", {"title": "删掉清零速度的一行", "summary": "第 6 行每帧把速度清零，所以角色不动。"})
        step_id = sub["structuredContent"]["step_id"]
        [group] = [p for m, p in ed.notes if m == "step.proposed"]
        assert group["step_id"] == step_id and group["source"] == "mcp:test-client"
        sid = group["session_id"]
        assert sid.startswith("mcp-")
        busy = await c.call("script_edit", {"path": "res://player.gd", "old_text": "\tmove_and_slide()\n", "new_text": ""})
        assert busy["isError"] and "SESSION_BUSY" in text(busy)
        st = (await c.call("changes_status", {"step_id": step_id}))["structuredContent"]
        assert st["state"] == "proposed"

        # applying is the developer's: there is no tool for it, only the editor's control-plane request
        r = await ed.request("step.apply", {"session_id": sid, "step_id": step_id, "origin": UI})
        assert r["result"]["state"] == "APPLIED"
        st = (await c.call("changes_status", {"step_id": step_id, "wait_seconds": 2}))["structuredContent"]
        assert st["state"] == "applied" and st["items"][0]["status"] == "applied"
        assert "velocity = Vector2.ZERO" not in ed.scripts["res://player.gd"]

        clients = (await ed.request("policy.get", {}))["result"]["mcp"]["clients"]
        assert [x["name"] for x in clients] == ["test-client"]
        listing = (await ed.request("session.list", {}))["result"]["sessions"]
        mine = next(s for s in listing if s["session_id"] == sid)
        assert mine["source"] == "mcp:test-client" and mine["mode"] == "suggest"
        hist = (await ed.request("session.history", {"session_id": sid}))["result"]["items"]
        assert any(i["kind"] == "tool" and i["text"].startswith("script.edit") for i in hist)
        assert any(i["kind"] == "assistant" and "清零" in i["text"] for i in hist)
        await c.close()
        await asyncio.sleep(0.2)
        assert (await ed.request("policy.get", {}))["result"]["mcp"]["clients"] == []

        calls = [a for a in audit_lines(env) if a["kind"] == "tool_call" and a.get("session_id") == sid]
        assert {a["tool"] for a in calls} >= {"script.read", "script.edit", "changes.submit"}
        assert all(a["source"] == "mcp:test-client" for a in calls)

    run(env, [], body)


def test_a_rejection_and_its_reason_reach_the_agent(env):
    async def body(ed, fake):
        await enable(ed)
        c = Client("C:/mock/project")
        await c.init()
        await c.call("script_edit", {"path": "res://player.gd", "old_text": "var speed := 200", "new_text": "var speed := 900"})
        step_id = (await c.call("changes_submit", {"title": "加快速度"}))["structuredContent"]["step_id"]
        sid = [p for m, p in ed.notes if m == "step.proposed"][0]["session_id"]
        await ed.request("step.reject", {"session_id": sid, "step_id": step_id, "reason": "太快了", "origin": UI})
        # a decision made meanwhile frees the session for the next group without asking for the status first
        r = await c.call("script_edit", {"path": "res://player.gd", "old_text": "var speed := 200", "new_text": "var speed := 250"})
        assert not r["isError"]
        st = (await c.call("changes_status", {"step_id": step_id}))["structuredContent"]
        assert st["state"] == "rejected" and st["message"] == "太快了"
        assert ed.scripts["res://player.gd"] == PLAYER_GD
        await c.close()

    run(env, [], body)


# ---- access levels, the policy and egress ----------------------------------------------------------------
def test_read_access_has_no_edits_and_the_policy_still_applies(env):
    async def body(ed, fake):
        await enable(ed, "read")
        c = Client("C:/mock/project")
        await c.init()
        names = {t["name"] for t in (await c.rpc("tools/list"))["result"]["tools"]}
        assert "script_read" in names and "script_edit" not in names and "changes_submit" not in names
        r = await c.call("script_edit", {"path": "res://player.gd", "old_text": "a", "new_text": "b"})
        assert r["isError"] and "UNSUPPORTED_OPERATION" in text(r)
        r = await c.call("script_read", {"path": "C:/Windows/win.ini"})
        assert r["isError"] and ("PATH_OUTSIDE_PROJECT" in text(r) or "INVALID_ARGUMENT" in text(r))
        r = await c.call("script_read", {})
        assert r["isError"] and "INVALID_ARGUMENT" in text(r)
        assert not any(a.get("path") == "C:/Windows/win.ini" for _, a in ed.tool_calls), "refused before the editor"
        await c.close()

    run(env, [], body)


def test_off_by_default_and_switching_off_disconnects(env):
    async def body(ed, fake):
        pol = (await ed.request("policy.get", {}))["result"]
        assert pol["mcp"]["access"] == "off" and endpoint.read("C:/mock/project") is None
        c = Client("C:/mock/project")
        await c.init()
        r = await c.call("script_read", {"path": "res://player.gd"})
        assert r["isError"] and "没有在运行" in text(r)
        assert (await c.rpc("tools/list"))["result"]["tools"], "the tool list is there even before GodotForge runs"

        await enable(ed)
        assert not (await c.call("script_read", {"path": "res://player.gd"}))["isError"], "the next call connects"
        await enable(ed, "off")
        assert endpoint.read("C:/mock/project") is None
        await asyncio.sleep(0.2)
        r = await c.call("script_read", {"path": "res://player.gd"})
        assert r["isError"] and "没有在运行" in text(r)
        await c.close()

    run(env, [], body)


def test_egress_deny_keeps_mcp_off_and_redact_redacts(env):
    async def body(ed, fake):
        await ed.request("policy.update", {"egress": {"mode": "deny"}, "origin": UI})
        r = await ed.request("policy.update", {"mcp": {"access": "read"}, "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT" and "禁止外发" in r["error"]["message"]
        assert (await ed.request("policy.get", {}))["result"]["mcp"]["available"] is False

        await ed.request("policy.update", {"egress": {"mode": "redact"}, "origin": UI})
        await enable(ed, "read")
        ed.scripts["res://secret.gd"] = 'extends Node\nvar api_key = "abcdefgh12345678xyz"\n'
        c = Client("C:/mock/project")
        await c.init()
        r = await c.call("script_read", {"path": "res://secret.gd"})
        assert "abcdefgh12345678xyz" not in json.dumps(r) and "[已脱敏:secret]" in text(r)
        last = (await ed.request("egress.last", {}))["result"]
        assert last["provider"] == "mcp" and "test-client" in last["model"] and last["redactions"][0]["rule"] == "secret"

        await ed.request("policy.update", {"egress": {"mode": "deny"}, "origin": UI})
        assert (await ed.request("policy.get", {}))["result"]["mcp"]["access"] == "off" and endpoint.read("C:/mock/project") is None
        await asyncio.sleep(0.2)
        assert (await c.call("script_read", {"path": "res://player.gd"}))["isError"]
        await c.close()

    run(env, [], body)


# ---- the agent channel's isolation (PROTOCOL 4.3) -----------------------------------------------------------
def test_the_agent_channel_knows_nothing_but_its_own_methods(env):
    async def body(ed, fake):
        await enable(ed)
        ep = endpoint.read("C:/mock/project")
        editor_token = json.loads((env / "runtime" / "test.json").read_text())["token"]
        url = f"ws://127.0.0.1:{ep['port']}"

        async def hello(token, method="agent.hello"):
            ws = await connect(url)
            params = {"token": token, "client": CLIENT, "project_root": "C:/mock/project"} if method == "agent.hello" else \
                {"protocol_version": "2.17.0-m9", "token": token, "editor_instance_id": "x", "godot_version": "mock",
                 "capabilities": [], "resume": {"session_id": None, "last_sequence": 0}, "project": {"root": "C:/mock/project", "project_id": "x"}}
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": "h", "method": method, "params": params}))
            return ws, json.loads(await ws.recv())

        for bad in ("x" * 40, editor_token):
            ws, r = await hello(bad)
            assert r["error"]["data"]["gf_code"] == "AUTH_DENIED", "only the MCP token opens the agent channel"
            await ws.close()
        ws, r = await hello(ep["token"], "session.hello")
        assert r["error"]["data"]["gf_code"] == "AUTH_DENIED", "the MCP token does not open the editor channel"
        await ws.close()

        ws, r = await hello(ep["token"])
        assert r["result"]["access"] == "suggest"
        assert schemas.errors("agent/agent.hello.result.json", r["result"]) == []
        for i, method in enumerate(sorted(schemas.registry()["methods"])):
            params = {"origin": {"kind": "ui", "widget": "dock", "action": "x"}, "session_id": "s", "step_id": "step-x"}
            await ws.send(json.dumps({"jsonrpc": "2.0", "id": f"m{i}", "method": method, "params": params}))
            reply = json.loads(await ws.recv())
            assert reply["error"]["code"] == -32601, method
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": "t", "method": "agent.tools", "params": {}}))
        tools = json.loads(await ws.recv())["result"]
        assert schemas.errors("agent/agent.tools.result.json", tools) == []
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": "c", "method": "agent.call",
                                  "params": {"name": "script_read", "arguments": {"path": "res://player.gd"}, "call_id": "1"}}))
        res = json.loads(await ws.recv())["result"]
        assert schemas.errors("agent/agent.call.result.json", res) == [] and not res["is_error"]
        await ws.close()
        assert not [m for m, _ in ed.notes if m.startswith(("step.state", "txn.state", "plan.state"))], "nothing reached the control plane"

    run(env, [], body)


# ---- the MCP protocol itself -------------------------------------------------------------------------------
def test_mcp_version_negotiation_and_errors(env):
    async def body(ed, fake):
        await enable(ed)
        old = Client("C:/mock/project")
        assert (await old.init("2024-11-05"))["protocolVersion"] == "2024-11-05"
        r = await old.call("script_read", {"path": "res://player.gd"})
        assert "structuredContent" not in r, "structured results only from 2025-06-18"
        await old.close()
        new = Client("C:/mock/project")
        assert (await new.init("2099-01-01"))["protocolVersion"] == "2025-06-18"
        assert (await new.rpc("ping"))["result"] == {}
        assert (await new.rpc("resources/list"))["error"]["code"] == -32601
        assert (await new.rpc("tools/call", {"name": 5}))["error"]["code"] == -32602
        r = await new.call("no_such_tool")
        assert r["isError"] and "没有这个工具" in text(r)
        await new.close()

    run(env, [], body)


def test_the_stdio_loop(env):
    """bridge.run over byte streams: line in, line out, nothing else on stdout."""
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "clientInfo": CLIENT}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    stdin = io.BytesIO(b"".join(json.dumps(l).encode() + b"\n" for l in lines) + b"not json\n")
    out = Out()
    assert asyncio.run(bridge_mod.run("C:/nowhere/project", stdin, out)) == 0
    assert [m.get("id") for m in out.lines] == [1, 2, None]
    assert out.lines[0]["result"]["protocolVersion"] == "2025-03-26"
    assert out.lines[2]["error"]["code"] == -32700


def test_the_agent_schemas_are_all_in_the_registry():
    reg = schemas.registry()
    refs = {spec[k] for section in ("agent_methods", "agent_tools") for n, spec in reg[section].items() if not n.startswith("$")
            for k in ("params", "result", "args") if k in spec}
    on_disk = {p.relative_to(schemas.schemas_dir()).as_posix() for p in (schemas.schemas_dir() / "agent").glob("*.json")}
    assert refs == on_disk
    assert set(reg["agent_methods"]) - {"$comment"} == {"agent.hello", "agent.tools", "agent.call", "agent.bye"}
    assert not (set(reg["agent_methods"]) | set(reg["agent_tools"])) & (set(reg["methods"]) | set(reg["tools"])), \
        "agent-channel names are not editor-channel names"
