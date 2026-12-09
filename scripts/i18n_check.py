"""The English interface stays complete (M10).

The plugin's Chinese text is the key of its translation: UI.t("中文") returns the English entry in
editor/addons/godotforge/i18n_en.gd when the interface is English. This check fails when
  - a Chinese string literal in an editor-side plugin file is not passed to UI.t() (or t() inside ui.gd),
    except in a const table (those are translated where they are shown) or on a line marked `# i18n: keep`;
  - a Chinese literal (wrapped or in a const table) has no English entry;
  - an English entry is no longer used;
  - the same for the Runtime: in the modules whose text the developer sees, every Chinese literal is passed to
    tr() (runtime/godotforge_runtime/i18n.py), except on lines marked `# i18n: keep`, and every tr() text has an
    entry in the Runtime's English table.

Usage: python scripts/i18n_check.py [--wrap] [--keys out.json]
  --wrap   wrap the plain Chinese literals of the plugin in UI.t() (a one-off helper; review the diff)
  --keys   write every Chinese key without an English entry to a JSON file (for translating)
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "editor" / "addons" / "godotforge"
PLUGIN_TABLE = PLUGIN / "i18n_en.gd"
RUNTIME = ROOT / "runtime" / "godotforge_runtime"
HAN = re.compile("[一-鿿　-〿＀-￯]")   # Chinese characters and full-width punctuation
KEEP = "# i18n: keep"


def literals(line: str, comment: str = "#"):
    """(start, end, body) of each double-quoted literal on the line, up to a comment."""
    out, i, n = [], 0, len(line)
    while i < n:
        c = line[i]
        if c == comment:
            break
        if c in "\"'":
            q = c
            if line.startswith(q * 3, i):   # a triple-quoted string on one line, or the start of a docstring
                j = line.find(q * 3, i + 3)
                if j < 0:
                    break
                i = j + 3
                continue
            j = i + 1
            while j < n and line[j] != q:
                j += 2 if line[j] == "\\" else 1
            if q == '"':
                out.append((i, j + 1, line[i + 1:j]))
            i = j + 1
            continue
        i += 1
    return out


def unescape(body: str) -> str:
    return body.encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8") if "\\" in body else body


# ---- the plugin ------------------------------------------------------------------------------------------------
def plugin_files():
    return [p for p in sorted(PLUGIN.glob("*.gd")) if p.name != PLUGIN_TABLE.name]


def scan_plugin(path: pathlib.Path):
    """Yield (line_no, start, end, body, kind) for every Chinese literal; kind: const | wrapped | keep | plain."""
    wrap_fn = "t(" if path.name == "ui.gd" else "UI.t("
    in_const, depth = False, 0
    for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        st = line.lstrip()
        if st.startswith("#"):
            continue
        lits = literals(line)
        if not in_const and (st.startswith("const ") or st.startswith("@export")):
            in_const, depth = True, 0
        for a, b, body in lits:
            if not HAN.search(body):
                continue
            if KEEP in line:
                kind = "keep"
            elif in_const:
                kind = "const"
            elif line[:a].endswith(wrap_fn):
                kind = "wrapped"
            else:
                kind = "plain"
            yield no, a, b, body, kind
        if in_const:
            code = line
            for a, b, _ in reversed(lits):
                code = code[:a] + code[b:]
            code = code.split("#")[0]
            depth += sum(code.count(c) for c in "[{(") - sum(code.count(c) for c in "]})")
            if depth <= 0:
                in_const = False


def read_table(path: pathlib.Path, comment: str = "#") -> dict:
    table = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        lits = literals(line, comment)
        if len(lits) >= 2 and line[lits[0][1]:lits[1][0]].strip() == ":":
            table[unescape(lits[0][2])] = unescape(lits[1][2])
    return table


def wrap_plugin() -> int:
    changed = 0
    for p in plugin_files():
        wrap_fn = "t(" if p.name == "ui.gd" else "UI.t("
        found = [f for f in scan_plugin(p) if f[4] == "plain"]
        if not found:
            continue
        lines = p.read_text(encoding="utf-8").split("\n")
        by_line: dict[int, list] = {}
        for no, a, b, body, _ in found:
            after = lines[no - 1][b:].lstrip()
            if after.startswith(":") and not after.startswith(":="):   # a dictionary key or a match pattern: by hand
                print(f"  by hand (key): {p.name}:{no}: {lines[no - 1].strip()[:100]}")
                continue
            by_line.setdefault(no, []).append((a, b))
        for no, spans in by_line.items():
            line = lines[no - 1]
            for a, b in sorted(spans, reverse=True):
                line = line[:a] + wrap_fn + line[a:b] + ")" + line[b:]
            lines[no - 1] = line
            changed += len(spans)
        if p.name != "ui.gd" and not any(l.startswith("const UI :=") for l in lines):
            at = next(i for i, l in enumerate(lines) if l.startswith("extends")) + 1
            while at < len(lines) and lines[at].startswith("##"):
                at += 1
            lines.insert(at, 'const UI := preload("res://addons/godotforge/ui.gd")')
        p.write_text("\n".join(lines), encoding="utf-8", newline="")
    print(f"wrapped {changed} literals")
    return 0


def check_plugin(problems: list, missing: set) -> None:
    table = read_table(PLUGIN_TABLE)
    used = set()
    for p in plugin_files():
        for no, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.lstrip().startswith("#") and literals(line) and literals(line)[-1][1] > len(line):
                problems.append(f"{p.relative_to(ROOT).as_posix()}:{no}: a string runs over the end of the line (write \\n)")
        for no, a, b, body, kind in scan_plugin(p):
            if kind == "keep":
                continue
            key = unescape(body)
            used.add(key)
            if kind == "plain":
                problems.append(f"{p.relative_to(ROOT).as_posix()}:{no}: not translated (wrap it in UI.t): \"{body[:60]}\"")
            elif key not in table:
                missing.add(key)
                problems.append(f"{p.relative_to(ROOT).as_posix()}:{no}: no English entry: \"{body[:60]}\"")
    for key in sorted(set(table) - used):
        problems.append(f"{PLUGIN_TABLE.relative_to(ROOT).as_posix()}: unused entry: \"{key[:60]}\"")
    for key, en in table.items():
        if HAN.search(en):
            problems.append(f"{PLUGIN_TABLE.relative_to(ROOT).as_posix()}: the English for \"{key[:40]}\" has Chinese in it")
        if key.count("%") != en.count("%"):
            problems.append(f"{PLUGIN_TABLE.relative_to(ROOT).as_posix()}: \"{key[:40]}\" and its English have different % placeholders")


# ---- the Runtime ---------------------------------------------------------------------------------------------
# Modules whose text reaches the developer (errors, card messages, statuses); the rest is read by the model only.
# Runtime modules whose text the developer sees (errors, card summaries, states, provider status). The rest is read
# only by the model (prompts, tool results) and stays Chinese; the system prompt sets the reply language.
RUNTIME_USER_FACING: list[str] = [
    "ipc/server.py", "policy/engine.py", "policy/paths.py", "conversations.py", "providers/openai_compat.py",
    "budget.py", "user_settings.py", "txn.py", "validation.py", "agent/verify.py", "lsp.py", "mcp/hub.py", "skills.py",
    "agent/suggest.py", "agent/game.py", "agent/collab.py", "audit_report.py",
]
# modules whose Chinese is mostly read by the model: only the tr(...) texts in them are checked (each needs an entry)
RUNTIME_PARTLY: list[str] = ["agent/loop.py"]
RUNTIME_TABLE = RUNTIME / "i18n_en.py"


def _runtime_literals(path: pathlib.Path):
    """Yield (line, text, kind) for every Chinese string in a Runtime module; kind: wrapped (tr's first argument),
    table (module or class level: translated where it is used, so it needs an entry), keep, plain (a problem)."""
    import ast
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src)
    parent = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    docs = {n.body[0].value for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}

    def in_body(n):
        c = n
        while c in parent:
            pa = parent[c]
            if isinstance(pa, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return c in pa.body
            c = pa
        return False

    for n in ast.walk(tree):
        if n in docs or isinstance(parent.get(n), ast.JoinedStr):
            continue
        if isinstance(n, ast.JoinedStr):
            text = "".join(str(v.value) for v in n.values if isinstance(v, ast.Constant))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str):
            text = n.value
        else:
            continue
        if not HAN.search(text):
            continue
        pa = parent.get(n)
        if any(KEEP in lines[i - 1] for i in range(n.lineno, n.end_lineno + 1)):
            kind = "keep"
        elif isinstance(n, ast.Constant) and isinstance(pa, ast.Call) and ((isinstance(pa.func, ast.Name) and pa.func.id == "tr") or (isinstance(pa.func, ast.Attribute) and pa.func.attr == "tr"))                  and pa.args and pa.args[0] is n:
            kind = "wrapped"
        elif isinstance(n, ast.Constant) and not in_body(n) and not (isinstance(pa, ast.Dict) and n in pa.keys):
            kind = "table"
        else:
            kind = "plain"
        yield n.lineno, text, kind


def check_runtime(problems: list, missing: set) -> None:
    import ast
    table = ast.literal_eval(RUNTIME_TABLE.read_text(encoding="utf-8").split("EN = ", 1)[1]) if RUNTIME_TABLE.exists() else {}
    used = set()
    for rel in RUNTIME_USER_FACING + RUNTIME_PARTLY:
        p = RUNTIME / rel
        where = p.relative_to(ROOT).as_posix()
        for no, text, kind in _runtime_literals(p):
            if kind == "keep" or (rel in RUNTIME_PARTLY and kind != "wrapped"):
                continue
            if kind == "plain":
                problems.append(f"{where}:{no}: not translated (wrap it in tr, or mark the line # i18n: keep): \"{text[:60]}\"")
                continue
            used.add(text)
            if text not in table:
                missing.add(text)
                problems.append(f"{where}:{no}: no English entry: \"{text[:60]}\"")
    tname = RUNTIME_TABLE.relative_to(ROOT).as_posix()
    for key in sorted(set(table) - used):
        problems.append(f"{tname}: unused entry: \"{key[:60]}\"")
    fields = re.compile(r"(?<!\{)\{[^{}]*\}")
    for key, en in table.items():
        if HAN.search(en):
            problems.append(f"{tname}: the English for \"{key[:40]}\" has Chinese in it")
        if sorted(fields.findall(key)) != sorted(fields.findall(en)):
            problems.append(f"{tname}: \"{key[:40]}\" and its English have different {{}} fields")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wrap", action="store_true")
    ap.add_argument("--keys")
    a = ap.parse_args()
    if a.wrap:
        return wrap_plugin()
    problems: list[str] = []
    missing: set[str] = set()
    check_plugin(problems, missing)
    check_runtime(problems, missing)
    if a.keys:
        pathlib.Path(a.keys).write_text(json.dumps(sorted(missing), ensure_ascii=False, indent=0), encoding="utf-8")
    for p in problems[:80]:
        print(p)
    if len(problems) > 80:
        print(f"... and {len(problems) - 80} more")
    print(f"i18n: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
