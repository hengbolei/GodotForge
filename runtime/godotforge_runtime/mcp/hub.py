"""The Runtime side of MCP access (MCP.md 3, 4, 6-8): the endpoint file, the agent channel and its sessions.

An agent connection is told apart from the editor by its first message (agent.hello with the MCP token). It is
served here, by a dispatcher that knows only agent.tools / agent.call / agent.bye: the editor channel's handlers,
control plane included, are not reachable from it (PROTOCOL 4.3).

Each connection is one session (source "mcp:<client>"), created in the project's store on its first tool call:
- read tools run through the same ToolGateway and PolicyEngine as the built-in agent;
- edit tools go to a ChangeGroupBuilder, as in suggest mode; changes.submit hands the group to the developer
  (step.proposed with the source), changes.status reads the decision. Applying is the developer's alone.
Every result passes the project's egress setting (redact: redacted; deny: MCP is off) and is audited with the
source. The session's tool lines are stored as events (not sent live) so the conversation can be opened later."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import sqlite3
import sys
import time
import uuid
from pathlib import Path

from websockets.exceptions import ConnectionClosed

from ..i18n import tr
from .. import __version__, egress, logs, schemas
from ..config import data_dir, project_dir, project_key
from ..ipc.connection import EditorConnection, ToolError
from . import endpoint, mapping

MAX_CALLS = 1000
MAX_ARGS_BYTES = 256 * 1024
MAX_WAIT = 50
STEP_STATES = {"PROPOSED": "proposed", "APPLIED": "applied", "REJECTED": "rejected", "SKIPPED": "skipped",
               "TAKEN_OVER": "taken_over", "UNDONE": "undone", "PARTIALLY_UNDONE": "partially_undone",
               "CONFLICTED": "conflicted", "FAILED": "failed"}
_NAME_OK = re.compile(r"[^A-Za-z0-9 ._\-]")


def client_label(name: str) -> str:
    """clientInfo.name as shown and audited: letters, digits, space and ._- only, at most 64 characters."""
    return _NAME_OK.sub("", str(name or ""))[:64].strip() or tr("MCP 客户端")


def _root(conn) -> str | None:
    return ((getattr(conn, "hello", None) or {}).get("project") or {}).get("root")


class McpHub:
    def __init__(self, runtime):
        self.rt = runtime
        self.token = secrets.token_urlsafe(32)
        logs.register_secret(self.token)
        self.port: int | None = None
        self.sessions: dict[str, AgentSession] = {}
        self.written: set[str] = set()   # project roots whose endpoint file this Runtime wrote
        self.log = logs.get()

    # ---- the endpoint file and the developer's settings -------------------------------------------------
    def sync(self, root: str | None, store) -> str:
        """Write or remove the project's endpoint file to match its MCP access; returns the access in force.
        Egress deny turns MCP off (MCP.md 7)."""
        if not root or store is None:
            return "off"
        access = store.mcp_access()
        if access != "off" and store.egress()["mode"] == "deny":
            access = store.set_mcp_access("off")
            self.log.info("MCP access switched off: this project's egress is deny")
        if access != "off" and self.port is not None:
            endpoint.write(root, self.port, self.token)
            self.written.add(root)
        else:
            endpoint.remove_if_ours(root)
            self.written.discard(root)
        return access

    def shutdown(self) -> None:
        for root in list(self.written):
            endpoint.remove_if_ours(root)
        self.written.clear()

    def clients(self, root: str | None) -> list[dict]:
        key = project_key(root) if root else None
        return [{"name": s.client, "session_id": s.session_id, "connected_at": s.connected_at}
                for s in self.sessions.values() if key and project_key(s.root) == key][:16]

    async def disconnect(self, root: str | None, reason: str) -> None:
        key = project_key(root) if root else None
        for s in list(self.sessions.values()):
            if key and project_key(s.root) == key:
                await s.close(reason)

    @staticmethod
    def client_config(root: str) -> dict:
        """What an MCP client runs (the settings page copies it): this Python, the Runtime's run.py, --mode mcp."""
        run_py = Path(__file__).resolve().parents[2] / "run.py"
        return {"command": sys.executable, "args": [str(run_py), "--mode", "mcp", "--project", root]}

    def describe(self, root: str | None, store) -> dict:
        out = {"access": store.mcp_access() if store is not None else "off",
               "available": store is None or store.egress()["mode"] != "deny", "clients": self.clients(root)}
        if root:
            out["client_config"] = self.client_config(root)
        return out

    async def editor_connected(self, conn) -> None:
        """An editor (re)connected: the change groups MCP sessions are waiting on are shown again."""
        key = project_key(_root(conn) or "")
        for s in list(self.sessions.values()):
            if project_key(s.root) == key and s.waiting is not None and s.waiting["method"] == "step.proposed":
                await conn.notify("step.proposed", s.waiting["params"])   # (a batch's txn.proposed is re-sent by the txn service)

    # ---- the agent channel ------------------------------------------------------------------------------
    def _link_for(self, root: str):
        key = project_key(root)
        for link in self.rt.links.values():
            conn = link.conn
            if conn is not None and _root(conn) and project_key(_root(conn)) == key:
                return link, _root(conn)
        return None, None

    async def serve(self, ws, hello: dict) -> None:
        chan = EditorConnection(ws)            # used only to send replies (no recorder: not the editor protocol)
        rid = str(hello.get("id"))
        params = hello.get("params") if isinstance(hello.get("params"), dict) else {}
        problems = schemas.errors("agent/agent.hello.params.json", params)
        if problems or not secrets.compare_digest(str(params.get("token", "")), self.token):
            await chan.respond_error(rid, "AUTH_DENIED", "handshake rejected")
            await ws.close()
            self.log.warning("MCP handshake rejected%s", f": {problems[0]}" if problems else "")
            return
        link, root = self._link_for(str(params["project_root"]))
        if link is None:
            await chan.respond_error(rid, "EDITOR_DISCONNECTED", tr("这个工程没有在 Godot 中打开（或 GodotForge 插件没有连接）"), True)
            await ws.close()
            return
        store = self.rt.store_for(root)
        access = self.sync(root, store)
        if access == "off":
            await chan.respond_error(rid, "AUTH_DENIED", tr("这个工程没有开启 MCP 接入（在 GodotForge 设置中开启）"))
            await ws.close()
            return
        session = AgentSession(self, link, root, store, access, client_label(params["client"]["name"]), chan)
        self.sessions[session.session_id] = session
        self.log.info("MCP client connected: %s (%s access, session %s)", session.client, access, session.session_id)
        try:
            await chan.respond(rid, {"session_id": session.session_id, "access": access, "source": session.source,
                                     "project": {"name": Path(root).name[:200]}, "runtime_version": __version__})
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict) or "method" not in msg:
                    continue
                if not await self._dispatch(session, chan, msg):
                    break
        except ConnectionClosed:
            pass
        finally:
            self.sessions.pop(session.session_id, None)
            await session.ended()
            self.log.info("MCP client disconnected: %s (session %s, %d calls)", session.client, session.session_id, session.calls)

    async def _dispatch(self, session: "AgentSession", chan: EditorConnection, msg: dict) -> bool:
        """One agent request, answered in order (one at a time per connection). False ends the connection."""
        method, rid = str(msg["method"]), msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        spec = {k: v for k, v in schemas.registry().get("agent_methods", {}).items() if not k.startswith("$")}.get(method)
        if spec is None:   # the agent channel knows nothing else: no control plane, no editor-channel method
            if rid is not None:
                await chan._send({"jsonrpc": "2.0", "id": str(rid), "error": {
                    "code": -32601, "message": f"method not found: {method[:80]}", "data": {"gf_code": "UNSUPPORTED_OPERATION"}}})
            return True
        problems = schemas.errors(spec["params"], params)
        if problems:
            if rid is not None:
                await chan.respond_error(str(rid), "INVALID_ARGUMENT", f"{method}: " + "; ".join(problems[:3]))
            return True
        if method == "agent.bye":
            if rid is not None:
                await chan.respond(str(rid), {})
            return False
        if rid is None:
            return True
        if method == "agent.tools":
            await chan.respond(str(rid), {"tools": session.tools()[0]})
        elif method == "agent.call":
            await chan.respond(str(rid), await session.call(params["name"], params["arguments"], params["call_id"]))
        elif method == "agent.hello":
            await chan.respond_error(str(rid), "INVALID_ARGUMENT", "already connected")
        return True


class AgentSession:
    def __init__(self, hub: McpHub, link, root: str, store, access: str, client: str, chan: EditorConnection):
        self.hub, self.link, self.root, self.store, self.access, self.client, self.chan = hub, link, root, store, access, client, chan
        self.session_id = f"mcp-{uuid.uuid4().hex[:10]}"
        self.source = f"mcp:{client}"
        self.connected_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.calls = 0
        self.created = False
        self.gateway = None
        self.builder = None
        self.waiting: dict | None = None   # the group waiting for the developer: {step_id, method, params}

    # ---- what the agent sees ----------------------------------------------------------------------------
    def tools(self) -> tuple[list[dict], dict[str, str]]:
        try:
            features = getattr(self.link, "features", None)
        except ToolError:
            features = None
        return mapping.tool_defs(self.access, features)

    def _mode(self) -> str:
        return mapping.mode_for(self.access)

    def _ensure_session(self) -> None:
        if self.created:
            return
        if self.store.session(self.session_id) is None:
            # provider column = the source: what drove this session (MCP.md 8)
            self.store.create_session(self.session_id, self._mode(), self.source, tr("{0}（MCP）", self.client))
            from .. import conversations
            conversations.record_turn(self.store, self.session_id, tr("{0} 经 MCP 连接了本工程", self.client), None)
        self.created = True

    def _gateway(self):
        if self.gateway is None:
            from ..agent.gateway import ToolGateway
            from ..agent.suggest import ChangeGroupBuilder
            self.gateway = ToolGateway(self.link, self.session_id, self._mode())
            if self.access == "suggest":
                self.builder = self.gateway.proposals = ChangeGroupBuilder(self.link, self.session_id)
            egress_mode = self.store.egress()["mode"]
            # a screenshot cannot be redacted (M6): only when content goes out as it is
            self.gateway.image_policy = lambda: (egress_mode == "confirm", tr("外发策略为脱敏：图片无法脱敏，截图没有返回"))
        return self.gateway

    # ---- one call -----------------------------------------------------------------------------------------
    async def call(self, mcp_tool: str, args: dict, call_id: str) -> dict:
        self.calls += 1
        egress_mode = self.store.egress()["mode"]
        if egress_mode == "deny":
            return mapping.result({"error": "EGRESS_DENIED", "message": tr("本工程已禁止外发：MCP 不可用")})
        if self.calls > MAX_CALLS:
            return mapping.result({"error": "BUDGET_EXCEEDED", "message": tr("本次连接的调用已超过 {0} 次，请重新连接", MAX_CALLS)})
        if len(json.dumps(args, ensure_ascii=False).encode("utf-8")) > MAX_ARGS_BYTES:
            return mapping.result({"error": "INVALID_ARGUMENT", "message": tr("参数太大（上限 256 KB）")})
        _, names = self.tools()
        name = names.get(mcp_tool)
        if name is None:
            return mapping.result({"error": "UNSUPPORTED_OPERATION", "message": tr("没有这个工具：{0}（MCP 接入档位为 {1}）", mcp_tool, self.access)})
        if not self.link.ready.is_set():
            return mapping.result({"error": "EDITOR_DISCONNECTED",
                                   "message": tr("GodotForge 没有在运行：请在 Godot 中打开这个工程并启用插件")})
        self._ensure_session()
        if self.waiting is not None:   # decided meanwhile (the agent need not ask changes_status first)
            step = self.store.step(self.waiting["step_id"])
            if step is None or step["state"] != "PROPOSED":
                self.waiting = None
                self.store.set_state(self.session_id, "ACTIVE")
        try:
            if name.startswith("changes."):
                out = await getattr(self, "_" + name.split(".", 1)[1])(args)
            else:
                out = await self._tool(name, args, call_id)
        except ToolError as e:
            out = {"error": e.gf_code, "message": e.message}
        target = next((args[k] for k in ("path", "scene_path", "script_path") if isinstance(args.get(k), str)), None)
        outcome = out.get("error") or ("proposed" if out.get("proposed") else "ok")
        egress.audit(project_dir(self.root), "tool_call", session_id=self.session_id, tool=name, target=target,
                     outcome=outcome, source=self.source)
        self.store.append_event(self.session_id, "tool_finished", {"message": f"{name} {'ok' if 'error' not in out else out['error']}"})
        out, counts = self._redacted(out, egress_mode)
        res = mapping.result(out)
        image = self.gateway.pending_image if self.gateway is not None else None
        if image is not None:
            self.gateway.pending_image = None
            if len(res["content"]) < 8:
                res["content"].append({"type": "image", "data": image["data"], "mimeType": image["mime"]})
        egress.record_sent(data_dir(), self.root, provider="mcp", model=tr("{0}（MCP 客户端）", self.client), mode=egress_mode,
                           messages=[{"role": "tool", "content": p.get("text", tr("[图片]"))} for p in res["content"]],
                           counts=counts, tools=0)
        return res

    async def _tool(self, name: str, args: dict, call_id: str) -> dict:
        from ..agent.suggest import is_edit_tool
        if is_edit_tool(name) and self.waiting is not None:
            return {"error": "SESSION_BUSY", "message": tr("上一组修改还在等待开发者审查；用 changes_status 查看结果后再提出新的修改")}
        return await self._gateway().call(f"mcp:{self.calls}:{call_id}", name, args)

    def _redacted(self, out, egress_mode: str):
        """What leaves for the client's model (MCP.md 7): with egress redact, every string of the result is redacted
        (before it is turned into JSON text, so quoted values are still recognised). (out, counts per rule)"""
        counts: dict[str, int] = {}
        if egress_mode != "redact":
            return out, counts
        rules = egress.rules_for(self.root)

        def walk(v):
            if isinstance(v, str):
                return egress.redact_text(v, rules, counts)
            if isinstance(v, dict):
                return {k: walk(x) for k, x in v.items()}
            if isinstance(v, list):
                return [walk(x) for x in v]
            return v
        return walk(out), counts

    # ---- the change group ----------------------------------------------------------------------------------
    async def _preview(self, args: dict) -> dict:
        self._gateway()
        items = []
        for i in (self.builder.items if self.builder is not None else []):
            proposed = i.get("proposed") if isinstance(i.get("proposed"), dict) else {}
            diff = proposed.get("unified")
            if diff is None and proposed.get("blob_ref"):
                data = self.builder.blobs.get(proposed["blob_ref"])
                diff = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else None
            if diff is None:
                diff = json.dumps(proposed, ensure_ascii=False)[:4000]
            items.append({"item_id": i["item_id"], "tool": i["tool"], "summary": i["summary"],
                          "targets": [t for t in i.get("targets", []) if t], "diff": diff[:20000]})
        out = {"items": items, "waiting_step": self.waiting["step_id"] if self.waiting else None}
        sem = self.builder.semantic() if self.builder is not None and self.builder.items else None
        if sem is not None:
            out["semantic"] = sem
        return out

    async def _submit(self, args: dict) -> dict:
        self._gateway()
        if self.waiting is not None:
            return {"error": "SESSION_BUSY", "message": tr("修改组 {0} 还在等待开发者审查", self.waiting['step_id'])}
        if self.builder is None or not self.builder.items:
            return {"error": "INVALID_ARGUMENT", "message": tr("没有待提交的修改：先用编辑工具提出修改")}
        summary = str(args.get("summary", "")).strip()
        step, params = await self.builder.finalize(str(args["title"]), {"source": self.source}, notify=False)
        if summary:
            self.store.append_event(self.session_id, "text_delta", {"text": summary})
            self.store.append_event(self.session_id, "text_done", {})
            self.store.append_message(self.session_id, {"role": "assistant", "content": summary})
        self.store.set_state(self.session_id, "WAITING_FOR_DEVELOPER")
        try:
            features = getattr(self.link, "features", None)
        except ToolError:
            features = None
        if features is not None and "mcp" not in features:
            params.pop("source", None)   # an editor before 2.15 does not know the field
        self.waiting = {"step_id": step["step_id"], "method": step["ask_method"], "params": params}
        await self.link.notify(step["ask_method"], params)
        from ..agent.suggest import ChangeGroupBuilder
        self.builder = self.gateway.proposals = ChangeGroupBuilder(self.link, self.session_id)   # the next group
        return {"step_id": step["step_id"], "state": "proposed",
                "message": tr("已提交给开发者审查：编辑器中出现了一张卡片。用 changes_status 查看结果（可以等待）。")}

    async def _status(self, args: dict) -> dict:
        step_id = str(args["step_id"])
        deadline = time.monotonic() + min(int(args.get("wait_seconds", 0)), MAX_WAIT)
        while True:
            step = self.store.step(step_id)
            if step is None or step["session_id"] != self.session_id:
                return {"error": "INVALID_ARGUMENT", "message": tr("本会话没有这个修改组：{0}", step_id)}
            if step["state"] != "PROPOSED" or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.25)
        if step["state"] != "PROPOSED" and self.waiting is not None and self.waiting["step_id"] == step_id:
            self.waiting = None
            self.store.set_state(self.session_id, "ACTIVE")
        out = {"step_id": step_id, "state": STEP_STATES.get(step["state"], "failed"),
               "items": [{"item_id": i["item_id"], "status": str(i.get("status", ""))} for i in step["items"]]}
        message = step.get("reason") or next((i.get("message") for i in step["items"] if i.get("message")), None)
        if step["state"] == "PROPOSED":
            message = tr("开发者还没有做出决定")
        if message:
            out["message"] = str(message)[:2000]
        return out

    # ---- the end -----------------------------------------------------------------------------------------
    async def close(self, reason: str) -> None:
        try:
            await self.chan.ws.close(reason=reason[:100])
        except Exception:
            pass

    async def ended(self) -> None:
        if not self.created:
            return
        try:
            s = self.store.session(self.session_id)
            if s is not None and s["state"] != "WAITING_FOR_DEVELOPER":
                self.store.set_state(self.session_id, "COMPLETED")
        except sqlite3.Error:   # the Runtime is shutting down (its stores closed first)
            pass
