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

from godotforge_runtime import PROTOCOL_VERSION
from godotforge_runtime.agent.suggest import PROJECT_GODOT, event_text, setting_text

ACTIVE = "res://scenes/player.tscn"
MOCK_PROJECT_GODOT = 'config_version=5\n\n[application]\n\nconfig/name="Mock"\n\n[display]\n\nwindow/size/viewport_width=1152\n'


class MockEditor:
    def __init__(self, data_dir: Path, instance: str, project_root: str = "C:/mock/project", protocol_version: str | None = None):
        self.data_dir, self.instance, self.project_root = data_dir, instance, project_root
        # the editor's protocol version: the Runtime's own by default; an older one to test negotiation (M8)
        self.protocol_version = protocol_version or PROTOCOL_VERSION
        self.hello_result: dict = {}
        self.nodes = {".": {"name": "Player", "type": "CharacterBody2D", "props": {"position": {"type": "Vector2", "x": 0, "y": 0}}}}
        self.scripts: dict[str, str] = {PROJECT_GODOT: MOCK_PROJECT_GODOT}
        self.other_scenes: dict[str, dict] = {}            # scene path -> nodes: scenes other than the active one (M4)
        self.open_tabs: list[str] = [ACTIVE]               # scenes open in the editor
        self.unsaved: set[str] = set()                     # files with unsaved changes (fs.status, M4)
        self.unsaved_content: dict[str, str] = {}          # unsaved text returned by fs.unsaved (M5)
        self.batch_requests: list[tuple[str, dict]] = []   # fs.status / fs.refresh / candidate.scene received
        self.errors: list[dict] = []
        # classdb.describe (2.14): classes the engine reference does not know, as the editor would report them
        self.classdb: dict[str, dict] = {}
        self.classdb_requests: list[str] = []
        self.current_script = None
        self.epoch = 0
        self.events: list[dict] = []
        self.duplicates = 0
        self.tool_calls: list[tuple[str, dict]] = []      # every tool.invoke received (including resends)
        self.invoke_params: list[dict] = []                # every tool.invoke's params (session id, base epoch), M6
        self.game_replies: dict[str, dict] = {}            # M6: canned results of game.* / runtime.* (the probe's side)
        self.executions: list[tuple[str, dict]] = []      # tools actually executed
        self.recent: dict[str, tuple[str, dict]] = {}     # request_id -> (args json, reply), like plugin.gd
        self.drop_reply_once: set[str] = set()            # tools whose next reply is "lost": execute, then drop the connection
        self.notes: list[tuple[str, dict]] = []           # notifications other than task.event
        self.groups_received: list[dict] = []             # edit.apply / edit.undo params, in order
        self._applied: dict[str, dict] = {}               # group_id -> snapshots for edit.undo
        self.lsp_port: int | None = None                  # reported in session.hello when set (tests/support/mock_lsp.py)
        self.resume_session = None
        self.resume_seq = 0
        self.ws = None
        self._reader = None
        self._pending: dict[str, asyncio.Future] = {}
        self._next = 0

    # ---- connection ---------------------------------------------------------
    async def connect(self, timeout: float = 30.0) -> dict:
        disc = self.data_dir / "runtime" / f"{self.instance}.json"
        for _ in range(int(timeout * 20)):
            if disc.exists():
                break
            await asyncio.sleep(0.05)
        info = json.loads(disc.read_text(encoding="utf-8"))
        self.ws = await connect(f"ws://127.0.0.1:{info['port']}")
        self._reader = asyncio.create_task(self._read_loop())
        params = {
            "protocol_version": self.protocol_version, "token": info["token"], "editor_instance_id": self.instance,
            "godot_version": "mock", "project": {"root": self.project_root, "project_id": "mock"},
            "capabilities": [], "resume": {"session_id": self.resume_session,
                                           "last_sequence": self.resume_seq if self.resume_session else None}}
        if self.lsp_port:
            params["language_server"] = {"port": self.lsp_port}
        hello = await self.request("session.hello", params)
        self.hello_result = hello.get("result", {})
        await self.notify("context.update", self.context())
        return hello

    async def disconnect(self) -> None:
        await self.ws.close()
        if self._reader:
            await asyncio.gather(self._reader, return_exceptions=True)

    async def request(self, method: str, params: dict, timeout: float = 30.0) -> dict:
        self._next += 1
        rid = f"e{self._next}"
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method: str, params: dict) -> None:
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}))

    async def start_task(self, text: str, mode: str = "ask", session_id: str | None = None, origin_kind: str = "ui",
                         level: str | None = None) -> dict:
        params = {"text": text, "mode": mode, "origin": {"kind": origin_kind, "widget": "dock", "action": "send"},
                  "context": self.context()}
        if session_id:
            params["session_id"] = session_id
        if level:
            params["level"] = level   # M8: execute permission level
        return await self.request("task.start", params)

    async def wait_event(self, pred, timeout: float = 30.0) -> dict:
        # generous: ci.ps1 runs test files side by side with editor suites, and a step can take over 10 s under load
        for _ in range(int(timeout * 50)):
            for e in self.events:
                if pred(e):
                    return e
            await asyncio.sleep(0.02)
        raise AssertionError(f"event not seen; got {[(e['type'], e.get('message')) for e in self.events]}")

    async def _read_loop(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            if msg.get("method") in ("edit.apply", "edit.undo"):
                await self._handle_group(msg)
            elif msg.get("method") in ("fs.status", "fs.refresh", "fs.unsaved", "candidate.scene"):
                await self._handle_batch(msg)
            elif msg.get("method") == "classdb.describe":   # like classdb_describe.gd: read-only
                name = msg["params"]["name"]
                self.classdb_requests.append(name)
                result = {"name": name, "kind": "none", "truncated": False, **self.classdb.get(name, {})}
                await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}))
            elif "method" in msg and "id" in msg:
                await self._handle_request(msg)
            elif "method" in msg:
                self._handle_notification(msg)
            elif msg.get("id") in self._pending:
                self._pending.pop(msg["id"]).set_result(msg)

    def _handle_notification(self, msg: dict) -> None:
        if msg["method"] != "task.event":
            self.notes.append((msg["method"], msg.get("params", {})))   # step.proposed, step.state, ...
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
        self.invoke_params.append(p)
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

    # ---- batch transactions (M4): fs.status / fs.refresh / candidate.scene, like batch.gd ------------
    async def _handle_batch(self, msg: dict) -> None:
        method, p = msg["method"], msg["params"]
        self.batch_requests.append((method, p))
        if method == "fs.status":
            result = {"files": [{"path": x, "open": x in self.unsaved or x in self.open_tabs, "unsaved": x in self.unsaved}
                                for x in p["paths"]], "new_epoch": self.epoch}
        elif method == "fs.unsaved":
            files = [{"path": x, "kind": "scene" if x.endswith((".tscn", ".scn")) else "script", "content": c,
                      "sha256": hashlib.sha256(c.encode()).hexdigest()} for x, c in sorted(self.unsaved_content.items())]
            result = {"files": files, "skipped": [], "new_epoch": self.epoch}
        elif method == "fs.refresh":
            reloaded = [x for x in p["paths"] if x in self.open_tabs and x not in self.unsaved]
            skipped = [{"path": x, "reason": "unsaved"} for x in p["paths"] if x in self.open_tabs and x in self.unsaved]
            self.epoch += 1
            result = {"refreshed": len(p["paths"]), "reloaded_scenes": reloaded, "skipped": skipped, "new_epoch": self.epoch}
        else:
            text = p["content"]
            results = []
            for i, op in enumerate(p["operations"]):
                a = op["arguments"]
                if op["tool"] == "scene.create":
                    text = f'[gd_scene format=3]\n\n[node name="{a["root_name"]}" type="{a["root_type"]}"]\n'
                    results.append({"tool": "scene.create", "result": {}})
                elif op["tool"] == "node.add":
                    text += f'\n[node name="{a["name"]}" type="{a["type"]}" parent="{a["parent_path"]}"]\n'
                    results.append({"tool": "node.add", "result": {}})
                elif op["tool"] == "node.set_property":
                    text += f'; {a["node_path"]}.{a["property"]} = {json.dumps(a["value"], sort_keys=True)}\n'
                    results.append({"tool": "node.set_property", "result": {}})
                else:
                    await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {
                        "code": -32000, "message": f"mock: {op['tool']}", "data": {
                            "gf_code": "UNSUPPORTED_OPERATION", "retryable": False, "details": {"operation_index": i}}}}))
                    return
            result = {"content": text, "sha256": hashlib.sha256(text.encode()).hexdigest(), "results": results}
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}))

    # ---- change groups (edit.apply / edit.undo), like editing.gd --------------------------
    async def _handle_group(self, msg: dict) -> None:
        p = msg["params"]
        self.groups_received.append({"method": msg["method"], **p})
        key = ("a:" if msg["method"] == "edit.apply" else "u:") + p["group_id"]
        args_key = json.dumps(p.get("operations", p.get("undo")), sort_keys=True)
        if key in self.recent:
            prev_args, reply = self.recent[key]
            reply = reply if prev_args == args_key else {"error": {"code": -32000, "message": "reused group id",
                                                                   "data": {"gf_code": "INVALID_ARGUMENT", "retryable": False}}}
        elif msg["method"] == "edit.apply":
            reply = self._apply_group(p)
        else:
            reply = self._undo_group(p)
        self.recent[key] = (args_key, reply)
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **reply}))

    def _apply_group(self, p: dict) -> dict:
        import copy
        scripts_before, nodes_before = dict(self.scripts), copy.deepcopy(self.nodes)
        others_before, tabs_before = copy.deepcopy(self.other_scenes), list(self.open_tabs)
        touched: list[str] = []
        results, undo = [], {"scene_actions": [], "scripts": [], "file_ops": []}
        sha = lambda t: hashlib.sha256(t.encode()).hexdigest()  # noqa: E731
        for i, op in enumerate(p["operations"]):
            t, a = op["tool"], op["arguments"]
            try:
                if t == "script.edit":
                    text = self.scripts[a["path"]]
                    if a.get("expected_sha256") and sha(text) != a["expected_sha256"]:
                        raise ValueError("EDITOR_STATE_CHANGED", "script changed since the proposal")
                    if text.count(a["old_text"]) != 1:
                        raise ValueError("INVALID_ARGUMENT", "old_text must occur exactly once")
                    after = text.replace(a["old_text"], a["new_text"], 1)
                    self.scripts[a["path"]] = after
                    line = text[:text.index(a["old_text"])].count("\n") + 1
                    n_new = a["new_text"].count("\n") + (0 if a["new_text"].endswith("\n") or not a["new_text"] else 1)
                    diff = {"kind": "text", "path": a["path"], "before_sha256": sha(text), "after_sha256": sha(after),
                            "added": n_new, "removed": a["old_text"].count("\n") or 1, "new_file": False}
                    res = {"path": a["path"], "before_sha256": sha(text), "after_sha256": sha(after), "from_line": line,
                           "to_line": line + n_new - 1, "in_buffer": True, "diff": diff}
                    undo["scripts"] = [s for s in undo["scripts"] if s["path"] != a["path"]] + [{"path": a["path"], "after_sha256": sha(after)}]
                elif t == "script.create":
                    if a["path"] in self.scripts:
                        raise ValueError("INVALID_ARGUMENT", "exists")
                    self.scripts[a["path"]] = a["content"]
                    fop = {"op": "create", "path": a["path"], "before_sha256": None, "after_sha256": sha(a["content"])}
                    res = {"path": a["path"], "sha256": sha(a["content"]), "file_ops": [fop],
                           "diff": {"kind": "text", "path": a["path"], "before_sha256": None, "after_sha256": sha(a["content"]),
                                    "added": a["content"].count("\n"), "removed": 0, "new_file": True}}
                    undo["file_ops"].append(fop)
                elif t in ("input.configure", "project_setting.set"):
                    res = self._project_setting(t, a, undo)
                elif hasattr(self, "scene_op") and t in ("node.reparent", "signal.connect", "script.attach", "resource.assign", "scene.create",
                                                           "node.add", "node.set_property"):
                    res = self.scene_op(t, a)   # FixtureEditor: scene edits of an eval project, recorded, not simulated in depth
                elif t in ("node.add", "node.set_property"):
                    scene = a.get("scene_path") or ACTIVE
                    if scene not in self.open_tabs:          # like editing.gd: open the target scene (M4)
                        self._nodes_of(scene)
                        self.open_tabs.append(scene)
                    touched += [] if scene in touched else [scene]
                    res = self.execute(t, a)
                    res["diff"] = ({"kind": "node_add", "scene_path": scene, "node_path": res["node_path"], "type": a["type"]}
                                   if t == "node.add" else
                                   {"kind": "property", "scene_path": scene, "node_path": res["node_path"],
                                    "property": a["property"], "old": res["old"], "new": res["new"]})
                else:
                    raise ValueError("UNSUPPORTED_OPERATION", t)
            except (ValueError, KeyError) as e:
                self.scripts, self.nodes = scripts_before, nodes_before        # all or nothing
                self.other_scenes, self.open_tabs = others_before, tabs_before
                code, message = e.args if isinstance(e, ValueError) else ("INVALID_ARGUMENT", f"not found: {e}")
                return {"error": {"code": -32000, "message": message, "data": {
                    "gf_code": code, "retryable": False, "details": {"operation_index": i, "request_id": op["request_id"]}}}}
            results.append({"request_id": op["request_id"], "tool": t, "result": res})
        for s in undo.get("project_settings", []):
            s["after_sha256"] = sha(self.scripts[PROJECT_GODOT])
        scene_tools = ("node.", "signal.connect", "script.attach", "resource.assign")
        for scene in touched:                           # one Undo entry per scene
            undo["scene_actions"].append({"scene_path": scene, "undo_label": p["undo_label"]})
        if not touched and any(op["tool"].startswith(scene_tools) for op in p["operations"]):
            undo["scene_actions"].append({"scene_path": getattr(self, "active_scene", ACTIVE), "undo_label": p["undo_label"]})
        opened = [s for s in self.open_tabs if s not in tabs_before]
        self.epoch += 1
        for r in results:
            r["result"]["new_epoch"] = self.epoch
        import copy as _c
        self._applied[p["group_id"]] = {"nodes_before": nodes_before, "nodes_after": _c.deepcopy(self.nodes),
                                        "others_before": others_before, "others_after": _c.deepcopy(self.other_scenes),
                                        "scripts_before": scripts_before}
        self.executions += [(op["tool"], op["arguments"]) for op in p["operations"]]
        out = {"group_id": p["group_id"], "results": results, "undo": undo, "new_epoch": self.epoch}
        if opened:
            out["opened_scenes"] = opened
        return {"result": out}

    def _undo_group(self, p: dict) -> dict:
        snap = self._applied.get(p["group_id"], {})
        sha = lambda t: hashlib.sha256(t.encode()).hexdigest()  # noqa: E731
        parts = []
        for a in p["undo"]["scene_actions"]:
            if a["scene_path"] == ACTIVE:
                ok = self.nodes == snap.get("nodes_after")
                if ok:
                    self.nodes = snap["nodes_before"]
            else:
                s = a["scene_path"]
                ok = self.other_scenes.get(s) == snap.get("others_after", {}).get(s)
                if ok:
                    self.other_scenes[s] = snap["others_before"][s]
            parts.append({"kind": "scene", "target": a["scene_path"], "status": "undone" if ok else "skipped",
                          **({} if ok else {"reason": "scene changed since"})})
        for s in p["undo"]["scripts"]:
            ok = sha(self.scripts.get(s["path"], "")) == s["after_sha256"]
            if ok:
                self.scripts[s["path"]] = snap["scripts_before"][s["path"]]
            parts.append({"kind": "script", "target": s["path"], "status": "undone" if ok else "skipped",
                          **({} if ok else {"reason": "脚本在应用之后又被修改过"})})
        for f in p["undo"]["file_ops"]:
            ok = sha(self.scripts.get(f["path"], "")) == f["after_sha256"]
            if ok:
                del self.scripts[f["path"]]
            parts.append({"kind": "file", "target": f["path"], "status": "undone" if ok else "skipped",
                          **({} if ok else {"reason": "file changed since"})})
        settings = p["undo"].get("project_settings", [])
        if settings:
            ok = sha(self.scripts.get(PROJECT_GODOT, "")) == settings[0]["after_sha256"]
            if ok:
                self.scripts[PROJECT_GODOT] = snap["scripts_before"][PROJECT_GODOT]
            parts.append({"kind": "project_setting", "target": PROJECT_GODOT, "status": "undone" if ok else "skipped",
                          **({} if ok else {"reason": "project.godot 在应用之后又被修改过"})})
        self.epoch += 1
        return {"result": {"group_id": p["group_id"], "parts": parts, "new_epoch": self.epoch}}

    def _project_setting(self, t: str, a: dict, undo: dict) -> dict:
        """input.configure / project_setting.set against a plain-text project.godot (like editing.gd)."""
        text = self.scripts.get(PROJECT_GODOT, "")
        before = hashlib.sha256(text.encode()).hexdigest()
        if t == "input.configure":
            name = "input/" + a["action"]
            events = [event_text(e) for e in a["events"]]
            value = json.dumps({"deadzone": 0.5, "events": events}, ensure_ascii=False)
        else:
            name = a["name"]
            if name.startswith(("autoload/", "input/")):
                raise ValueError("UNSUPPORTED_OPERATION", name)
            value = json.dumps(a["value"].get("value"), ensure_ascii=False)
        old = setting_text(text, name)
        section, _, key = name.partition("/")
        lines = text.split("\n")
        if old is not None:
            lines = [f"{key}={value}" if l.strip().startswith(key + "=") else l for l in lines]
        elif f"[{section}]" in lines:
            lines.insert(lines.index(f"[{section}]") + 1, f"{key}={value}")
        else:
            lines += ["", f"[{section}]", f"{key}={value}"]
        self.scripts[PROJECT_GODOT] = after = "\n".join(lines)
        undo.setdefault("project_settings", [])
        if not any(s["name"] == name for s in undo["project_settings"]):
            undo["project_settings"].append({"name": name, "before": old, "after_sha256": "0" * 64})
        fop = {"op": "write", "path": PROJECT_GODOT, "before_sha256": before, "after_sha256": hashlib.sha256(after.encode()).hexdigest()}
        if t == "input.configure":
            return {"action": a["action"], "created": old is None, "file_ops": [fop],
                    "diff": {"kind": "input_action", "action": a["action"], "events_before": [] if old is None else ["(old)"],
                             "events_after": events}}
        old_v = None if old is None else {"type": "Variant", "repr": old}
        return {"name": name, "old": old_v, "new": a["value"], "file_ops": [fop],
                "diff": {"kind": "project_setting", "name": name, "old": old_v, "new": a["value"]}}

    async def _error(self, rid, code, message):
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32000, "message": message, "data": {"gf_code": code, "retryable": False}}}))

    # ---- editor model ---------------------------------------------------------
    def context(self) -> dict:
        return {"epoch": self.epoch, "active_scene": ACTIVE, "selection": [],
                "open_scenes": list(self.open_tabs), "current_script": self.current_script,
                "recent_errors": self.errors[-5:]}

    def _nodes_of(self, scene: str | None) -> dict:
        if not scene or scene == ACTIVE:
            return self.nodes
        return self.other_scenes[scene]      # KeyError: no such scene -> INVALID_ARGUMENT

    def execute(self, tool: str, args: dict) -> dict:
        if tool in self.game_replies:
            return json.loads(json.dumps(self.game_replies[tool]))
        if tool == "editor.context":
            return self.context()
        if tool == "scene.inspect":
            scene = args.get("scene_path") or ACTIVE
            return {"scene_path": scene, "nodes": [
                {"path": path, "name": n["name"], "type": n["type"], "owner_ok": True, "script": ""}
                for path, n in self._nodes_of(scene).items()]}
        if tool == "node.inspect":
            n = self._nodes_of(args.get("scene_path"))[args["node_path"]]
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
            self._nodes_of(args.get("scene_path"))[path] = {"name": args["name"], "type": args["type"], "props": {}}
            self.epoch += 1
            return {"node_path": path, "undo_label": "AI: node.add"}
        if tool == "node.set_property":
            n = self._nodes_of(args.get("scene_path"))[args["node_path"]]
            old = n["props"].get(args["property"])
            n["props"][args["property"]] = args["value"]
            self.epoch += 1
            return {"node_path": args["node_path"], "old": old, "new": args["value"], "undo_label": "AI: node.set_property"}
        raise KeyError(tool)
