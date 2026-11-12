"""Mock GDScript language server (A2-3 tests): Content-Length framed JSON-RPC over loopback TCP.

Behaves like Godot's on the points the Runtime relies on: initialize -> result; didOpen with a text ->
publishDiagnostics for that uri; didClose -> publishDiagnostics again (Godot re-checks the file on
disk), which the client must not mistake for the next check. A line containing `undefined_call`
is an error, `var unused` a warning. Records every message it received."""

from __future__ import annotations

import asyncio
import json


def diagnose(text: str) -> list[dict]:
    out = []
    for i, line in enumerate(text.split("\n")):
        if "undefined_call" in line:
            col = line.index("undefined_call")
            out.append({"range": {"start": {"line": i, "character": col}, "end": {"line": i, "character": col + 14}},
                        "severity": 1, "source": "gdscript", "message": 'Function "undefined_call()" not found in base self.'})
            # Godot reports some problems twice with different wording; one exact duplicate here
            out.append(dict(out[-1]))
        if "var unused" in line:
            out.append({"range": {"start": {"line": i, "character": 1}, "end": {"line": i, "character": 11}},
                        "severity": 2, "source": "gdscript", "message": '(UNUSED_VARIABLE): The local variable "unused" is declared but never used.'})
    return out


class MockLsp:
    def __init__(self):
        self.received: list[dict] = []
        self.server: asyncio.base_events.Server | None = None
        self.port = 0
        self.connections = 0
        self._writers: list[asyncio.StreamWriter] = []
        self.disk_diagnostics: list[dict] = [{"range": {"start": {"line": 0, "character": 0}}, "severity": 1,
                                              "message": "STALE: diagnostics of the file on disk"}]

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            for w in self._writers:   # wait_closed() waits for open client connections (3.12)
                w.close()
            await self.server.wait_closed()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)

        async def send(msg: dict) -> None:
            body = json.dumps(msg).encode("utf-8")
            writer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            await writer.drain()

        try:
            while True:
                length = 0
                while True:
                    line = await reader.readline()
                    if not line:
                        return
                    if not line.strip():
                        break
                    k, _, v = line.decode().partition(":")
                    if k.lower() == "content-length":
                        length = int(v)
                msg = json.loads(await reader.readexactly(length))
                self.received.append(msg)
                m = msg.get("method")
                if m == "initialize":
                    await send({"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {}}})
                elif m == "textDocument/didOpen":
                    doc = msg["params"]["textDocument"]
                    await asyncio.sleep(0.01)
                    await send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                                "params": {"uri": doc["uri"].replace("file:///C:", "file:///c%3A"), "diagnostics": diagnose(doc["text"])}})
                elif m == "textDocument/didClose":
                    await asyncio.sleep(0.05)
                    await send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                                "params": {"uri": msg["params"]["textDocument"]["uri"], "diagnostics": self.disk_diagnostics}})
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()

    def opened(self) -> list[dict]:
        return [m["params"]["textDocument"] for m in self.received if m.get("method") == "textDocument/didOpen"]
