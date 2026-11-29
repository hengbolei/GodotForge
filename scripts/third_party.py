"""THIRD_PARTY_NOTICES.md for a release (M10, P10-1): everything the release ships that is not GodotForge's own code,
with its license and the license texts, built from what is actually in the release - never from a hand-kept list.

- EditorHost (editor_host.dll): the crates linked into it (cargo metadata, normal dependencies of editor_host
  for the release target; proc-macro crates only run at build time and are listed separately), the Rust standard
  library, and the GCC runtime support code the windows-gnu target links in.
- The Runtime's Python packages (runtime/lib/*.dist-info, as copied by scripts/bundle_deps.py).
- The embeddable Python (its own LICENSE.txt, unchanged: it carries the PSF license, the licenses of the libraries
  built into it and Microsoft's terms for the Visual C++ runtime).
- The official Godot class reference (godot-docs-*.zip, LICENSE.txt inside).

Every license must be on ALLOWED (an SPDX expression is evaluated: OR needs one allowed side, AND both); a package
with no license, or with no license text to copy, fails the check. MPL-2.0 (file-level copyleft) also needs a
source repository link, which the notices give (MPL 2.0 section 3.2).

Usage: python scripts/third_party.py --stage dist/godotforge-<version> [--out FILE] [--check FILE]
  --check: fail if FILE (normally THIRD_PARTY_NOTICES.md in the repository) differs from what was generated."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-pc-windows-gnu"
ALLOWED = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Zlib", "0BSD", "Unicode-3.0", "Unicode-DFS-2016",
           "Unlicense", "CC0-1.0", "BSL-1.0", "MPL-2.0", "PSF-2.0"}
COPYLEFT_FILE_LEVEL = {"MPL-2.0"}
LICENSE_NAMES = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|UNLICENSE)([-._].*)?$", re.I)
# old-style metadata ("License: BSD-3-Clause" or a classifier) -> SPDX
CLASSIFIERS = {"MIT License": "MIT", "Apache Software License": "Apache-2.0", "BSD License": "BSD-3-Clause",
               "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0", "Python Software Foundation License": "PSF-2.0"}


class NoticeError(Exception):
    pass


def spdx_ok(expr: str) -> bool:
    """Evaluate an SPDX expression against ALLOWED ("A OR B", "(A OR B) AND C", "A/B" as written by old crates)."""
    tokens = re.findall(r"\(|\)|[A-Za-z0-9.+-]+", expr.replace("/", " OR "))
    pos = 0

    def atom() -> bool:
        nonlocal pos
        tok = tokens[pos]; pos += 1
        if tok == "(":
            v = disj()
            pos += 1                      # ")"
            return v
        nxt = tokens[pos] if pos < len(tokens) else ""
        if nxt.upper() == "WITH":         # "Apache-2.0 WITH LLVM-exception": the exception only adds permissions
            pos += 2
        return tok in ALLOWED

    def conj() -> bool:
        nonlocal pos
        v = atom()
        while pos < len(tokens) and tokens[pos].upper() == "AND":
            pos += 1
            v = atom() and v
        return v

    def disj() -> bool:
        nonlocal pos
        v = conj()
        while pos < len(tokens) and tokens[pos].upper() == "OR":
            pos += 1
            v = conj() or v
        return v

    if not tokens:
        return False
    try:
        return disj() and pos == len(tokens)
    except IndexError:
        return False


def mentions(expr: str, ids: set[str]) -> set[str]:
    return {t for t in re.findall(r"[A-Za-z0-9.+-]+", expr) if t in ids}


def read_text(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()


# ---- EditorHost ---------------------------------------------------------------------------------------------------
def cargo_packages(cargo_dir: Path) -> list[dict]:
    env = dict(os.environ)
    env["PATH"] = str(Path.home() / ".cargo" / "bin") + os.pathsep + env.get("PATH", "")
    out = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--offline", "--filter-platform", TARGET],
                         cwd=cargo_dir, capture_output=True, text=True, encoding="utf-8", env=env)
    if out.returncode != 0:
        raise NoticeError("cargo metadata failed: " + out.stderr.strip()[-400:])
    meta = json.loads(out.stdout)
    pkgs = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    root = meta["resolve"]["root"]
    seen: dict[str, bool] = {}            # id -> build time only (a proc-macro or reached only through one)
    stack = [(root, False)]
    while stack:
        pid, build_only = stack.pop()
        if pid in seen and (seen[pid] is False or build_only):
            continue
        seen[pid] = build_only
        is_macro = any("proc-macro" in t["kind"] for t in pkgs[pid]["targets"])
        for dep in nodes[pid]["deps"]:
            if any(k["kind"] is None for k in dep["dep_kinds"]):       # normal dependency (not dev, not build script)
                stack.append((dep["pkg"], build_only or is_macro or
                              any("proc-macro" in t["kind"] for t in pkgs[dep["pkg"]]["targets"])))
    out_list = []
    for pid, build_only in seen.items():
        if pid == root:
            continue
        p = pkgs[pid]
        d = Path(p["manifest_path"]).parent
        files = sorted(f for f in d.iterdir() if f.is_file() and LICENSE_NAMES.match(f.name))
        if p.get("license_file"):
            files = [d / p["license_file"]] + [f for f in files if f.name != Path(p["license_file"]).name]
        out_list.append({"name": p["name"], "version": p["version"], "license": p.get("license") or "",
                         "source": p.get("repository") or f"https://crates.io/crates/{p['name']}/{p['version']}",
                         "files": files, "build_only": build_only})
    return sorted(out_list, key=lambda x: (x["build_only"], x["name"]))


def toolchain_doc(name: str) -> Path | None:
    out = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True, text=True,
                         env=dict(os.environ, PATH=str(Path.home() / ".cargo" / "bin") + os.pathsep + os.environ.get("PATH", "")))
    if out.returncode != 0:
        return None
    p = Path(out.stdout.strip()) / "share" / "doc" / name
    return p if p.is_file() else None


# ---- the Runtime --------------------------------------------------------------------------------------------------
def python_packages(lib: Path) -> list[dict]:
    res = []
    for d in sorted(lib.glob("*.dist-info")):
        meta = Parser().parsestr(read_text(d / "METADATA"), headersonly=True)
        expr = (meta.get("License-Expression") or "").strip()
        if not expr:
            lic = (meta.get("License") or "").strip()
            first = lic.splitlines()[0].strip() if lic else ""
            if first and len(first) < 40 and spdx_ok(first):
                expr = first
            else:
                cls = [CLASSIFIERS.get(c.split("::")[-1].strip()) for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
                cls = [c for c in cls if c]
                expr = " OR ".join(dict.fromkeys(cls))
        files = sorted(f for f in d.rglob("*") if f.is_file() and LICENSE_NAMES.match(f.name))
        url = ""
        for u in meta.get_all("Project-URL") or []:
            label, _, link = u.partition(",")
            if label.strip().lower() in ("source", "source code", "repository", "github", "code", "homepage") and link.strip():
                url = link.strip()
                break
        url = url or (meta.get("Home-page") or "").strip() or f"https://pypi.org/project/{meta['Name']}/{meta['Version']}/"
        res.append({"name": meta["Name"], "version": meta["Version"], "license": expr, "source": url, "files": files,
                    "build_only": False})
    return res


def godot_docs_zip(stage: Path) -> Path:
    docs = sorted((stage / "runtime" / "godot_docs").glob("godot-docs-*.zip"))
    if len(docs) != 1:
        raise NoticeError("need exactly one runtime/godot_docs/godot-docs-*.zip")
    return docs[0]


def standard_texts(stage: Path) -> dict[str, str]:
    """Full standard license texts by SPDX id, from Godot's COPYRIGHT.txt (Debian copyright format: a stand-alone
    "License: <id>" paragraph, text lines indented by one space, " ." for an empty line). Used for a package that
    names a standard license but ships no text of it (the godot-rust crates: MPL-2.0)."""
    with zipfile.ZipFile(godot_docs_zip(stage)) as z:
        text = z.read("COPYRIGHT.txt").decode("utf-8").replace("\r\n", "\n")
    res = {}
    for m in re.finditer(r"(?m)^License: (\S+)\n((?: .*\n?)+)", text):
        body = "\n".join("" if ln.strip() == "." else ln[1:] for ln in m.group(2).rstrip("\n").split("\n"))
        res[m.group(1)] = body.strip()
    return res


def fill_standard(items: list[dict], std: dict[str, str]) -> None:
    """The standard text when a package ships none, and always for MPL-2.0: its own file is often only the short
    notice pointing at the license (certifi), and MPL 3.1 / 3.2 want recipients to get the license itself."""
    for it in items:
        if it["license"] in std and (not it["files"] or it["license"] in COPYLEFT_FILE_LEVEL):
            it["std"] = it["license"]


# ---- the notices --------------------------------------------------------------------------------------------------
def check(items: list[dict], where: str) -> list[str]:
    errs = []
    for it in items:
        label = f"{where}: {it['name']} {it['version']}"
        if not it["license"]:
            errs.append(f"{label}: no license in its metadata")
        elif not spdx_ok(it["license"]):
            errs.append(f"{label}: license {it['license']!r} is not on the allowed list")
        if not it["files"] and not it.get("std"):
            errs.append(f"{label}: no license text to copy")
        if mentions(it["license"], COPYLEFT_FILE_LEVEL) and not it["source"]:
            errs.append(f"{label}: {it['license']} needs a source link")
    return errs


def render(rust: list[dict], py: list[dict], stage: Path, std: dict[str, str]) -> str:
    texts: dict[str, str] = {}            # sha -> text
    used: dict[str, list[str]] = {}       # sha -> packages

    def ref(it: dict) -> str:
        keys = []
        for t in [read_text(f) for f in it["files"]] + ([std[it["std"]]] if it.get("std") else []):
            k = hashlib.sha256(t.encode()).hexdigest()[:12]
            texts.setdefault(k, t)
            used.setdefault(k, [])
            tag = f"{it['name']} {it['version']}"
            if tag not in used[k]:
                used[k].append(tag)
            keys.append(f"[{k}](#t-{k})")
        return ", ".join(keys)

    def table(items: list[dict]) -> list[str]:
        rows = ["| Package | Version | License | Source | License text |", "|---|---|---|---|---|"]
        for it in items:
            rows.append(f"| {it['name']} | {it['version']} | {it['license']} | {it['source']} | {ref(it)} |")
        return rows

    linked = [r for r in rust if not r["build_only"]]
    macros = [r for r in rust if r["build_only"]]
    mpl = sorted({f"{it['name']} {it['version']} ({it['source']})" for it in rust + py if mentions(it["license"], COPYLEFT_FILE_LEVEL)})
    lines = [
        "# Third-party notices",
        "",
        "GodotForge itself is licensed under the MIT License (see LICENSE). This release also contains the software",
        "listed below, each under its own license. The full license texts follow the lists. Generated by",
        "`scripts/third_party.py` from the files in the release; do not edit by hand.",
        "",
        "本发布包除 GodotForge 自己的代码（MIT 许可，见 LICENSE）之外，还包含以下第三方软件，各自按其许可证分发；许可证全文附在列表之后。",
        "",
        "## 1. EditorHost (`addons/godotforge/bin/editor_host.dll`)",
        "",
        "Rust crates linked into the library:",
        "",
        *table(linked),
        "",
        "Crates that only run while the library is built (procedural macros; none of their code is in the library):",
        "",
        *table(macros),
        "",
        "The library also contains the Rust standard library (MIT OR Apache-2.0, https://github.com/rust-lang/rust) and",
        f"the GCC runtime support code that Rust's `{TARGET}` target links in, which the GCC Runtime Library Exception",
        "allows to be distributed under any terms (text below).",
        "",
        "## 2. The Runtime's Python packages (`runtime/lib/`)",
        "",
        *table(py),
        "",
        "## 3. Python 3.12 (embeddable package, `runtime/python/`)",
        "",
        "The Windows embeddable package of CPython 3.12 from python.org, unchanged except for `python312._pth` (the",
        "module search path, so that it finds the Runtime and its packages). Its license, including the licenses of",
        "the libraries built into it (OpenSSL, libffi, SQLite, bzip2, xz, zlib, expat and others) and Microsoft's terms",
        "for the Visual C++ runtime files, is `runtime/python/LICENSE.txt` and is reproduced in full below.",
        "",
        "## 4. Godot class reference (`runtime/godot_docs/`)",
        "",
        "The class reference of the pinned Godot version (XML files from the Godot repository), used to answer questions",
        "about the engine API. Godot Engine is licensed under the MIT License; `LICENSE.txt` and `COPYRIGHT.txt` (the",
        "third-party copyright notices of the engine) are inside the zip. The license is reproduced below.",
        "",
    ]
    if mpl:
        lines += [
            "## 5. Source code of MPL-2.0 components",
            "",
            "The following components are licensed under the Mozilla Public License 2.0. GodotForge does not modify them;",
            "their source code is available from:",
            "",
            *[f"- {m}" for m in mpl],
            "",
        ]
    lines += ["## License texts", ""]
    gcc = toolchain_doc("COPYING.RUNTIME")
    if gcc is None:
        raise NoticeError("the Rust toolchain has no share/doc/COPYING.RUNTIME (GCC Runtime Library Exception)")
    extra = [("gcc-runtime-exception", "GCC Runtime Library Exception (Rust's windows-gnu target)", read_text(gcc))]
    py_lic = stage / "runtime" / "python" / "LICENSE.txt"
    if not py_lic.is_file():
        raise NoticeError(f"missing {py_lic}")
    extra.append(("python", "Python (runtime/python/LICENSE.txt)", read_text(py_lic)))
    docs = godot_docs_zip(stage)
    with zipfile.ZipFile(docs) as z:
        if "LICENSE.txt" not in z.namelist() or "COPYRIGHT.txt" not in z.namelist():
            raise NoticeError(f"{docs.name} has no LICENSE.txt / COPYRIGHT.txt")
        extra.append(("godot", "Godot Engine (LICENSE.txt in the class reference zip)", z.read("LICENSE.txt").decode("utf-8").replace("\r\n", "\n").strip()))
    for k in sorted(texts, key=lambda k: used[k][0].lower()):
        lines += [f'<a id="t-{k}"></a>', f"### {k}", "", "Used by: " + ", ".join(used[k]), "", "```", texts[k], "```", ""]
    for k, title, text in extra:
        lines += [f'<a id="t-{k}"></a>', f"### {title}", "", "```", text, "```", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stage", type=Path, required=True, help="the release folder (dist/godotforge-<version>)")
    ap.add_argument("--out", type=Path, help="write the notices here (default: <stage>/THIRD_PARTY_NOTICES.md)")
    ap.add_argument("--check", type=Path, help="fail if this file differs from the generated notices")
    a = ap.parse_args()
    try:
        rust = cargo_packages(ROOT / "editor_host")
        py = python_packages(a.stage / "runtime" / "lib")
        std = standard_texts(a.stage)
        fill_standard(rust, std)
        fill_standard(py, std)
        errs = check(rust, "crate") + check(py, "python package")
        if errs:
            raise NoticeError("license check failed:\n  " + "\n  ".join(errs))
        text = render(rust, py, a.stage, std) + "\n"
    except NoticeError as e:
        print(f"third_party: {e}", file=sys.stderr)
        return 1
    out = a.out or (a.stage / "THIRD_PARTY_NOTICES.md")
    out.write_text(text, encoding="utf-8", newline="\n")
    lic = sorted({it["license"] for it in rust + py})
    print(f"third_party: {sum(not r['build_only'] for r in rust)} linked crates, {sum(r['build_only'] for r in rust)} "
          f"build-time crates, {len(py)} Python packages; licenses: {'; '.join(lic)}")
    if a.check:
        have = a.check.read_text(encoding="utf-8").replace("\r\n", "\n") if a.check.is_file() else ""
        if have != text:
            print(f"third_party: {a.check.name} is out of date - run: python scripts/third_party.py --stage {a.stage} "
                  f"--out {a.check.name}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
