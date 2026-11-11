"""Editor connection: JSON-RPC over WebSocket (see docs/design/PROTOCOL.md)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Callable


class ToolError(Exception):
    def __init__(self, gf_code: str, message: str, retryable: bool = False):
        super().__init__(f"{gf_code}: {message}")
        self.gf_code = gf_code
        self.message = message
        self.retryable = retryable


class EditorConnection:
    def __init__(self, ws, recorder: Callable[[str, str], None] | None = None):
        self.ws = ws
        self.recorder = recorder  # recorder(direction, raw_text); direction is "in" or "out"
        self.hello: dict[str, Any] = {}
        self.context: dict[str, Any] = {}
        self.epoch: int | None = None
        self._next = 0
        self._seq = 0
        self._pending: dict[str, asyncio.Future] = {}

    async def _send(self, msg: dict) -> None:
        raw = json.dumps(msg, ensure_ascii=False)
        if self.recorder:
            self.recorder("out", raw)
        await self.ws.send(raw)

    def record_in(self, raw: str) -> None:
        if self.recorder:
            self.recorder("in", raw)

    async def request(self, method: str, params: dict, timeout: float = 15.0) -> dict:
        self._next += 1
        rid = f"r{self._next}"
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def event(self, session_id: str, type_: str, **payload) -> None:
        self._seq += 1
        await self.notify("task.event", {"session_id": session_id, "sequence": self._seq, "type": type_, **payload})

    async def respond(self, rid: str, result: dict) -> None:
        await self._send({"jsonrpc": "2.0", "id": rid, "result": result})

    async def respond_error(self, rid: str, gf_code: str, message: str, retryable: bool = False) -> None:
        await self._send({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32000, "message": message, "data": {"gf_code": gf_code, "retryable": retryable}}})

    def on_response(self, msg: dict) -> None:
        fut = self._pending.get(str(msg.get("id")))
        if fut is not None and not fut.done():
            fut.set_result(msg)

    async def invoke(self, tool: str, arguments: dict, *, base_epoch: int | None | str = "auto",
                     undo_label: str | None = None, timeout: float = 15.0) -> dict:
        """Call an editor tool. Raises ToolError on failure; tracks editor_epoch."""
        params: dict[str, Any] = {"schema_version": "2.0", "request_id": f"req-{uuid.uuid4().hex[:12]}",
                                  "tool": tool, "arguments": arguments}
        if base_epoch == "auto":
            base_epoch = self.epoch
        if base_epoch is not None:
            params["base_epoch"] = base_epoch
        if undo_label:
            params["undo_label"] = undo_label
        msg = await self.request("tool.invoke", params, timeout=timeout)
        if "error" in msg:
            data = msg["error"].get("data", {})
            raise ToolError(data.get("gf_code", "ENGINE_ERROR"), msg["error"].get("message", ""), data.get("retryable", False))
        result = msg.get("result", {})
        if "new_epoch" in result:
            self.epoch = int(result["new_epoch"])
        return result
