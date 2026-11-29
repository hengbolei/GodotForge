"""M10 P10-1: scripts/third_party.py - the license check and THIRD_PARTY_NOTICES.md (the real release is checked by
scripts/build_release.ps1, which also fails when the committed notices are out of date)."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("third_party", ROOT / "scripts" / "third_party.py")
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)


@pytest.mark.parametrize("expr,ok", [
    ("MIT", True), ("MIT OR Apache-2.0", True), ("Apache-2.0 OR MIT", True), ("MIT/Apache-2.0", True),
    ("(MIT OR Apache-2.0) AND Unicode-3.0", True), ("Unlicense OR MIT", True), ("MPL-2.0", True),
    ("Apache-2.0 WITH LLVM-exception", True),
    ("GPL-3.0-only", False), ("MIT AND GPL-2.0", False), ("GPL-2.0 OR MIT", True),   # OR: one allowed side is enough
    ("LGPL-2.1-or-later", False), ("AGPL-3.0", False), ("", False), ("MIT (", False), ("Proprietary", False),
])
def test_spdx_expressions_against_the_allowed_list(expr, ok):
    assert tp.spdx_ok(expr) is ok


def item(name="pkg", license="MIT", files=(Path("LICENSE"),), source="https://example.org/pkg", **kw):
    return {"name": name, "version": "1.0", "license": license, "files": list(files), "source": source,
            "build_only": False, **kw}


def test_the_check_refuses_unknown_missing_and_textless_licenses():
    assert tp.check([item()], "crate") == []
    errs = tp.check([item("a", license=""), item("b", license="GPL-3.0"), item("c", files=()),
                     item("d", license="MPL-2.0", source=""), item("e", files=(), std="MIT")], "crate")
    assert len(errs) == 4 and all(any(n in e for e in errs) for n in ("a 1.0", "b 1.0", "c 1.0", "d 1.0"))
    assert not any("e 1.0" in e for e in errs), "a standard text stands in for a missing file"


def test_python_metadata_old_and_new_style(tmp_path):
    def dist(name, headers, lic="LICENSE"):
        d = tmp_path / f"{name}-1.0.dist-info"
        (d / "licenses").mkdir(parents=True)
        (d / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n{headers}\n\nbody\n", encoding="utf-8")
        if lic:
            (d / "licenses" / lic).write_text("license text", encoding="utf-8")
    dist("new", "License-Expression: BSD-3-Clause\nProject-URL: Source, https://src.example/new")
    dist("old", "License: Apache-2.0\nClassifier: License :: OSI Approved :: Apache Software License")
    dist("cls", "License: Copyright (c) someone, all the long text of a license here and more\n"
                "Classifier: License :: OSI Approved :: MIT License", lic="COPYING")
    dist("none", "Summary: x", lic=None)
    got = {p["name"]: p for p in tp.python_packages(tmp_path)}
    assert got["new"]["license"] == "BSD-3-Clause" and got["new"]["source"] == "https://src.example/new"
    assert got["old"]["license"] == "Apache-2.0" and got["old"]["source"].startswith("https://pypi.org/project/old/")
    assert got["cls"]["license"] == "MIT" and got["cls"]["files"][0].name == "COPYING"
    errs = tp.check(list(got.values()), "python package")
    assert len(errs) == 2 and all("none 1.0" in e for e in errs)


def test_standard_texts_come_from_godots_copyright_file(tmp_path):
    rt = tmp_path / "runtime" / "godot_docs"
    rt.mkdir(parents=True)
    copyright_txt = ("Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n\n"
                     "Files: thirdparty/certs/*\nCopyright: Mozilla Contributors\nLicense: MPL-2.0\n\n"
                     "License: MPL-2.0\n Mozilla Public License Version 2.0\n ==================================\n .\n"
                     " 1. Definitions\n     indented line\n\nLicense: Zlib\n zlib text\n")
    with zipfile.ZipFile(rt / "godot-docs-4.7.2-stable.zip", "w") as z:
        z.writestr("COPYRIGHT.txt", copyright_txt)
        z.writestr("LICENSE.txt", "MIT")
    std = tp.standard_texts(tmp_path)
    assert std["MPL-2.0"] == "Mozilla Public License Version 2.0\n==================================\n\n1. Definitions\n    indented line"
    assert std["Zlib"] == "zlib text"
    items = [item("godot", license="MPL-2.0", files=()), item("certifi", license="MPL-2.0"), item("x", license="Zlib")]
    tp.fill_standard(items, std)
    assert items[0]["std"] == "MPL-2.0" and items[1]["std"] == "MPL-2.0", "MPL: the full text even with a notice file"
    assert "std" not in items[2], "other licenses: their own file is enough"


def test_the_committed_notices_and_license_travel_with_the_release():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "Mozilla Public License Version 2.0" in notices and "GCC Runtime Library Exception" in notices
    assert "https://github.com/godot-rust/gdext" in notices
    lock = (ROOT / "editor_host" / "Cargo.lock").read_text(encoding="utf-8")
    for crate in ("godot-core", "serde_json", "sha2"):
        assert f'name = "{crate}"' in lock and f"| {crate} |" in notices
    for req in (ROOT / "runtime" / "requirements.txt").read_text(encoding="utf-8").splitlines():
        name = req.split("#")[0].split("==")[0].split(">=")[0].split("[")[0].strip()
        if name:
            assert f"| {name} |" in notices or f"| {name.replace('-', '_')} |" in notices, name
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    br = (ROOT / "scripts" / "build_release.ps1").read_text(encoding="utf-8")
    assert "third_party.py" in br and "--check" in br
