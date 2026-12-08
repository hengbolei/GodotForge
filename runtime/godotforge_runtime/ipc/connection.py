"""Editor connection: JSON-RPC over WebSocket (see docs/design/PROTOCOL.md)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Callable

from websockets.exceptions import ConnectionClosed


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
        self.event_store: Callable[[str, str, dict], int] | None = None
        self.store = None  # storage.Store for this editor's project, set after the handshake
        self.provider_id: str | None = None
        self.link = None  # EditorLink for this editor instance, set after the handshake
        self.hello: dict[str, Any] = {}
        self.features: set[str] | None = None   # protocol features both sides support (M8; None = all, before the handshake)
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
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout)
        except ConnectionClosed:
            raise ToolError("EDITOR_DISCONNECTED", "editor connection closed", retryable=True)
        except asyncio.TimeoutError:
            raise ToolError("TIMEOUT", f"{method} timed out after {timeout}s")
        finally:
            self._pending.pop(rid, None)

    def fail_pending(self) -> None:
        """Called when the socket closes: outstanding requests fail instead of hanging until timeout."""
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ToolError("EDITOR_DISCONNECTED", "editor connection closed", retryable=True))

    async def notify(self, method: str, params: dict) -> None:
        """Best effort: a notification to a closed editor is dropped. task.event payloads are
        persisted before sending, so the editor gets them on resume."""
        try:
            await self._send({"jsonrpc": "2.0", "method": method, "params": params})
        except ConnectionClosed:
            pass

    async def event(self, session_id: str, type_: str, **payload) -> None:
        """Emit a task.event. With a store attached, the sequence is per session and persisted,
        so a reconnecting editor can resume from its last seen sequence."""
        if self.event_store is not None:
            seq = self.event_store(session_id, type_, payload)
        else:
            self._seq += 1
            seq = self._seq
        await self.notify("task.event", {"session_id": session_id, "sequence": seq, "type": type_, **payload})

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
                     undo_label: str | None = None, timeout: float = 15.0, negative_test: bool = False,
                     request_id: str | None = None, session_id: str | None = None) -> dict:
        """Call an editor tool. Raises ToolError on failure; tracks editor_epoch.

        negative_test: the request is deliberately invalid (tests the editor's own checks). Its
        request_id starts with "neg-"; the contract checker then requires an error response."""
        prefix = "neg" if negative_test else "req"
        params: dict[str, Any] = {"schema_version": "2.0", "request_id": request_id or f"{prefix}-{uuid.uuid4().hex[:12]}",
                                  "tool": tool, "arguments": arguments}
        if base_epoch == "auto":
            base_epoch = self.epoch
        if base_epoch is not None:
            params["base_epoch"] = base_epoch
        if undo_label:
            params["undo_label"] = undo_label
        if session_id:
            params["session_id"] = session_id     # M6: game.run tells the editor the run is this session's
        msg = await self.request("tool.invoke", params, timeout=timeout)
        if "error" in msg:
            data = msg["error"].get("data", {})
            raise ToolError(data.get("gf_code", "ENGINE_ERROR"), msg["error"].get("message", ""), data.get("retryable", False))
        result = msg.get("result", {})
        if "new_epoch" in result:
            self.epoch = int(result["new_epoch"])
        return result


class EditorLink:
    """A stable handle for one editor instance across reconnects.

    Sessions hold the link, not a connection: tool calls and events always go to the
    editor's current connection. The lock makes "replay missed events, then go live"
    atomic with respect to new events, so the editor never sees them out of order."""

    _own = ("conn", "lock", "ready", "waits", "cancels", "txn", "validation", "game", "locale")

    def __init__(self):
        object.__setattr__(self, "conn", None)
        object.__setattr__(self, "txn", None)                # txn.TransactionService of the project (M4)
        object.__setattr__(self, "validation", None)         # validation.ValidationRunner of the project (M5)
        object.__setattr__(self, "game", None)               # the current game run (game.state params), M6
        object.__setattr__(self, "locale", "zh")             # the developer's language (M10, session.set_locale)
        object.__setattr__(self, "lock", asyncio.Lock())
        object.__setattr__(self, "ready", asyncio.Event())   # set while an editor is connected
        object.__setattr__(self, "cancels", set())             # sessions the developer cancelled (not a shutdown)
        object.__setattr__(self, "waits", {})                # session id -> agent.collab.Pending (what it waits for)

    def detach(self, conn: "EditorConnection") -> None:
        """The connection closed. The link keeps it (attributes stay readable) but is not ready."""
        if self.conn is conn:
            self.ready.clear()

    async def wait_connected(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self.ready.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def __getattr__(self, name):
        if self.conn is None:
            raise ToolError("EDITOR_DISCONNECTED", "no editor connected", retryable=True)
        return getattr(self.conn, name)

    def __setattr__(self, name, value):
        if name in self._own:
            object.__setattr__(self, name, value)
        else:
            setattr(self.conn, name, value)

    async def attach(self, conn: "EditorConnection", session_id: str | None, last_sequence: int) -> int:
        """Make conn the live connection and replay the events it missed. Returns the replay count."""
        async with self.lock:
            prev = self.conn
            if prev is not None and prev is not conn:
                # carry editor-side state that sessions rely on
                for attr in ("provider_id",):
                    if getattr(conn, attr, None) is None:
                        setattr(conn, attr, getattr(prev, attr, None))
            object.__setattr__(self, "conn", conn)
            self.ready.set()
            replay = conn.store.events_after(session_id, last_sequence) if session_id and conn.store.session(session_id) else []
            for seq, type_, payload in replay:
                await conn.notify("task.event", {"session_id": session_id, "sequence": seq, "type": type_, **payload})
            return len(replay)

    async def event(self, session_id: str, type_: str, **payload) -> None:
        conn = self.conn
        seq = conn.event_store(session_id, type_, payload)  # persisted first
        async with self.lock:
            await self.conn.notify("task.event", {"session_id": session_id, "sequence": seq, "type": type_, **payload})
