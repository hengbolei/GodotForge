"""M6 step 2 (P6-1, P5-2): the debug probe, driven in a real headless Godot without an editor.

The probe gets a test transport instead of EngineDebugger (the real channel is tested with the editor's
DebuggerBridge in step 3); requests and replies are the same dictionaries (schemas/v2/probe.json)."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_runner_gd import FIXTURE, GODOT

REPO = Path(__file__).resolve().parents[2]
PROBE = REPO / "editor/addons/godotforge/probe/godotforge_probe.gd"
HARNESS = REPO / "tests/fixtures/m6_probe/probe_harness.gd"

pytestmark = pytest.mark.skipif(not GODOT.exists(), reason="pinned Godot binary not installed")


def tree(p: Path) -> dict:
    return {f.relative_to(p).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(p.rglob("*"))
            if f.is_file() and ".godot" not in f.relative_to(p).parts}


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    d = tmp_path_factory.mktemp("probe")
    proj = d / "game"
    shutil.copytree(FIXTURE, proj)
    (proj / "addons/godotforge/probe").mkdir(parents=True)
    shutil.copy2(PROBE, proj / "addons/godotforge/probe/godotforge_probe.gd")
    shutil.copy2(HARNESS, proj / "probe_harness.gd")
    before = tree(proj)
    out = d / "report.json"
    p = subprocess.run([str(GODOT), "--headless", "--fixed-fps", "60", "--path", str(proj), "--script", "res://probe_harness.gd",
                        "--", f"--report={out}"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert out.exists(), p.stdout[-2000:] + p.stderr[-2000:]
    r = json.loads(out.read_text(encoding="utf-8"))
    r["_written"] = sorted(set(tree(proj)) - set(before))
    r["_log"] = p.stdout + p.stderr
    return r


CHECKS = [
    "gate: outside an editor debug run the probe frees itself and sends nothing",
    "hello: version and scene",
    "inspect: the exported speed, position and velocity; the children",
    "inspect: a missing node is an error",
    "inject_input + sample: 30 samples, the square moves about speed x 0.5, velocity.x reaches 300",
    "sample: a missing node gives nulls and an error, not a failure",
    "sample alone (no input): the keys were released, the square stands still",
    "one job at a time",
    "unknown key refused",
    "unknown step kind refused (no code path)",
    "set_temp: old and new values, a temp id",
    "the temporary speed takes effect",
    "revert_temp: every change undone, newest first, back to the original",
    "set_temp refuses a wrong type, an unknown property and a new resource",
    "pause: the game stops",
    "step: runs 5 frames and pauses again",
    "capture without a picture (headless) is an error, not an empty image",
    "unknown request refused",
]


@pytest.mark.parametrize("name", CHECKS)
def test_probe(report, name):
    c = report["checks"].get(name)
    assert c is not None, f"check did not run: {name}\n{report['_log'][-1500:]}"
    assert c["ok"], c["detail"]


def test_the_probe_writes_nothing_to_disk(report):
    assert report["_written"] == [], "files written: " + ", ".join(report["_written"])


def test_messages_match_the_probe_schema(report):
    from godotforge_runtime import schemas
    assert "hello" in report["messages"] and "reply" in report["messages"]
    assert set(report["messages"]) <= {"hello", "reply", "chunk"}
    assert not schemas.errors("probe.json#/$defs/hello", {"probe_version": 1, "engine": "4.7.2", "scene": "res://x.tscn"})


def test_the_probe_stands_alone():
    """It must load without the rest of the plugin (an export, or the project opened without GodotForge)."""
    src = PROBE.read_text(encoding="utf-8")
    assert "preload(" not in src and "res://addons/godotforge/" not in src.replace("res://addons/godotforge/probe", "")
    for banned in ("FileAccess.open", "DirAccess", "ResourceSaver", "OS.execute", "OS.create_process", "Expression", "str_to_var"):
        assert banned not in src, banned
