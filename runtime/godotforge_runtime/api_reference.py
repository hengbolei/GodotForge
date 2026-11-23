"""Engine API reference and the write check (docs/design/AGENT.md 7.1; ROADMAP A9-4).

The Godot knowledge "what exists, with which signature" comes from the developer's own engine, not the model's
memory:

reference  `godot --doctool` dumps every class of the engine (classes, inheritance, methods with their
           parameters, properties, signals, constants, enums). Built once per engine binary into
           <data dir>/api_reference/<binary sha>.sqlite (about two seconds), with a full-text table over the names.
           The engine binary carries signatures only; the descriptions come from Godot's official class reference
           (doc/classes, modules/*/doc_classes of the engine's tag), shipped as godot_docs/godot-docs-<tag>.zip
           (dist/cache in the repository; scripts/pack_godot_docs.py). --doctool merges into those files, so the
           signatures are always the running engine's and the texts the official ones. Without the zip:
           signatures only (lookup says so).
lookup     `api.lookup`: a class, Class.member, a global function, or English keywords; a miss names the
           closest names and, for Godot 3 names, what the engine's own 3->4 converter makes of them.
check      the write check on script.edit / script.create: the engine's own 3->4 converter
           (`--validate-conversion-3to4`, run on a throw-away project holding only the new text - no project
           code) plus `KnownClass.member` references whose member does not exist. Warnings only.

Read-only and offline: nothing here sends anything anywhere. No vector store (ADR-011). Every engine run goes
through validation.run_process (fixed executable, no shell, a Job Object on Windows, timeouts).
GODOTFORGE_API_CHECK=off turns the write check off.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from . import logs
from .config import data_dir

SCHEMA_VERSION = 3
BUILD_TIMEOUT_S = 120.0
CHECK_TIMEOUT_S = 30.0
MAX_TEXT = 2400            # brief answers: about 800 tokens
MAX_CHECK_CHARS = 200_000
GLOBAL_CLASSES = ("@GlobalScope", "@GDScript")
STOPWORDS = {"a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "is", "are", "be", "with", "by", "at", "it",
             "how", "do", "does", "i", "my", "can", "what", "which", "that", "this", "from", "into", "before", "after",
             "through", "make", "use", "using", "get", "set", "when", "way"}
MEMBER_KINDS = ("method", "member", "signal", "constant", "annotation", "constructor", "operator", "theme_item")
_lock = threading.Lock()
_open: dict[str, "Reference"] = {}
_check_cache: dict[str, list[dict]] = {}


def enabled() -> bool:
    """GODOTFORGE_API_REFERENCE=off turns the whole feature off - no api.lookup, no prompt rule, no write check -
    to measure what it changes (benchmarks; AGENT.md 7.1.5)."""
    return os.environ.get("GODOTFORGE_API_REFERENCE", "").lower() not in ("off", "0", "false")


def _godot() -> Path | None:
    from .validation import godot_binary
    return godot_binary()


def _run(args: list[str], cwd: str | None, timeout: float):
    from .validation import run_process
    return run_process(args, cwd, timeout)


def _sha(p: Path) -> str:
    from .validation import binary_sha256
    return binary_sha256(p)


# ---- building ------------------------------------------------------------------------------------------
def _numeric(version: str) -> str:
    """"4.7.2-stable (official)" and "4.7.2.stable.official.ed1daf0bf" are the same engine: compare 4.7.2."""
    m = re.match(r"\s*(\d+\.\d+(?:\.\d+)?)", version)
    return m.group(1) if m else version.strip()


def docs_zip(version: str = "") -> Path | None:
    """The official class reference for this engine: GODOTFORGE_GODOT_DOCS, else the release's godot_docs/, else the
    repository's dist/cache. A zip named for the same version wins; any other one still gives descriptions
    (--doctool keeps the texts of what still exists)."""
    env = os.environ.get("GODOTFORGE_GODOT_DOCS")
    if env:
        return Path(env) if Path(env).is_file() else None
    from .config import resource_path
    found: list[Path] = []
    for d in (resource_path("godot_docs"), Path(__file__).resolve().parents[2] / "dist" / "cache"):
        if d.is_dir():
            found += sorted(d.glob("godot-docs-*.zip"))
    if not found:
        return None
    want = _numeric(version)
    same = [z for z in found if _numeric(z.name.removeprefix("godot-docs-")) == want]
    return (same or found)[-1]


_BB_REF = re.compile(r"\[(?:method|member|signal|constant|enum|annotation|theme_item|param|operator|constructor) ([^\]]+)\]")


def clean(text: str) -> str:
    """Godot's class-reference markup to plain text for the model: [method x] -> x, [code]x[/code] -> `x`,
    the GDScript part of code blocks (C# dropped), links to their text."""
    if not text:
        return ""
    t = re.sub(r"\[csharp\].*?\[/csharp\]", "", text, flags=re.S)
    t = re.sub(r"\[/?(?:codeblocks|gdscript)\]", "", t)
    t = re.sub(r"\[codeblock[^\]]*\]\n?(.*?)\[/codeblock\]", lambda m: "\n" + m.group(1).rstrip() + "\n", t, flags=re.S)
    t = re.sub(r"\[code\](.*?)\[/code\]", r"`\1`", t, flags=re.S)
    t = _BB_REF.sub(lambda m: m.group(1), t)
    t = re.sub(r"\[url=[^\]]*\](.*?)\[/url\]", r"\1", t, flags=re.S)
    t = re.sub(r"\[/?(?:b|i|u|s|kbd|center|font[^\]]*|color[^\]]*)\]", "", t)
    t = t.replace("[br]", "\n").replace("[lb]", "[").replace("[rb]", "]")
    t = re.sub(r"\[([A-Z@][A-Za-z0-9_]*)\]", r"\1", t)          # [ClassName]
    lines = [ln.strip() for ln in t.replace("\t", "    ").splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def first_para(text: str) -> str:
    return text.split("\n")[0].strip() if text else ""


def _tokens(name: str) -> str:
    """CharacterBody2D -> "character body 2d characterbody2d"; one_way_collision -> "one way collision ..."."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_|(?<=[A-Za-z])(?=[0-9]+[A-Z]?$)", " ", name.lstrip("@"))
    return f"{spaced.lower()} {name.lower().lstrip('@')}"


def _signature(kind: str, el: ET.Element, cls: str) -> tuple[str, str]:
    """(signature, type) of a member element."""
    name = el.get("name", "")
    if kind in ("method", "constructor", "operator", "annotation", "signal"):
        params = []
        for p in sorted(el.findall("param"), key=lambda p: int(p.get("index", "0"))):
            s = f"{p.get('name')}: {p.get('type', 'Variant')}"
            if p.get("enum"):
                s = f"{p.get('name')}: {p.get('enum')}"
            if p.get("default") is not None:
                s += f" = {p.get('default')}"
            params.append(s)
        quals = el.get("qualifiers", "")
        if "vararg" in quals:
            params.append("...")
        ret = el.find("return")
        rtype = (ret.get("enum") or ret.get("type", "void")) if ret is not None else "void"
        prefix = {"signal": "signal ", "annotation": "", "operator": ""}.get(kind, "static " if "static" in quals else "")
        sig = f"{prefix}{name}({', '.join(params)})" + ("" if kind == "signal" else f" -> {rtype}")
        if "const" in quals:
            sig += " const"
        return sig, rtype
    if kind == "member":
        t = el.get("enum") or el.get("type", "Variant")
        sig = f"{name}: {t}" + (f" = {el.get('default')}" if el.get("default") is not None else "")
        return sig, t
    if kind == "constant":
        enum = el.get("enum")
        return f"{name} = {el.get('value', '')}" + (f"  ({enum})" if enum else ""), enum or "int"
    if kind == "theme_item":
        return f"theme {el.get('data_type', '')} {name}: {el.get('type', '')}", el.get("type", "")
    return name, ""


def _parse_dump(root: Path) -> tuple[list[tuple], list[tuple]]:
    classes, members = [], []
    for f in sorted(root.rglob("*.xml")):
        try:
            c = ET.parse(f).getroot()
        except ET.ParseError:
            continue
        if c.tag != "class":
            continue
        cname = c.get("name", "")
        brief = clean(c.findtext("brief_description") or "")
        classes.append((cname, c.get("inherits") or "", c.get("api_type") or "", brief, clean(c.findtext("description") or ""),
                        clean(c.get("deprecated") or "")))
        for group, kind in (("methods", "method"), ("members", "member"), ("signals", "signal"), ("constants", "constant"),
                            ("annotations", "annotation"), ("constructors", "constructor"), ("operators", "operator"),
                            ("theme_items", "theme_item")):
            g = c.find(group)
            if g is None:
                continue
            for el in g:
                sig, typ = _signature(kind, el, cname)
                desc = clean(el.findtext("description") or el.text or "")
                members.append((cname, kind, el.get("name", ""), sig, typ, el.get("enum") or "", desc,
                                clean(el.get("deprecated") or "")))
    return classes, members


def _engine_version(godot: Path) -> str:
    v = _run([str(godot), "--version"], None, 30.0)
    return (v.output.strip().splitlines() or [""])[-1].strip()


def _wanted_doc(name: str) -> bool:
    """Only the class reference out of the docs zip: doc/classes/*.xml, modules/*/doc_classes/*.xml."""
    parts = name.split("/")
    return (name.endswith(".xml") and ".." not in parts and not name.startswith("/")
            and ((len(parts) == 3 and parts[:2] == ["doc", "classes"])
                 or (len(parts) == 4 and parts[0] == "modules" and parts[2] == "doc_classes")))


def build(godot: Path, out: Path, docs: Path | None = None) -> dict:
    """Dump the engine's API with --doctool (merged into the official class reference when there is one) and write
    the SQLite reference to `out` (atomically)."""
    import zipfile
    t0 = time.monotonic()
    version = _engine_version(godot)
    # cleanup errors ignored: a build still running when the process exits must not end in a traceback
    with tempfile.TemporaryDirectory(prefix="gf_doctool_", ignore_cleanup_errors=True) as tmp:
        if docs is not None:
            with zipfile.ZipFile(docs) as z:
                for n in z.namelist():
                    if _wanted_doc(n):
                        z.extract(n, tmp)
        r = _run([str(godot), "--headless", "--doctool", tmp], tmp, BUILD_TIMEOUT_S)
        if r.exit_code != 0 or not any(Path(tmp).rglob("*.xml")):
            raise RuntimeError(f"--doctool failed (exit {r.exit_code}): {r.output[-400:]}")
        classes, members = _parse_dump(Path(tmp))
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_suffix(".part")
    part.unlink(missing_ok=True)
    db = sqlite3.connect(part)
    with db:
        db.executescript("""
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE classes (name TEXT PRIMARY KEY, inherits TEXT, api_type TEXT, brief TEXT, description TEXT,
                                  deprecated TEXT);
            CREATE TABLE members (class TEXT, kind TEXT, name TEXT, signature TEXT, type TEXT, enum TEXT,
                                  description TEXT, deprecated TEXT);
            CREATE INDEX members_name ON members(name);
            CREATE INDEX members_class ON members(class);
            CREATE VIRTUAL TABLE search USING fts5(tokens, body, class UNINDEXED, name UNINDEXED, kind UNINDEXED,
                                                   tokenize = 'porter unicode61');
        """)
        db.executemany("INSERT INTO classes VALUES (?,?,?,?,?,?)", classes)
        db.executemany("INSERT INTO members VALUES (?,?,?,?,?,?,?,?)", members)
        # names (weighted) and the first paragraph of the text: "jump through platforms" finds one_way_collision
        db.executemany("INSERT INTO search VALUES (?,?,?,?,?)",
                       [(_tokens(c[0]), f"{c[3]} {first_para(c[4])}", c[0], "", "class") for c in classes])
        db.executemany("INSERT INTO search VALUES (?,?,?,?,?)",
                       [(f"{_tokens(m[2])} {_tokens(m[0])}", first_para(m[6]), m[0], m[2], m[1])
                        for m in members if m[1] != "operator"])
        has_desc = any(c[3] or c[4] for c in classes)
        db.executemany("INSERT INTO meta VALUES (?,?)", [
            ("schema", str(SCHEMA_VERSION)), ("engine_version", version), ("binary_sha256", _sha(godot)),
            ("built_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())), ("descriptions", "1" if has_desc else "0"),
            ("classes", str(len(classes))), ("members", str(len(members))),
            ("docs", docs.name if docs is not None else "")])
    db.close()
    os.replace(part, out)
    info = {"engine_version": version, "classes": len(classes), "members": len(members),
            "docs": docs.name if docs is not None else None, "seconds": round(time.monotonic() - t0, 2)}
    logs.get().info("api reference built: %s", info)
    return info


# ---- reading -------------------------------------------------------------------------------------------
class Reference:
    def __init__(self, path: Path):
        self.path = path
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.meta = dict(self.db.execute("SELECT key, value FROM meta").fetchall())
        self._q = threading.Lock()

    @property
    def version(self) -> str:
        return self.meta.get("engine_version", "")

    def q(self, sql: str, args=()) -> list[tuple]:
        with self._q:
            return self.db.execute(sql, args).fetchall()

    def cls(self, name: str) -> tuple | None:
        r = self.q("SELECT name, inherits, api_type, brief, description, deprecated FROM classes WHERE name=?", (name,))
        return r[0] if r else None

    def chain(self, name: str) -> list[str]:
        out = []
        while name and name not in out:
            out.append(name)
            c = self.cls(name)
            name = c[1] if c else ""
        return out

    def member(self, cls: str, name: str) -> tuple | None:
        """(class it is defined in, kind, name, signature, description, deprecated), walking the inheritance."""
        for c in self.chain(cls):
            r = self.q("SELECT class, kind, name, signature, description, deprecated FROM members WHERE class=? AND name=? "
                       "ORDER BY CASE kind WHEN 'method' THEN 0 WHEN 'member' THEN 1 ELSE 2 END", (c, name))
            if r:
                return r[0]
        enum = self.q("SELECT class, 'enum', enum, '', '', '' FROM members WHERE class IN (%s) AND enum=? LIMIT 1"
                      % ",".join("?" * len(self.chain(cls))), (*self.chain(cls), f"{cls}.{name}"))
        return enum[0] if enum else None

    def member_names(self, cls: str) -> list[str]:
        names: list[str] = []
        for c in self.chain(cls):
            names += [r[0] for r in self.q("SELECT name FROM members WHERE class=?", (c,))]
        return names

    def search(self, words: str, limit: int = 8) -> list[tuple]:
        """Every word first; when nothing has them all, any of them, best ranked first. English, stemmed (porter);
        names weigh ten times the text."""
        terms = [w for w in re.findall(r"[A-Za-z0-9]+", words.lower()) if w and w not in STOPWORDS]
        if not terms:
            return []
        sql = "SELECT class, name, kind FROM search WHERE search MATCH ? ORDER BY bm25(search, 10.0, 1.0) LIMIT ?"
        try:
            hits = self.q(sql, (" ".join(f'"{t}"*' for t in terms), limit))
            if not hits and len(terms) > 1:
                hits = self.q(sql, (" OR ".join(f'"{t}"*' for t in terms), limit))
            return hits
        except sqlite3.OperationalError:
            return []


_versions: dict[str, str] = {}


def _engine_version_cached(godot: Path) -> str:
    k = _sha(godot)
    if k not in _versions:
        _versions[k] = _engine_version(godot)
    return _versions[k]


def reference(build_if_missing: bool = True) -> Reference | None:
    """The reference for the developer's engine binary, built on first use; None when there is no engine."""
    godot = _godot()
    if godot is None:
        return None
    docs = docs_zip(_engine_version_cached(godot))
    key = _sha(godot)[:16] + "-" + (hashlib.sha256(docs.read_bytes()).hexdigest()[:8] if docs is not None else "nodocs")
    with _lock:
        if key in _open:
            return _open[key]
        path = data_dir() / "api_reference" / f"{key}.sqlite"
        ok = False
        if path.is_file():
            try:
                ok = Reference(path).meta.get("schema") == str(SCHEMA_VERSION)
            except sqlite3.Error:
                ok = False
        if not ok:
            if not build_if_missing:
                return None
            try:
                build(godot, path, docs)
            except (RuntimeError, OSError, sqlite3.Error) as e:
                logs.get().warning("api reference: could not build (%s)", e)
                return None
        _open[key] = Reference(path)
        return _open[key]


def warm_up() -> None:
    """Build the reference ahead of the first lookup (about 9 s with the docs), in a background thread when the
    editor connects. GODOTFORGE_API_WARMUP=0 skips it (tests)."""
    if os.environ.get("GODOTFORGE_API_WARMUP", "") == "0":
        return
    threading.Thread(target=lambda: reference(), name="api-reference-warm-up", daemon=True).start()


def editor_version(reported: str = "") -> str:
    """The developer's Godot version: what the editor reported in session.hello, else GODOTFORGE_GODOT_VERSION."""
    return reported or os.environ.get("GODOTFORGE_GODOT_VERSION", "")


# ---- api.lookup ----------------------------------------------------------------------------------------
def _clip(lines: list[str], limit: int) -> str:
    out, n = [], 0
    for ln in lines:
        if n + len(ln) + 1 > limit:
            out.append("…（更多内容用 detail: \"full\" 查看）")
            break
        out.append(ln)
        n += len(ln) + 1
    return "\n".join(out)


def _class_text(ref: Reference, name: str, full: bool) -> list[str]:
    c = ref.cls(name)
    chain = ref.chain(name)
    lines = [f"class {name}" + (f"  继承：{' → '.join(chain[1:])}" if len(chain) > 1 else "")]
    if c and c[5]:
        lines.append(f"已弃用：{c[5]}")
    if c and c[3]:
        lines.append(c[3])
    if c and c[4]:
        lines.append(c[4] if full else first_para(c[4]))
    for kind, title in (("method", "方法"), ("member", "属性"), ("signal", "信号"), ("constant", "常量")):
        rows = ref.q("SELECT signature FROM members WHERE class=? AND kind=? ORDER BY name", (name, kind))
        if rows:
            lines.append(f"{title}（本类定义 {len(rows)} 个）：")
            lines += [f"  {r[0]}" for r in rows]
    if len(chain) > 1:
        lines.append(f"继承来的成员：查询“{chain[1]}”或“{name}.成员名”。")
    return lines


def lookup(query: str, detail: str = "brief", editor: str = "") -> dict:
    query = query.strip()
    ref = reference()
    if ref is None:
        return {"found": False, "engine_version": "", "text": "引擎 API 参考不可用：找不到 Godot 可执行文件或无法生成参考。", "suggestions": []}
    full = detail == "full"
    limit = 20000 if full else MAX_TEXT
    head: list[str] = []
    ev = editor_version(editor)
    if ev and ref.version and _numeric(ev) != _numeric(ref.version):
        head.append(f"注意：参考来自 Godot {ref.version}，编辑器是 {ev}。")
    if ref.meta.get("descriptions") == "0":
        note = "（参考只含签名：Godot 可执行文件不带说明文字）"
    else:
        note = ""

    def done(found: bool, lines: list[str], suggestions: list[str] | None = None) -> dict:
        text = _clip(head + lines + ([note] if note and found else []), limit)
        return {"found": found, "engine_version": ref.version, "text": text, "suggestions": (suggestions or [])[:8]}

    m = re.fullmatch(r"([@A-Za-z_][A-Za-z0-9_]*)\s*[.:]\s*([A-Za-z_][A-Za-z0-9_]*)\s*(\(\))?", query)
    if m:
        cname, mname = m.group(1), m.group(2)
        if ref.cls(cname) is None:
            return done(False, [f"Godot {ref.version} 中没有类 {cname}。"] + _converter_hint(cname), _close_classes(ref, cname))
        hit = ref.member(cname, mname)
        if hit is None:
            close = difflib.get_close_matches(mname, ref.member_names(cname), n=6, cutoff=0.6)
            return done(False, [f"{cname}（含父类）中没有 {mname}。"] + _converter_hint(mname, member=True),
                        [f"{cname}.{c}" for c in close])
        defined, kind, name, sig, desc, dep = hit
        lines = [f"{defined}.{sig}" if kind != "enum" else f"enum {name}（{defined}）"]
        if defined != cname:
            lines.append(f"（{cname} 继承自 {defined}）")
        if dep:
            lines.append(f"已弃用：{dep}")
        if desc:
            lines.append(desc if full else desc.split("\n")[0])
        return done(True, lines)

    if re.fullmatch(r"[@A-Za-z_][A-Za-z0-9_]*", query):
        if ref.cls(query) is not None:
            return done(True, _class_text(ref, query, full))
        rows = ref.q("SELECT class, signature, description, deprecated FROM members WHERE name=? AND class IN (?,?)",
                     (query, *GLOBAL_CLASSES))
        if rows:
            out = []
            for cls_, sig, desc, dep in rows:
                out.append(f"{sig}    （全局函数，{cls_}）")
                if dep:
                    out.append(f"已弃用：{dep}")
                if desc:
                    out.append(desc if full else first_para(desc))
            return done(True, out)
        owners = ref.q("SELECT DISTINCT class, kind FROM members WHERE name=? LIMIT 12", (query,))
        if owners:
            return done(True, [f"{query} 是这些类的成员：" + "、".join(f"{c}（{k}）" for c, k in owners),
                               f"用“类名.{query}”查看签名。"])
        hits = ref.search(query)
        if not hits:
            return done(False, [f"Godot {ref.version} 中没有名为 {query} 的类、全局函数或成员。"] + _converter_hint(query),
                        _close_classes(ref, query))
        return done(True, ["相关的条目："] + [_hit_line(ref, h) for h in hits])

    hits = ref.search(query)
    if not hits:
        return done(False, [f"没有找到与“{query}”相关的条目。只支持英文检索：试试类名、成员名或说明中的英文单词。"])
    return done(True, ["相关的条目（按名称与说明检索）："] + [_hit_line(ref, h) for h in hits])


# ---- classes the reference does not know: the editor's answer (classdb.describe, protocol 2.14) -----------
_QUERY_CLASS = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(?:\s*[.:]\s*([A-Za-z_][A-Za-z0-9_]*))?\s*(?:\(\))?")


def class_of_query(query: str) -> tuple[str, str] | None:
    """(class, member or "") when the query names a class the reference does not have; else None."""
    m = _QUERY_CLASS.fullmatch(query.strip())
    if not m:
        return None
    ref = reference(build_if_missing=False)
    if ref is not None and ref.cls(m.group(1)) is not None:
        return None
    return m.group(1), m.group(2) or ""


def from_editor(described: dict, member: str, full: bool, version: str = "") -> dict | None:
    """api.lookup result from the editor's classdb.describe; None when the editor does not know the class either."""
    kind = described.get("kind")
    name = str(described.get("name", ""))
    if kind == "script_class":
        text = (f"{name} 是工程中的脚本类（class_name）：{described.get('script_path', '')}，继承 {described.get('inherits', '')}。"
                "它不在引擎参考中；用 script.read 查看它的成员。")
        return {"found": True, "engine_version": version, "text": text, "suggestions": []}
    if kind != "engine_class":
        return None
    origin = {"extension": "GDExtension", "editor_extension": "GDExtension（编辑器）", "editor": "编辑器"}.get(
        str(described.get("api_type", "")), "编辑器中注册的类")
    head = f"class {name}  继承：{described.get('inherits', '')}（来自{origin}，不在官方参考中；只有签名）"
    groups = (("methods", "方法"), ("properties", "属性"), ("signals", "信号"), ("constants", "常量"))
    if member:
        for key, _ in groups:
            for s in described.get(key, []):
                bare = s.removeprefix("static ").removeprefix("signal ")
                if re.match(rf"{re.escape(member)}\b", bare):
                    return {"found": True, "engine_version": version, "text": f"{name}.{s}\n{head}", "suggestions": []}
        names = [re.split(r"[(:= ]", s.removeprefix("static ").removeprefix("signal "))[0]
                 for key, _ in groups for s in described.get(key, [])]
        close = difflib.get_close_matches(member, names, n=6, cutoff=0.6)
        return {"found": False, "engine_version": version, "suggestions": [f"{name}.{c}" for c in close],
                "text": f"{name} 本类中没有 {member}（继承来的成员查询“{described.get('inherits', '')}.{member}”）。\n{head}"}
    lines = [head]
    for key, title in groups:
        items = described.get(key, [])
        if items:
            lines.append(f"{title}（本类定义 {len(items)} 个）：")
            lines += [f"  {s}" for s in items]
    if described.get("truncated"):
        lines.append("（列表已截断）")
    return {"found": True, "engine_version": version, "text": _clip(lines, 20000 if full else MAX_TEXT), "suggestions": []}


def _hit_line(ref: Reference, h: tuple) -> str:
    cls, name, kind = h
    if kind == "class":
        c = ref.cls(cls)
        return f"  class {cls}" + (f"（继承 {c[1]}）" if c and c[1] else "") + (f" — {_short(c[3])}" if c and c[3] else "")
    row = ref.q("SELECT signature, description FROM members WHERE class=? AND name=? AND kind=? LIMIT 1", (cls, name, kind))
    sig, desc = (row[0][0], row[0][1]) if row else (name, "")
    return f"  {cls}.{sig}" + (f" — {_short(first_para(desc))}" if desc else "")


def _short(text: str, n: int = 110) -> str:
    text = " ".join(text.split())
    cut = text.find(". ")
    if 0 < cut < n:
        return text[:cut + 1]
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _close_classes(ref: Reference, name: str) -> list[str]:
    names = [r[0] for r in ref.q("SELECT name FROM classes")]
    return difflib.get_close_matches(name, names, n=6, cutoff=0.6)


def _converter_hint(name: str, member: bool = False) -> list[str]:
    """What the engine's own 3->4 converter makes of a Godot 3 name ("" when it does not know it)."""
    code = f"func _f():\n\tvar _o\n\t_o.{name}()\n" if member else f"extends {name}\n"
    for w in check_code(code, use_reference=False):
        if w.get("suggestion"):
            return [f"这是 Godot 3 的写法；Godot 4 中：{w['suggestion']}"]
    return []


# ---- write check ---------------------------------------------------------------------------------------
_RENAME = re.compile(r'^\s*Line\s*\((\d+)\),\s*(.+?)\s*->\s*(.+?)\s+-\s+LINE\s+"""\s?(.*?)\s?"""\s*$')
_FULL = re.compile(r'^\s*Line\s*\(\d+\)\s*-\s*FULL LINES\s*-\s*"""\s?(.*?)\s?"""\s*=====>\s*"""\s?(.*?)\s?"""\s*$')
_STATIC_REF = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")


def _strip_strings_and_comments(line: str) -> str:
    line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', line)
    return line.split("#", 1)[0]


def check_code(text: str, use_reference: bool = True, force: bool = False) -> list[dict]:
    """Warnings for new GDScript text: Godot 3 habits (the engine's converter) and KnownClass.member references
    that do not exist. [] when the check is off or the engine is unavailable. Never raises.
    force: check even with the feature switched off (the benchmark grades both sides the same way)."""
    if not text.strip():
        return []
    if not force and (not enabled() or os.environ.get("GODOTFORGE_API_CHECK", "").lower() in ("off", "0", "false")):
        return []
    text = text[:MAX_CHECK_CHARS]
    key = hashlib.sha256((("r" if use_reference else "n") + text).encode("utf-8")).hexdigest()
    if key in _check_cache:
        return _check_cache[key]
    warnings = _converter_warnings(text)
    if use_reference:
        warnings += _reference_warnings(text)
    warnings.sort(key=lambda w: w["line"])
    if len(_check_cache) > 512:
        _check_cache.clear()
    _check_cache[key] = warnings
    return warnings


def _converter_warnings(text: str) -> list[dict]:
    godot = _godot()
    if godot is None:
        return []
    lines = text.splitlines()
    tmp = tempfile.mkdtemp(prefix="gf_api_check_")
    try:
        Path(tmp, "project.godot").write_text('config_version=4\n\n[application]\n\nconfig/name="check"\n', encoding="utf-8")
        Path(tmp, "check.gd").write_text(text, encoding="utf-8")
        r = _run([str(godot), "--headless", "--path", tmp, "--validate-conversion-3to4"], tmp, CHECK_TIMEOUT_S)
    except OSError as e:
        logs.get().warning("api check: converter not run (%s)", e)
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out: list[dict] = []
    for raw in r.output.splitlines():
        m = _RENAME.match(raw)
        if m:
            n, old, new = int(m.group(1)), m.group(2).strip(), m.group(3).strip()
            if old == new:
                continue
            out.append({"line": n, "found": old, "suggestion": f"{old} → {new}", "source": "godot_3to4"})
            continue
        m = _FULL.match(raw)
        if m:
            old, new = m.group(1).strip(), m.group(2).strip()
            n = next((i + 1 for i, ln in enumerate(lines) if ln.strip() == old), 0)
            if old.startswith(".") and n > 1 and lines[n - 2].rstrip().endswith("\\"):
                # a method chain continued with "\" (".set_trans(...)" on its own line) is Godot 4; the converter
                # reads a leading "." as Godot 3's parent call and suggests super. (M8 DeepSeek API eval, A04)
                continue
            out.append({"line": n, "found": old, "suggestion": new.replace("\t", "; "), "source": "godot_3to4"})
    return out


def _reference_warnings(text: str) -> list[dict]:
    ref = reference()
    if ref is None:
        return []
    out = []
    for i, raw in enumerate(text.splitlines(), 1):
        line = _strip_strings_and_comments(raw)
        ext = re.match(r"\s*extends\s+([A-Z][A-Za-z0-9_]*)", line)
        if ext:
            c = ref.cls(ext.group(1))
            if c is not None and c[5]:
                out.append({"line": i, "found": ext.group(1), "suggestion": f"{ext.group(1)} 已弃用：{c[5]}",
                            "source": "reference"})
        for m in _STATIC_REF.finditer(line):
            cls, name = m.group(1), m.group(2)
            if ref.cls(cls) is None or name == "new":   # ClassName.new(): the constructor, not a listed member
                continue
            hit = ref.member(cls, name)
            if hit is not None:
                if hit[5]:
                    out.append({"line": i, "found": f"{cls}.{name}", "suggestion": f"{cls}.{name} 已弃用：{hit[5]}",
                                "source": "reference"})
                continue
            close = difflib.get_close_matches(name, ref.member_names(cls), n=3, cutoff=0.68)
            out.append({"line": i, "found": f"{cls}.{name}",
                        "suggestion": f"{cls} 没有 {name}" + (f"，是不是 {'、'.join(close)}？" if close else ""),
                        "source": "reference"})
    return out
