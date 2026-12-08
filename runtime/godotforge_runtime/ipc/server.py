"""Runtime server: loopback WebSocket, per-instance discovery, handshake, sessions, dispatch.

Lifecycle (M1):
- Launched by the editor plugin with --instance <id> --parent-pid <editor pid>, or started
  by hand / by test scripts with just --instance.
- Exits when the parent editor process dies, or when no editor has been connected for the
  idle grace period (only when a parent pid was given).
- Session events are persisted per project; a reconnecting editor resumes from its last sequence."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import time
import uuid
from pathlib import Path

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from .. import PROTOCOL_VERSION, __version__, i18n, logs, schemas
from ..i18n import tr
from ..config import project_dir
from ..policy import config as policy_config
from ..procutil import is_process_alive
from ..providers import registry as provider_registry
from ..blobs import BlobStore
from ..storage import Store
from . import discovery
from .connection import EditorConnection, EditorLink

_ERROR_CODES = set(json.loads((schemas.schemas_dir() / "common.json").read_text(encoding="utf-8"))
                   ["$defs"]["ErrorCode"]["enum"])

IDLE_GRACE_SECONDS = 30.0
STARTUP_GRACE_SECONDS = 60.0


def _redact(obj):
    """Recordings may be committed: strip the session token and local absolute paths."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "token":
                out[k] = "<redacted:token>"
            elif k == "api_key":
                out[k] = "<redacted:api-key>"   # provider.set_key (M8)
            elif k == "root" and isinstance(v, str):
                out[k] = "<redacted:project-root>"
            elif k == "client_config":
                out[k] = {"command": "<redacted:client-config>", "args": []}   # M9: this machine's Python and project paths"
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
    def __init__(self, mode: str, instance: str, report_path: Path | None = None, repeat: int = 3,
                 parent_pid: int | None = None):
        self.mode = mode
        self.instance = instance
        self.report_path = report_path
        self.repeat = repeat
        self.parent_pid = parent_pid
        self.token = secrets.token_urlsafe(32)
        logs.register_secret(self.token)
        self.log = logs.get()
        self.done = asyncio.Event()
        self.stop = asyncio.Event()
        self.exit_code = 0
        self.active_connections = 0
        self.last_disconnect = time.monotonic()
        self.ever_connected = False
        self.stores: dict[str, Store] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.links: dict[str, EditorLink] = {}
        self.selected_provider: dict[str, str] = {}   # editor instance -> provider id (survives reconnects)
        self.blobs = BlobStore()
        self.background: set[asyncio.Task] = set()     # e.g. transaction recovery when an editor connects (M4)
        from ..mcp.hub import McpHub
        self.mcp = McpHub(self)                        # M9: MCP access (docs/design/MCP.md)

    # ---- storage --------------------------------------------------------------
    def store_for(self, project_root: str) -> Store:
        if project_root not in self.stores:
            self.stores[project_root] = Store(project_dir(project_root) / "state.sqlite")
        return self.stores[project_root]

    # ---- connection -----------------------------------------------------------
    async def handler(self, ws) -> None:
        conn = EditorConnection(ws)   # the recorder is attached once the connection is known to be the editor's
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            msg = json.loads(raw)
            params = msg.get("params", {}) if isinstance(msg, dict) else {}
            if isinstance(msg, dict) and msg.get("method") == "agent.hello":
                # M9 (MCP.md 4): an MCP bridge. Served by its own dispatcher (not recorded: not the editor protocol);
                # never becomes an editor connection.
                await self.mcp.serve(ws, msg)
                return
            conn.recorder = make_recorder()
            conn.record_in(raw)
            if msg.get("method") != "session.hello" or not secrets.compare_digest(str(params.get("token", "")), self.token):
                await conn.respond_error(str(msg.get("id")), "AUTH_DENIED", "handshake rejected")
                await ws.close()
                self.log.warning("handshake rejected")
                return
            if str(params.get("protocol_version", "")).split(".")[0] != PROTOCOL_VERSION.split(".")[0]:
                await conn.respond_error(str(msg.get("id")), "PROTOCOL_INCOMPATIBLE", "protocol major version mismatch")
                await ws.close()
                return
            conn.hello = {k: v for k, v in params.items() if k != "token"}
            # M8 (I8-1): an editor of another minor version is welcome; both sides use what they both support
            conn.features = schemas.common_features(str(params.get("protocol_version", "")))
            store = self.store_for(conn.hello.get("project", {}).get("root", "."))
            conn.store = store
            conn.event_store = store.append_event
            conn.blobs = self.blobs
            instance = str(conn.hello.get("editor_instance_id", "default"))
            link = self.links.setdefault(instance, EditorLink())
            conn.link = link
            i18n.use(link)   # M10: everything run for this editor (requests, sessions) speaks its language
            # Availability checks may touch the network (local endpoint probe): keep them off the event loop.
            conn.provider_id = self.selected_provider.get(instance) or await asyncio.to_thread(provider_registry.default_id)

            resume = params.get("resume") or {}
            await conn.respond(str(msg["id"]), {
                "protocol_version": PROTOCOL_VERSION,
                "runtime_version": __version__,
                "capabilities": ["sessions", "resume"],
                "features": sorted(conn.features),
                "connection_id": f"conn-{uuid.uuid4().hex[:8]}",
                "resumed": bool(resume.get("session_id")) and store.session(resume["session_id"]) is not None,
            })
            self.active_connections += 1
            self.ever_connected = True
            self.log.info("editor connected: godot=%s instance=%s", conn.hello.get("godot_version"),
                          conn.hello.get("editor_instance_id"))
            from .. import api_reference
            api_reference.warm_up()   # M8 (AGENT.md 7.1): the first api.lookup should not wait for the build
            replayed = await link.attach(conn, resume.get("session_id"), int(resume.get("last_sequence") or 0))
            self.mcp.sync(self._root(conn), store)          # M9: the MCP endpoint file follows the project's setting
            await self.mcp.editor_connected(conn)           # change groups MCP sessions wait on are shown again
            if replayed:
                self.log.info("resumed session %s: replayed %d events", resume.get("session_id"), replayed)
            # an interrupted batch commit is recovered (M4). In the background: it asks the editor to reload files,
            # and the editor's answers are read only after this handshake. No commit can start before it is done
            # (the TransactionService's commit lock, and the journal blocks commits until recovery).
            self.background.add(asyncio.create_task(self._txn_on_connect(conn)))
            # waiting sessions resume (A3-3)
            self._resume_waiting(conn)
            # whatever a session is waiting for is shown again (same id: the editor de-duplicates)
            for pending in list(link.waits.values()):
                await conn.notify(pending.method, pending.params)

            reader = asyncio.create_task(self._read_loop(conn))
            if self.mode in ("demo", "eval"):
                if self.mode == "demo":
                    from ..m0.demo import run_demo
                    report = await run_demo(conn)
                else:
                    from ..m0.evaluate import run_eval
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
            conn.fail_pending()
            if conn.link is not None:
                conn.link.detach(conn)
            if conn.hello:
                self.active_connections -= 1
                self.last_disconnect = time.monotonic()
            self.log.info("editor disconnected")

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
        if msg["method"] == "session.bye":
            reason = msg.get("params", {}).get("reason")
            self.log.info("editor said bye (%s)", reason)
            if self.parent_pid is not None and self.mode == "serve":
                self.log.info("shutting down (managed runtime, editor left)")
                self.stop.set()
            return
        if msg["method"] == "index.update":
            self._apply_index(conn, msg.get("params", {}))
            return
        if msg["method"] == "game.state":
            # M6: a run of the game (the developer's own too); runtime.* tools need one with the probe connected
            params = msg.get("params", {})
            errs = schemas.errors("methods/game.state.params.json", params)
            if errs:
                self.log.warning("game.state ignored: %s", errs[0])
                return
            conn.link.game = None if params["state"] in ("stopped", "crashed") else params
            self.log.info("game %s: %s (by %s, probe %s)", params["run_id"], params["state"], params["started_by"], params["probe"])
            return
        if msg["method"] == "context.update":
            conn.context = msg.get("params", {})
            if "epoch" in conn.context:
                conn.epoch = int(conn.context["epoch"])

    def _apply_index(self, conn: EditorConnection, params: dict) -> None:
        # Index data comes from the editor process: validate before it reaches the store.
        errs = schemas.errors("methods/index.update.params.json", params)
        if errs:
            self.log.warning("index.update rejected: %s", errs[:3])
            return
        summary = conn.store.index.apply(params)
        if summary is not None:
            self.log.info("index %s scan done: %d files, revision %s", params["kind"], summary["files"], summary["revision"])
            if not summary["consistent"]:
                self.log.warning("index revision differs from the editor's (%s vs %s)",
                                 summary["revision"], summary["editor_revision"])

    # Control-plane methods (registry "control_plane": true) must come from a UI action.
    def _egress_refusal(self, conn: EditorConnection) -> tuple[str, str] | None:
        """(gf_code, message) if the selected provider may not receive this project's content (A1-4)."""
        provider = provider_registry.get(conn.provider_id) if conn.provider_id else None
        if provider is None or not getattr(provider, "egress", False):
            return None
        state = conn.store.egress()
        if state["mode"] == "deny":
            return "EGRESS_DENIED", tr("本项目已禁止外发，{0} 是云端模型。请切换到本地模型，或在 Dock 中关闭“禁止外发”。", provider.label)
        if provider.id not in state["granted"]:
            return "POLICY_REQUIRES_APPROVAL", tr("首次向 {0} 发送本项目内容，需要开发者确认。", provider.label)
        return None

    def _with_egress(self, conn: EditorConnection, listing: dict) -> dict:
        state = conn.store.egress()
        for p in listing["providers"]:
            if p["egress"]:
                p["egress_granted"] = p["id"] in state["granted"]
                if state["mode"] == "deny" and p["available"]:
                    p["available"] = False
                    p["unavailable_reason"] = tr("本项目已禁止外发")
        return listing

    def _resume_waiting(self, conn: EditorConnection) -> None:
        """Sessions of this project that were waiting (plan, question, step) when the previous Runtime stopped:
        register the wait again and continue the run from its checkpoint once the developer answers."""
        from ..agent.collab import Pending
        from ..agent.suggest import public_item, undo_scope
        for cp in conn.store.records("run", "WAITING"):
            sid = cp["session_id"]
            if (sid in self.tasks and not self.tasks[sid].done()) or sid in conn.link.waits:
                continue
            kind, id_ = cp["pending"]["kind"], cp["pending"]["id"]
            future = asyncio.get_running_loop().create_future()
            if kind == "plan":
                p = conn.store.record("plan", id_)
                method, params = "plan.proposed", {"session_id": sid, "plan_id": id_, "summary": p["summary"], "steps": p["steps"],
                                                   "acceptance": p["acceptance"], **({"tests": p["tests"]} if p.get("tests") else {}),
                                                   **({"revision_of": p["revision_of"]} if p.get("revision_of") else {})}
            elif kind == "question":
                q = conn.store.record("question", id_)
                method, params = "ask.question", {k: v for k, v in q.items() if k not in ("state", "answer")}
            elif kind == "exec":
                x = conn.store.record("exec", id_)
                method, params = "exec.request", {k: v for k, v in x.items() if k not in ("state", "args")}
            else:
                s = conn.store.step(id_)
                method = "step.proposed"
                params = {"session_id": sid, "step_id": id_, "title": s["title"], "items": [public_item(i) for i in s["items"]],
                          "undo_scope": undo_scope(s["items"]), **{k: s[k] for k in ("plan_id", "plan_step", "policy") if k in s}}
                if s.get("semantic") and "semantic_diff" in (getattr(conn, "features", None) or ()):
                    params["semantic"] = s["semantic"]
                if s.get("track") == "batch":   # a batch transaction: its card is txn.proposed (M4)
                    from ..txn import TxnError, service_for
                    try:
                        svc = service_for(conn.link)
                        method, params = "txn.proposed", svc.proposed(svc.load(s["txn_id"]))
                    except TxnError as e:
                        self.log.warning("cannot resume batch step %s: %s", id_, e.message)
                if s["state"] != "PROPOSED":   # decided while no Runtime was waiting for it
                    future.set_result({"step_id": id_, "state": s["state"], "items": [public_item(i) for i in s["items"]]})
            conn.link.waits[sid] = Pending(kind, id_, sid, method, params, future)
            self.log.info("resuming session %s: waiting for %s %s", sid, kind, id_)
            self.tasks[sid] = asyncio.create_task(self._run_session(conn.link, sid, cp["text"], cp["mode"], [], resume=cp))

    async def _txn_decision(self, conn: EditorConnection, rid: str, method: str, params: dict) -> None:
        """txn.approve / txn.discard / txn.restore (control plane). The transaction's change group (a step the
        session may be waiting for) is finished from the outcome."""
        from ..agent.suggest import StepService
        from ..txn import TxnError, service_for
        sid, txn_id = str(params.get("session_id", "")), str(params.get("txn_id", ""))
        try:
            service = service_for(conn.link)
            txn = service.load(txn_id)
            if txn["session_id"] != sid:
                raise TxnError("INVALID_ARGUMENT", tr("事务 {0} 不属于会话 {1}", txn_id, sid))
            if method == "txn.approve":
                result = await service.approve(txn_id, str(params.get("candidate_sha256", "")))
            elif method == "txn.discard":
                result = await service.discard(txn_id)
            else:
                result = await service.restore(txn_id, str(params.get("action", "")))
        except TxnError as e:
            await conn.respond_error(rid, e.code if e.code in _ERROR_CODES else "ENGINE_ERROR", e.message)
            return
        self.log.info("%s %s -> %s", method, txn_id, result["state"])
        await conn.respond(rid, {k: result[k] for k in ("txn_id", "state", "message") if k in result})
        step_id = txn.get("step_id")
        if method == "txn.restore" or not step_id:
            return
        step = await StepService(conn.link).batch_decided(sid, step_id, result)
        pending = conn.link.waits.get(sid)
        if step is not None and pending is not None and pending.kind == "step" and pending.id == step_id and not pending.future.done():
            pending.future.set_result(step)

    async def _txn_on_connect(self, conn: EditorConnection) -> None:
        """Interrupted commits are recovered before anything else; transactions that need the developer's
        decision are shown again (M4, R-04 / R-05)."""
        from ..txn import TxnError, service_for
        try:
            service = service_for(conn.link)
            for out in await service.recover():
                self.log.warning("transaction %s recovered at start-up: %s", out["txn_id"], out["state"])
            for txn in service.needing_recovery():
                await conn.notify("txn.state", service.state_params(txn))
        except Exception as e:     # never takes the connection down; the journal stays and blocks commits
            self.log.warning("transaction recovery: %s", e)
        finally:
            self.background.discard(asyncio.current_task())

    def _policy(self, conn: EditorConnection) -> dict:
        """policy.get / policy.update result: egress (with the redaction rules in force), autonomy, budget."""
        from .. import budget, egress
        root = self._root(conn)
        grant = conn.store.record("exec_grant", "project")
        out = {"egress": {**conn.store.egress(), "redact_rules": egress.rule_names(root)},
               "autonomy": policy_config.describe(root), "budget": budget.state(conn.store),
               "exec_project_granted": grant is not None and grant["state"] == "GRANTED"}
        if conn.features is None or "mcp" in conn.features:   # M9 (2.15)
            out["mcp"] = self.mcp.describe(root, conn.store)
        return out

    @staticmethod
    def _budget_problem(b: dict) -> str | None:
        money = [b[k] for k in ("task", "day") if isinstance(b.get(k), dict)]
        if len({m["currency"] for m in money}) > 1:
            return tr("任务与每天的预算必须使用同一种货币")
        for k in ("task", "day"):
            m = b.get(k)
            if isinstance(m, dict) and not m.get("amount", 0) > 0:
                return tr("{0} 预算必须大于 0（不限请设为 null）", k)
        return None

    @staticmethod
    def _root(conn: EditorConnection) -> str | None:
        return (conn.hello.get("project") or {}).get("root")

    CONTROL_PLANE = {name for name, spec in schemas.registry()["methods"].items() if spec.get("control_plane")}

    async def _dispatch_request(self, conn: EditorConnection, msg: dict) -> None:
        method, rid, params = msg["method"], str(msg["id"]), msg.get("params", {})
        if method in self.CONTROL_PLANE and params.get("origin", {}).get("kind") != "ui":
            await conn.respond_error(rid, "POLICY_DENIED", f"{method} must originate from the UI")
            return
        # R-07 (M4): a request whose parameters do not match its schema is refused before any handler runs
        spec = schemas.registry()["methods"].get(method)
        if method == "provider.set_key" and isinstance(params, dict) and params.get("api_key"):
            logs.register_secret(str(params["api_key"]))   # before anything could log it (M8)
        if spec is not None and spec.get("direction") == "editor_to_runtime" and spec.get("params"):
            problems = schemas.errors(spec["params"], params) if isinstance(params, dict) else ["params must be an object"]
            if problems:
                if method == "provider.set_key":   # a schema message can quote the value: never for a key
                    problems = [tr("API Key 的格式不对（8~512 个可见字符，不含空格）") if any("api_key" in x for x in problems)
                                else tr("参数不完整")]
                await conn.respond_error(rid, "INVALID_ARGUMENT", f"{method}: " + "; ".join(problems[:3]))
                return
        if method in self.CONTROL_PLANE and self._root(conn):
            # audit (A4-3): the developer's decisions - ids and choices; free text only as a short summary
            from .. import egress
            keep = {k: params[k] for k in ("session_id", "step_id", "plan_id", "txn_id", "question_id", "option_id", "action",
                                           "exclude", "provider_id", "mode", "egress", "autonomy", "budget",
                                           "request_id", "decision", "report_id", "levels", "tests") if k in params}
            for k in ("text", "reason", "feedback"):
                if params.get(k):
                    keep[k] = str(params[k])[:200]
            if isinstance(params.get("touchpoint"), dict):   # M7: where the task was started (kind.action)
                keep["touchpoint"] = f"{params['touchpoint'].get('kind')}.{params['touchpoint'].get('action')}"
            egress.audit(project_dir(self._root(conn)), "decision", method=method, **keep)
        if method == "task.start":
            mode = str(params.get("mode", "ask"))
            if mode not in ("ask", "suggest", "execute"):
                await conn.respond_error(rid, "INVALID_ARGUMENT", f"unknown mode {mode!r}")
                return
            needs = {"suggest": "suggest", "execute": "execute"}.get(mode)
            if needs and conn.features is not None and needs not in conn.features:
                await conn.respond_error(rid, "UNSUPPORTED_OPERATION", tr("这个版本的编辑器插件不支持 {0} 模式（协议功能 {1}）", mode, needs))
                return
            from ..agent import touchpoint as tp_mod
            touchpoint = params.get("touchpoint") if isinstance(params.get("touchpoint"), dict) else None
            why = tp_mod.mode_error(touchpoint, mode)
            if why is not None:   # M7: explain never edits, fix / change never skip review
                await conn.respond_error(rid, "INVALID_ARGUMENT", why)
                return
            refusal = self._egress_refusal(conn)
            if refusal is not None:
                await conn.respond_error(rid, *refusal)
                return
            session_id = params.get("session_id") or f"sess-{uuid.uuid4().hex[:8]}"
            running = session_id in self.tasks and not self.tasks[session_id].done()
            reviewing = touchpoint is not None and bool(params.get("session_id")) and bool(conn.store.proposed_steps(session_id))
            if running or reviewing:
                # retryable (M7): a task that continues a conversation while it runs says "busy" instead of queuing;
                # a touchpoint (which cannot see the Dock) is also refused while a change group waits for review -
                # the Dock itself may still send a follow-up then, as before
                what = tr("还有任务在运行") if running else tr("还有修改组在等待审查")
                await conn.respond_error(rid, "SESSION_BUSY", tr("当前对话{0}，请先处理完再发起", what), True)
                return
            exists = conn.store.session(session_id) is not None
            history = conn.store.messages(session_id) if exists else []
            if not exists:
                conn.store.create_session(session_id, mode, conn.provider_id, str(params.get("text", "")))
            from .. import conversations
            conversations.record_turn(conn.store, session_id, str(params.get("text", "")), touchpoint)   # 2.13 history
            await conn.respond(rid, {"session_id": session_id})
            ctx = params.get("context", {})
            conn.context = ctx or conn.context
            if "epoch" in ctx:
                conn.epoch = int(ctx["epoch"])
            # The session talks to the editor through its link, so it survives reconnects.
            self.tasks[session_id] = asyncio.create_task(
                self._run_session(conn.link, session_id, str(params.get("text", "")), mode, history, touchpoint=touchpoint,
                                  level=params.get("level") if mode == "execute" else None))
        elif method == "task.cancel":
            await conn.respond(rid, await self._cancel(conn, str(params.get("session_id", ""))))
        elif method == "provider.list":
            listing = await asyncio.to_thread(provider_registry.describe, conn.provider_id)
            # A provider.select may have been handled while the list was being built (in a thread):
            # report the selection as it is now, or the Dock would snap back to a stale choice.
            listing["selected"] = conn.provider_id
            await conn.respond(rid, self._with_egress(conn, listing))
        elif method == "blob.get":
            chunk = self.blobs.chunk(str(params.get("blob_ref", "")), int(params.get("offset", 0)), int(params.get("length", 1)))
            if chunk is None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", "unknown or expired blob")
            else:
                await conn.respond(rid, chunk)
        elif method == "policy.get":
            await conn.respond(rid, self._policy(conn))
        elif method == "policy.update":
            # egress first, then autonomy, then budget; each validated before anything is written
            e = params.get("egress", {})
            unknown = [p for p in e.get("granted", []) if provider_registry.get(p) is None]
            if unknown:
                await conn.respond_error(rid, "INVALID_ARGUMENT", f"unknown provider {unknown[0]!r}")
                return
            budget = params.get("budget")
            if budget is not None:
                problem = self._budget_problem({**conn.store.budget_limits(), **budget})   # as it would be after the update
                if problem:
                    await conn.respond_error(rid, "INVALID_ARGUMENT", problem)
                    return
            mcp = params.get("mcp")
            if mcp is not None and mcp["access"] != "off" and (e.get("mode") or conn.store.egress()["mode"]) == "deny":
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("本工程设置为禁止外发，不能开启 MCP 接入（MCP 客户端读到的内容会发给它使用的模型）"))
                return
            if e:
                self.log.info("egress policy updated: %s", conn.store.set_egress(e.get("mode"), e.get("granted")))
                if e.get("mode") == "deny" and conn.store.mcp_access() != "off":
                    self.mcp.sync(self._root(conn), conn.store)    # MCP goes off with egress deny (MCP.md 7)
                    await self.mcp.disconnect(self._root(conn), "egress deny")
            if mcp is not None and mcp["access"] != conn.store.mcp_access():
                conn.store.set_mcp_access(mcp["access"])
                self.mcp.sync(self._root(conn), conn.store)
                await self.mcp.disconnect(self._root(conn), "MCP access changed")   # clients reconnect with the new access
                self.log.info("MCP access: %s", mcp["access"])
            if "autonomy" in params:
                a = params["autonomy"]
                try:
                    policy_config.update(self._root(conn), str(a.get("scope", "")), dict(a.get("levels", {})))
                except (ValueError, OSError) as err:
                    await conn.respond_error(rid, "INVALID_ARGUMENT", str(err))
                    return
                self.log.info("autonomy updated (%s): %s", a.get("scope"), a.get("levels"))
            if budget is not None:
                self.log.info("budget limits updated: %s", conn.store.set_budget_limits(budget))
            if params.get("exec_grant") == "revoke":
                conn.store.save_record("exec_grant", "project", "", "REVOKED", {})
                self.log.info("project-wide permission to run project code revoked")
            await conn.respond(rid, self._policy(conn))
        elif method == "session.set_locale":   # M10, 2.18: the developer's language for what the Runtime shows
            conn.link.locale = str(params["locale"])
            await conn.respond(rid, {"locale": conn.link.locale})
        elif method == "skill.list":   # M9 A9-3, 2.17 (AGENT.md 7.3.4)
            from .. import skills
            found, problems = skills.discover(((conn.hello or {}).get("project") or {}).get("root"))
            await conn.respond(rid, {"folder": f"res://{skills.FOLDER}/", "skills": [skills.public(s) for s in found],
                                     "problems": problems[:100]})
        elif method in ("session.list", "session.history"):
            from .. import conversations   # M8, 2.13 (FRONTEND.md 4): read-only, this project's own store
            if method == "session.list":
                running = {sid for sid, task in self.tasks.items() if not task.done()}
                listing = conversations.list_sessions(conn.store, limit=int(params.get("limit", 50)),
                                                      before=params.get("before"), running=running)
                if conn.features is not None and "mcp" not in conn.features:
                    for s in listing["sessions"]:
                        s.pop("source", None)   # 2.15
                await conn.respond(rid, listing)
            else:
                sid = str(params.get("session_id", ""))
                h = conversations.history(conn.store, sid)
                if h is None:
                    await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有这个会话：{0}", sid))
                else:
                    await conn.respond(rid, h)
        elif method == "audit.report":
            from .. import audit_report
            from ..txn import TxnError, service_for
            root = self._root(conn)

            def load_txn(txn_id):
                try:
                    return service_for(conn.link).load(txn_id)
                except (TxnError, ValueError, OSError):
                    return None

            sid = str(params.get("session_id", ""))
            # built on this thread: the project database connection belongs to it (it is quick: one session's records)
            report = audit_report.build(conn.store, project_dir(root) if root else None, sid, blobs=self.blobs, load_txn=load_txn)
            if report is None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有这个会话：{0}", sid))
                return
            await conn.respond(rid, {"session_id": sid, "report": report, "markdown": audit_report.markdown(report)})
        elif method == "egress.last":
            from .. import egress
            from ..config import data_dir
            await conn.respond(rid, egress.last_sent(data_dir(), self._root(conn)))
        elif method == "egress.grant":
            pid = str(params.get("provider_id", ""))
            if provider_registry.get(pid) is None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", f"unknown provider {pid!r}")
                return
            if not getattr(provider_registry.get(pid), "egress", False):
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("{0} 不向外发送内容，无需确认", pid))
                return
            state = conn.store.egress()
            if state["mode"] == "deny":
                await conn.respond_error(rid, "EGRESS_DENIED", tr("本项目已禁止外发，需先在 Dock 中关闭“禁止外发”"))
                return
            state = conn.store.set_egress(granted=state["granted"] + [pid])
            self.log.info("egress granted for this project: %s", pid)
            await conn.respond(rid, {"egress": state})
        elif method in ("step.apply", "step.reject", "step.takeover", "step.undo", "step.skip"):
            from ..agent.suggest import StepError, StepService
            service = StepService(conn.link)
            sid, step_id = str(params.get("session_id", "")), str(params.get("step_id", ""))
            pending = conn.link.waits.get(sid)
            waiting = pending is not None and pending.kind == "step" and pending.id == step_id
            if method == "step.skip" and not waiting:
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("只有执行模式中正在等待审查的步骤可以跳过"))
                return
            try:
                if method == "step.apply":
                    result = await service.apply(sid, step_id, list(params.get("exclude", [])))
                elif method == "step.reject":
                    result = await service.reject(sid, step_id, str(params.get("reason", "")))
                elif method == "step.takeover":
                    result = await service.takeover(sid, step_id)
                elif method == "step.skip":
                    result = await service.skip(sid, step_id)
                else:
                    result = await service.undo(sid, step_id)
            except StepError as e:
                await conn.respond_error(rid, e.code if e.code in _ERROR_CODES else "ENGINE_ERROR", e.message)
                return
            self.log.info("%s %s -> %s", method, step_id, result["state"])
            await conn.respond(rid, result)
            if waiting and not pending.future.done() and method != "step.undo":
                pending.future.set_result({**result, **({"reason": params["reason"]} if params.get("reason") else {})})
        elif method in ("txn.approve", "txn.discard", "txn.restore"):
            await self._txn_decision(conn, rid, method, params)
        elif method in ("plan.confirm", "plan.revise", "plan.reject"):
            sid, plan_id = str(params.get("session_id", "")), str(params.get("plan_id", ""))
            pending = conn.link.waits.get(sid)
            if pending is None or pending.kind != "plan" or pending.id != plan_id or pending.future.done():
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有等待确认的计划 {0}", plan_id))
                return
            decision, state = {"plan.confirm": ("confirmed", "CONFIRMED"), "plan.revise": ("revision_requested", "REVISION_REQUESTED"),
                               "plan.reject": ("rejected", "REJECTED")}[method]
            feedback = str(params.get("feedback") or params.get("reason") or "")
            self.log.info("%s %s", method, plan_id)
            await conn.respond(rid, {"plan_id": plan_id, "state": state})
            pending.future.set_result({"decision": decision, **({"feedback": feedback} if feedback else {})})
        elif method == "ask.answer":
            sid, qid = str(params.get("session_id", "")), str(params.get("question_id", ""))
            pending = conn.link.waits.get(sid)
            if pending is None or pending.kind != "question" or pending.id != qid or pending.future.done():
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有等待回答的问题 {0}", qid))
                return
            if pending.params.get("questions"):
                # a batch (M8): one answer per question, each an option of that question and/or free text
                answers = params.get("answers")
                items = {q["id"]: q for q in pending.params["questions"]}
                problem = None
                if not isinstance(answers, list) or {a.get("id") for a in answers} != set(items):
                    problem = tr("需要每个问题各一个回答（answers）")
                else:
                    for a in answers:
                        opt = a.get("option_id")
                        if opt is not None and opt not in {o["id"] for o in items[a["id"]]["options"]}:
                            problem = tr("问题 {0} 没有这个选项：{1}", a['id'], opt)
                        elif opt is None and not str(a.get("text") or "").strip():
                            problem = tr("问题 {0} 还没有回答", a['id'])
                if problem:
                    await conn.respond_error(rid, "INVALID_ARGUMENT", problem)
                    return
                self.log.info("ask.answer %s (%d answers)", qid, len(answers))
                await conn.respond(rid, {"question_id": qid, "state": "ANSWERED"})
                pending.future.set_result({"option_id": None, "text": "",
                                           "answers": [{"id": a["id"], "option_id": a.get("option_id"), "text": str(a.get("text") or "")}
                                                       for a in answers]})
                return
            option = params.get("option_id")
            if option is not None and option not in {o["id"] for o in pending.params["options"]}:
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有这个选项：{0}", option))
                return
            if params.get("text") and not pending.params.get("allow_free_text", True) and option is None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("这个问题需要选择一个选项"))
                return
            self.log.info("ask.answer %s", qid)
            await conn.respond(rid, {"question_id": qid, "state": "ANSWERED"})
            pending.future.set_result({"option_id": option, "text": str(params.get("text") or "")})
        elif method == "provider.select":
            pid = str(params.get("provider_id", ""))
            if provider_registry.get(pid) is None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", f"unknown provider {pid!r}")
                return
            conn.provider_id = pid
            self.selected_provider[str(conn.hello.get("editor_instance_id", "default"))] = pid
            self.log.info("provider selected: %s", pid)
            await conn.respond(rid, {"selected": pid})
        elif method in ("provider.set_key", "provider.delete_key", "provider.configure_local"):
            await self._provider_setup(conn, rid, method, params)
        elif method == "exec.grant":
            sid, req = str(params.get("session_id", "")), str(params.get("request_id", ""))
            pending = conn.link.waits.get(sid)
            if pending is None or pending.kind != "exec" or pending.id != req or pending.future.done():
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有等待授权的执行请求 {0}", req))
                return
            decision = str(params.get("decision", ""))
            if decision == "allow_project" and not pending.params.get("project_option"):
                await conn.respond_error(rid, "INVALID_ARGUMENT", tr("这个请求不能授权整个项目"))
                return
            self.log.info("exec.grant %s -> %s", req, decision)
            await conn.respond(rid, {"request_id": req, "state": "GRANTED" if decision in ("allow_session", "allow_project") else "DENIED"})
            pending.future.set_result({"decision": decision})
        elif method == "validation.run":
            await self._validation_run(conn, rid, params)
        elif method == "validation.cancel":
            from ..validation import validation_for
            report_id = str(params.get("report_id", ""))
            try:
                runner = validation_for(conn.link)
            except ValueError as e:
                await conn.respond_error(rid, "UNSUPPORTED_OPERATION", str(e))
                return
            cancelled = runner.cancel(report_id)
            self.log.info("validation.cancel %s -> %s", report_id, cancelled)
            await conn.respond(rid, {"report_id": report_id, "state": "CANCELLED" if cancelled else "FINISHED"})
        else:
            await conn.respond_error(rid, "UNSUPPORTED_OPERATION", f"unknown method: {method}")

    async def _validation_run(self, conn: EditorConnection, rid: str, params: dict) -> None:
        """validation.run (control plane): the developer's own click. It is the authorization for this one run
        (it does not authorize the session's model). The report comes as validation.state."""
        from ..validation import ValidationBusy, resolve_tests, validation_for
        try:
            runner = validation_for(conn.link)
        except ValueError as e:
            await conn.respond_error(rid, "UNSUPPORTED_OPERATION", str(e))
            return
        if runner.current is not None:
            await conn.respond_error(rid, "EDITOR_BUSY", tr("已有一个验证在运行"), True)
            return
        sid = str(params.get("session_id") or "") or None
        plan = None
        if sid:
            plans = [r for r in conn.store.records("plan", "CONFIRMED") + conn.store.records("plan", "COMPLETED") if r["session_id"] == sid]
            plan = {**plans[-1], "state": "CONFIRMED"} if plans else None
        tests, unknown = resolve_tests(plan, params.get("tests"))
        if unknown:
            await conn.respond_error(rid, "INVALID_ARGUMENT", tr("没有已确认的测试：{0}", tr('、').join(unknown)))
            return
        levels = list(params.get("levels") or (["L1", "L2", "L3", "L4"] if tests else ["L1", "L2", "L3"]))
        report_id = f"val-{uuid.uuid4().hex[:12]}"
        await conn.respond(rid, {"report_id": report_id})
        self.log.info("validation.run %s %s (developer)", report_id, levels)

        async def go():
            try:
                report = await runner.run(levels, scene=params.get("scene"), tests=tests, session_id=sid, report_id=report_id)
                conn.store.save_record("validation", report_id, sid or "", report["overall_status"],
                                       {"report": report, "requested_by": "developer"})
            except ValidationBusy:
                pass
            except Exception as e:  # noqa: BLE001 - the card must not wait forever
                self.log.warning("validation %s failed: %s", report_id, e)
            finally:
                self.background.discard(asyncio.current_task())

        self.background.add(asyncio.create_task(go()))

    async def _provider_setup(self, conn: EditorConnection, rid: str, method: str, params: dict) -> None:
        """The first-run wizard (M8): a cloud key into the OS credential store, or the local endpoint into the
        user's settings. The key is never echoed: replies say only where a key comes from now."""
        from .. import credentials, user_settings

        def status(pid: str) -> dict:
            p = provider_registry.get(pid)
            ok, reason = p.available()
            out = {"provider_id": pid, "available": ok,
                   "credential_source": p.credential_source() if hasattr(p, "credential_source") else None}
            if not ok:
                out["unavailable_reason"] = reason
            return out

        if method == "provider.configure_local":
            base, model = str(params["base_url"]).strip(), str(params["model"]).strip()
            why = user_settings.local_endpoint_error(base)
            if why is not None:
                await conn.respond_error(rid, "INVALID_ARGUMENT", why)
                return
            user_settings.save_local(base, model)
            self.log.info("local endpoint saved: %s (%s)", base, model)
            await conn.respond(rid, {**status("local"), "base_url": base, "model": model})
            return
        pid = str(params.get("provider_id", ""))
        p = provider_registry.get(pid)
        key_env = getattr(getattr(p, "cfg", None), "key_env", None)
        if p is None or getattr(p, "kind", "") != "cloud" or not key_env:
            await conn.respond_error(rid, "INVALID_ARGUMENT", tr("{0!r} 不是需要 API Key 的云端模型", pid))
            return
        try:
            if method == "provider.set_key":
                credentials.store_write(key_env, str(params["api_key"]).strip())
                self.log.info("API key for %s saved to the credential store", pid)
                await conn.respond(rid, status(pid))
            else:
                deleted = credentials.store_delete(key_env)
                self.log.info("API key for %s deleted from the credential store: %s", pid, deleted)
                await conn.respond(rid, {**status(pid), "deleted": deleted})
        except (credentials.CredentialStoreError, ValueError) as e:
            await conn.respond_error(rid, "ENGINE_ERROR", tr("系统凭据库不可用：{0}", type(e).__name__))

    async def _run_session(self, conn: EditorConnection, session_id: str, text: str, mode: str,
                           history: list[dict], resume: dict | None = None, touchpoint: dict | None = None,
                           level: str | None = None) -> None:
        from ..agent import run_task
        if resume is None:
            await conn.event(session_id, "session_state", message="running")
        trace: dict = {}
        try:
            await run_task(conn, session_id, text, mode=mode, history=history, trace=trace, resume=resume,
                           touchpoint=touchpoint, level=level)
        except asyncio.CancelledError:
            if trace.get("stop") == "shutdown":
                return   # the checkpoint keeps the session; the next Runtime resumes it
            # Keep the question and whatever answer was shown, so a follow-up has the context.
            for m in trace.get("new_messages", []):
                conn.store.append_message(session_id, m)
            conn.store.set_state(session_id, "CANCELLED")
            return
        for m in trace.get("new_messages", []):
            conn.store.append_message(session_id, m)
        if trace.get("stop") == "proposed":
            # suggest mode: a change group is waiting for the developer (step.apply / reject / takeover)
            conn.store.set_state(session_id, "WAITING_FOR_DEVELOPER")
            await conn.event(session_id, "session_state", message="waiting")
            return
        state = "COMPLETED" if trace.get("stop") in ("done", "refusal") else "FAILED"
        conn.store.set_state(session_id, state)
        await conn.event(session_id, "session_state", message=state.lower())

    async def _cancel(self, conn: EditorConnection, session_id: str) -> dict:
        task = self.tasks.get(session_id)
        if task is None:
            s = conn.store.session(session_id)
            return {"cancelled": False, "state": s["state"] if s and s["state"] in ("COMPLETED", "FAILED", "CANCELLED") else "UNKNOWN"}
        if task.done():
            return {"cancelled": False, "state": conn.store.session(session_id)["state"]}
        conn.link.cancels.add(session_id)   # the developer's cancel, not a Runtime shutdown
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        # Report cancelled only once the session has actually stopped (PROTOCOL 4.1).
        return {"cancelled": task.done(), "state": "CANCELLED" if task.done() else "UNKNOWN"}

    # ---- lifecycle -------------------------------------------------------------
    async def watchdog(self) -> None:
        """Exit when the parent editor dies or nobody has been connected for a while."""
        if self.parent_pid is None:
            return
        while not self.stop.is_set():
            await asyncio.sleep(2.0)
            if not is_process_alive(self.parent_pid):
                self.log.info("parent editor %s exited; shutting down", self.parent_pid)
                self.stop.set()
            elif self.active_connections == 0:
                grace = IDLE_GRACE_SECONDS if self.ever_connected else STARTUP_GRACE_SECONDS
                if time.monotonic() - self.last_disconnect > grace:
                    self.log.info("no editor connected for %.0fs; shutting down", grace)
                    self.stop.set()


async def amain(mode: str, instance: str, report_path: Path | None, repeat: int = 3,
                project: Path | None = None, parent_pid: int | None = None) -> int:
    log = logs.setup(instance)
    rt = Runtime(mode, instance, report_path, repeat, parent_pid)
    if mode == "eval":
        if project is None:
            raise SystemExit("--project is required for eval mode")
        from ..m0.evaluate import prepare_scenes
        prepare_scenes(project, repeat)  # before the editor starts, so its first scan sees them
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    async with serve(rt.handler, sock=sock, max_size=8 * 1024 * 1024):
        discovery.write(instance, port, rt.token)
        rt.mcp.port = port
        log.info("listening on 127.0.0.1:%d (mode=%s, instance=%s, parent=%s)", port, mode, instance, parent_pid)
        watchdog = asyncio.create_task(rt.watchdog())
        try:
            if mode in ("demo", "eval"):
                await rt.done.wait()
                await asyncio.sleep(0.5)  # let m0.done flush
            else:
                await rt.stop.wait()
        finally:
            watchdog.cancel()
            discovery.remove_if_ours(instance)
            rt.mcp.shutdown()
            for s in rt.stores.values():
                s.close()
    return rt.exit_code
