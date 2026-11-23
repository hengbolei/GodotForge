"""M5 step 3 (A5-1): ValidationRunner - validation copy, L1~L4, job object, timeouts, cancel, R-09 / R-10.

Runs the real pinned Godot on a temporary copy of tests/fixtures/m5_runner treated as the developer's project.
Skipped when the Godot binary is not installed."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from godotforge_runtime import procutil, schemas, validation
from godotforge_runtime.validation import ValidationBusy, ValidationRunner, run_process
from test_runner_gd import FIXTURE, GODOT, PLAYER, s06

pytestmark = pytest.mark.skipif(not GODOT.exists(), reason="pinned Godot binary not installed")
VR = "common.json#/$defs/ValidationReport"
ALL = ["L1", "L2", "L3", "L4"]


def project(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    p = tmp_path / "game"
    shutil.copytree(FIXTURE, p)
    for rel, text in (files or {}).items():
        (p / rel).parent.mkdir(parents=True, exist_ok=True)
        (p / rel).write_text(text, encoding="utf-8")
    return p


def tree_hash(p: Path) -> dict[str, str]:
    return {f.relative_to(p).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(p.rglob("*")) if f.is_file()}


class FakeEditor:
    def __init__(self, files=(), skipped=(), epoch=41):
        self.result = {"files": [{"path": k, "kind": "scene" if k.endswith(".tscn") else "script", "content": v,
                                  "sha256": hashlib.sha256(v.encode()).hexdigest()} for k, v in files],
                       "skipped": list(skipped), "new_epoch": epoch}

    async def unsaved(self):
        return self.result


def validate(proj: Path, tmp_path: Path, levels=ALL, tests=None, **kw) -> tuple[dict, list]:
    sent = []

    async def notify(method, params):
        sent.append((method, params))

    async def go():
        v = ValidationRunner(str(proj), tmp_path / "data", notify=notify, godot=GODOT, **kw)
        return await v.run(levels, tests=tests, session_id="s1")

    report = asyncio.run(go())
    assert not schemas.errors(VR, report), schemas.errors(VR, report)
    return report, sent


def issues(report, level=None, kind=None):
    return [i for i in report["issues"] if (level is None or i["level"] == level) and (kind is None or i["kind"] == kind)]


# ---- the correct project passes, and the developer's project is never touched ------------------------
def test_s06_passes_every_level_without_touching_the_project(tmp_path):
    proj = project(tmp_path)
    before = tree_hash(proj)
    report, sent = validate(proj, tmp_path, tests=[s06(k) for k in "DAWS"])
    assert report["overall_status"] == "passed", report["summary"]
    assert {lv: v["status"] for lv, v in report["levels"].items()} == dict.fromkeys(ALL, "passed")
    assert report["functional_validation"] is True and report["levels"]["L4"]["checked"] == 4
    assert report["levels"]["L2"]["checked"] >= 5 and report["levels"]["L1"]["checked"] >= 5
    assert [t["level"] for t in report["tests"]] == ["L3", "L4", "L4", "L4", "L4"]
    assert report["engine"]["version"].startswith("4.7.2") and len(report["engine"]["binary_sha256"]) == 64
    assert report["test_plan_sha256"] and report["target"]["project_sha256"] and report["seed"] == 7
    assert report["exit_code"] == 0 and not report["timed_out"] and not report["cancelled"]
    assert "未做功能验证" not in report["summary"]
    assert tree_hash(proj) == before, "the developer's project is untouched"
    assert not (proj / ".godot").exists() and not (proj / "godotforge_tests").exists()
    # progress, then the report, both valid on the wire
    assert [m for m, _ in sent] == ["validation.state"] * len(sent) and sent[-1][1]["state"] == "done"
    for _, p in sent:
        assert not schemas.errors("methods/validation.state.params.json", p), p


# ---- failures, with the real file and line ---------------------------------------------------------
def test_a_wrong_implementation_fails_l4_with_the_assertion_named(tmp_path):
    proj = project(tmp_path, {"scripts/player.gd": PLAYER.replace("* speed", "* 100.0")})
    report, _ = validate(proj, tmp_path, tests=[s06("D")])
    assert report["overall_status"] == "failed" and report["levels"]["L4"]["status"] == "failed"
    assert report["levels"]["L3"]["status"] == "passed"
    assert "半秒移动 speed × 0.5" in report["summary"] and report["functional_validation"] is True


def test_a08_injected_parse_error_names_file_and_line_then_the_fix_passes(tmp_path):
    proj = project(tmp_path, {"scripts/player.gd": PLAYER.replace("move_and_slide()", "move_and_slide(")})
    line = PLAYER.splitlines().index("\tmove_and_slide()") + 1
    report, _ = validate(proj, tmp_path, tests=[s06("D")])
    assert report["overall_status"] == "failed" and report["levels"]["L2"]["status"] == "failed"
    assert report["levels"]["L3"]["status"] == report["levels"]["L4"]["status"] == "not_run"
    hit = issues(report, "L2", "parse_error")
    assert hit and hit[0]["file"] == "res://scripts/player.gd" and hit[0]["line"] == line, report["issues"]
    assert "res://scripts/player.gd" in report["summary"] and f"第 {line} 行" in report["summary"]
    # repaired: the next validation syncs the change and passes
    (proj / "scripts/player.gd").write_text(PLAYER, encoding="utf-8")
    report, _ = validate(proj, tmp_path, tests=[s06("D")])
    assert report["overall_status"] == "passed", report["summary"]


def test_runtime_error_is_reported_at_l3_with_file_and_line(tmp_path):
    broken = PLAYER.replace("\tmove_and_slide()", "\tvar n = null\n\tn.queue_free()\n\tmove_and_slide()")
    line = broken.splitlines().index("\tn.queue_free()") + 1
    report, _ = validate(tmp_path_proj := project(tmp_path, {"scripts/player.gd": broken}), tmp_path, levels=["L1", "L2", "L3"])
    assert tmp_path_proj and report["overall_status"] == "failed" and report["levels"]["L3"]["status"] == "failed"
    assert any(i["file"] == "res://scripts/player.gd" and i.get("line") == line for i in issues(report, "L3", "runtime_error"))


def test_l1_finds_missing_input_actions_and_references(tmp_path):
    scene = (FIXTURE / "scenes/player.tscn").read_text(encoding="utf-8").replace("res://scripts/player.gd", "res://scripts/gone.gd")
    proj = project(tmp_path, {"scripts/player.gd": PLAYER.replace('"move_up"', '"jump_up"'), "scenes/broken.tscn": scene})
    report, _ = validate(proj, tmp_path, levels=["L1"])
    assert report["overall_status"] == "failed" and report["levels"]["L1"]["status"] == "failed"
    msgs = {(i["file"], i.get("line"), i["message"]) for i in issues(report, "L1", "structure")}
    assert ("res://scripts/player.gd", 7, "InputMap 中没有动作 jump_up") in msgs, msgs
    assert any(f == "res://scenes/broken.tscn" and "gone.gd" in m for f, _, m in msgs), msgs
    assert report["exit_code"] is None and report["engine"].get("version") is None, "L1 alone starts no engine"


# ---- the editor's unsaved changes are what is validated ---------------------------------------------
def test_unsaved_editor_buffers_are_validated_not_the_disk(tmp_path):
    proj = project(tmp_path)
    ed = FakeEditor(files=[("res://scripts/player.gd", PLAYER.replace("* speed", "* 100.0"))],
                    skipped=[{"path": "res://scenes/level.scn", "reason": "二进制场景（.scn）的未保存修改不会进入验证副本"}])
    report, _ = validate(proj, tmp_path, tests=[s06("D")], editor=ed)
    assert report["overall_status"] == "failed" and report["levels"]["L4"]["status"] == "failed"
    assert report["target"]["editor_epoch"] == 41
    assert any("level.scn" in i["message"] for i in issues(report, "L1", "warning"))
    assert (proj / "scripts/player.gd").read_text(encoding="utf-8") == PLAYER, "disk unchanged"
    # without the buffer, the same copy validates the disk again (the overlay does not stick)
    report, _ = validate(proj, tmp_path, tests=[s06("D")], editor=FakeEditor())
    assert report["overall_status"] == "passed", report["summary"]


def test_own_plugin_is_not_in_the_copy(tmp_path):
    godot = (FIXTURE / "project.godot").read_text(encoding="utf-8")
    proj = project(tmp_path, {
        "project.godot": godot + '\n[editor_plugins]\n\nenabled=PackedStringArray("res://addons/godotforge/plugin.cfg")\n',
        "addons/godotforge/plugin.cfg": '[plugin]\nname="GodotForge"\nscript="plugin.gd"\n',
        "addons/godotforge/plugin.gd": "@tool\nextends EditorPlugin\nfunc _enter_tree():\n\tpush_error('must not run')\n"})
    report, _ = validate(proj, tmp_path, levels=["L1", "L2"])
    copy = tmp_path / "data" / "validation" / "proj"
    assert not (copy / "addons" / "godotforge").exists()
    assert "addons/godotforge" not in (copy / "project.godot").read_text(encoding="utf-8")
    assert report["overall_status"] == "passed", report["summary"]


# ---- R-10: never "passed" for what did not run --------------------------------------------------------
def test_l4_without_tests_is_not_a_pass(tmp_path):
    report, _ = validate(project(tmp_path), tmp_path, tests=[])
    assert report["levels"]["L4"]["status"] == "skipped" and report["overall_status"] == "incomplete"
    assert report["functional_validation"] is False and "未做功能验证" in report["summary"]


def test_l1_to_l3_can_pass_but_say_no_functional_validation(tmp_path):
    report, _ = validate(project(tmp_path), tmp_path, levels=["L1", "L2", "L3"])
    assert report["overall_status"] == "passed" and report["functional_validation"] is False
    assert "未做功能验证" in report["summary"] and report["test_plan_sha256"] is None


def test_exit_code_zero_without_the_drivers_report_is_not_a_pass(tmp_path, monkeypatch):
    fake = tmp_path / "fake_runner.gd"
    fake.write_text("extends SceneTree\n\nfunc _initialize() -> void:\n\tquit(0)\n", encoding="utf-8")
    monkeypatch.setattr(validation, "RUNNER_SOURCE", fake)
    report, _ = validate(project(tmp_path), tmp_path, levels=["L3"])
    assert report["exit_code"] == 0 and report["overall_status"] == "error"
    assert report["levels"]["L3"]["status"] == "error" and issues(report, "L3", "missing_marker")


def test_a_driver_that_lies_about_the_plan_is_not_believed(tmp_path, monkeypatch):
    fake = tmp_path / "fake_runner.gd"
    fake.write_text('extends SceneTree\n\nfunc _initialize() -> void:\n\tvar r := ""\n\tfor a in OS.get_cmdline_user_args():\n'
                    '\t\tif a.begins_with("--report="):\n\t\t\tr = a.substr(9)\n'
                    '\tvar f := FileAccess.open(r, FileAccess.WRITE)\n'
                    '\tf.store_string(JSON.stringify({"complete": true, "plan_sha256": "0".repeat(64), "tests": [{"test_id": "test-l3-boot", "status": "passed", "assertions": []}], "errors": []}))\n'
                    '\tf.close()\n\tprint("GODOTFORGE_RUNNER_DONE ", "0".repeat(64))\n\tquit(0)\n', encoding="utf-8")
    monkeypatch.setattr(validation, "RUNNER_SOURCE", fake)
    report, _ = validate(project(tmp_path), tmp_path, levels=["L3"])
    assert report["overall_status"] == "error" and "Hash" in issues(report, "L3", "missing_marker")[0]["message"]


# ---- R-09: hangs, cancel, runaway output -> the process tree is gone -----------------------------------
HANG = """extends Node

func _ready() -> void:
\tvar pid := OS.create_process("cmd.exe", ["/c", "ping", "-n", "1000", "127.0.0.1"])
\tvar f := FileAccess.open("res://child_pid.txt", FileAccess.WRITE)
\tf.store_string(str(pid))
\tf.close()
\twhile true:
\t\tpass
"""


def _hang_project(tmp_path):
    return project(tmp_path, {"scripts/hang.gd": HANG, "scenes/hang.tscn": (
        '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://scripts/hang.gd" id="1"]\n\n'
        '[node name="Hang" type="Node"]\nscript = ExtResource("1")\n')})


def _child_pid(tmp_path) -> int:
    return int((tmp_path / "data" / "validation" / "proj" / "child_pid.txt").read_text())


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows")
def test_r09_a_hanging_scene_times_out_and_the_whole_tree_is_terminated(tmp_path):
    proj = _hang_project(tmp_path)
    t0 = time.monotonic()

    async def go():
        v = ValidationRunner(str(proj), tmp_path / "data", godot=GODOT, timeout_s=20)
        return await v.run(["L3"], scene="res://scenes/hang.tscn")

    report = asyncio.run(go())
    assert not schemas.errors(VR, report)
    assert report["overall_status"] == "timed_out" and report["timed_out"] and report["exit_code"] is None
    assert report["levels"]["L3"]["status"] == "error" and issues(report, "L3", "timeout")
    assert time.monotonic() - t0 < 35
    child = _child_pid(tmp_path)
    assert child > 0 and not procutil.is_process_alive(child), "the scene's child process was terminated too"


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows")
def test_r09_cancel_terminates_the_tree_and_reports_cancelled(tmp_path):
    proj = _hang_project(tmp_path)

    async def go():
        v = ValidationRunner(str(proj), tmp_path / "data", godot=GODOT, timeout_s=90)
        task = asyncio.create_task(v.run(["L3"], scene="res://scenes/hang.tscn"))
        pid_file = tmp_path / "data" / "validation" / "proj" / "child_pid.txt"
        for _ in range(600):
            if pid_file.exists() and pid_file.read_text():
                break
            await asyncio.sleep(0.05)
        assert v.cancel("val-other") is False and v.cancel() is True
        t0 = time.monotonic()
        report = await task
        return report, time.monotonic() - t0

    report, after_cancel = asyncio.run(go())
    assert report["overall_status"] == "cancelled" and report["cancelled"] and issues(report, "L3", "cancelled")
    assert after_cancel < 5, "terminated within the grace period"
    assert not procutil.is_process_alive(_child_pid(tmp_path))


def test_runaway_output_is_cut_off(tmp_path):
    noisy = "extends Node\n\nfunc _ready() -> void:\n\twhile true:\n\t\tprint(\"spam spam spam spam spam spam spam spam\")\n"
    proj = project(tmp_path, {"scripts/noisy.gd": noisy, "scenes/noisy.tscn": (
        '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://scripts/noisy.gd" id="1"]\n\n'
        '[node name="Noisy" type="Node"]\nscript = ExtResource("1")\n')})

    async def go():
        v = ValidationRunner(str(proj), tmp_path / "data", godot=GODOT, timeout_s=60, max_output=1024 * 1024)
        return await v.run(["L3"], scene="res://scenes/noisy.tscn")

    report = asyncio.run(go())
    assert report["overall_status"] == "error" and report["levels"]["L3"]["status"] == "error"
    assert any("上限" in i["message"] for i in issues(report, "L3", "engine_error"))


def test_one_validation_at_a_time(tmp_path):
    proj = _hang_project(tmp_path)

    async def go():
        v = ValidationRunner(str(proj), tmp_path / "data", godot=GODOT, timeout_s=60)
        task = asyncio.create_task(v.run(["L3"], scene="res://scenes/hang.tscn"))
        await asyncio.sleep(0.2)
        with pytest.raises(ValidationBusy):
            await v.run(["L1"])
        v.cancel()
        return await task

    assert asyncio.run(go())["overall_status"] == "cancelled"


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are Windows")
def test_run_process_leaves_no_process_behind_even_on_a_normal_exit(tmp_path):
    """A process that starts a grandchild and exits at once: the grandchild is terminated with the job."""
    code = ("import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(p.pid, flush=True)\n")
    r = run_process([sys.executable, "-c", code], str(tmp_path), 30, threading.Event())
    assert r.exit_code == 0 and not r.timed_out
    child = int(r.output.split()[0])
    for _ in range(50):
        if not procutil.is_process_alive(child):
            break
        time.sleep(0.05)
    assert not procutil.is_process_alive(child)


def test_godot_binary_prefers_the_console_build_next_to_the_editor(tmp_path, monkeypatch):
    gui = tmp_path / "Godot_v4.7.2-stable_win64.exe"
    gui.write_bytes(b"x")
    monkeypatch.setenv("GODOTFORGE_GODOT", str(gui))
    assert validation.godot_binary() == gui
    (tmp_path / "Godot_v4.7.2-stable_win64_console.exe").write_bytes(b"x")
    assert validation.godot_binary().name == "Godot_v4.7.2-stable_win64_console.exe"
    monkeypatch.setenv("GODOTFORGE_GODOT", str(tmp_path / "missing.exe"))
    assert validation.godot_binary() is None


def test_no_godot_is_an_error_not_a_pass(tmp_path):
    async def go():
        v = ValidationRunner(str(project(tmp_path)), tmp_path / "data", godot=tmp_path / "nope.exe")
        return await v.run(["L1", "L2"])

    report = asyncio.run(go())
    assert report["levels"]["L1"]["status"] == "passed" and report["levels"]["L2"]["status"] == "error"
    assert report["overall_status"] == "error"


def test_the_validation_copy_is_synced_incrementally(tmp_path):
    proj = project(tmp_path)
    dst = tmp_path / "copy"
    first = validation.sync_copy(proj, dst)
    assert first["copied"] == first["files"] > 0
    again = validation.sync_copy(proj, dst)
    assert again["copied"] == 0 and again["removed"] == 0
    (proj / "scripts/probe.gd").unlink()
    os.utime(proj / "scripts/player.gd", ns=(time.time_ns(), time.time_ns()))
    third = validation.sync_copy(proj, dst)
    assert third["copied"] == 1 and third["removed"] == 1 and not (dst / "scripts/probe.gd").exists()


def test_the_validation_copy_handles_paths_over_260_characters(tmp_path):
    """A tool's cache deep under .godot/ (or anywhere) must not stop validation (seen in M9 P9-2 on Windows, where
    the system-wide long-path setting is off by default)."""
    proj = project(tmp_path)
    deep = validation.long_path(proj).joinpath(".godot", "some_tool_cache", *(["a_rather_long_folder_name_" + str(i) for i in range(8)]))
    deep.mkdir(parents=True)
    (deep / "entry.json").write_text("{}", encoding="utf-8")
    assert len(str(proj / ".godot/some_tool_cache") ) + 8 * 27 > 260
    dst = tmp_path / "copy"
    out = validation.sync_copy(proj, dst)
    copied = validation.long_path(dst).joinpath(".godot", "some_tool_cache", *(["a_rather_long_folder_name_" + str(i) for i in range(8)]), "entry.json")
    assert copied.read_text(encoding="utf-8") == "{}" and out["copied"] == out["files"]
    assert validation.sync_copy(proj, dst)["copied"] == 0, "and incrementally"
    # the failure seen first: short paths in the project, a copy whose own root is deep (the data folder)
    far = tmp_path / ("d" * 120) / ("e" * 60) / "proj"
    out = validation.sync_copy(proj, far)
    assert out["copied"] == out["files"] and validation.long_path(far).joinpath(
        ".godot", "some_tool_cache", *(["a_rather_long_folder_name_" + str(i) for i in range(8)]), "entry.json").exists()
    if os.name == "nt":
        assert str(validation.long_path(tmp_path)).startswith("\\\\?\\")
        assert str(validation.long_path(Path("\\\\server\\share\\x"))).startswith("\\\\?\\UNC\\server")


def test_the_driver_never_runs_from_the_developers_project(tmp_path):
    """Even if the project ships its own godotforge_tests/runner.gd, the copy gets the protected one."""
    proj = project(tmp_path, {"godotforge_tests/runner.gd": "extends SceneTree\nfunc _initialize():\n\tquit(0)\n"})
    report, _ = validate(proj, tmp_path, levels=["L3"])
    copy = tmp_path / "data" / "validation" / "proj" / "godotforge_tests" / "runner.gd"
    assert copy.read_bytes() == validation.RUNNER_SOURCE.read_bytes()
    assert report["overall_status"] == "passed"


def test_subprocess_is_never_given_a_shell():
    src = Path(validation.__file__).read_text(encoding="utf-8")
    assert "shell=True" not in src and "os.system" not in src and "subprocess.run(" not in src
    assert subprocess  # (imported for symmetry with the runner tests)
