"""Semantic layer v2 (AGENT.md 7.2, M9 A9-2): the reference graph over the project index, and the semantic diff of a
change group (what it does to scenes, nodes and the top-level declarations of scripts, and which other files it
reaches through references).

The edge kinds are inferred from the file types at both ends; the scanner and index.update are unchanged. Everything
here is read-only and lists no sensitive file (DESIGN 11.2)."""

from __future__ import annotations

import hashlib
import json
import re
from collections import deque

from .policy import paths

SCENE_EXT = (".tscn", ".scn")
SCRIPT_EXT = (".gd", ".cs")
MAX_DEPTH = 5
IMPACT_DEPTH = 3
IMPACT_MAX = 20


def edge_kind(src: str, dst: str) -> str:
    """instance: a scene instancing a scene; script; scene: a non-scene loading a scene; resource: anything else."""
    d = dst.lower()
    if d.endswith(SCRIPT_EXT):
        return "script"
    if d.endswith(SCENE_EXT):
        return "instance" if src.lower().endswith(SCENE_EXT) else "scene"
    return "resource"


class RefGraph:
    """Read access to index_deps as a graph of res:// paths (uid:// resolved)."""

    def __init__(self, index):
        self.conn = index.conn
        self.uids = {u: p for u, p in self.conn.execute("SELECT uid, path FROM index_files WHERE uid IS NOT NULL")}
        self.path_uids: dict[str, list[str]] = {}
        for u, p in self.uids.items():
            self.path_uids.setdefault(p, []).append(u)
        self.known = {r[0] for r in self.conn.execute("SELECT path FROM index_files")}

    def resolve(self, dst: str) -> str:
        return self.uids.get(dst, dst)

    def uses(self, path: str) -> list[tuple[str, bool]]:
        """(dst path, missing) for each reference of path."""
        out = {}
        for (d,) in self.conn.execute("SELECT dst FROM index_deps WHERE src=?", (path,)):
            p = self.resolve(d)
            out[p] = p not in self.known
        return sorted(out.items())

    def used_by(self, path: str) -> list[str]:
        keys = [path] + self.path_uids.get(path, [])
        rows = self.conn.execute(f"SELECT DISTINCT src FROM index_deps WHERE dst IN ({','.join('?' * len(keys))})", keys)
        return sorted(r[0] for r in rows if r[0] != path)

    def walk(self, path: str, direction: str, depth: int) -> list[dict]:
        """Breadth-first, each file once (cycles are fine), nearest first."""
        seen = {path}
        out: list[dict] = []
        q = deque([(path, 0)])
        while q:
            cur, d = q.popleft()
            if d >= depth:
                continue
            if direction == "uses":
                nxt = self.uses(cur)
            else:
                nxt = [(p, False) for p in self.used_by(cur)]
            for p, missing in nxt:
                if p in seen:
                    continue
                seen.add(p)
                src, dst = (cur, p) if direction == "uses" else (p, cur)
                ref = {"path": p, "kind": edge_kind(src, dst), "depth": d + 1}
                if d > 0:
                    ref["via"] = cur
                if direction == "uses":
                    ref["missing"] = missing
                out.append(ref)
                if not missing:
                    q.append((p, d + 1))
        return [r for r in out if not paths.sensitive(r["path"])]


def refs(index, path: str, direction: str = "used_by", depth: int = 1, limit: int = 50) -> dict:
    g = RefGraph(index)
    found = g.walk(path, direction, max(1, min(MAX_DEPTH, depth)))
    return {"path": path, "direction": direction, "exists": path in g.known,
            "total": len(found), "truncated": len(found) > limit, "refs": found[:limit]}


# ---- scripts: top-level declarations ---------------------------------------------------------------------------
_DECL = [
    ("extends", re.compile(r"^extends\s+(.+?)\s*$")),
    ("class_name", re.compile(r"^class_name\s+(\w+)")),
    ("signal", re.compile(r"^signal\s+(\w+)")),
    ("func", re.compile(r"^(?:static\s+)?func\s+(\w+)")),
    ("const", re.compile(r"^const\s+(\w+)")),
    ("enum", re.compile(r"^enum\s+(\w+)")),
    ("class", re.compile(r"^class\s+(\w+)")),
    ("var", re.compile(r"^(?:static\s+)?var\s+(\w+)")),
]
_ANNOT = re.compile(r"^(@\w+(?:\([^)]*\))?\s*)+")
_ANON_ENUM = re.compile(r"^enum\s*\{")


def _strip_comment(line: str) -> str:
    """The line without a trailing # comment (outside "..." and '...' strings), right-stripped."""
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#":
            return line[:i].rstrip()
        i += 1
    return line.rstrip()


def gd_symbols(text: str) -> dict[tuple[str, str], str] | None:
    """{(kind, name): fingerprint} of the top-level declarations; None when a top-level line is not understood.
    The fingerprint covers the declaration and its indented body, without comments and blank lines, so a change
    of comments or spacing only is no change. kind export = a var with an @export annotation; extends and
    class_name use the name "" and their value as the fingerprint."""
    out: dict[tuple[str, str], str] = {}
    cur: tuple[str, str] | None = None
    body: list[str] = []
    pending_export = False
    anon = 0

    def close():
        if cur is not None and cur[0] not in ("extends", "class_name"):
            out[cur] = hashlib.sha1("\n".join(body).encode("utf-8")).hexdigest()[:12]

    for raw in text.splitlines():
        line = _strip_comment(raw.replace("\t", "    "))
        if not line.strip():
            continue
        if line[0] == " " or line[0] in ")]}":
            if cur is not None:
                body.append(line.strip() if line[0] in ")]}" else line)
            continue
        m = _ANNOT.match(line)
        annots = m.group(0) if m else ""
        rest = line[len(annots):].strip()
        if annots and not rest:
            close()
            cur, body = None, []
            pending_export = pending_export or "@export" in annots
            continue
        export = pending_export or "@export" in annots
        pending_export = False
        close()
        cur, body = None, []
        if _ANON_ENUM.match(rest):
            anon += 1
            cur, body = ("enum", f"<{anon}>"), [rest]
            continue
        for kind, rx in _DECL:
            dm = rx.match(rest)
            if dm:
                name = dm.group(1)
                if kind in ("extends", "class_name"):
                    out[(kind, "")] = name
                    cur = (kind, "")
                else:
                    if kind == "var" and export:
                        kind = "export"
                    cur, body = (kind, name), [annots.strip() + " " + rest if annots else rest]
                break
        else:
            if annots.strip() in ("@tool",) or rest.startswith("@"):
                continue
            return None
    close()
    return out


def script_changes(before: str | None, after: str) -> dict:
    """{"symbols": [...]} or {"unparsed": True}. A new script lists its declarations as added."""
    a = gd_symbols(after)
    b = {} if before is None else gd_symbols(before)
    if a is None or b is None:
        return {"unparsed": True, "symbols": []}
    order = {"extends": 0, "class_name": 1, "signal": 2, "export": 3, "const": 4, "enum": 5, "var": 6, "func": 7, "class": 8}
    syms = []
    for key in sorted(set(a) | set(b), key=lambda k: (order.get(k[0], 9), k[1])):
        kind, name = key
        if kind in ("extends", "class_name"):
            if a.get(key) == b.get(key):
                continue
            change = "added" if key not in b else "removed" if key not in a else "changed"
            syms.append({"kind": kind, "name": str(a.get(key) or b.get(key)), "change": change})
            continue
        if name.startswith("<"):
            name = ""
        if key not in b:
            syms.append({"kind": kind, "name": name, "change": "added"})
        elif key not in a:
            syms.append({"kind": kind, "name": name, "change": "removed"})
        elif a[key] != b[key]:
            syms.append({"kind": kind, "name": name, "change": "changed"})
    return {"symbols": syms[:100]}


# ---- the change group ------------------------------------------------------------------------------------------
def _short(v) -> str:
    if isinstance(v, dict):
        if v.get("path"):
            return str(v["path"])
        if "value" in v:
            v = v["value"]
        elif v.get("class"):
            return f"{v['class']}"
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 80 else s[:79] + "…"


def scene_changes(items: list[dict]) -> list[dict]:
    scenes: dict[str, dict] = {}

    def node(scene: str, path: str) -> list:
        s = scenes.setdefault(scene, {"path": scene, "new": False, "nodes": {}})
        return s["nodes"].setdefault(path or ".", [])

    for it in items:
        d = it.get("proposed") or {}
        k = d.get("kind")
        if k == "scene_create":
            scenes.setdefault(d["path"], {"path": d["path"], "new": True, "nodes": {}})["new"] = True
            node(d["path"], ".").append({"what": "added", "type": d["root_type"]})
        elif k == "node_add":
            node(d["scene_path"], d["node_path"]).append({"what": "added", "type": d["type"]})
        elif k == "node_move":
            node(d["scene_path"], d["from_path"]).append({"what": "moved", "to": d["to_path"]})
        elif k == "property":
            node(d["scene_path"], d["node_path"]).append({"what": "property", "property": d["property"], "value": _short(d["new"])})
        elif k == "signal_connect":
            node(d["scene_path"], d["source_path"]).append({"what": "signal", "signal": d["signal"],
                                                            "target": d["target_path"], "method": d["method"]})
        elif k == "script_attach":
            node(d["scene_path"], d["node_path"]).append({"what": "script", "script": d["new_script"]})
    out = []
    for s in list(scenes.values())[:20]:
        nodes = [{"node_path": p, "changes": ch[:20]} for p, ch in list(s["nodes"].items())[:50]]
        out.append({"path": s["path"], "new": s["new"], "nodes": nodes})
    return out


def impact(index, changed: set[str]) -> tuple[list[dict], int]:
    """Files outside the group that reference a changed file, up to IMPACT_DEPTH steps away."""
    if index is None or index.stored_revision() is None:
        return [], 0
    g = RefGraph(index)
    best: dict[str, dict] = {}
    for path in sorted(changed):
        for r in g.walk(path, "used_by", IMPACT_DEPTH):
            if r["path"] in changed:
                continue
            ref = {"path": r["path"], "kind": r["kind"], "via": r.get("via", path), "depth": r["depth"]}
            if r["path"] not in best or ref["depth"] < best[r["path"]]["depth"]:
                best[r["path"]] = ref
    found = sorted(best.values(), key=lambda r: (r["depth"], r["path"]))
    return [{k: r[k] for k in ("path", "kind", "via")} for r in found[:IMPACT_MAX]], len(found)


def group_diff(items: list[dict], original: dict[str, str], virtual: dict[str, str], index) -> dict:
    """The semantic diff of a change group (step.proposed semantic)."""
    scripts = []
    for path in sorted({i["arguments"]["path"] for i in items if i["tool"] in ("script.edit", "script.create")}):
        if not path.endswith(".gd") or path not in virtual:
            continue
        before = original.get(path)
        scripts.append({"path": path, "new": before is None, **script_changes(before, virtual[path])})
    changed = {t for i in items for t in i.get("targets", []) if t}
    found, total = impact(index, changed)
    return {"scenes": scene_changes(items), "scripts": scripts[:20], "impact": found, "impact_total": total}
