"""Runtime server: loopback WebSocket, discovery file, handshake, dispatch."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import sys
import time
import uuid
from pathlib import Path

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from . import PROTOCOL_VERSION, __version__
from .connection import EditorConnection


def discovery_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GodotForge" / "runtime" / "discovery.json"


def log(*args) -> None:
    print("[runtime]", *args, file=sys.stderr, flush=True)


def _redact(obj):
    """Recordings may be committed: strip the session token and local absolute paths."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "token":
                out[k] = "<redacted:token>"
            elif k == "root" and isinstance(v, str):
                out[k] = "<redacted:project-root>"
            else:
                out[k] = _redact(v)
        return out
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj


def make_recorder():
    """If GODOTFORGE_RECORD is set, append every frame (redacted) to that JSONL file."""
    path = os.environ.get("GODOTFORGE_RECORD")
    if not path:
        return None
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")

    def record(direction: str, raw: str) -> None:
        try:
            msg = _redact(json.loads(raw))
        except json.JSONDecodeError:
            msg = {"unparseable": True}
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"dir": direction, "msg": msg}, ensure_ascii=False) + "\n")

    return record


class Runtime:
    def __init__(self, mode: str, report_path: Path | None = None, repeat: int = 3):
        self.mode = mode
        self.report_path = report_path
        self.repeat = repeat
        self.token = secrets.token_urlsafe(32)
        self.done = asyncio.Event()
        self.exit_code = 0

    async def handler(self, ws) -> None:
        conn = EditorConnection(ws, make_recorder())
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            conn.record_in(raw)
            msg = json.loads(raw)
            params = msg.get("params", {}) if isinstance(msg, dict) else {}
            if msg.get("method") != "session.hello" or not secrets.compare_digest(str(params.get("token", "")), self.token):
                await conn.respond_error(str(msg.get("id")), "AUTH_DENIED", "handshake rejected")
                await ws.close()
                log("handshake rejected")
                return
            if str(params.get("protocol_version", "")).split(".")[0] != PROTOCOL_VERSION.split(".")[0]:
                await conn.respond_error(str(msg.get("id")), "PROTOCOL_INCOMPATIBLE", "protocol major version mismatch")
                await ws.close()
                return
            conn.hello = {k: v for k, v in params.items() if k != "token"}
            await conn.respond(str(msg["id"]), {
                "protocol_version": PROTOCOL_VERSION,
                "runtime_version": __version__,
                "capabilities": ["m0"],
                "connection_id": f"conn-{uuid.uuid4().hex[:8]}",
                "resumed": False,
            })
            log("editor connected:", conn.hello.get("godot_version"), conn.hello.get("project", {}).get("root"))
            reader = asyncio.create_task(self._read_loop(conn))
            if self.mode in ("demo", "eval"):
                if self.mode == "demo":
                    from .demo import run_demo
                    report = await run_demo(conn)
                else:
                    from .evaluate import run_eval
                    report = await run_eval(conn, self.repeat)
                self.exit_code = 0 if report["ok"] else 1
                if self.report_path:
                    self.report_path.parent.mkdir(parents=True, exist_ok=True)
                    self.report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                await conn.notify("m0.done", {"ok": report["ok"]})
                self.done.set()
            await reader
        except ConnectionClosed:
            pass
        finally:
            log("editor disconnected")

    async def _read_loop(self, conn: EditorConnection) -> None:
        try:
            async for raw in conn.ws:
                conn.record_in(raw)
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "method" in msg:
                    if "id" in msg:
                        asyncio.create_task(self._dispatch_request(conn, msg))
                    else:
                        self._dispatch_notification(conn, msg)
                elif "id" in msg:
                    conn.on_response(msg)
        except ConnectionClosed:
            pass

    def _dispatch_notification(self, conn: EditorConnection, msg: dict) -> None:
        if msg["method"] == "context.update":
            conn.context = msg.get("params", {})
            if "epoch" in conn.context:
                conn.epoch = int(conn.context["epoch"])

    async def _dispatch_request(self, conn: EditorConnection, msg: dict) -> None:
        method, rid, params = msg["method"], str(msg["id"]), msg.get("params", {})
        if method == "task.start":
            origin = params.get("origin", {})
            if origin.get("kind") != "ui":
                await conn.respond_error(rid, "POLICY_DENIED", "task.start must originate from the UI")
                return
            session_id = f"sess-{uuid.uuid4().hex[:8]}"
            await conn.respond(rid, {"session_id": session_id})
            ctx = params.get("context", {})
            if "epoch" in ctx:
                conn.epoch = int(ctx["epoch"])
            from .agent import run_task
            asyncio.create_task(run_task(conn, session_id, str(params.get("text", ""))))
        else:
            await conn.respond_error(rid, "UNSUPPORTED_OPERATION", f"unknown method: {method}")


async def amain(mode: str, report_path: Path | None, repeat: int = 3, project: Path | None = None) -> int:
    rt = Runtime(mode, report_path, repeat)
    if mode == "eval":
        if project is None:
            raise SystemExit("--project is required for eval mode")
        from .evaluate import prepare_scenes
        prepare_scenes(project, repeat)  # before the editor starts, so its first scan sees them
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    disc = discovery_path()
    disc.parent.mkdir(parents=True, exist_ok=True)
    async with serve(rt.handler, sock=sock, max_size=8 * 1024 * 1024):
        disc.write_text(json.dumps({
            "port": port,
            "token": rt.token,
            "pid": os.getpid(),
            "protocol_version": PROTOCOL_VERSION,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }), encoding="utf-8")
        log(f"listening on 127.0.0.1:{port} (mode={mode})")
        try:
            if mode in ("demo", "eval"):
                await rt.done.wait()
                await asyncio.sleep(0.5)  # let m0.done flush
            else:
                await asyncio.Future()
        finally:
            try:
                disc.unlink()
            except FileNotFoundError:
                pass
    return rt.exit_code
