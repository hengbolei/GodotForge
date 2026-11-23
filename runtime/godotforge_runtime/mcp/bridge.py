"""The MCP bridge (MCP.md 2, 10): what an MCP client starts as a subprocess.

stdio, one JSON-RPC message per line, UTF-8. Only initialize / ping / tools/list / tools/call (and the client's
notifications) are answered; capabilities: tools only. Each tool call goes to the Runtime that serves the project, over
the agent channel, with the MCP token from the project's endpoint file. The bridge keeps no project state: when
GodotForge is not running (no endpoint file, the Runtime gone, MCP switched off) a call says so and the next call tries
again. Nothing but protocol messages goes to stdout; diagnostics go to stderr."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .. import __version__
from . import endpoint, mapping

SUPPORTED = ["2025-06-18", "2025-03-26", "2024-11-05"]   # newest first
STRUCTURED_SINCE = "2025-06-18"
NOT_RUNNING = "GodotForge 没有在运行：请在 Godot 中打开这个工程、启用 GodotForge 插件，并在 GodotForge 设置中开启 MCP 接入"
INSTRUCTIONS = ("GodotForge 连接的是 Godot 4 编辑器中正在打开的工程。读工具返回工程的真实状态；编辑工具不会直接修改工程，"
                "而是加入待提交的修改组，最后用 changes_submit 交给开发者在编辑器中审查，再用 changes_status 查看结果。")

log = logging.getLogger("godotforge.mcp")


class AgentLink:
    """The agent channel to the Runtime, (re)opened on demand."""

    def __init__(self, project: str):
        self.project = project
        self.ws = None
        self.client = {"name": "MCP 客户端"}
        self.protocol = SUPPORTED[0]
        self.access: str | None = None
        self._next = 0

    async def _open(self) -> None:
        ep = endpoint.read(self.project)
        if ep is None:
            raise RuntimeError(NOT_RUNNING)
        try:
            self.ws = await connect(f"ws://127.0.0.1:{int(ep['port'])}", max_size=8 * 1024 * 1024, open_timeout=5)
        except (OSError, WebSocketException, asyncio.TimeoutError) as e:
            self.ws = None
            raise RuntimeError(NOT_RUNNING) from e
        res = await self._request("agent.hello", {"token": ep["token"], "client": self.client, "mcp_protocol": self.protocol,
                                                  "project_root": str(ep.get("project_root") or self.project)})
        self.access = res["access"]
        log.info("connected to GodotForge: %s access, session %s", res["access"], res["session_id"])

    async def _request(self, method: str, params: dict) -> dict:
        self._next += 1
        rid = f"a{self._next}"
        try:
            await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False))
            while True:
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), 600))
                if isinstance(msg, dict) and msg.get("id") == rid:
                    break
        except (ConnectionClosed, OSError, asyncio.TimeoutError) as e:
            self.ws = None
            raise RuntimeError(NOT_RUNNING) from e
        if "error" in msg:
            err = msg["error"]
            if method == "agent.hello":
                await self.close()
            raise RuntimeError(f"{err.get('data', {}).get('gf_code', 'ERROR')}：{err.get('message', '')}")
        return msg.get("result", {})

    async def request(self, method: str, params: dict) -> dict:
        if self.ws is None:
            await self._open()
        try:
            return await self._request(method, params)
        except RuntimeError:
            if self.ws is not None:
                raise
            await self._open()     # the Runtime restarted (e.g. the editor reopened the project): once more
            return await self._request(method, params)

    async def close(self) -> None:
        if self.ws is not None:
            try:
                await self._request("agent.bye", {"reason": "client closed"})
            except Exception:
                pass
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None


class Bridge:
    def __init__(self, project: str, out=None):
        self.project = project
        self.link = AgentLink(project)
        self.out = out or sys.stdout.buffer
        self.calls = 0

    def send(self, msg: dict) -> None:
        self.out.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.out.flush()

    def instructions(self) -> str:
        """INSTRUCTIONS, plus the project's Skills (AGENT.md 7.3.5): an agent can load them with skill_load."""
        from .. import skills
        found, _ = skills.discover(self.project)
        if not found:
            return INSTRUCTIONS
        return (INSTRUCTIONS + "工程中有开发者写的 Skills（某类任务的做法说明），任务相符时先用 skill_load 读取：\n"
                + "\n".join(f"- {s.name}：{s.description}" for s in found))

    def reply(self, rid, result: dict) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "result": result})

    def error(self, rid, code: int, message: str) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}})

    async def handle(self, msg) -> None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and "id" in msg and "method" not in msg:
                return   # a response to something we never asked
            self.error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
            return
        method, rid = msg["method"], msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if rid is None:   # notifications: initialized, cancelled (calls are answered in order; nothing to cancel)
            return
        if method == "initialize":
            asked = str(params.get("protocolVersion", ""))
            self.link.protocol = asked if asked in SUPPORTED else SUPPORTED[0]
            info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            self.link.client = {"name": str(info.get("name") or "MCP 客户端")[:64] or "MCP 客户端",
                                **({"version": str(info["version"])[:64]} if info.get("version") else {})}
            self.reply(rid, {"protocolVersion": self.link.protocol, "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": "godotforge", "version": __version__}, "instructions": self.instructions()})
        elif method == "ping":
            self.reply(rid, {})
        elif method == "tools/list":
            try:
                tools = (await self.link.request("agent.tools", {}))["tools"]
            except RuntimeError as e:
                log.info("tools/list while not connected: %s", e)
                tools = mapping.tool_defs("suggest", None)[0]   # what it would offer; calls say why they cannot run
            self.reply(rid, {"tools": tools})
        elif method == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(args, dict):
                self.error(rid, -32602, "tools/call needs a name and an arguments object")
                return
            self.calls += 1
            try:
                res = await self.link.request("agent.call", {"name": name[:64], "arguments": args, "call_id": f"c{self.calls}"})
            except RuntimeError as e:
                self.reply(rid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
                return
            out = {"content": res["content"], "isError": bool(res["is_error"])}
            if "structured" in res and self.link.protocol >= STRUCTURED_SINCE:
                out["structuredContent"] = res["structured"]
            self.reply(rid, out)
        else:
            self.error(rid, -32601, f"method not found: {method[:80]}")


async def run(project: Path, stdin=None, out=None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s godotforge-mcp %(levelname)s %(message)s")
    bridge = Bridge(str(project), out)
    stdin = stdin or sys.stdin.buffer
    loop = asyncio.get_running_loop()
    try:
        while True:
            line = await loop.run_in_executor(None, stdin.readline)
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8") if isinstance(line, bytes) else line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                bridge.error(None, -32700, "parse error")
                continue
            await bridge.handle(msg)
    finally:
        await bridge.link.close()
    return 0
