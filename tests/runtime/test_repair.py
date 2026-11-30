"""M5 step 5 (A5-2): confirmed tests in the plan, locked; the repair flow after a failed validation (CP-REPAIR)
and the auto-repair budget. Real Runtime + Fake model + Mock Editor; the full loop runs the real Godot."""

from __future__ import annotations

import copy

import pytest

from godotforge_runtime.agent.collab import MAX_AUTO_REPAIR_ROUNDS, Collaboration
from godotforge_runtime.policy import PolicyEngine
from test_exec_validation import grant, godot, project
from test_execute import UI, note, tool_results
from test_recovery import restart
from test_runner_gd import FIXTURE, PLAYER, s06
from test_sessions import env, run  # noqa: F401  (env is a fixture)

PG = "res://scripts/player.gd"
SLOW = PLAYER.replace("* speed", "* 100.0")          # ignores the Inspector's speed: the S-06 speed test fails


def plan_with(tests, files=(PG,)):
    return {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "WASD 方块", "steps": [{"title": "玩家脚本", "files": list(files)}],
        "acceptance": ["按 D 半秒移动 speed × 0.5"], "tests": tests}}]}


def call(name, **args):
    return {"tool_calls": [{"name": name, "arguments": args}]}


FIX = call("script.edit", path=PG, old_text="* 100.0", new_text="* speed")
REPAIR_Q = call("ask_developer", question="验证失败：速度没有用 Inspector 的值（scripts/player.gd 第 7 行写死了 100）。怎么修？",
                checkpoint="CP-REPAIR", options=[{"id": "fix", "label": "改回 * speed"}, {"id": "stop", "label": "先停下"}],
                recommended="fix")


async def start(ed, text="做一个 WASD 方块"):
    return (await ed.start_task(text, mode="execute"))["result"]["session_id"]


async def ended(ed, sid, timeout=30.0):
    e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                            and e.get("message") in ("completed", "failed", "cancelled"), timeout)
    return e["message"]


# ---- the plan carries its tests ------------------------------------------------------------------------
def test_tests_are_shown_with_the_plan_and_reported_locked_once_confirmed(env):
    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        assert [t["test_id"] for t in p["tests"]] == ["test-wasd-d"] and p["tests"][0]["steps"][2]["keys"] == ["D"]
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["decision"] == "confirmed" and out["tests"] == ["test-wasd-d"] and "锁定" in out["message"]

    run(env, [plan_with([s06("D")]), {"text": "好。"}], body)


def test_bad_tests_are_refused_before_the_developer_sees_the_plan(env):
    dup = [s06("D"), s06("D")]
    outside = [{**s06("D"), "scene": "res://.godot/imported/x.tscn"}]

    async def body(ed, fake):
        sid = await start(ed)
        assert await ended(ed, sid) == "completed"
        assert not [m for m, _ in ed.notes if m == "plan.proposed"]
        assert "不能重复" in tool_results(fake, 1)[-1]["message"]
        assert tool_results(fake, 2)[-1]["error"] == "INVALID_ARGUMENT"

    run(env, [plan_with(dup), plan_with(outside), {"text": "好。"}], body)


def test_the_plan_card_with_its_tests_survives_a_runtime_restart(env):
    async def before(ed):
        sid = await start(ed)
        return sid, await note(ed, "plan.proposed")

    async def after(ed, fake, value):
        sid, p = value
        again = await note(ed, "plan.proposed")
        assert again == p and again["tests"][0]["test_id"] == "test-wasd-d"
        await ed.request("plan.reject", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"

    restart(env, [plan_with([s06("D")]), {"text": "好。"}], before, after)


# ---- the repair gate and its budget (no engine) ---------------------------------------------------------
def _collab(level: str) -> Collaboration:
    return Collaboration(None, "s1", PolicyEngine("execute", {"repair_after_failure": level}))


def _report(status: str, functional=True) -> dict:
    return {"overall_status": status, "functional_validation": functional}


def test_ask_needs_a_cp_repair_answer_before_any_edit():
    c = _collab("ask")
    assert c.repair_gate() is None, "no failure, no gate"
    msg = c.validated(_report("failed"))
    assert "CP-REPAIR" in msg and "不能修改已确认的测试" in msg
    blocked = c.repair_gate()
    assert blocked["error"] == "POLICY_REQUIRES_APPROVAL" and blocked["checkpoint"] == "CP-REPAIR"
    c.repair["needed"] = False            # what answering a CP-REPAIR question does (collab._answered)
    assert c.repair_gate() is None
    c.validated(_report("failed"))
    assert c.repair_gate() is not None, "each failure needs the developer's direction again"
    c.validated(_report("passed"))
    assert c.repair_gate() is None and c.repair == {"needed": False, "failures": 0}


def test_auto_repairs_within_the_budget_then_stops():
    c = _collab("auto")
    for n in range(1, MAX_AUTO_REPAIR_ROUNDS + 1):
        msg = c.validated(_report("failed"))
        assert f"第 {n} / {MAX_AUTO_REPAIR_ROUNDS} 轮" in msg and c.repair_gate() is None
    msg = c.validated(_report("failed"))
    assert "用完" in msg and c.repair_gate()["error"] == "BUDGET_EXCEEDED"


@pytest.mark.parametrize("level", ["ask", "auto"])
def test_validating_again_with_nothing_changed_is_refused(level):
    """M10 (live S-03): after a failed validation the model re-ran it three times with nothing changed, until the
    turn limit. The same input gives the same result: the Runtime says so instead of running it."""
    c = _collab(level)
    assert c.exec_precheck({}) is None, "the first validation runs"
    c.validated(_report("failed"))
    out = c.exec_precheck({})
    assert out is not None and "没有应用任何修改" in out["message"] and "测试本身" in out["message"]
    c.checks["changes"] += 1                      # what an applied change group does (collab, step applied)
    assert c.exec_precheck({}) is None, "after a change, validating again is the point"
    c.validated(_report("passed"))
    assert c.exec_precheck({}) is None, "after a pass, nothing is refused"


def test_never_repairs():
    c = _collab("never")
    assert "不要修改任何文件" in c.validated(_report("timed_out"))
    assert c.repair_gate()["error"] == "POLICY_DENIED"


def test_passing_without_l4_says_so_and_cancel_is_not_a_failure():
    c = _collab("ask")
    assert "未做功能验证" in c.validated(_report("passed", functional=False))
    assert "取消" in c.validated(_report("cancelled")) and c.repair_gate() is None


# ---- the whole loop (real Godot) ----------------------------------------------------------------------------
@godot
def test_failed_validation_cp_repair_fix_and_revalidation(env):
    """Plan with the S-06 test -> confirmed -> the implementation ignores the Inspector's speed -> validate.run fails
    L4 -> an edit before asking is refused -> CP-REPAIR question answered -> the fix is reviewed and applied (it is
    in the editor's buffer, unsaved) -> the second validation, not asked again, validates the buffer and passes."""
    script = [plan_with([s06("D")]), call("validate.run", reason="完成后验证"), FIX, REPAIR_Q, FIX,
              call("validate.run", reason="修复后重新验证"), {"text": "已修复，L1~L4 全部通过。"}]

    async def body(ed, fake):
        ed.scripts[PG] = SLOW
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        x = await note(ed, "exec.request")
        assert x["levels"] == ["L1", "L2", "L3", "L4"] and x["tests"] == ["test-wasd-d"]
        await ed.request("exec.grant", grant(sid, x["request_id"]))
        q = await note(ed, "ask.question", timeout=120)
        assert q["checkpoint"] == "CP-REPAIR"
        first = tool_results(fake, 2)[-1]
        assert first["report"]["overall_status"] == "failed" and first["report"]["levels"]["L4"]["status"] == "failed"
        assert first["report"]["functional_validation"] is True and "CP-REPAIR" in first["message"]
        refused = tool_results(fake, 3)[-1]
        assert refused["error"] == "POLICY_REQUIRES_APPROVAL", "no edit before the developer chose a direction"
        assert not ed.groups_received
        await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI, "option_id": "fix"})
        step = await note(ed, "step.proposed")
        r = await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        assert r["result"]["state"] == "APPLIED"
        ed.unsaved_content[PG] = ed.scripts[PG]          # the fix sits in the editor's buffer, not on disk
        assert await ended(ed, sid, timeout=120) == "completed"
        second = tool_results(fake, 6)[-1]
        assert second["report"]["overall_status"] == "passed" and second["report"]["functional_validation"] is True, second["report"]["summary"]
        assert [m for m, _ in ed.notes].count("exec.request") == 1
        assert (FIXTURE / "scripts/player.gd").read_text(encoding="utf-8") == PLAYER

    run(env, script, body, project_root=project(env, {"scripts/player.gd": SLOW}))


@godot
def test_the_developers_validation_runs_the_sessions_confirmed_tests(env):
    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        r = await ed.request("validation.run", {"origin": UI, "session_id": sid})
        rid = r["result"]["report_id"]
        done = await note(ed, "validation.state", lambda m: m["report_id"] == rid and m["state"] == "done", timeout=120)
        rep = done["report"]
        assert rep["overall_status"] == "passed" and rep["functional_validation"] is True
        assert [t["test_id"] for t in rep["tests"] if t["level"] == "L4"] == ["test-wasd-d", "test-wasd-w"]
        bad = await ed.request("validation.run", {"origin": UI, "session_id": sid, "tests": ["test-other"]})
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, [plan_with([s06("D"), s06("W")]), {"text": "好。"}], body, project_root=project(env))


def test_a_confirmed_test_cannot_be_changed_except_by_a_new_plan(env):
    """The model has no tool that edits a test; a changed test is a new plan the developer confirms again."""
    weaker = copy.deepcopy(s06("D"))
    weaker["steps"] = [s for s in weaker["steps"] if s.get("id") != "speed"]

    async def body(ed, fake):
        sid = await start(ed)
        p1 = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p1["plan_id"], "origin": UI})
        p2 = await note(ed, "plan.proposed", lambda m: m["plan_id"] != p1["plan_id"])
        assert p2["revision_of"] == p1["plan_id"] and len(p2["tests"][0]["steps"]) == len(p1["tests"][0]["steps"]) - 1
        assert (await note(ed, "plan.state", lambda m: m["plan_id"] == p1["plan_id"] and m["state"] == "ABANDONED"))
        await ed.request("plan.reject", {"session_id": sid, "plan_id": p2["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        # the tests of a plan that was not confirmed cannot be run
        out = tool_results(fake, 3)[-1]
        assert out["error"] == "INVALID_ARGUMENT" and "test-wasd-d" in out["message"]

    run(env, [plan_with([s06("D")]), plan_with([weaker]), call("validate.run", tests=["test-wasd-d"]), {"text": "好。"}], body)


@pytest.mark.parametrize("tool", ["script.create", "script.edit"])
def test_the_runner_folder_is_not_the_models(tool):
    """res://godotforge_tests/ only ever exists in the validation copy; the model cannot write there either."""
    args = {"path": "res://godotforge_tests/runner.gd", "content": "extends SceneTree"} if tool == "script.create" else \
        {"path": "res://godotforge_tests/runner.gd", "old_text": "a", "new_text": "b"}
    e = PolicyEngine("execute", {"create_file": "auto", "edit_other_script": "auto"}, enforce_plan=False)
    d = e.evaluate(tool, args)
    assert d.outcome == "deny" and d.stage == "path" and "测试驱动器" in d.reason, d
    assert e.evaluate(tool, {**args, "path": "res://scripts/x.gd"}).outcome == "allow"


# ---- a plan with tests is validated before the run ends (M5 step 8, found in the live S-06 run) ----------------
def test_a_plan_with_tests_is_reminded_to_validate_once_before_ending(env):
    """The model applies its step and stops without running the confirmed tests: the Runtime reminds it once. Here
    the developer then declines to run project code, so nothing runs and there is no second reminder."""
    edit = call("script.edit", path="res://player.gd", old_text="var speed := 200", new_text="var speed := 300")
    script = [plan_with([s06("D")], files=("res://player.gd",)), edit, {"text": "完成了。"},
              call("validate.run", reason="按提醒验证"), {"text": "没有授权运行，未做引擎验证。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        step = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        x = await note(ed, "exec.request")
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"
        reminders = [e for e in ed.events if e["session_id"] == sid and "功能测试还没有运行" in e.get("message", "")]
        assert len(reminders) == 1 and len(fake.calls) == 5
        assert any("[GodotForge] 计划中有已确认的功能测试" in m.get("content", "") for m in fake.calls[3]["messages"] if m["role"] == "user")

    run(env, script, body)


def test_no_reminder_without_tests_or_without_changes(env):
    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert not [e for e in ed.events if "功能测试还没有运行" in e.get("message", "")], "nothing changed: nothing to validate"
        # (the unfinished plan step is reminded about as before; only the validation reminder must not come)

    run(env, [plan_with([s06("D")], files=("res://player.gd",)), {"text": "先这样。"}], body)


def test_new_value_types_match_what_the_editor_reports():
    """Found in the live S-06: a colour (32-bit floats in the editor) and a new embedded resource were flagged as
    "the change differs from the proposal" although they were applied as proposed."""
    from godotforge_runtime.agent.suggest import _value_same as same
    assert same({"type": "Color", "r": 0.2, "g": 0.4, "b": 1}, {"type": "Color", "r": 0.20000000298023224, "g": 0.4000000059604645, "b": 1.0, "a": 1.0})
    assert same({"type": "Resource", "class": "RectangleShape2D", "properties": {}}, {"type": "Object", "class": "RectangleShape2D", "path": ""})
    assert not same({"type": "Resource", "class": "RectangleShape2D"}, {"type": "Object", "class": "CircleShape2D", "path": ""})
    assert same({"type": "PackedVector2Array", "items": [{"x": -16, "y": -16}]}, {"type": "PackedVector2Array", "items": [{"x": -16.0, "y": -16.0}]})
    assert not same({"type": "Vector2", "x": 1, "y": 2}, {"type": "Vector2", "x": 1, "y": 3})
    assert not same({"type": "Color", "r": 0.2, "g": 0.4, "b": 1}, {"type": "Color", "r": 0.2, "g": 0.4, "b": 0.9, "a": 1})
