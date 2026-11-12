"""Mock Editor (ROADMAP I1-2): the editor side of the protocol, in Python.

Lets Agent-side code be tested deterministically without Godot. Behaves like the
GDScript plugin: handshake with resume, context.update, tool execution against an
in-memory scene / scripts / error list, editor_epoch, and event de-duplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from websockets.asyncio.client import connect


class MockEditor:
    def __init__(self, data_dir: Path, instance: str, project_root: str = "C:/mock/project"):
        self.data_dir, self.instance, self.project_root = data_dir, instance, project_root
        self.nodes = {".": {"name": "Player", "type": "CharacterBody2D", "props": {"position": {"type": "Vector2", "x": 0, "y": 0}}}}
        self.scripts: dict[str, str] = {}
        self.errors: list[dict] = []
        self.current_script = None
        self.epoch = 0
        self.events: list[dict] = []
        self.duplicates = 0
        self.tool_calls: list[tuple[str, dict]] = []      # every tool.invoke received (including resends)
        self.executions: list[tuple[str, dict]] = []      # tools actually executed
        self.recent: dict[str, tuple[str, dict]] = {}     # request_id -> (args json, reply), like plugin.gd
        self.drop_reply_once: set[str] = set()            # tools whose next reply is "lost": execute, then drop the connection
        self.resume_session = None
        self.resume_seq = 0
        self.ws = None
        self._reader = None
        self._pending: dict[str, asyncio.Future] = {}
        self._next = 0

    # ---- connection ---------------------------------------------------------
    async def connect(self, timeout: float = 10.0) -> dict:
        disc = self.data_dir / "runtime" / f"{self.instance}.json"
        for _ in range(int(timeout * 20)):
            if disc.exists():
                break
            await asyncio.sleep(0.05)
        info = json.loads(disc.read_text(encoding="utf-8"))
        self.ws = await connect(f"ws://127.0.0.1:{info['port']}")
        self._reader = asyncio.create_task(self._read_loop())
        hello = await self.request("session.hello", {
            "protocol_version": "2.4.0-m2", "token": info["token"], "editor_instance_id": self.instance,
            "godot_version": "mock", "project": {"root": self.project_root, "project_id": "mock"},
            "capabilities": [], "resume": {"session_id": self.resume_session,
                                           "last_sequence": self.resume_seq if self.resume_session else None}})
        await self.notify("context.update", self.context())
        return hello

    async def disconnect(self) -> None:
        await self.ws.close()
        if self._reader:
            await asyncio.gather(self._reader, return_exceptions=True)

    async def request(self, method: str, params: dict, timeout: float = 10.0) -> dict:
        self._next += 1
        rid = f"e{self._next}"
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method: str, params: dict) -> None:
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}))

    async def start_task(self, text: str, mode: str = "ask", session_id: str | None = None, origin_kind: str = "ui") -> dict:
        params = {"text": text, "mode": mode, "origin": {"kind": origin_kind, "widget": "dock", "action": "send"},
                  "context": self.context()}
        if session_id:
            params["session_id"] = session_id
        return await self.request("task.start", params)

    async def wait_event(self, pred, timeout: float = 10.0) -> dict:
        for _ in range(int(timeout * 50)):
            for e in self.events:
                if pred(e):
                    return e
            await asyncio.sleep(0.02)
        raise AssertionError(f"event not seen; got {[(e['type'], e.get('message')) for e in self.events]}")

    async def _read_loop(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if "method" in msg and "id" in msg:
                await self._handle_request(msg)
            elif "method" in msg:
                self._handle_notification(msg)
            elif msg.get("id") in self._pending:
                self._pending.pop(msg["id"]).set_result(msg)

    def _handle_notification(self, msg: dict) -> None:
        if msg["method"] != "task.event":
            return
        p = msg["params"]
        if p["session_id"] == self.resume_session and p["sequence"] <= self.resume_seq:
            self.duplicates += 1  # same rule as plugin.gd
            return
        self.resume_session, self.resume_seq = p["session_id"], p["sequence"]
        self.events.append(p)

    async def _handle_request(self, msg: dict) -> None:
        p = msg["params"]
        self.tool_calls.append((p["tool"], p.get("arguments", {})))
        rid, args_key = p.get("request_id", ""), json.dumps(p.get("arguments", {}), sort_keys=True)
        if rid in self.recent:                      # resent after a lost reply: answer from memory
            prev_args, reply = self.recent[rid]
            if prev_args != args_key:
                await self._error(msg["id"], "INVALID_ARGUMENT", "request_id reused with different arguments")
            else:
                await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **reply}))
            return
        if p.get("base_epoch") is not None and p["base_epoch"] != self.epoch:
            reply = {"error": {"code": -32000, "message": "stale epoch", "data": {"gf_code": "EDITOR_STATE_CHANGED", "retryable": False}}}
        else:
            try:
                result = self.execute(p["tool"], p.get("arguments", {}))
                self.executions.append((p["tool"], p.get("arguments", {})))
                result["new_epoch"] = self.epoch
                reply = {"result": result}
            except KeyError as e:
                reply = {"error": {"code": -32000, "message": f"not found: {e}", "data": {"gf_code": "INVALID_ARGUMENT", "retryable": False}}}
        self.recent[rid] = (args_key, reply)
        if p["tool"] in self.drop_reply_once:
            self.drop_reply_once.discard(p["tool"])
            await self.ws.close()                   # executed, but the reply never arrives
            return
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **reply}))

    async def _error(self, rid, code, message):
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32000, "message": message, "data": {"gf_code": code, "retryable": False}}}))

    # ---- editor model ---------------------------------------------------------
    def context(self) -> dict:
        return {"epoch": self.epoch, "active_scene": "res://scenes/player.tscn", "selection": [],
                "open_scenes": ["res://scenes/player.tscn"], "current_script": self.current_script,
                "recent_errors": self.errors[-5:]}

    def execute(self, tool: str, args: dict) -> dict:
        if tool == "editor.context":
            return self.context()
        if tool == "scene.inspect":
            return {"scene_path": "res://scenes/player.tscn", "nodes": [
                {"path": path, "name": n["name"], "type": n["type"], "owner_ok": True, "script": ""}
                for path, n in self.nodes.items()]}
        if tool == "node.inspect":
            n = self.nodes[args["node_path"]]
            return {"node_path": args["node_path"], "type": n["type"],
                    "properties": {k: n["props"][k] for k in args["properties"] if k in n["props"]}}
        if tool == "script.read":
            text = self.scripts[args["path"]]
            lines = text.splitlines()
            a, b = args.get("from_line", 1), min(args.get("to_line", len(lines)), len(lines))
            return {"path": args["path"], "text": "\n".join(f"{i}\t{lines[i - 1]}" for i in range(a, b + 1)),
                    "sha256": hashlib.sha256(text.encode()).hexdigest(), "line_count": len(lines),
                    "from_line": a, "to_line": b, "from_buffer": False, "truncated": False}
        if tool == "errors.read":
            return {"errors": self.errors[-args.get("limit", 20):]}
        if tool == "node.add":
            path = args["name"] if args["parent_path"] == "." else f"{args['parent_path']}/{args['name']}"
            self.nodes[path] = {"name": args["name"], "type": args["type"], "props": {}}
            self.epoch += 1
            return {"node_path": path, "undo_label": "AI: node.add"}
        raise KeyError(tool)
