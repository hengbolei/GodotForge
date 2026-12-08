"""Suggest mode (ROADMAP A2-2): proposals, change groups, and the developer's review.

During a suggest-mode turn the model's edit tool calls are NOT executed. ChangeGroupBuilder checks
each one against a virtual copy of the project (so later proposals can build on earlier ones in
the same turn), computes the proposal diff, and answers the model at once - an invalid proposal
(old_text not found, node missing, file exists) comes back as an error the model can fix in the
same turn. When the turn ends, the items form one change group: step.proposed goes to the editor
and the session waits for the developer.

StepService carries out the developer's decision (step.apply with exclusions / reject / takeover /
undo). Applying sends ONE edit.apply - the editor validates everything before changing anything -
and compares every item's actual diff with its proposal. The decision is written into the session
history, so the model knows what happened on its next turn."""

from __future__ import annotations

import re
import difflib
import hashlib
import json
import asyncio
import uuid

from ..i18n import tr
from .. import schemas
from ..blobs import BlobStore, inline_or_ref
from ..ipc.connection import ToolError
from ..policy.engine import targets
from . import verify

EDIT_RISKS = {"edit_script", "create_file", "scene_edit", "modify_project_godot", "autoload_change", "delete"}
SCENE_TOOLS = {"node.add", "node.set_property", "node.reparent", "signal.connect", "script.attach", "resource.assign"}
PROJECT_TOOLS = {"input.configure", "project_setting.set"}   # M3: written to project.godot at once
PROJECT_GODOT = "res://project.godot"
# Track selection (M4 step 6, DESIGN 9.1): a change group goes through a batch transaction (track B: candidate
# workspace, one preview, atomic commit, recovery) when it is large; small groups stay in the editor (track A).
BATCH_MIN_SCENES = 3
BATCH_MIN_FILES = 6
MOUSE_TEXT = {"left": "鼠标左键", "right": "鼠标右键", "middle": "鼠标中键"}


def event_text(e: dict) -> str:
    if e.get("type") == "key":
        return str(e.get("key", ""))
    if e.get("type") == "mouse_button":
        return tr(MOUSE_TEXT[e.get("button")]) if e.get("button") in MOUSE_TEXT else str(e.get("button"))
    return tr("手柄按钮 {0}", e.get('button'))


def setting_text(project_godot: str, name: str) -> str | None:
    """The raw value of a setting in project.godot text (multi-line values included), or None."""
    section, _, key = name.partition("/")
    lines = project_godot.split("\n")
    inside = False
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            inside = s == f"[{section}]"
            continue
        if inside and s.startswith(key + "="):
            value, j = s[len(key) + 1:], i
            while value.count("{") > value.count("}") and j + 1 < len(lines):
                j += 1
                value += "\n" + lines[j]
            return value
    return None
RECONNECT_WAIT = 30.0


class ProposalError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_edit_tool(name: str) -> bool:
    spec = schemas.registry()["tools"].get(name, {})
    return spec.get("risk_class") in EDIT_RISKS


def _fmt(value) -> str:
    if not isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    t = value.get("type")
    if t == "Vector2":
        return f"Vector2({value['x']:g}, {value['y']:g})"
    if t == "Color":
        return f"Color({value['r']:g}, {value['g']:g}, {value['b']:g}, {value.get('a', 1):g})"
    if t == "Object":
        return value.get("path") or value.get("class", "Object")
    if t == "PackedVector2Array":
        pts = value.get("items", [])
        shown = ", ".join(f"({p['x']:g}, {p['y']:g})" for p in pts[:4])
        return f"PackedVector2Array[{len(pts)}]({shown}{', …' if len(pts) > 4 else ''})"
    if t == "Resource":
        props = ", ".join(f"{k}={_fmt(v)}" for k, v in (value.get("properties") or {}).items())
        return tr("新建 {0}({1})", value.get('class', 'Resource'), props)
    return json.dumps(value.get("value", value), ensure_ascii=False)


def _unified(path: str, before: str, after: str) -> tuple[str, int, int]:
    lines = list(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                      fromfile=path, tofile=path, n=3))
    added = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    text = "".join(l if l.endswith("\n") else l + "\n\\ No newline at end of file\n" for l in lines)
    return text, added, removed


async def read_full(conn, path: str) -> str | None:
    """Full text of a file as the editor sees it (open buffer or disk), or None if it does not exist.
    script.read pages by lines and prefixes line numbers; the text is rebuilt and checked by hash."""
    lines: list[str] = []
    first = None
    start = 1
    while True:
        try:
            r = await conn.invoke("script.read", {"path": path, "from_line": start}, base_epoch=None)
        except ToolError as e:
            if e.gf_code == "INVALID_ARGUMENT" and "not found" in e.message:
                return None
            raise
        first = first or r
        if r["text"]:
            lines += [l.split("\t", 1)[1] if "\t" in l else "" for l in r["text"].split("\n")]
        if r["to_line"] >= r["line_count"]:
            break
        start = r["to_line"] + 1
    body = "\n".join(lines)
    for candidate in (body + "\n", body):   # script.read drops the final newline; the hash tells which
        if sha(candidate) == first["sha256"]:
            return candidate
    raise ToolError("ENGINE_ERROR", tr("无法还原 {0} 的全文（Hash 不一致）", path))


# ---- building a change group ------------------------------------------------------------
_LINE_PREFIX = re.compile(r"^\d+\t")


def _strip_line_numbers(s: str) -> str | None:
    """old_text copied with script.read's "N<tab>" prefixes: the text without them, when every line carries one."""
    lines = s.split("\n")
    body = [l for l in lines if l != ""]
    if not body or not all(_LINE_PREFIX.match(l) for l in body):
        return None
    return "\n".join(_LINE_PREFIX.sub("", l, count=1) for l in lines)


def _spaces_to_tabs(s: str) -> str:
    return "\n".join(re.sub(r"^((?:    )+)", lambda m: "\t" * (len(m.group(1)) // 4), l) for l in s.split("\n"))


def repair_edit(text: str, old: str, new: str) -> tuple[str, str, str] | None:
    """M10: a script.edit whose old_text is not in the file, because it was copied with script.read's line numbers
    or indented with spaces where the file uses tabs - small models do both (local suggest_v1). Tries those two
    repairs, alone and together; accepted only when the repaired old_text occurs exactly once. new_text gets the
    same repair (line numbers only if every line of it has one). Returns (old, new, note for the model)."""
    tabs = "\n\t" in text or text.startswith("\t")
    tries = []
    stripped = _strip_line_numbers(old)
    if stripped is not None:
        tries.append((stripped, _strip_line_numbers(new) or new, tr("已去掉 old_text 中误带的行号前缀")))
    if tabs:
        base = tries[0] if tries else (old, new, "")
        tries.append((_spaces_to_tabs(base[0]), _spaces_to_tabs(base[1]),
                      tr("，").join(x for x in (base[2], tr("把行首的 4 个空格换成了制表符（这个文件用制表符缩进）")) if x)))
    for o, n, why in tries:
        if o and text.count(o) == 1:
            return o, n, tr("（{0}；以后请从 script.read 结果中逐字复制，去掉行号）", why)
    return None


class ChangeGroupBuilder:
    def __init__(self, conn, session_id: str, blobs: BlobStore | None = None):
        self.conn = conn
        self.session_id = session_id
        self.blobs = blobs or getattr(conn, "blobs", None) or BlobStore()
        self.items: list[dict] = []
        self.virtual: dict[str, str] = {}       # path -> text as it will be after the proposals so far
        self.original: dict[str, str] = {}      # path -> text before this group (the card's API check compares)
        self.touched: set[str] = set()          # scripts already edited or created in this group
        self.nodes: dict[str, dict[str, str]] = {}   # scene -> node path -> type (+ proposed nodes)
        self._new_nodes: set[tuple[str, str]] = set()   # (scene, node path) added by this group
        self.decisions: list = []               # execute mode: the PolicyEngine's decision for each item
        self._created_scenes: dict[str, str] = {}   # scene.create in this group: path -> root type
        self._scene_now = ""

    async def propose(self, name: str, args: dict) -> dict:
        try:
            item = await getattr(self, "_" + name.replace(".", "_"))(dict(args))
        except ProposalError as e:
            return {"error": e.code, "message": e.message}
        item_id = f"item-{len(self.items) + 1}"
        active = (getattr(self.conn, "context", None) or {}).get("active_scene")
        note = item.pop("note", "")
        self.items.append({"item_id": item_id, "tool": name, "status": "proposed", "targets": targets(name, args, active), **item})
        return {"proposed": True, "item_id": item_id, "summary": item["summary"],
                "message": tr("已加入修改组：开发者审查并应用后才会生效，现在还没有改动任何内容。") + note}

    # -- reading the project -------------------------------------------------------------
    async def _read(self, path: str) -> str | None:
        """Full text of a file as the editor sees it (open buffer or disk), or None if it does not exist."""
        if path in self.virtual:
            return self.virtual[path]
        try:
            text = await read_full(self.conn, path)
        except ToolError as e:
            raise ProposalError(e.gf_code, e.message)
        if text is not None:
            self.virtual[path] = text
            self.original.setdefault(path, text)
        return text

    async def _scene(self, args: dict) -> str:
        """The scene a scene tool changes: scene_path, else the active scene. Another scene than the active
        one is fine (M4): the editor opens it when the group is applied."""
        active = (getattr(self.conn, "context", None) or {}).get("active_scene") or ""
        scene = args.get("scene_path") or active
        if not scene:
            raise ProposalError("INVALID_ARGUMENT", tr("编辑器中没有打开的场景；请用 scene_path 指明要修改的场景"))
        if scene not in self.nodes:
            created = self._created_scenes.get(scene)
            if created is not None:          # scene.create earlier in this group: only its root so far
                self.nodes[scene] = {".": created}
            else:
                try:
                    r = await self.conn.invoke("scene.inspect", {"scene_path": scene}, base_epoch=None)
                except ToolError as e:
                    raise ProposalError(e.gf_code, tr("无法读取场景 {0}：{1}", scene, e.message))
                self.nodes[scene] = {n["path"]: n["type"] for n in r["nodes"]}
        self._scene_now = scene
        return scene

    def _need(self, path: str) -> None:
        if path not in self.nodes[self._scene_now]:
            raise ProposalError("INVALID_ARGUMENT", tr("节点不存在：{0}（{1}；先用 scene.inspect 确认节点路径）", path, self._scene_now))

    async def _current(self, scene: str, node: str, prop: str):
        if (scene, node) in self._new_nodes:
            return None
        r = await self.conn.invoke("node.inspect", {"scene_path": scene, "node_path": node, "properties": [prop]}, base_epoch=None)
        if prop not in r["properties"]:
            raise ProposalError("INVALID_ARGUMENT", tr("{0}（{1}）没有属性 {2}", node, r['type'], prop))
        return r["properties"][prop]

    def _text_diff(self, path: str, before: str | None, after: str) -> dict:
        unified, added, removed = _unified(path, before or "", after)
        return {"kind": "text", "path": path, "before_sha256": sha(before) if before is not None else None,
                "after_sha256": sha(after), "added": added, "removed": removed, "new_file": before is None,
                **inline_or_ref(self.blobs, unified)}

    # -- proposals, one per tool -----------------------------------------------------------
    async def _script_edit(self, a: dict) -> dict:
        path = a["path"]
        text = await self._read(path)
        if text is None:
            raise ProposalError("INVALID_ARGUMENT", tr("脚本不存在：{0}", path))
        n = text.count(a["old_text"])
        fixed_note = ""
        if n == 0:
            repaired = repair_edit(text, a["old_text"], a["new_text"])
            if repaired is not None:
                a["old_text"], a["new_text"], fixed_note = repaired
                n = 1
        if n == 0:
            raise ProposalError("INVALID_ARGUMENT", tr("old_text 在 {0} 中找不到：需要从 script.read 的结果中逐字复制（去掉行号与制表符前缀）", path))
        if n > 1:
            raise ProposalError("INVALID_ARGUMENT", tr("old_text 在 {0} 中出现了 {1} 次，请包含更多上下文使其唯一", path, n))
        after = text.replace(a["old_text"], a["new_text"], 1)
        if path not in self.touched:
            a["expected_sha256"] = sha(text)   # the editor refuses if the script changed before applying
        else:
            a.pop("expected_sha256", None)     # checked against the text after the earlier edit instead
        self.touched.add(path)
        self.virtual[path] = after
        diff = self._text_diff(path, text, after)
        out = {"arguments": a, "proposed": diff, "summary": tr("修改 {0}（+{1} -{2} 行）", path, diff['added'], diff['removed'])}
        if fixed_note:
            out["note"] = fixed_note   # told to the model with the result, so it copies exactly next time
        return out

    async def _script_create(self, a: dict) -> dict:
        path = a["path"]
        if await self._read(path) is not None:
            raise ProposalError("INVALID_ARGUMENT", tr("文件已存在：{0}（新建工具不会覆盖，修改请用 script.edit）", path))
        self.virtual[path] = a["content"]
        self.touched.add(path)
        diff = self._text_diff(path, None, a["content"])
        return {"arguments": a, "proposed": diff, "summary": tr("新建 {0}（{1} 行）", path, diff['added'])}

    async def _scene_create(self, a: dict) -> dict:
        if await self._read(a["path"]) is not None:
            raise ProposalError("INVALID_ARGUMENT", tr("文件已存在：{0}", a['path']))
        self.virtual[a["path"]] = ""
        self._created_scenes[a["path"]] = a["root_type"]
        return {"arguments": a, "summary": tr("新建场景 {0}（根节点 {1}：{2}）", a['path'], a['root_name'], a['root_type']),
                "proposed": {"kind": "scene_create", "path": a["path"], "root_type": a["root_type"], "root_name": a["root_name"]}}

    async def _node_add(self, a: dict) -> dict:
        scene = await self._scene(a)
        parent = a.get("parent_path", ".")
        self._need(parent)
        path = a["name"] if parent == "." else f"{parent}/{a['name']}"
        nodes = self.nodes[scene]
        if path in nodes:
            raise ProposalError("INVALID_ARGUMENT", tr("{0} 下已有名为 {1} 的节点", parent, a['name']))
        nodes[path] = a["type"]
        self._new_nodes.add((scene, path))
        summary = (tr("在场景根节点下添加 {0}（{1}）", a['name'], a['type']) if parent == "."
                   else tr("在 {0} 下添加 {1}（{2}）", parent, a['name'], a['type']))
        return {"arguments": a, "summary": summary,
                "proposed": {"kind": "node_add", "scene_path": scene, "node_path": path, "type": a["type"]}}

    async def _node_set_property(self, a: dict) -> dict:
        scene = await self._scene(a)
        self._need(a["node_path"])
        old = await self._current(scene, a["node_path"], a["property"])
        where = "" if a["node_path"] in ("", ".") else f"{a['node_path']}."      # the root: just the property
        return {"arguments": a, "summary": tr("设置 {0}{1} = {2}", where, a['property'], _fmt(a['value'])),
                "proposed": {"kind": "property", "scene_path": scene, "node_path": a["node_path"],
                             "property": a["property"], "old": old, "new": a["value"]}}

    async def _node_reparent(self, a: dict) -> dict:
        scene = await self._scene(a)
        self._need(a["node_path"])
        self._need(a["new_parent_path"])
        name = a["node_path"].rsplit("/", 1)[-1]
        to = name if a["new_parent_path"] == "." else f"{a['new_parent_path']}/{name}"
        nodes = self.nodes[scene]
        for p in [p for p in nodes if p == a["node_path"] or p.startswith(a["node_path"] + "/")]:
            nodes[to + p[len(a["node_path"]):]] = nodes.pop(p)
        return {"arguments": a, "summary": tr("把 {0} 移到 {1} 下", a['node_path'], a['new_parent_path']),
                "proposed": {"kind": "node_move", "scene_path": scene, "from_path": a["node_path"], "to_path": to}}

    async def _signal_connect(self, a: dict) -> dict:
        scene = await self._scene(a)
        self._need(a["source_path"])
        self._need(a["target_path"])
        return {"arguments": a, "summary": tr("连接信号 {0}.{1} → {2}.{3}()", a['source_path'], a['signal'], a['target_path'], a['method']),
                "proposed": {"kind": "signal_connect", "scene_path": scene, **{k: a[k] for k in
                             ("source_path", "signal", "target_path", "method")}}}

    async def _script_attach(self, a: dict) -> dict:
        scene = await self._scene(a)
        self._need(a["node_path"])
        if await self._read(a["script_path"]) is None:
            raise ProposalError("INVALID_ARGUMENT", tr("脚本不存在：{0}（可以在同一组里先 script.create）", a['script_path']))
        old = await self._current(scene, a["node_path"], "script")
        return {"arguments": a, "summary": tr("给 {0} 挂载 {1}", a['node_path'], a['script_path']),
                "proposed": {"kind": "script_attach", "scene_path": scene, "node_path": a["node_path"],
                             "old_script": (old or {}).get("path", ""), "new_script": a["script_path"]}}

    async def _resource_assign(self, a: dict) -> dict:
        scene = await self._scene(a)
        self._need(a["node_path"])
        old = await self._current(scene, a["node_path"], a["property"])
        return {"arguments": a, "summary": tr("把 {0} 赋给 {1}.{2}", a['resource_path'], a['node_path'], a['property']),
                "proposed": {"kind": "property", "scene_path": scene, "node_path": a["node_path"], "property": a["property"],
                             "old": old, "new": {"type": "Object", "class": "Resource", "path": a["resource_path"]}}}

    # -- project.godot (M3) ---------------------------------------------------------------------
    async def _input_configure(self, a: dict) -> dict:
        current = setting_text(await self._read(PROJECT_GODOT) or "", "input/" + a["action"])
        new = [event_text(e) for e in a["events"]]
        before = [] if current is None else [tr("（已有 {0} 个绑定）", max(1, current.count('Object(')))]
        after = (before if a.get("mode") == "add" else []) + new
        verb = tr("新建") if current is None else (tr("追加") if a.get("mode") == "add" else tr("修改"))
        return {"arguments": a, "summary": tr("{0}输入动作 {1}：{2}（project.godot）", verb, a['action'], tr('、').join(new)),
                "proposed": {"kind": "input_action", "action": a["action"], "events_before": before, "events_after": after}}

    async def _project_setting_set(self, a: dict) -> dict:
        raw = setting_text(await self._read(PROJECT_GODOT) or "", a["name"])
        old = None if raw is None else {"type": "Variant", "repr": raw[:2000]}
        return {"arguments": a, "summary": tr("项目设置 {0} = {1}（project.godot）", a['name'], _fmt(a['value'])),
                "proposed": {"kind": "project_setting", "name": a["name"], "old": old, "new": a["value"]}}

    # -- track B: the files of a batch transaction ----------------------------------------------
    async def _candidate_files(self, service) -> dict[str, bytes]:
        """New content of every file the group changes: scripts from the virtual copy, scenes by the editor
        (candidate.scene: the saved scene plus this group's scene operations, without opening it)."""
        from ..txn import TxnError, candidate_scene
        files: dict[str, bytes] = {}
        scene_ops: dict[str, list] = {}
        created: set[str] = set()
        for i in self.items:
            a = i["arguments"]
            if i["tool"] in ("script.edit", "script.create"):
                files[a["path"]] = self.virtual[a["path"]].encode("utf-8")
            elif i["tool"] == "scene.create":
                scene_ops.setdefault(a["path"], []).append({"tool": "scene.create", "arguments": a})
                created.add(a["path"])
            elif i["tool"] in SCENE_TOOLS:
                scene_ops.setdefault(i["targets"][0], []).append({"tool": i["tool"], "arguments": a})
        for scene, ops in scene_ops.items():
            content = None if scene in created else service._read(scene)
            if content is None and scene not in created:
                raise TxnError("INVALID_ARGUMENT", tr("场景不存在：{0}", scene))
            files[scene], _ = await candidate_scene(self.conn, scene, content, ops)
        return files

    async def _batch(self, step: dict, extra: dict) -> dict | None:
        """Prepare the transaction for a large group; None (and the group stays in the editor) when it cannot."""
        from ..txn import TxnError, service_for
        try:
            feats = getattr(self.conn, "features", None)
        except ToolError:
            feats = None
        if feats is not None and "batch" not in feats:
            return None   # M8: an editor without batch transactions (protocol < 2.8) applies the group itself
        try:
            service = service_for(self.conn)
            files = await self._candidate_files(service)
            return await service.prepare(self.session_id, step["title"], files, plan_id=extra.get("plan_id"),
                                         plan_step=extra.get("plan_step"), step_id=step["step_id"], announce=False)
        except (TxnError, ToolError) as e:
            import logging
            logging.getLogger("godotforge.txn").warning("batch transaction not prepared (%s: %s); applying in the editor",
                                                        getattr(e, "code", getattr(e, "gf_code", "?")), getattr(e, "message", e))
            return None

    # -- the group ---------------------------------------------------------------------------
    async def finalize(self, title: str, extra: dict | None = None, *, in_run: bool = False, notify: bool = True):
        """Store the change group and tell the editor; None if nothing was proposed.
        extra: plan_id / plan_step / policy (execute mode). in_run: the group belongs to a running
        execute-mode session, which gets the outcome as tool results (not as a history note).
        notify=False returns (step, params) for a caller that sends step["ask_method"] itself.
        A large group (choose_track) becomes a batch transaction: txn.proposed instead of step.proposed."""
        if not self.items:
            return None
        await self._api_warnings()
        step = {"step_id": f"step-{uuid.uuid4().hex[:10]}", "session_id": self.session_id, "state": "PROPOSED",
                "title": title[:200] or tr("修改"), "items": self.items, "undo": None, **(extra or {}),
                **({"in_run": True} if in_run else {})}
        params = {"session_id": self.session_id, "step_id": step["step_id"], "title": step["title"],
                  "items": [card_item(i, self.conn) for i in self.items], "undo_scope": undo_scope(self.items), **(extra or {})}
        sem = self.semantic()
        if sem is not None:
            step["semantic"] = sem
            features = getattr(self.conn, "features", None)
            if features is None or "semantic_diff" in features:
                params["semantic"] = sem
        step["ask_method"] = "step.proposed"
        if choose_track(self.items) == "batch":
            proposed = await self._batch(step, extra or {})
            if proposed is not None:
                step.update(track="batch", txn_id=proposed["txn_id"], ask_method="txn.proposed")
                params = proposed
        self.conn.store.save_step(step)
        if not notify:
            return step, params
        await self.conn.notify(step["ask_method"], params)
        return step


    def semantic(self) -> dict | None:
        """The group's semantic diff (AGENT.md 7.2.2); None when it cannot be computed (never blocks the group)."""
        from .. import semantic
        try:
            store = getattr(self.conn, "store", None)
            return semantic.group_diff(self.items, self.original, self.virtual, getattr(store, "index", None))
        except Exception:
            import logging
            logging.getLogger("godotforge.semantic").exception("semantic diff failed")
            return None

    async def _api_warnings(self) -> None:
        """The engine API check (AGENT.md 7.1.4) on the card: for each script this group changes, the lines it adds
        or changes in the final text, checked once (so a later edit in the group that fixes an earlier one leaves
        no warning). They go on the last item that touches the script. Never blocks anything."""
        from .. import api_reference
        for path in sorted(self.touched):
            if not path.endswith(".gd"):
                continue
            after = self.virtual.get(path, "")
            changed = _changed_lines(self.original.get(path), after)
            if not changed:
                continue
            found = await asyncio.to_thread(api_reference.check_code, after)
            texts = [ln for n, ln in enumerate(after.splitlines(), 1) if n in changed]
            mine = [w for w in found if w["line"] in changed or (w["line"] == 0 and any(w["found"] in ln for ln in texts))]
            last = next((i for i in reversed(self.items) if path in i.get("targets", [])), None)
            if last is not None:
                if mine:
                    last["api_warnings"] = [{"line": int(w["line"]), "found": str(w["found"])[:500],
                                             "suggestion": str(w["suggestion"])[:1000], "source": str(w.get("source", ""))[:40]}
                                            for w in mine[:20]]
                else:
                    last.pop("api_warnings", None)


def _changed_lines(before: str | None, after: str) -> set[int]:
    """1-based line numbers of after that are new or changed relative to before (all of them for a new file)."""
    new = after.splitlines()
    if before is None:
        return set(range(1, len(new) + 1))
    out: set[int] = set()
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, before.splitlines(), new, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out.update(range(j1 + 1, j2 + 1))
    return out


def card_item(item: dict, conn) -> dict:
    """An item as step.proposed sends it: api_warnings only to an editor with the feature api_reference (2.14)."""
    out = public_item(item)
    features = getattr(conn, "features", None)
    if item.get("api_warnings") and (features is None or "api_reference" in features):
        out["api_warnings"] = item["api_warnings"]
    return out


def choose_track(items: list[dict]) -> str:
    """"batch" for a group that changes BATCH_MIN_SCENES scenes or BATCH_MIN_FILES files, else "editor".
    Always "editor" when the group writes project.godot (the editor keeps project settings in memory), attaches a
    script created in the same group (it does not exist in the project before the commit) or changes a binary
    scene (.scn: the candidate is built from text)."""
    tools = {i["tool"] for i in items}
    if tools & PROJECT_TOOLS:
        return "editor"
    created = {i["arguments"]["path"] for i in items if i["tool"] == "script.create"}
    if any(i["tool"] == "script.attach" and i["arguments"].get("script_path") in created for i in items):
        return "editor"
    files = {t for i in items for t in i.get("targets", []) if t}
    scenes = {t for t in files if t.endswith((".tscn", ".scn"))}
    if any(s.endswith(".scn") for s in scenes):
        return "editor"
    return "batch" if len(scenes) >= BATCH_MIN_SCENES or len(files) >= BATCH_MIN_FILES else "editor"


def public_item(item: dict) -> dict:
    return {k: v for k, v in item.items() if k in ("item_id", "tool", "summary", "status", "proposed", "actual", "mismatch", "message")}


def undo_scope(items: list[dict]) -> dict:
    tools = {i["tool"] for i in items}
    return {"scene": bool(tools & SCENE_TOOLS), "script": "script.edit" in tools,
            "files": bool(tools & ({"script.create", "scene.create"} | PROJECT_TOOLS))}


# ---- the developer's decision -------------------------------------------------------------
def _value_same(pn, an) -> bool:
    """A proposed value against what the editor reports: numbers within float precision (the editor stores 32-bit
    floats in colours), a new embedded resource against the object of that class it became (M5)."""
    if isinstance(pn, dict) and pn.get("type") == "Resource":
        return isinstance(an, dict) and an.get("type") == "Object" and an.get("class") == pn.get("class")
    if isinstance(pn, bool) or isinstance(an, bool):
        return pn == an
    if isinstance(pn, (int, float)) and isinstance(an, (int, float)):
        return abs(float(pn) - float(an)) <= 1e-5 * max(1.0, abs(float(pn)))
    if isinstance(pn, dict) and isinstance(an, dict):
        if pn.get("type") == "Color" and an.get("type") == "Color":
            pn = {"a": 1, **pn}
        if pn.get("type") in ("int", "float") and an.get("type") in ("int", "float"):
            return _value_same(pn.get("value"), an.get("value"))
        return set(pn) == set(an) and all(_value_same(pn[k], an[k]) for k in pn)
    if isinstance(pn, list) and isinstance(an, list):
        return len(pn) == len(an) and all(_value_same(a, b) for a, b in zip(pn, an))
    return pn == an


def _same(proposed: dict | None, actual: dict | None) -> bool:
    """Does the editor's actual change match the proposal (on the fields a proposal can know)?"""
    if not proposed or not actual or proposed.get("kind") != actual.get("kind"):
        return False
    kind = proposed["kind"]
    if kind == "text":
        return proposed["after_sha256"] == actual["after_sha256"]
    if kind == "property":
        pn, an = proposed["new"], actual["new"]
        if isinstance(pn, dict) and pn.get("type") == "Object":
            return proposed["node_path"] == actual["node_path"] and isinstance(an, dict) and an.get("path") == pn.get("path")
        return proposed["node_path"] == actual["node_path"] and proposed["property"] == actual["property"] and _value_same(pn, an)
    if kind == "input_action":
        new = [e.casefold() for e in proposed["events_after"] if not e.startswith(("（", "("))]   # i18n: keep (the "already bound" note, either language)
        got = [e.casefold() for e in actual.get("events_after", [])]
        return proposed["action"] == actual.get("action") and got[len(got) - len(new):] == new
    if kind == "project_setting":
        pn, an = proposed["new"], actual.get("new")
        same = pn == an or (isinstance(pn, dict) and isinstance(an, dict) and pn.get("type") in ("int", "float")
                            and an.get("type") in ("int", "float") and float(pn["value"]) == float(an["value"]))
        return proposed["name"] == actual.get("name") and same
    keys = {"node_add": ("node_path", "type"), "node_move": ("from_path", "to_path"), "script_attach": ("node_path", "new_script"),
            "signal_connect": ("source_path", "signal", "target_path", "method"), "scene_create": ("path", "root_type")}[kind]
    return all(proposed.get(k) == actual.get(k) for k in keys)


class StepError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class StepService:
    def __init__(self, conn):
        self.conn = conn   # EditorLink

    def _load(self, session_id: str, step_id: str, *states: str) -> dict:
        step = self.conn.store.step(step_id)
        if step is None or step["session_id"] != session_id:
            raise StepError("INVALID_ARGUMENT", tr("没有这个修改组：{0}", step_id))
        if states and step["state"] not in states:
            raise StepError("INVALID_ARGUMENT", tr("修改组当前状态为 {0}，不能执行这个操作", step['state']))
        return step

    async def _request(self, method: str, params: dict) -> dict:
        """Editor request that survives a reconnect: resent with the same group_id (the editor de-duplicates)."""
        for attempt in range(3):
            try:
                return await self.conn.request(method, params, timeout=30.0)
            except ToolError as e:
                if e.gf_code == "EDITOR_DISCONNECTED" and attempt < 2 and await self.conn.wait_connected(RECONNECT_WAIT):
                    continue
                raise StepError(e.gf_code, e.message)
        raise AssertionError("unreachable")

    async def _finish(self, step: dict, message: str, note: str) -> dict:
        self.conn.store.save_step(step)
        if not step.get("in_run"):   # a running execute-mode session is told through its tool results instead
            self.conn.store.append_message(step["session_id"], {"role": "user", "content": tr("[开发者审查] {0}", note)})
        result = {"step_id": step["step_id"], "state": step["state"], "items": [public_item(i) for i in step["items"]]}
        if message:
            result["message"] = message
        if step.get("verification") is not None:
            result["verification"] = step["verification"]
        await self.conn.notify("step.state", {"session_id": step["session_id"], **result})
        return result

    # -- batch transactions (track B) ----------------------------------------------------------------
    TXN_TO_STEP = {"COMMITTED": "APPLIED", "DISCARDED": "REJECTED", "CONFLICTED": "CONFLICTED",
                   "ROLLED_BACK": "FAILED", "RECOVERY_REQUIRED": "FAILED"}

    async def batch_decided(self, session_id: str, step_id: str, txn: dict) -> dict | None:
        """The developer decided on a batch transaction (txn.approve / txn.discard): finish its change group.
        None while the transaction is still open (blocked by unsaved files: the developer can approve again)."""
        state = self.TXN_TO_STEP.get(txn["state"])
        step = self.conn.store.step(step_id)
        if state is None or step is None or step["session_id"] != session_id or step["state"] != "PROPOSED":
            return None
        step["state"] = state
        for i in step["items"]:
            i["status"] = "applied" if state == "APPLIED" else ("failed" if state in ("FAILED", "CONFLICTED") else i["status"])
        message = txn.get("message", "")
        if txn["state"] == "RECOVERY_REQUIRED":
            message = tr("批量提交中断，{0}", message)
        verb = {"APPLIED": tr("已提交"), "REJECTED": tr("被丢弃，没有应用"), "CONFLICTED": tr("没有提交（内容已变化）"),
                "FAILED": tr("没有提交")}[state]
        note = tr("批量事务「{0}」{1}", step['title'], verb) + (tr("：{0}", message) if message and state != "APPLIED" else tr("。"))
        if state == "APPLIED":
            note += tr("（{0} 个文件已写入磁盘；编辑器已重新加载）", len({t for i in step['items'] for t in i.get('targets', [])}))
        return await self._finish(step, message if state != "APPLIED" else "", note)

    async def apply(self, session_id: str, step_id: str, exclude: list[str]) -> dict:
        step = self._load(session_id, step_id, "PROPOSED")
        if step.get("track") == "batch":
            raise StepError("INVALID_ARGUMENT", tr("这组修改是批量事务，请在事务卡片中批准或丢弃"))
        chosen = [i for i in step["items"] if i["item_id"] not in exclude]
        for i in step["items"]:
            if i["item_id"] in exclude:
                i["status"] = "excluded"
        if not chosen:
            step["state"] = "REJECTED"
            return await self._finish(step, tr("所有项都被去掉，没有应用任何修改"), tr("修改组「{0}」的所有项都被去掉，没有应用。", step['title']))
        params = {"group_id": "grp-" + step_id[5:], "session_id": session_id, "step_id": step_id,
                  "undo_label": ("AI: " + step["title"])[:200],
                  "operations": [{"request_id": f"req-{step_id[5:]}-{i['item_id']}", "tool": i["tool"], "arguments": i["arguments"]}
                                 for i in chosen]}
        scripts = [i["arguments"]["path"] for i in chosen if i["tool"] in ("script.edit", "script.create")
                   and i["arguments"]["path"].endswith(".gd")]
        before = await self._texts([p for p in dict.fromkeys(scripts)
                                    if any(i["tool"] == "script.edit" and i["arguments"]["path"] == p for i in chosen)])
        msg = await self._request("edit.apply", params)
        if "error" in msg:
            err = msg["error"]
            code = err.get("data", {}).get("gf_code", "ENGINE_ERROR")
            index = err.get("data", {}).get("details", {}).get("operation_index")
            if isinstance(index, int) and 0 <= index < len(chosen):
                chosen[index]["status"] = "failed"
                chosen[index]["message"] = err.get("message", "")
            step["state"] = "CONFLICTED" if code == "EDITOR_STATE_CHANGED" else "FAILED"
            hint = tr("编辑器中的内容在提出修改之后已经变化，请重新生成修改") if step["state"] == "CONFLICTED" else err.get("message", "")
            return await self._finish(step, hint, tr("修改组「{0}」没有应用：{1}。项目没有任何变化。", step['title'], hint))
        result = msg["result"]
        self.conn.epoch = result.get("new_epoch", getattr(self.conn, "epoch", None))
        for item, r in zip(chosen, result["results"]):
            item["status"] = "applied"
            item["actual"] = r["result"].get("diff")
            item["mismatch"] = not _same(item.get("proposed"), item["actual"])
        step["state"] = "APPLIED"
        step["undo"] = result["undo"]
        excluded = [i["item_id"] for i in step["items"] if i["status"] == "excluded"]
        mismatched = [i["item_id"] for i in chosen if i["mismatch"]]
        note = tr("修改组「{0}」已应用", step['title']) + (tr("（去掉了 {0}）", ', '.join(excluded)) if excluded else "") + tr("。")
        if result.get("opened_scenes"):
            step["opened_scenes"] = result["opened_scenes"]
            note += tr(" 为此在编辑器中打开了 {0}（修改尚未保存，开发者保存场景后才写入磁盘）。", tr('、').join(result['opened_scenes']))
        message = tr("实际修改与提案不一致：{0}", ', '.join(mismatched)) if mismatched else ""
        if result.get("opened_scenes"):
            message = tr("；").join(x for x in (message, tr("已在编辑器中打开 {0}（未保存）", tr('、').join(result['opened_scenes']))) if x)
        if scripts:
            step["verification"] = await self._verify(before, list(dict.fromkeys(scripts)))
            note += " " + verify.describe(step["verification"])
        return await self._finish(step, message, note + (" " + message if message else ""))

    async def _texts(self, paths: list[str]) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for p in paths:
            try:
                out[p] = await read_full(self.conn, p)
            except ToolError:
                out[p] = None
        return out

    async def _verify(self, before: dict[str, str | None], paths: list[str]) -> dict:
        """A2-3: check every edited / created script with the editor's language server."""
        try:
            after = {p: t for p, t in (await self._texts(paths)).items() if t is not None}
            return await verify.verify_scripts(self.conn, before, after)
        except Exception as e:   # verification must never turn an applied change into a failure
            return {"available": False, "message": tr("验证出错：{0}: {1}", type(e).__name__, e)[:2000], "scripts": []}

    async def reject(self, session_id: str, step_id: str, reason: str = "") -> dict:
        step = self._load(session_id, step_id, "PROPOSED")
        step["state"] = "REJECTED"
        if reason:
            step["reason"] = reason[:500]   # M9: an MCP client reads it with changes.status
        return await self._finish(step, "", tr("修改组「{0}」被拒绝，没有应用。", step['title']) + (tr("原因：{0}", reason) if reason else ""))

    async def skip(self, session_id: str, step_id: str) -> dict:
        """Execute mode: this step is not applied; the session goes on with the next one."""
        step = self._load(session_id, step_id, "PROPOSED")
        step["state"] = "SKIPPED"
        return await self._finish(step, "", tr("修改组「{0}」被跳过，没有应用。", step['title']))

    async def takeover(self, session_id: str, step_id: str) -> dict:
        step = self._load(session_id, step_id, "PROPOSED")
        step["state"] = "TAKEN_OVER"
        return await self._finish(step, "", tr("修改组「{0}」没有应用：开发者要自己修改。下次回答前请重新读取相关文件。", step['title']))

    async def undo(self, session_id: str, step_id: str) -> dict:
        step = self._load(session_id, step_id, "APPLIED")
        if step.get("track") == "batch":
            raise StepError("UNSUPPORTED_OPERATION", tr("批量事务已写入磁盘，不在编辑器的撤销历史中；请用版本控制或再次修改来还原"))
        msg = await self._request("edit.undo", {"group_id": "grp-" + step_id[5:], "undo": step["undo"]})
        if "error" in msg:
            raise StepError(msg["error"].get("data", {}).get("gf_code", "ENGINE_ERROR"), msg["error"].get("message", ""))
        parts = msg["result"]["parts"]
        self.conn.epoch = msg["result"].get("new_epoch", getattr(self.conn, "epoch", None))
        for item in step["items"]:
            if item["status"] != "applied":
                continue
            if item["tool"] in SCENE_TOOLS:   # each scene has its own Undo entry (M4: cross-scene groups)
                part = next((p for p in parts if p["kind"] == "scene" and p["target"] in item.get("targets", [])),
                            next((p for p in parts if p["kind"] == "scene"), None))
            elif item["tool"] in PROJECT_TOOLS:
                part = next((p for p in parts if p["kind"] == "project_setting"), None)
            else:
                part = next((p for p in parts if p["kind"] in ("script", "file") and p["target"] == item["arguments"]["path"]), None)
            if part is None:
                continue
            item["status"] = part["status"]
            if part.get("reason"):
                item["message"] = part["reason"]
        all_undone = all(p["status"] == "undone" for p in parts)
        step["state"] = "UNDONE" if all_undone else "PARTIALLY_UNDONE"
        skipped = "; ".join(tr("{0}：{1}", p['target'], p['reason']) for p in parts if p["status"] == "skipped")
        return await self._finish(step, skipped, tr("修改组「{0}」已撤销", step['title']) + (tr("，部分未撤销：{0}", skipped) if skipped else "") + tr("。"))
