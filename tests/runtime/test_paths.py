"""M4 step 2 (A4-2, R-08): path policy - the fixed attack set, links on disk, sensitive files, and the
policy stage that every model tool call goes through."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from test_index import batch, entry

from godotforge_runtime.policy import PolicyEngine
from godotforge_runtime.policy import paths
from godotforge_runtime.storage.index import ProjectIndex

REPO = Path(__file__).resolve().parents[2]
CASES = json.loads((REPO / "tests/fixtures/path_attacks.json").read_text(encoding="utf-8"))["cases"]


def _verdict(c) -> str:
    why = paths.check(c["path"], write=c["access"] == "write", folder=c["access"] == "folder")
    return "allow" if why is None else "deny"


@pytest.mark.parametrize("case", CASES, ids=[f"{c['expect']}:{c['why']}" for c in CASES])
def test_attack_set(case):
    assert _verdict(case) == case["expect"], case


def test_attack_set_is_mostly_attacks():
    assert sum(c["expect"] == "deny" for c in CASES) >= 50
    assert sum(c["expect"] == "allow" for c in CASES) >= 8      # the policy is not "deny everything"


# ---- the policy stage of a tool call ----------------------------------------------------------------
def _engine(mode="execute", root=None):
    e = PolicyEngine(mode, {k: "auto" for k in ("edit_current_script", "edit_other_script", "create_file", "scene_edit")})
    e.project_root = root
    e.confirm_plan(["res://scripts/a.gd", "res://addons/godotforge/plugin.gd", "res://scenes/main.tscn"])
    return e


def test_every_attack_is_refused_by_a_tool_call():
    """Each denied case, used as the path of a tool call of its kind, stops at the path stage."""
    e = _engine()
    for c in CASES:
        if c["expect"] != "deny":
            continue
        if c["access"] == "write":
            tool, args = "script.create", {"path": c["path"], "content": "extends Node\n"}
        elif c["access"] == "folder":
            tool, args = "project.index", {"path_prefix": c["path"]}
        else:
            tool, args = "project.index", {"references": c["path"]}
        d = e.evaluate(tool, args)
        assert d.outcome == "deny" and d.code in ("PATH_OUTSIDE_PROJECT", "INVALID_ARGUMENT"), (c, d)


def test_writing_the_plugin_or_settings_is_refused_even_with_a_plan():
    e = _engine()
    d = e.evaluate("script.edit", {"path": "res://addons/godotforge/plugin.gd", "old_text": "a", "new_text": "b"})
    assert d.outcome == "deny" and d.code == "PATH_OUTSIDE_PROJECT" and d.stage == "path"
    # but reading it is fine
    assert e.evaluate("script.read", {"path": "res://addons/godotforge/plugin.gd"}).outcome == "allow"


def test_the_active_scene_counts_as_a_write_target():
    """A scene tool without scene_path changes the active scene: if that scene is protected, refused."""
    e = _engine()
    e.active_scene = "res://addons/godotforge/dock.tscn"
    d = e.evaluate("node.add", {"parent_path": ".", "type": "Node2D", "name": "X"})
    assert d.outcome == "deny" and d.stage == "path"
    e.active_scene = "res://scenes/main.tscn"
    assert e.evaluate("node.add", {"parent_path": ".", "type": "Node2D", "name": "X"}).outcome == "allow"


# ---- links on disk ------------------------------------------------------------------------------------
@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts/a.gd").write_text("extends Node\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git/config").write_text("[core]\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.gd").write_text("# outside\n", encoding="utf-8")
    return root, outside


def _junction(link: Path, target: Path) -> bool:
    """A directory junction (no privilege needed on Windows), else a directory symlink."""
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def _symlink(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link)
        return True
    except OSError:      # Windows without Developer Mode / privilege
        return False


def test_ordinary_paths_pass_on_disk(project):
    root, _ = project
    assert paths.resolve(str(root), "res://scripts/a.gd", write=True) is None
    assert paths.resolve(str(root), "res://scripts/new/b.gd", write=True) is None     # does not exist yet
    assert paths.resolve(str(root), "res://", folder=True) is None


def test_junction_leaving_the_project_is_refused(project):
    root, outside = project
    if not _junction(root / "linked", outside):
        pytest.skip("cannot create a junction / directory link here")
    assert "工程之外" in paths.resolve(str(root), "res://linked/secret.gd")
    assert "工程之外" in paths.resolve(str(root), "res://linked/new.gd", write=True)   # creating through it
    assert paths.resolve(str(root), "res://linked/", folder=True) is not None


def test_junction_to_a_protected_folder_inside_the_project_is_refused(project):
    root, _ = project
    if not _junction(root / "vcs", root / ".git"):
        pytest.skip("cannot create a junction / directory link here")
    why = paths.resolve(str(root), "res://vcs/config")
    assert why is not None and ".git" in why


def test_junction_inside_the_project_is_allowed(project):
    root, _ = project
    if not _junction(root / "alias", root / "scripts"):
        pytest.skip("cannot create a junction / directory link here")
    assert paths.resolve(str(root), "res://alias/a.gd") is None


def test_file_symlink_leaving_the_project_is_refused(project):
    root, outside = project
    if not _symlink(root / "scripts/evil.gd", outside / "secret.gd"):
        pytest.skip("symbolic links need privilege on this machine")
    assert paths.resolve(str(root), "res://scripts/evil.gd") is not None
    assert paths.resolve(str(root), "res://scripts/evil.gd", write=True) is not None


def test_hard_link_is_not_written(project):
    root, outside = project
    try:
        os.link(outside / "secret.gd", root / "scripts/hard.gd")
    except OSError:
        pytest.skip("hard links not supported here")
    assert paths.resolve(str(root), "res://scripts/hard.gd") is None          # reading is harmless
    assert "硬链接" in paths.resolve(str(root), "res://scripts/hard.gd", write=True)


def test_tool_call_through_a_junction_is_refused(project):
    root, outside = project
    if not _junction(root / "linked", outside):
        pytest.skip("cannot create a junction / directory link here")
    e = _engine(root=str(root))
    e.confirm_plan(["res://linked/secret.gd"])
    d = e.evaluate("script.edit", {"path": "res://linked/secret.gd", "old_text": "#", "new_text": "x"})
    assert d.outcome == "deny" and d.code == "PATH_OUTSIDE_PROJECT"
    assert (outside / "secret.gd").read_text(encoding="utf-8") == "# outside\n"


def test_windows_short_name_alias_is_refused(project):
    """On Windows, ".godot" style names get an 8.3 alias; whatever it is, it cannot be used."""
    root, _ = project
    if os.name != "nt":
        pytest.skip("8.3 names are a Windows feature")
    (root / ".godot").mkdir()
    out = subprocess.run(["cmd", "/c", "dir", "/x", "/a", str(root)], capture_output=True, text=True).stdout
    short = next((ln.split()[-2] for ln in out.splitlines() if ln.rstrip().endswith(" .godot") and "~" in ln), None)
    if not short:
        pytest.skip("8.3 names are disabled on this volume")
    assert paths.resolve(str(root), f"res://{short}/x.cfg") is not None


# ---- sensitive files are not listed --------------------------------------------------------------
def test_index_never_lists_sensitive_files():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    idx = ProjectIndex(conn)
    files = [entry(p) for p in ("res://scripts/a.gd", "res://.env", "res://android/release.keystore",
                                "res://certs/server.pem", "res://addons/x/.git/config", "res://addons/godotforge/plugin.gd")]
    idx.apply(batch(files))
    listed = [f["path"] for f in idx.query(limit=50)["files"]]
    assert listed == ["res://addons/godotforge/plugin.gd", "res://scripts/a.gd"]
    assert idx.query(limit=50)["total"] == 2
