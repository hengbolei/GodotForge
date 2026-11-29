"""M10 G10-1: install.ps1 puts GodotForge into any project - the shared Runtime once per machine (data directory,
app/<version>), the plugin into addons/godotforge/ and enabled in project.godot - and -Remove takes it out again.
Run against a small fake release (the real one is checked end to end by scripts/build_release.ps1)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY = '"res://addons/godotforge/plugin.cfg"'
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="install.ps1 is the Windows installer")


def make_release(where: Path, build: str = "b1") -> Path:
    rel = where / "release"
    addon = rel / "addons" / "godotforge"
    addon.mkdir(parents=True)
    (addon / "plugin.cfg").write_text('[plugin]\n\nname="GodotForge"\nversion="9.9.9-test"\n', encoding="utf-8")
    (addon / "plugin.gd").write_text("@tool\nextends EditorPlugin\n", encoding="utf-8")
    (addon / "release.json").write_text(json.dumps({"version": "9.9.9-test", "runtime": "9.9.9-test", "build": build}), encoding="utf-8")
    rt = rel / "runtime"
    (rt / "python").mkdir(parents=True)
    (rt / "python" / "python.exe").write_bytes(b"")
    (rt / "run.py").write_text(f"# build {build}\n", encoding="utf-8")
    shutil.copy(ROOT / "scripts" / "release" / "install.ps1", rel)
    return rel


def make_project(where: Path, text: str = '; Engine configuration file.\nconfig_version=5\n\n[application]\n\nconfig/name="P"\n') -> Path:
    proj = where / "my project"            # a space in the path, as on many machines
    proj.mkdir()
    (proj / "project.godot").write_bytes(text.encode("utf-8"))
    return proj


def run(rel: Path, data: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, GODOTFORGE_DATA_DIR=str(data))
    return subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(rel / "install.ps1"), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)


def godot(proj: Path) -> str:
    return (proj / "project.godot").read_bytes().decode("utf-8")


def test_install_into_a_project_twice_and_remove(tmp_path):
    rel, data, proj = make_release(tmp_path), tmp_path / "data", make_project(tmp_path)
    r = run(rel, data, "-Project", str(proj))
    assert r.returncode == 0, r.stdout + r.stderr
    app = data / "app" / "9.9.9-test"
    assert (app / "run.py").is_file() and (app / ".installed").read_text(encoding="utf-8") == "b1"
    assert (proj / "addons" / "godotforge" / "plugin.cfg").is_file()
    assert "[editor_plugins]" in godot(proj) and godot(proj).count(ENTRY) == 1
    assert 'config/name="P"' in godot(proj)
    stamp = (app / ".installed").stat().st_mtime_ns
    r = run(rel, data, str(proj))                       # positional: a folder dragged onto install.cmd
    assert r.returncode == 0, r.stdout + r.stderr
    assert (app / ".installed").stat().st_mtime_ns == stamp, "the same build is not copied again"
    assert godot(proj).count(ENTRY) == 1
    r = run(rel, data, "-Project", str(proj), "-Remove")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (proj / "addons" / "godotforge").exists()
    assert "godotforge" not in godot(proj) and "[editor_plugins]" not in godot(proj)
    assert (app / "run.py").is_file(), "the shared Runtime stays for the other projects"


def test_other_plugins_line_endings_and_the_probe_autoload_are_respected(tmp_path):
    text = ('config_version=5\r\n\r\n[autoload]\r\n\r\nGodotForgeProbe="*res://addons/godotforge/probe/probe.gd"\r\n'
            'Other="*res://other.gd"\r\n\r\n[editor_plugins]\r\n\r\nenabled=PackedStringArray("res://addons/gut/plugin.cfg")\r\n')
    rel, data, proj = make_release(tmp_path), tmp_path / "data", make_project(tmp_path, text)
    assert run(rel, data, "-Project", str(proj)).returncode == 0
    g = godot(proj)
    assert 'enabled=PackedStringArray("res://addons/gut/plugin.cfg", "res://addons/godotforge/plugin.cfg")' in g
    assert "\n" not in g.replace("\r\n", ""), "CRLF kept"
    assert run(rel, data, "-Project", str(proj), "-Remove").returncode == 0
    g = godot(proj)
    assert 'enabled=PackedStringArray("res://addons/gut/plugin.cfg")' in g
    assert "GodotForgeProbe" not in g and 'Other="*res://other.gd"' in g


def test_a_new_build_replaces_the_runtime_and_an_old_plugin_with_its_own_runtime(tmp_path):
    data, proj = tmp_path / "data", make_project(tmp_path)
    old = proj / "addons" / "godotforge"
    (old / "runtime" / "python").mkdir(parents=True)           # an M8 copy: the Runtime inside the plugin
    (old / "plugin.cfg").write_text('[plugin]\nname="GodotForge"\n', encoding="utf-8")
    first = tmp_path / "one"; first.mkdir()
    assert run(make_release(first, "b1"), data, "-Project", str(proj)).returncode == 0
    assert not (old / "runtime").exists()
    second = tmp_path / "two"; second.mkdir()
    r = run(make_release(second, "b2"), data, "-Project", str(proj))
    assert r.returncode == 0, r.stdout + r.stderr
    app = data / "app" / "9.9.9-test"
    assert (app / ".installed").read_text(encoding="utf-8") == "b2" and "b2" in (app / "run.py").read_text(encoding="utf-8")
    assert not Path(str(app) + ".new").exists()


def test_refuses_what_is_not_ours(tmp_path):
    rel, data = make_release(tmp_path), tmp_path / "data"
    proj = make_project(tmp_path)
    foreign = proj / "addons" / "godotforge"
    foreign.mkdir(parents=True)
    (foreign / "mine.txt").write_text("x", encoding="utf-8")
    before = godot(proj)
    r = run(rel, data, "-Project", str(proj))
    assert r.returncode == 1 and (foreign / "mine.txt").is_file() and godot(proj) == before
    plain = tmp_path / "not a project"; plain.mkdir()
    assert run(rel, data, "-Project", str(plain)).returncode == 1
    assert not (data / "app").exists(), "nothing installed for a folder that is not a project"


def test_the_plugin_looks_for_the_runtime_where_the_installer_puts_it():
    gd = (ROOT / "editor/addons/godotforge/runtime_launcher.gd").read_text(encoding="utf-8")
    ps = (ROOT / "scripts/release/install.ps1").read_text(encoding="utf-8-sig")
    assert 'path_join("app")' in gd and '"app\\" + $info.runtime' in ps
    assert "release.json" in gd and "release.json" in ps
    assert (ROOT / "scripts/release/install.ps1").read_bytes().startswith(b"\xef\xbb\xbf"), "BOM: Windows PowerShell 5.1 reads it as UTF-8"
    assert not (ROOT / "editor/addons/godotforge/release.json").exists(), "only a release has release.json"
