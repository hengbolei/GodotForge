"""M5 step 2 (P5-1): the protected test driver tools/test_runner/runner.gd, run in real headless Godot.

Each test copies tests/fixtures/m5_runner (a WASD square, the S-06 shape) to a temporary validation copy, puts the
runner in res://godotforge_tests/, optionally swaps in a broken implementation, and runs a declarative plan.
Skipped when the pinned Godot binary is not installed (engine/bin is not committed)."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from godotforge_runtime import schemas

REPO = Path(__file__).resolve().parents[2]
GODOT = REPO / "engine" / "bin" / "Godot_v4.7.2-stable_win64_console.exe"
RUNNER = REPO / "tools" / "test_runner" / "runner.gd"
FIXTURE = REPO / "tests" / "fixtures" / "m5_runner"

pytestmark = pytest.mark.skipif(not GODOT.exists(), reason="pinned Godot binary not installed")

# S-06 as the developer would confirm it: each direction moves the square by speed * 0.5 in half a second.
DIRS = {"D": ("x", 1), "A": ("x", -1), "S": ("y", 1), "W": ("y", -1)}


def s06(key: str, fps: int = 60) -> dict:
    axis, sign = DIRS[key]
    other = "y" if axis == "x" else "x"
    return {"test_id": f"test-wasd-{key.lower()}", "title": f"按 {key}", "scene": "res://scenes/player.tscn",
            "physics_fps": fps, "seed": 7, "timeout_s": 20, "steps": [
                {"do": "wait", "frames": 5},
                {"do": "record", "name": "p0", "node": ".", "property": "position"},
                {"do": "press", "keys": [key], "frames": fps // 2},
                {"do": "assert", "id": "moves", "label": f"按 {key} 移动", "node": ".", "property": "position",
                 "component": axis, "minus": "p0", "op": "gt" if sign > 0 else "lt", "expect": 0},
                {"do": "assert", "id": "speed", "label": "半秒移动 speed × 0.5", "node": ".", "property": "position",
                 "component": axis, "minus": "p0", "op": "approx",
                 "expect": {"from": {"node": ".", "property": "speed"}, "times": 0.5 * sign}, "tolerance": 0.1, "relative": True},
                {"do": "assert", "id": "straight", "label": "不偏向另一个轴", "node": ".", "property": "position",
                 "component": other, "minus": "p0", "op": "approx", "expect": 0, "tolerance": 0.5},
                {"do": "wait", "frames": 2},
                {"do": "assert", "id": "stops", "label": "松开后停下", "node": ".", "property": "velocity",
                 "component": "length", "op": "eq", "expect": 0}]}


def run(tmp_path: Path, tests: list[dict], files: dict[str, str] | None = None, timeout: float = 60) -> tuple[dict | None, str, int]:
    proj = tmp_path / "proj"
    if not proj.exists():
        shutil.copytree(FIXTURE, proj)
        (proj / "godotforge_tests").mkdir()
        shutil.copy2(RUNNER, proj / "godotforge_tests" / "runner.gd")
    for rel, text in (files or {}).items():
        (proj / rel).write_text(text, encoding="utf-8")
    for t in tests:
        assert not schemas.errors("common.json#/$defs/TestPlan", t), t["test_id"]
    plan, report = tmp_path / "plan.json", tmp_path / "report.json"
    plan.write_text(json.dumps({"tests": tests}, ensure_ascii=False), encoding="utf-8")
    report.unlink(missing_ok=True)
    fps = tests[0].get("physics_fps", 60) if tests else 60
    p = subprocess.run([str(GODOT), "--headless", "--fixed-fps", str(fps), "--path", str(proj),
                        "--script", "res://godotforge_tests/runner.gd", "--", f"--plan={plan}", f"--report={report}"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    out = p.stdout + p.stderr
    return (json.loads(report.read_text(encoding="utf-8")) if report.exists() else None), out, p.returncode


def by_id(result: dict) -> dict:
    return {a["id"]: a for a in result["assertions"]}


PLAYER = (FIXTURE / "scripts" / "player.gd").read_text(encoding="utf-8")


# ---- S-06: the correct implementation passes, wrong ones are told apart --------------------------------
def test_s06_correct_implementation_passes_all_four_directions(tmp_path):
    report, out, code = run(tmp_path, [s06(k) for k in "DAWS"])
    assert report["complete"] and code == 0 and "GODOTFORGE_RUNNER_DONE" in out
    assert [t["status"] for t in report["tests"]] == ["passed"] * 4, report["tests"]
    for t in report["tests"]:
        assert abs(abs(by_id(t)["speed"]["actual"]) - 150) < 0.01      # speed 300 for 30 ticks at 60 Hz
    assert report["errors"] == []


@pytest.mark.parametrize("name, body, failing", [
    # the Inspector value is ignored: moves, but at the wrong speed
    ("hard-coded speed", PLAYER.replace("* speed", "* 100.0"), {"speed"}),
    # velocity is computed and then thrown away: nothing moves
    ("velocity zeroed", PLAYER.replace("\tmove_and_slide()", "\tvelocity = Vector2.ZERO\n\tmove_and_slide()"), {"moves", "speed"}),
    # left and right swapped in the code
    ("axes swapped", PLAYER.replace('"move_left", "move_right"', '"move_right", "move_left"'), {"moves", "speed"}),
    # keeps sliding after the key is released
    ("never stops", PLAYER.replace("\tvelocity = Input", "\tvar v := Input").replace(" * speed\n", " * speed\n\tif v != Vector2.ZERO:\n\t\tvelocity = v\n"), {"stops"}),
])
def test_s06_wrong_implementations_fail_the_right_assertions(tmp_path, name, body, failing):
    report, _, code = run(tmp_path, [s06("D")], {"scripts/player.gd": body})
    t = report["tests"][0]
    assert t["status"] == "failed" and code == 1, (name, t)
    assert {a["id"] for a in t["assertions"] if a["status"] == "failed"} == failing, (name, t["assertions"])


def test_a_failed_assertion_says_what_the_value_did_during_the_test(tmp_path):
    """M6 step 8 (models CI): a jump test asserted after the player had landed; the message only said "actual
    -0.03", and the model concluded the key never reached the game. Now the message carries the range the value
    had (and when), next to the frame the assertion read it."""
    test = {"test_id": "test-late", "title": "断言太晚", "scene": "res://scenes/player.tscn", "physics_fps": 60,
            "timeout_s": 20, "steps": [
                {"do": "wait", "frames": 5},
                {"do": "record", "name": "p0", "node": ".", "property": "position"},
                {"do": "press", "keys": ["D"], "frames": 10},
                {"do": "wait", "frames": 20},
                {"do": "assert", "id": "still_moving", "label": "还在移动", "node": ".", "property": "velocity",
                 "component": "x", "op": "gt", "expect": 0},
                {"do": "assert", "id": "went_left", "label": "向左", "node": ".", "property": "position",
                 "component": "x", "minus": "p0", "op": "lt", "expect": 0}]}
    report, _, _ = run(tmp_path, [test])
    a = by_id(report["tests"][0])
    late, left = a["still_moving"], a["went_left"]
    assert late["status"] == "failed" and left["status"] == "failed", report["tests"][0]
    assert "断言在第 36 帧" in late["message"] and "最大 300" in late["message"], late["message"]
    assert "相对 p0 的变化最小 0" in left["message"] and "最大 50" in left["message"], left["message"]


def test_the_project_inputmap_is_what_is_tested(tmp_path):
    """Keys go through the real InputMap: rebinding move_right to the arrow key makes the D test fail, even though
    the movement code is unchanged."""
    godot = (FIXTURE / "project.godot").read_text(encoding="utf-8")
    line = next(ln for ln in godot.splitlines() if ln.startswith("move_right="))
    rebound = godot.replace(line, line.replace('"physical_keycode":68', '"physical_keycode":4194321'))
    report, _, _ = run(tmp_path, [s06("D")], {"project.godot": rebound})
    assert by_id(report["tests"][0])["moves"]["status"] == "failed"


# ---- errors with the real file and line --------------------------------------------------------------
def test_runtime_script_error_is_reported_with_its_file_and_line(tmp_path):
    broken = PLAYER.replace("\tmove_and_slide()", "\tvar n = null\n\tn.queue_free()\n\tmove_and_slide()")
    line = broken.splitlines().index("\tn.queue_free()") + 1
    report, _, _ = run(tmp_path, [s06("D")], {"scripts/player.gd": broken})
    t = report["tests"][0]
    assert t["status"] in ("failed", "error")
    hits = [e for e in t["errors"] if e["file"] == "res://scripts/player.gd" and e["line"] == line]
    assert hits and hits[0]["kind"] == "script_error", t["errors"][:3]


def test_errors_alone_make_a_test_an_error_even_when_assertions_hold(tmp_path):
    """A script error that does not break the asserted behaviour is still not a pass."""
    noisy = PLAYER.replace("\tmove_and_slide()", "\tmove_and_slide()\n\tif velocity.x > 0:\n\t\tpush_error(\"boom\")")
    report, _, code = run(tmp_path, [s06("D")], {"scripts/player.gd": noisy})
    t = report["tests"][0]
    assert all(a["status"] == "passed" for a in t["assertions"])
    assert t["status"] == "error" and "res://scripts/player.gd" in t["message"] and code == 1


def test_parse_error_blocks_the_test_and_names_the_file(tmp_path):
    report, _, _ = run(tmp_path, [s06("D")], {"scripts/player.gd": PLAYER.replace("move_and_slide()", "move_and_slide(")})
    t = report["tests"][0]
    assert t["status"] == "error"
    assert any(e["file"].endswith("scripts/player.gd") and e["line"] > 0 for e in report["errors"]), report["errors"][:5]
    assert all(a["status"] == "blocked" for a in t["assertions"]) and len(t["assertions"]) == 4


def test_missing_input_action_is_an_engine_error(tmp_path):
    report, _, _ = run(tmp_path, [s06("D")], {"scripts/player.gd": PLAYER.replace('"move_right"', '"move_rigth"')})
    t = report["tests"][0]
    assert t["status"] in ("failed", "error")
    assert any("move_rigth" in e["message"] for e in t["errors"])


# ---- determinism, isolation, timeouts ----------------------------------------------------------------
def _probe(test_id: str, seed: int) -> dict:
    return {"test_id": test_id, "title": "probe", "scene": "res://scenes/probe.tscn", "seed": seed, "physics_fps": 30,
            "steps": [{"do": "press", "keys": ["Space"], "frames": 4}, {"do": "wait", "frames": 1},
                      {"do": "assert", "id": "held", "label": "按住 4 帧", "node": ".", "property": "space_down_ticks", "op": "eq", "expect": 4},
                      {"do": "assert", "id": "unhandled", "label": "_unhandled_input 收到一次按下", "node": ".", "property": "unhandled_keys", "op": "eq", "expect": 1},
                      {"do": "assert", "id": "autoload", "label": "自动加载可用", "node": ".", "property": "autoload_ok", "op": "eq", "expect": True},
                      {"do": "assert", "id": "roll", "label": "随机数", "node": ".", "property": "roll", "op": "exists"}]}


def test_seed_frames_and_input_paths_are_fixed(tmp_path):
    tests = [_probe("test-a", 7), _probe("test-b", 7), _probe("test-c", 8)]
    report, _, code = run(tmp_path, tests)
    assert code == 0 and [t["status"] for t in report["tests"]] == ["passed"] * 3, report["tests"]
    # the same seed gives the same random number in a fresh scene; another seed does not
    rolls = []
    for i in range(2):
        r, _, _ = run(tmp_path, [{**_probe("test-a", 7), "steps": [
            {"do": "wait", "frames": 1},
            {"do": "assert", "id": "roll", "label": "随机数", "node": ".", "property": "roll", "op": "lt", "expect": -1}]}])
        rolls.append(by_id(r["tests"][0])["roll"]["actual"])
    assert rolls[0] == rolls[1]
    r, _, _ = run(tmp_path, [{**_probe("test-a", 8), "steps": [
        {"do": "assert", "id": "roll", "label": "随机数", "node": ".", "property": "roll", "op": "lt", "expect": -1}]}])
    assert by_id(r["tests"][0])["roll"]["actual"] != rolls[0]


def test_each_test_starts_fresh_with_keys_released(tmp_path):
    held = {**s06("D"), "test_id": "test-held", "steps": [{"do": "press", "keys": ["D"], "frames": 10}]}
    after = {**s06("D"), "test_id": "test-after", "steps": [
        {"do": "wait", "frames": 3},
        {"do": "assert", "id": "origin", "label": "新实例在原点", "node": ".", "property": "position", "component": "length", "op": "eq", "expect": 0},
        {"do": "assert", "id": "still", "label": "没有按键", "node": ".", "property": "velocity", "component": "length", "op": "eq", "expect": 0}]}
    report, _, _ = run(tmp_path, [held, after])
    assert [t["status"] for t in report["tests"]] == ["passed", "passed"], report["tests"]


def test_a_test_that_overruns_its_time_is_an_error_and_the_rest_still_run(tmp_path):
    slow = PLAYER.replace("\tmove_and_slide()", "\tmove_and_slide()\n\tOS.delay_msec(50)")
    hang = {**s06("D"), "test_id": "test-slow", "timeout_s": 1, "steps": [
        {"do": "wait", "frames": 200},
        {"do": "assert", "id": "never", "label": "不会运行", "node": ".", "property": "speed", "op": "gt", "expect": 0}]}
    probe = _probe("test-next", 1)
    report, _, code = run(tmp_path, [hang, probe], {"scripts/player.gd": slow})
    t0, t1 = report["tests"]
    assert t0["status"] == "error" and "超时" in t0["message"] and by_id(t0)["never"]["status"] == "blocked"
    assert t1["status"] == "passed" and code == 1


# ---- what the report says when things are wrong ------------------------------------------------------
def test_bad_references_are_errors_not_passes(tmp_path):
    t = {**s06("D"), "test_id": "test-refs", "steps": [
        {"do": "wait", "frames": 1},
        {"do": "assert", "id": "no_node", "label": "节点", "node": "Missing", "property": "position", "component": "x", "op": "eq", "expect": 0},
        {"do": "assert", "id": "no_prop", "label": "属性", "node": ".", "property": "sped", "op": "gt", "expect": 0},
        {"do": "assert", "id": "no_record", "label": "记录", "node": ".", "property": "position", "component": "x", "minus": "p9", "op": "eq", "expect": 0},
        {"do": "assert", "id": "vector", "label": "向量不指定分量", "node": ".", "property": "position", "op": "eq", "expect": 0},
        {"do": "assert", "id": "exists", "label": "节点存在", "node": "Shape", "property": "shape", "op": "exists"},
        {"do": "assert", "id": "not_exists", "label": "节点不存在", "node": "Gone", "property": "shape", "op": "exists"}]}
    report, _, code = run(tmp_path, [t])
    a = by_id(report["tests"][0])
    assert {k: v["status"] for k, v in a.items()} == {"no_node": "error", "no_prop": "error", "no_record": "error",
                                                      "vector": "error", "exists": "passed", "not_exists": "failed"}
    assert report["tests"][0]["status"] == "error" and code == 1


def test_a_change_with_no_expect_is_compared_with_zero(tmp_path):
    # models write "the change since p0 is < ..." and leave the number out; that means "it went down" (M10 run)
    t = {**s06("D"), "test_id": "test-change", "steps": [
        {"do": "record", "name": "p0", "node": ".", "property": "position", "component": "x"},
        {"do": "press", "keys": ["D"], "frames": 20},
        {"do": "assert", "id": "moved_right", "label": "向右", "node": ".", "property": "position", "component": "x", "minus": "p0", "op": "gt"},
        {"do": "assert", "id": "not_left", "label": "不向左", "node": ".", "property": "position", "component": "x", "minus": "p0", "op": "lt"},
        {"do": "assert", "id": "no_expect", "label": "没有期望值", "node": ".", "property": "speed", "op": "lt"},
        {"do": "assert", "id": "method", "label": "方法", "node": ".", "property": "is_on_floor", "op": "eq", "expect": True}]}
    report, _, _ = run(tmp_path, [t])
    a = by_id(report["tests"][0])
    assert {k: v["status"] for k, v in a.items()} == {"moved_right": "passed", "not_left": "failed", "no_expect": "error",
                                                      "method": "error"}
    assert "期望值" in a["no_expect"]["message"] and "是方法" in a["method"]["message"]


def test_unloadable_scene_is_an_error(tmp_path):
    report, _, code = run(tmp_path, [{**s06("D"), "scene": "res://scenes/nope.tscn"}])
    t = report["tests"][0]
    assert t["status"] == "error" and "nope.tscn" in t["message"] and code == 1


def test_report_carries_the_plan_hash_and_is_only_complete_at_the_end(tmp_path):
    report, out, _ = run(tmp_path, [s06("D")])
    plan_bytes = (tmp_path / "plan.json").read_bytes()
    assert report["plan_sha256"] == hashlib.sha256(plan_bytes).hexdigest()
    assert report["complete"] is True and report["engine"].startswith("4.7.2")
    assert not (tmp_path / "report.json.tmp").exists()
    assert f"GODOTFORGE_RUNNER_DONE {report['plan_sha256']}" in out


def test_a_broken_plan_file_still_writes_a_report_that_says_so(tmp_path):
    run(tmp_path, [s06("D")])
    (tmp_path / "plan.json").write_text("{not json", encoding="utf-8")
    p = subprocess.run([str(GODOT), "--headless", "--path", str(tmp_path / "proj"), "--script", "res://godotforge_tests/runner.gd",
                        "--", f"--plan={tmp_path / 'plan.json'}", f"--report={tmp_path / 'report.json'}"],
                       capture_output=True, text=True, timeout=60)
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["tests"] == [] and report["errors"][0]["kind"] == "runner_error" and p.returncode == 1


# ---- the plan is data --------------------------------------------------------------------------------
def test_the_runner_has_no_way_to_run_plan_content_as_code():
    """The protected runner reads values and sends key events; nothing in it evaluates, calls or loads by a name
    taken from the plan, other than loading the plan's res:// scene."""
    src = RUNNER.read_text(encoding="utf-8")
    for banned in ("Expression", "str_to_var", "callv", ".call(", "call_deferred(", "OS.execute", "OS.create_process",
                   "OS.shell_open", "GDScript.new", "set_script", "load(str", "Callable("):
        assert banned not in src, banned
    # two loads: the plan's scene, and the L2 check of a listed res:// file (never the runner's own folder)
    assert src.count("ResourceLoader.load(") == 2 and 'path.begins_with("res://")' in src
    assert 'path.begins_with("res://godotforge_tests/")' in src


def test_unknown_step_kinds_are_refused_at_run_time_too(tmp_path):
    """The Runtime validates plans against the schema first; the runner still refuses what it does not know."""
    t = copy.deepcopy(s06("D"))
    t["steps"].insert(1, {"do": "eval", "code": "get_tree().quit()"})
    (tmp_path / "x").mkdir()
    proj = tmp_path / "x"
    shutil.copytree(FIXTURE, proj / "proj")
    (proj / "proj" / "godotforge_tests").mkdir()
    shutil.copy2(RUNNER, proj / "proj" / "godotforge_tests" / "runner.gd")
    (proj / "plan.json").write_text(json.dumps({"tests": [t]}), encoding="utf-8")
    subprocess.run([str(GODOT), "--headless", "--path", str(proj / "proj"), "--script", "res://godotforge_tests/runner.gd",
                    "--", f"--plan={proj / 'plan.json'}", f"--report={proj / 'report.json'}"], capture_output=True, timeout=60)
    r = json.loads((proj / "report.json").read_text(encoding="utf-8"))["tests"][0]
    assert r["status"] == "error" and "eval" in r["message"]
    assert all(a["status"] == "blocked" for a in r["assertions"])
