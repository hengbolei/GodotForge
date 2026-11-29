"""Editor side for evaluations: the Mock Editor serving a real Godot project directory.

Scripts and text resources are read from disk; scenes are parsed from the .tscn files (node tree,
instanced scenes, scripts, simple property values); each task sets the editor context (active
scene, current script, captured errors). The project index is sent as index.update, built the
same way as the Rust IndexScanner (path, size, mtime, SHA-256, dependency summary).

The model, the Runtime, the agent loop, the tools' schemas and the protocol are all real; only the
editor process is simulated. The real editor's tool behaviour is covered by the round-trip and
Dock tests."""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))

from support.mock_editor import MockEditor  # noqa: E402

TEXT_EXT = {"gd", "gdshader", "tscn", "tres", "cfg", "json", "md", "txt", "godot"}
_ATTR = re.compile(r'(\w+)="([^"]*)"')
_LITERAL = re.compile(r'["\']\*?(res://[^"\'\n]+)["\']')


def _attrs(line: str) -> dict:
    return dict(_ATTR.findall(line))


_RES_TYPE = {"gd": "Script", "tscn": "PackedScene", "png": "Texture2D", "svg": "Texture2D", "jpg": "Texture2D",
             "webp": "Texture2D", "wav": "AudioStream", "ogg": "AudioStream", "mp3": "AudioStream", "gdshader": "Shader"}


class TscnText:
    """Just enough of the text scene format to apply the scene tools the way the editor would save them."""

    def __init__(self, text: str):
        self.lines = text.split("\n")

    # where things are
    def _node_paths(self) -> list[tuple[int, str]]:
        out = []
        for i, line in enumerate(self.lines):
            if line.startswith("[node"):
                a = _attrs(line)
                parent = a.get("parent")
                out.append((i, "." if parent is None else (a["name"] if parent == "." else f"{parent}/{a['name']}")))
        return out

    def _node(self, path: str) -> int:
        for i, p in self._node_paths():
            if p == path:
                return i
        raise ValueError("NODE_NOT_FOUND", f"no node {path}")

    def _section_end(self, i: int) -> int:
        j = i + 1
        while j < len(self.lines) and not self.lines[j].startswith("["):
            j += 1
        while j > i + 1 and not self.lines[j - 1].strip():
            j -= 1
        return j

    def _first(self, prefix: str) -> int | None:
        return next((i for i, l in enumerate(self.lines) if l.startswith(prefix)), None)

    # values
    def _new_id(self, kind: str) -> str:
        n = 1
        while any(f'id="{kind}_ai{n}"' in l for l in self.lines):
            n += 1
        return f"{kind}_ai{n}"

    def _ext(self, path: str) -> str:
        for l in self.lines:
            if l.startswith("[ext_resource") and _attrs(l).get("path") == path:
                return _attrs(l)["id"]
        rid = self._new_id("ext")
        line = f'[ext_resource type="{_RES_TYPE.get(path.rsplit(".", 1)[-1], "Resource")}" path="{path}" id="{rid}"]'
        last = max((i for i, l in enumerate(self.lines) if l.startswith("[ext_resource")), default=None)
        at = last + 1 if last is not None else 1
        self.lines[at:at] = ([""] if last is None else []) + [line]
        return rid

    def _value(self, v: dict) -> str:
        t = v["type"]
        if t == "Vector2":
            return f"Vector2({float(v['x'])!r}, {float(v['y'])!r})"
        if t == "Color":
            return f"Color({float(v['r'])!r}, {float(v['g'])!r}, {float(v['b'])!r}, {float(v.get('a', 1.0))!r})"
        if t == "int":
            return str(int(v["value"]))
        if t == "float":
            return repr(float(v["value"]))
        if t == "bool":
            return "true" if v["value"] else "false"
        if t == "String":
            return '"' + str(v["value"]).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
        if t == "PackedVector2Array":
            return "PackedVector2Array(" + ", ".join(f"{float(p['x'])!r}, {float(p['y'])!r}" for p in v["items"]) + ")"
        if t == "Resource":   # a new embedded resource (node.set_property, M5)
            sid = self._new_id("sub")
            section = [f'[sub_resource type="{v["class"]}" id="{sid}"]'] + [
                f"{k} = {self._value(pv)}" for k, pv in (v.get("properties") or {}).items()] + [""]
            at = self._first("[node")
            at = at if at is not None else len(self.lines)
            self.lines[at:at] = section
            return f'SubResource("{sid}")'
        raise ValueError("INVALID_ARGUMENT", f"value type {t}")

    def _set(self, node_path: str, prop: str, raw: str) -> None:
        i = self._node(node_path)
        end = self._section_end(i)
        for j in range(i + 1, end):
            if self.lines[j].split(" = ", 1)[0] == prop:
                self.lines[j] = f"{prop} = {raw}"
                return
        self.lines.insert(end, f"{prop} = {raw}")

    # the tools
    def apply(self, tool: str, a: dict) -> str:
        if tool == "node.add":
            parent = a.get("parent_path", ".")
            if parent != ".":
                self._node(parent)
            path = a["name"] if parent == "." else f"{parent}/{a['name']}"
            if any(p == path for _, p in self._node_paths()):
                raise ValueError("INVALID_ARGUMENT", f"{path} already exists")
            at = self._first("[connection")
            block = [f'[node name="{a["name"]}" type="{a["type"]}" parent="{parent}"]', ""]
            if at is None:
                while self.lines and not self.lines[-1].strip():
                    self.lines.pop()
                self.lines += [""] + block
            else:
                self.lines[at:at] = block
        elif tool == "node.set_property":
            self._node(a["node_path"])
            self._set(a["node_path"], a["property"], self._value(a["value"]))
        elif tool == "script.attach":
            self._node(a["node_path"])
            self._set(a["node_path"], "script", f'ExtResource("{self._ext(a["script_path"])}")')
        elif tool == "resource.assign":
            self._node(a["node_path"])
            self._set(a["node_path"], a["property"], f'ExtResource("{self._ext(a["resource_path"])}")')
        elif tool == "signal.connect":
            self._node(a["source_path"])
            self._node(a["target_path"])
            while self.lines and not self.lines[-1].strip():
                self.lines.pop()
            self.lines += ["", f'[connection signal="{a["signal"]}" from="{a["source_path"]}" to="{a["target_path"]}" method="{a["method"]}"]', ""]
        elif tool == "node.reparent":
            old, new_parent = a["node_path"], a["new_parent_path"]
            i = self._node(old)
            if new_parent != ".":
                self._node(new_parent)
            name = old.rsplit("/", 1)[-1]
            new = name if new_parent == "." else f"{new_parent}/{name}"
            for j, p in self._node_paths():
                if p == old:
                    self.lines[j] = re.sub(r'parent="[^"]*"', f'parent="{new_parent}"', self.lines[j])
                elif p.startswith(old + "/"):
                    par = _attrs(self.lines[j])["parent"]
                    self.lines[j] = self.lines[j].replace(f'parent="{par}"', f'parent="{new + par[len(old):]}"')
            for j, l in enumerate(self.lines):
                if l.startswith("[connection"):
                    for key in ("from", "to"):
                        v = _attrs(l).get(key, "")
                        if v == old or v.startswith(old + "/"):
                            l = l.replace(f'{key}="{v}"', f'{key}="{new + v[len(old):]}"')
                    self.lines[j] = l
        else:
            raise ValueError("UNSUPPORTED_OPERATION", tool)
        text = "\n".join(self.lines)
        return text if text.endswith("\n") else text + "\n"


class FixtureEditor(MockEditor):
    def __init__(self, data_dir: Path, instance: str, project_dir: Path):
        super().__init__(data_dir, instance, project_root=str(project_dir).replace("\\", "/"))
        self.project_dir = project_dir
        self.paths: dict[str, Path] = {}
        for p in sorted(project_dir.rglob("*")):
            rel = p.relative_to(project_dir).as_posix()
            if (p.is_file() and not any(part.startswith(".") for part in rel.split("/"))
                    and not rel.endswith((".uid", ".import"))):   # same exclusions as the Rust IndexScanner
                self.paths["res://" + rel] = p
        self.scripts = {k: p.read_text(encoding="utf-8") for k, p in self.paths.items()
                        if k.rsplit(".", 1)[-1] in TEXT_EXT}
        self.active_scene = "res://scenes/main.tscn"
        self.selection: list[str] = []

    # ---- per-task context -------------------------------------------------------------
    def setup(self, ctx: dict) -> None:
        self.active_scene = ctx.get("active_scene", "res://scenes/main.tscn")
        self.selection = list(ctx.get("selection", []))
        self.current_script = ctx.get("current_script")
        self.errors = list(ctx.get("errors", []))
        self.tool_calls.clear()

    def context(self) -> dict:
        return {"epoch": self.epoch, "active_scene": self.active_scene, "selection": self.selection,
                "open_scenes": [self.active_scene], "current_script": self.current_script,
                "recent_errors": self.errors[-5:]}

    # ---- scenes -----------------------------------------------------------------------
    def scene(self, path: str) -> dict[str, dict]:
        text = self.scripts[path]
        ext, subs, nodes, cur = {}, {}, {}, None
        for line in text.splitlines():
            if line.startswith("[ext_resource"):
                a = _attrs(line)
                ext[a["id"]] = (a.get("type", ""), a.get("path", ""))
            elif line.startswith("[sub_resource"):
                a = _attrs(line)
                subs[a["id"]] = a.get("type", "")
            elif line.startswith("[node"):
                a = _attrs(line)
                parent = a.get("parent")
                npath = "." if parent is None else (a["name"] if parent == "." else f"{parent}/{a['name']}")
                node = {"name": a["name"], "type": a.get("type", ""), "script": "", "props": {}}
                inst = re.search(r'instance=ExtResource\("([^"]+)"\)', line)
                if inst:
                    root = self.scene(ext[inst.group(1)][1])["."]
                    node.update(type=root["type"], script=root["script"], props=dict(root["props"]))
                nodes[npath] = cur = node
            elif line.startswith("["):
                cur = None
            elif cur is not None and " = " in line:
                key, raw = line.split(" = ", 1)
                cur["props"][key] = self._value(raw.strip(), ext, subs)
                if key == "script":
                    cur["script"] = cur["props"][key].get("path", "")
        return nodes

    @staticmethod
    def _value(raw: str, ext: dict, subs: dict) -> dict:
        if m := re.fullmatch(r'ExtResource\("([^"]+)"\)', raw):
            t, p = ext.get(m.group(1), ("Resource", ""))
            return {"type": "Object", "class": "GDScript" if t == "Script" else t, "path": p}
        if m := re.fullmatch(r'SubResource\("([^"]+)"\)', raw):
            return {"type": "Object", "class": subs.get(m.group(1), "Resource"), "path": ""}
        if m := re.fullmatch(r"Vector2\(([-\d.]+), ([-\d.]+)\)", raw):
            return {"type": "Vector2", "x": float(m.group(1)), "y": float(m.group(2))}
        if re.fullmatch(r"-?\d+\.\d*", raw):
            return {"type": "float", "value": float(raw)}
        if re.fullmatch(r"-?\d+", raw):
            return {"type": "int", "value": int(raw)}
        if raw in ("true", "false"):
            return {"type": "bool", "value": raw == "true"}
        if raw.startswith('"') and raw.endswith('"'):
            return {"type": "String", "value": raw[1:-1]}
        return {"type": "Variant", "repr": raw}

    def execute(self, tool: str, args: dict) -> dict:
        if tool == "scene.inspect":
            path = args.get("scene_path") or self.active_scene
            return {"scene_path": path, "nodes": [{"path": p, "name": n["name"], "type": n["type"], "owner_ok": True,
                                                   "script": n["script"]} for p, n in self.scene(path).items()]}
        if tool == "node.inspect":
            path = args.get("scene_path") or self.active_scene
            n = self.scene(path)[args["node_path"]]
            return {"node_path": args["node_path"], "type": n["type"],
                    "properties": {k: n["props"].get(k) for k in args["properties"]}}
        return super().execute(tool, args)

    # ---- scene edits (execute-mode evaluation) -------------------------------------------
    def scene_op(self, tool: str, a: dict) -> dict:
        """A scene edit inside a change group: applied to the .tscn text (M10), so the model's next scene.inspect /
        node.inspect sees what it was told was applied - as in the real editor - and the scene is graded with the
        other changed files (L1~L2 load it in the pinned Godot). Recorded in self.scene_ops; answered with the
        diff an editor would report, so the Runtime's proposal / actual comparison holds. Before M10 the edit was
        only recorded: the model saw its node "applied" yet missing, retried and gave up (execute_v2 E02 / E04)."""
        self.scene_ops = getattr(self, "scene_ops", [])
        self.scene_ops.append((tool, a))
        scene = a.get("scene_path") or self.active_scene
        if tool != "scene.create":
            if scene not in self.scripts or not scene.endswith(".tscn"):
                raise ValueError("INVALID_ARGUMENT", f"no scene {scene}")
            self.scripts[scene] = TscnText(self.scripts[scene]).apply(tool, a)
        if tool == "scene.create":
            self.scripts[a["path"]] = f'[gd_scene format=3]\n\n[node name="{a["root_name"]}" type="{a["root_type"]}"]\n'
            fop = {"op": "create", "path": a["path"], "before_sha256": None,
                   "after_sha256": hashlib.sha256(self.scripts[a["path"]].encode()).hexdigest()}
            return {"path": a["path"], "file_ops": [fop],
                    "diff": {"kind": "scene_create", "path": a["path"], "root_type": a["root_type"], "root_name": a["root_name"]}}
        if tool == "node.add":
            parent = a.get("parent_path", ".")
            path = a["name"] if parent == "." else f"{parent}/{a['name']}"
            return {"node_path": path, "undo_label": "AI", "diff": {"kind": "node_add", "scene_path": scene, "node_path": path, "type": a["type"]}}
        if tool == "node.set_property":
            return {"node_path": a["node_path"], "old": None, "new": a["value"], "undo_label": "AI",
                    "diff": {"kind": "property", "scene_path": scene, "node_path": a["node_path"], "property": a["property"],
                             "old": None, "new": a["value"]}}
        if tool == "node.reparent":
            name = a["node_path"].rsplit("/", 1)[-1]
            to = name if a["new_parent_path"] == "." else f"{a['new_parent_path']}/{name}"
            return {"old_path": a["node_path"], "new_path": to, "undo_label": "AI",
                    "diff": {"kind": "node_move", "scene_path": scene, "from_path": a["node_path"], "to_path": to}}
        if tool == "signal.connect":
            return {"undo_label": "AI", "diff": {"kind": "signal_connect", "scene_path": scene,
                                                 **{k: a[k] for k in ("source_path", "signal", "target_path", "method")}}}
        if tool == "script.attach":
            return {"node_path": a["node_path"], "undo_label": "AI",
                    "diff": {"kind": "script_attach", "scene_path": scene, "node_path": a["node_path"], "old_script": "",
                             "new_script": a["script_path"]}}
        new = {"type": "Object", "class": "Resource", "path": a["resource_path"]}   # resource.assign
        return {"node_path": a["node_path"], "property": a["property"], "old": None, "new": new, "undo_label": "AI",
                "diff": {"kind": "property", "scene_path": scene, "node_path": a["node_path"], "property": a["property"],
                         "old": None, "new": new}}

    # ---- index ------------------------------------------------------------------------
    def index_batch(self) -> dict:
        files = []
        for res, p in self.paths.items():
            data = p.read_bytes()
            ext = res.rsplit(".", 1)[-1]
            deps: list[str] = []
            if ext in ("tscn", "tres"):
                deps = sorted({_attrs(l).get("path") for l in data.decode().splitlines()
                               if l.startswith("[ext_resource") and _attrs(l).get("path")})
            elif ext in ("gd", "gdshader", "godot"):
                deps = sorted(set(_LITERAL.findall(data.decode())) - {res})
            files.append({"path": res, "size": len(data), "mtime_ms": int(p.stat().st_mtime * 1000),
                          "sha256": hashlib.sha256(data).hexdigest(), "deps": deps})
        h = hashlib.sha256()
        for f in sorted(files, key=lambda f: f["path"]):
            h.update(f["path"].encode() + b"\0" + f["sha256"].encode() + b"\n")
        return {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": True, "files": files,
                "removed": [], "revision": "rev-" + h.hexdigest()[:16]}
