"""M6 step 7 (A-12): no AI runtime dependency. A project with GodotForge enabled and the probe installed exports a
game without GodotForge (no scripts, no probe, no editor-only GDExtension, no autoload), the exported game starts
without errors, and the project runs with standard Godot - with the probe still registered (outside an editor debug
run it does nothing), and with the plugin disabled. Real Godot; skipped when the pinned binary is not installed."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from test_runner_gd import GODOT

REPO = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(not GODOT.exists(), reason="pinned Godot binary not installed")

PROJECT = """config_version=5

[application]

config/name="ExportCheck"
run/main_scene="res://m6_feel/main.tscn"

[autoload]

GodotForgeProbe="*res://addons/godotforge/probe/godotforge_probe.gd"

[editor_plugins]

enabled=PackedStringArray("res://addons/godotforge/plugin.cfg")
"""
PRESETS = """[preset.0]

name="Windows Desktop"
platform="Windows Desktop"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter="*.tmp"
export_path=""
encryption_include_filters=""
encryption_exclude_filters=""
encrypt_pck=false
encrypt_directory=false

[preset.0.options]
"""
# benign engine shutdown messages of a headless editor or game, not about the project
BENIGN = re.compile(r"ObjectDB instances were leaked|resources still in use at exit|at: (cleanup|clear) \(")


def _godot(args: list[str], cwd: Path, timeout=180) -> tuple[int, str]:
    env = {**os.environ, "GODOTFORGE_INSTANCE": "exportcheck"}     # the plugin does not launch a Runtime
    p = subprocess.run([str(GODOT), *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env)
    return p.returncode, p.stdout + p.stderr


def _errors(out: str) -> list[str]:
    lines = out.splitlines()
    return [l for i, l in enumerate(lines) if ("ERROR" in l or "SCRIPT ERROR" in l) and not BENIGN.search(l)
            and not (i + 1 < len(lines) and BENIGN.search(lines[i + 1]))]


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("export")
    proj = d / "game"
    shutil.copytree(REPO / "benchmarks/fixtures/m6_feel", proj / "m6_feel")
    shutil.copytree(REPO / "editor/addons/godotforge", proj / "addons/godotforge",
                    ignore=shutil.ignore_patterns("*.uid"))
    (proj / "project.godot").write_text(PROJECT, encoding="utf-8")
    (proj / "export_presets.cfg").write_text(PRESETS, encoding="utf-8")
    code, out = _godot(["--headless", "--path", str(proj), "--import"], d)
    assert code == 0, out[-2000:]
    return proj


@pytest.fixture(scope="module")
def exported(project: Path) -> tuple[Path, str]:
    pack = project.parent / "game.zip"
    code, out = _godot(["--headless", "--path", str(project), "--export-pack", "Windows Desktop", str(pack)], project.parent)
    assert code == 0 and pack.exists(), out[-2000:]
    return pack, out


def test_the_plugin_makes_every_preset_exclude_godotforge(project, exported):
    text = (project / "export_presets.cfg").read_text(encoding="utf-8")
    assert 'exclude_filter="*.tmp,addons/godotforge/*"' in text, "added to the developer's own filter, which stays"
    assert "[preset.0.options]" in text and text.count("\n") == PRESETS.count("\n"), "nothing else in the file changed"


def test_the_export_contains_no_godotforge(exported):
    pack, out = exported
    z = zipfile.ZipFile(pack)
    names = z.namelist()
    assert [n for n in names if "godotforge" in n.lower()] == []
    assert not any(n.endswith((".gdextension", ".dll")) for n in names)
    ext = z.read(".godot/extension_list.cfg").decode() if ".godot/extension_list.cfg" in names else ""
    assert "godotforge" not in ext, "the editor-only GDExtension is not in the exported extension list"
    assert b"GodotForgeProbe" not in z.read("project.binary"), "no probe autoload in the exported settings"
    assert any(n.startswith("m6_feel/") for n in names), "the game itself is there"
    assert "没有排除" not in out


def test_the_exported_game_starts_without_errors(exported):
    pack, _ = exported
    run = pack.parent / "run"
    run.mkdir(exist_ok=True)
    code, out = _godot(["--headless", "--main-pack", str(pack), "--quit-after", "120"], run)
    assert code == 0 and _errors(out) == [], out[-2000:]


def test_the_project_runs_with_standard_godot_probe_still_registered(project):
    """Not an editor debug run: the probe frees itself; nothing GodotForge reports an error."""
    code, out = _godot(["--headless", "--path", str(project), "--quit-after", "120"], project.parent)
    assert code == 0 and _errors(out) == [], out[-2000:]


def _disabled_copy(project: Path, tmp_path: Path) -> Path:
    """What disabling the plugin leaves: no editor plugin, no probe autoload (the addon's files still there)."""
    copy = tmp_path / "game"
    shutil.copytree(project, copy, ignore=shutil.ignore_patterns(".godot"))
    text = (copy / "project.godot").read_text(encoding="utf-8")
    text = re.sub(r"\[autoload\]\s+GodotForgeProbe=.*?\n", "", text)
    text = re.sub(r"\[editor_plugins\]\s+enabled=.*?\n", "", text)
    (copy / "project.godot").write_text(text, encoding="utf-8")
    return copy


def test_the_project_runs_with_the_plugin_disabled(project, tmp_path):
    copy = _disabled_copy(project, tmp_path)
    code, out = _godot(["--headless", "--path", str(copy), "--quit-after", "120"], tmp_path)
    assert code == 0 and _errors(out) == [], out[-2000:]


@pytest.mark.xfail(strict=True, reason="known bug (M6 step 7): the first editor open of a project with the plugin disabled "
                                       "but the EditorHost library present crashes on exit (godot-rust teardown); the game "
                                       "itself is not affected. strict: this test fails loudly once the bug is fixed")
def test_first_editor_open_with_the_plugin_disabled_does_not_crash(project, tmp_path):
    copy = _disabled_copy(project, tmp_path)
    code, out = _godot(["--headless", "--path", str(copy), "--import"], tmp_path)
    assert code == 0, f"exit code {code}"
