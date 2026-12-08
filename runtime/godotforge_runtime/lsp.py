"""LspClient (ROADMAP A2-3): diagnostics from the editor's built-in GDScript language server.

Godot runs a language server inside the editor (default 127.0.0.1:6005, also headless; M0 verified).
The Runtime connects to it over TCP, Content-Length framed JSON-RPC, and asks for diagnostics of a
text it supplies: didOpen with the text -> the server parses it and publishes diagnostics -> didClose.
Because the text is ours, the same call checks the editor's current buffer, a file on disk, or the
text a suggest-mode proposal WOULD produce - nothing is written anywhere.

Only loopback is ever contacted, whatever host the editor settings name. One connection per
(port, project root), requests serialised by a lock; the connection is re-made after a failure.
If the server is unreachable, callers get LspUnavailable and report "not verified" - never "no errors"."""

from __future__ import annotations

import asyncio
import json
import time
from urllib.parse import quote, unquote

from .i18n import tr
from . import logs

DEFAULT_PORT = 6005
CONNECT_TIMEOUT = 3.0
REPLY_TIMEOUT = 10.0
SETTLE_SECONDS = 0.3
RETRY_AFTER = 30.0
SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}


class LspUnavailable(Exception):
    pass


def root_uri(project_root: str) -> str:
    p = project_root.replace("\\", "/").rstrip("/")
    return "file:///" + quote(p.lstrip("/"), safe="/:")


class LspClient:
    def __init__(self, project_root: str, port: int = DEFAULT_PORT):
        self.root = root_uri(project_root)
        self.port = int(port)
        self.lock = asyncio.Lock()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._next = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._published: dict[str, list] = {}     # uri -> diagnostics of the latest publish
        self._events: dict[str, asyncio.Event] = {}
        self.server_name = ""
        self._down_until = 0.0   # after a failed connect, answer "unavailable" at once for a while

    def uri(self, res_path: str) -> str:
        if not res_path.startswith("res://"):
            raise ValueError(f"not a res:// path: {res_path}")
        return self.root + "/" + quote(res_path[len("res://"):], safe="/")

    # ---- transport -------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing() and self._task is not None and not self._task.done()

    async def _connect(self) -> None:
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", self.port), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError) as e:
            raise LspUnavailable(tr("无法连接编辑器的 GDScript 语言服务（127.0.0.1:{0}）：{1}", self.port, e or type(e).__name__))
        self._task = asyncio.create_task(self._read_loop())
        init = await self._call("initialize", {"processId": None, "rootUri": self.root, "capabilities": {
            "textDocument": {"publishDiagnostics": {}}}})
        self.server_name = str((init.get("serverInfo") or {}).get("name", "")) if isinstance(init, dict) else ""
        await self._send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = self._task = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(LspUnavailable(tr("语言服务连接已关闭")))
        self._pending.clear()

    async def _send(self, msg: dict) -> None:
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        self._writer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        await self._writer.drain()

    async def _call(self, method: str, params: dict):
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            msg = await asyncio.wait_for(fut, REPLY_TIMEOUT)
        except asyncio.TimeoutError:
            raise LspUnavailable(tr("语言服务没有回应 {0}", method))
        finally:
            self._pending.pop(rid, None)
        if "error" in msg:
            raise LspUnavailable(tr("语言服务拒绝 {0}：{1}", method, msg['error'].get('message', '')))
        return msg.get("result")

    async def _read_loop(self) -> None:
        try:
            while True:
                length = None
                while True:
                    line = await self._reader.readline()
                    if not line:
                        raise ConnectionError("closed")
                    line = line.strip()
                    if not line:
                        break
                    k, _, v = line.decode("ascii", "replace").partition(":")
                    if k.lower() == "content-length":
                        length = int(v.strip())
                if length is None:
                    continue
                msg = json.loads((await self._reader.readexactly(length)).decode("utf-8"))
                self._dispatch(msg)
        except (ConnectionError, asyncio.IncompleteReadError, OSError, ValueError) as e:
            logs.get().info("GDScript language server connection ended: %s", e)
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(LspUnavailable(tr("语言服务连接已断开")))

    def _dispatch(self, msg: dict) -> None:
        if "id" in msg and "method" not in msg:
            fut = self._pending.get(msg["id"])
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif msg.get("method") == "textDocument/publishDiagnostics":
            p = msg.get("params") or {}
            uri = _norm(str(p.get("uri", "")))
            self._published[uri] = list(p.get("diagnostics") or [])
            ev = self._events.get(uri)
            if ev is not None:
                ev.set()
        elif "id" in msg and "method" in msg:
            # a server -> client request (e.g. workspace/configuration): answer so the server never waits
            asyncio.create_task(self._send({"jsonrpc": "2.0", "id": msg["id"], "result": None}))

    # ---- the one operation -------------------------------------------------------------
    async def diagnostics(self, res_path: str, text: str) -> list[dict]:
        """Diagnostics the server reports for `text` as the content of res_path."""
        async with self.lock:
            if not self.connected and time.monotonic() < self._down_until:
                raise LspUnavailable(tr("编辑器的 GDScript 语言服务不可用（127.0.0.1:{0}）", self.port))
            for attempt in (1, 2):
                try:
                    if not self.connected:
                        await self.close()
                        await self._connect()
                    return await self._check(res_path, text)
                except (LspUnavailable, ConnectionError, OSError) as e:
                    await self.close()
                    if attempt == 2:
                        self._down_until = time.monotonic() + RETRY_AFTER
                        raise e if isinstance(e, LspUnavailable) else LspUnavailable(str(e))
        raise AssertionError("unreachable")

    async def _check(self, res_path: str, text: str) -> list[dict]:
        uri = self.uri(res_path)
        key = _norm(uri)
        ev = self._events[key] = asyncio.Event()
        try:
            await self._send({"jsonrpc": "2.0", "method": "textDocument/didOpen", "params": {"textDocument": {
                "uri": uri, "languageId": "gdscript", "version": 1, "text": text}}})
            try:
                await asyncio.wait_for(ev.wait(), REPLY_TIMEOUT)
            except asyncio.TimeoutError:
                raise LspUnavailable(tr("语言服务没有给出 {0} 的诊断", res_path))
            found = self._published.get(key, [])
            # close again so the server goes back to the file on disk; whatever it publishes for the
            # closed document is swallowed here, not taken for the next check of the same file
            ev.clear()
            await self._send({"jsonrpc": "2.0", "method": "textDocument/didClose", "params": {"textDocument": {"uri": uri}}})
            try:
                await asyncio.wait_for(ev.wait(), SETTLE_SECONDS)
            except asyncio.TimeoutError:
                pass
        finally:
            self._events.pop(key, None)
        return [_simplify(d) for d in found]


def _norm(uri: str) -> str:
    """Servers differ in drive-letter case and percent-encoding; compare decoded and case-folded."""
    return unquote(uri).replace("\\", "/").casefold()


def _simplify(d: dict) -> dict:
    start = (d.get("range") or {}).get("start") or {}
    return {"line": int(start.get("line", 0)) + 1, "column": int(start.get("character", 0)) + 1,
            "severity": SEVERITY.get(d.get("severity", 1), "error"), "message": str(d.get("message", ""))[:500]}


_clients: dict[tuple[str, int, int], LspClient] = {}


def client_for(project_root: str, port: int) -> LspClient:
    """One client per project, port and event loop (a client's lock and socket belong to one loop)."""
    key = (project_root, int(port), id(asyncio.get_running_loop()))
    if key not in _clients:
        _clients[key] = LspClient(project_root, int(port))
    return _clients[key]
