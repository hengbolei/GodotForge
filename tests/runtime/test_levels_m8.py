"""M8: execute mode's permission levels (task.start level) - manual / plan / auto - batched questions and the
project-wide permission to run project code. Table-driven over every model tool, then through the protocol
(real Runtime + Fake model + Mock Editor; every message checked against schemas/v2 by run()).

The rules, written from the plan rather than from the engine:
  manual  no plan needed; every change asks
  plan    a confirmed plan first (CP-PLAN); outside it asks (CP-SCOPE); inside it applies by itself
  auto    no plan needed; nothing asks
  every level: never refuses; project.godot changes keep their autonomy level (ask = CP-IMPACT); running project
  code asks CP-EXEC from the engine (the session's grant, the project's grant or the auto level answer it)."""

from __future__ import annotations

import itertools

import pytest

from test_execute import P, UI, edit, ended, note, tool_results
from test_policy import ARGS, CHANGE, PLANS, SCENE, CURRENT, TARGET, all_tools, kind_of  # noqa: F401  (fixture)
from test_exec_validation import VALIDATE, godot, grant, project
from test_sessions import env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime.policy import DEFAULTS, KEYS, PolicyEngine

XLEVELS = ("manual", "plan", "auto")
AUTONOMY = ("auto", "ask", "never")


def expected(spec, xlevel, autonomy, plan):
    risk = spec["risk_class"]
    if "execute" not in spec["modes"]:
        return ("deny", "POLICY_DENIED", None)
    if risk == "read_project":
        return ("deny", "POLICY_DENIED", None) if autonomy == "never" else ("allow", None, None)
    if risk in ("plan", "ask"):
        return ("allow", None, None)
    if risk == "run_game":
        return ("deny", "POLICY_DENIED", None) if autonomy == "never" else ("ask", None, "CP-EXEC")
    assert risk in CHANGE
    if autonomy == "never":
        return ("deny", "POLICY_DENIED", None)
    if xlevel == "plan":
        if plan == "none":
            return ("deny", "POLICY_REQUIRES_APPROVAL", "CP-PLAN")
        if plan == "other":
            return ("ask", None, "CP-SCOPE")
    if risk == "modify_project_godot":          # high impact: its autonomy level in every execute level
        return ("ask", None, "CP-IMPACT") if autonomy == "ask" else ("allow", None, None)
    return ("ask", None, None) if xlevel == "manual" else ("allow", None, None)


def test_every_level_follows_the_rules(all_tools):
    checked = 0
    for (tool, spec), xlevel, autonomy, plan in itertools.product(all_tools.items(), XLEVELS, AUTONOMY, PLANS):
        kind = kind_of(tool, spec, True)
        levels = dict(DEFAULTS)
        if kind in KEYS:
            levels[kind] = autonomy
        engine = PolicyEngine("execute", levels, level=xlevel)
        engine.active_scene = SCENE
        engine.current_script = CURRENT
        if plan == "covers":
            engine.confirm_plan([TARGET.get(tool, SCENE)])
        elif plan == "other":
            engine.confirm_plan(["res://something_else.gd"])
        d = engine.evaluate(tool, ARGS[tool])
        want = expected(spec, xlevel, autonomy if kind in KEYS else "auto", plan)
        assert (d.outcome, d.code, d.checkpoint) == want, (tool, xlevel, autonomy, plan, d)
        checked += 1
    assert checked == len(all_tools) * 3 * 3 * 3


def test_levels_only_touch_execute_mode_and_none_is_the_old_behaviour():
    assert PolicyEngine("suggest", dict(DEFAULTS), level="auto").level is None
    old = PolicyEngine("execute", dict(DEFAULTS))
    d = old.evaluate("script.edit", ARGS["script.edit"])
    assert (d.outcome, d.checkpoint) == ("deny", "CP-PLAN"), "no level: a plan first, as before M8"
    old.confirm_plan([CURRENT])
    assert old.evaluate("script.edit", ARGS["script.edit"]).outcome == "ask", "no level: the autonomy default (ask)"
    assert PolicyEngine("execute", {**DEFAULTS, "repair_after_failure": "never"}, level="auto").repair_level() == "never"
    assert PolicyEngine("execute", dict(DEFAULTS), level="auto").repair_level() == "auto"
    assert PolicyEngine("execute", dict(DEFAULTS), level="plan").repair_level() == "ask"


# ---- through the protocol ---------------------------------------------------------------------------------
OPTS = [{"id": "a", "label": "Shift"}, {"id": "b", "label": "双击"}]
BATCH = {"tool_calls": [{"name": "ask_developer", "arguments": {"questions": [
    {"id": "key", "question": "冲刺用哪个键？", "options": OPTS, "recommended": "a"},
    {"id": "speed", "question": "冲刺速度？", "options": [{"id": "x2", "label": "2 倍"}, {"id": "x3", "label": "3 倍"}], "recommended": "x2"}]}}]}
ONE = {"tool_calls": [{"name": "ask_developer", "arguments": {"question": "还有一个问题？", "options": OPTS}}]}


def plan(files=(P,)):
    return {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "调速度", "steps": [{"title": "改速度", "files": list(files)}], "acceptance": ["速度变快"]}}]}


async def start(ed, level, text="把速度改快一点"):
    return (await ed.start_task(text, mode="execute", level=level))["result"]["session_id"]


def waits(ed, sid):
    return [e.get("message") for e in ed.events if e["session_id"] == sid and e["type"] == "session_state"].count("waiting")


def test_plan_level_one_batched_question_a_plan_then_no_more_stops(env):
    script = [BATCH, ONE, plan(), {"tool_calls": [edit()]}, {"text": "已按 Shift、2 倍完成。"}]

    async def body(ed, fake):
        sid = await start(ed, "plan")
        q = await note(ed, "ask.question")
        assert [x["id"] for x in q["questions"]] == ["key", "speed"] and q["options"] == []
        bad = await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI,
                                              "answers": [{"id": "key", "option_id": "a"}]})
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "every question needs its answer"
        r = await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI,
                                            "answers": [{"id": "key", "option_id": "a"}, {"id": "speed", "option_id": None, "text": "2.5 倍"}]})
        assert r["result"]["state"] == "ANSWERED"
        p = await note(ed, "plan.proposed")
        assert "auto_confirmed" not in p
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert "var speed := 300" in ed.scripts[P], "inside the confirmed plan: applied without a review"
        step = await note(ed, "step.proposed")
        assert step["policy"] == {"level": "auto"}
        assert waits(ed, sid) == 2, "the developer decided twice: the questions, the plan"
        answers = tool_results(fake, 1)[-1]["answers"]
        assert answers == [{"id": "key", "option_id": "a", "text": ""}, {"id": "speed", "option_id": None, "text": "2.5 倍"}]
        second = tool_results(fake, 2)[-1]
        assert second["error"] == "POLICY_DENIED" and "集中问过一次" in second["message"]

    run(env, script, body)


def test_plan_level_no_design_question_after_the_plan_but_cp_repair_is_allowed(env):
    repair = {"tool_calls": [{"name": "ask_developer", "arguments": {"question": "验证没过，怎么修？", "options": OPTS,
                                                                     "checkpoint": "CP-REPAIR"}}]}
    script = [plan(), ONE, repair, {"text": "好。"}]

    async def body(ed, fake):
        sid = await start(ed, "plan")
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        q = await note(ed, "ask.question")
        assert q["checkpoint"] == "CP-REPAIR"
        await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI, "option_id": "a"})
        assert await ended(ed, sid) == "completed"
        assert "计划已经确认" in tool_results(fake, 2)[-1]["message"]

    run(env, script, body)


def test_manual_level_needs_no_plan_and_reviews_every_change(env):
    script = [{"tool_calls": [edit()]}, {"text": "已改为 300。"}]

    async def body(ed, fake):
        sid = await start(ed, "manual")
        step = await note(ed, "step.proposed")
        assert step["policy"] == {"level": "ask"} and "var speed := 200" in ed.scripts[P], "waits for the review"
        await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed" and "var speed := 300" in ed.scripts[P]
        assert waits(ed, sid) == 1
        assert not [m for m, _ in ed.notes if m == "plan.proposed"]

    run(env, script, body)


def test_auto_level_confirms_its_plan_applies_changes_and_still_asks_for_project_godot(env):
    dash = {"name": "input.configure", "arguments": {"action": "dash", "events": [{"type": "key", "key": "Shift"}]}}
    script = [plan(files=(P, "res://project.godot")), {"tool_calls": [edit()]}, {"tool_calls": [dash]}, {"text": "完成。"}]

    async def body(ed, fake):
        sid = await start(ed, "auto")
        p = await note(ed, "plan.proposed")
        assert p["auto_confirmed"] is True
        assert (await note(ed, "plan.state", lambda s: s["state"] == "CONFIRMED"))["plan_id"] == p["plan_id"]
        impact = await note(ed, "step.proposed", lambda s: s["policy"].get("checkpoint") == "CP-IMPACT")
        assert "var speed := 300" in ed.scripts[P], "the script change applied without asking"
        await ed.request("step.apply", {"session_id": sid, "step_id": impact["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert waits(ed, sid) == 1, "only the high-impact change waited"
        assert tool_results(fake, 1)[-1]["decision"] == "confirmed"

    run(env, script, body)


def test_a_batch_needs_an_editor_that_shows_it(env):
    async def body(ed, fake):
        sid = (await ed.start_task("加冲刺", mode="execute"))["result"]["session_id"]   # 2.11: no levels, no ask_batch
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["error"] == "UNSUPPORTED_OPERATION" and "一次只问一个" in out["message"]

    run(env, [BATCH, {"text": "好。"}], body, protocol_version="2.11.0-m7")


def test_the_project_option_is_offered_in_the_plan_level_only(env):
    async def body(ed, fake):
        sid = await start(ed, "manual")
        x = await note(ed, "exec.request")
        assert "project_option" not in x
        r = await ed.request("exec.grant", grant(sid, x["request_id"], "allow_project"))
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"

    run(env, [VALIDATE, {"text": "未验证。"}], body)


@godot
def test_allow_project_is_remembered_until_revoked(env):
    script = [VALIDATE, {"text": "通过。"}, VALIDATE, {"text": "通过。"}, VALIDATE, {"text": "未验证。"}]

    async def body(ed, fake):
        sid = await start(ed, "plan", "验证一下")
        x = await note(ed, "exec.request")
        assert x["project_option"] is True
        assert (await ed.request("exec.grant", grant(sid, x["request_id"], "allow_project")))["result"]["state"] == "GRANTED"
        assert await ended(ed, sid, timeout=120) == "completed"
        assert (await ed.request("policy.get", {}))["result"]["exec_project_granted"] is True
        sid2 = await start(ed, "plan", "再验证")
        assert await ended(ed, sid2, timeout=120) == "completed"
        assert len([1 for m, _ in ed.notes if m == "exec.request"]) == 1, "a new session is not asked again"
        r = await ed.request("policy.update", {"origin": UI, "exec_grant": "revoke"})
        assert r["result"]["exec_project_granted"] is False
        sid3 = await start(ed, "plan", "第三次")
        x3 = await note(ed, "exec.request", lambda p: p["session_id"] == sid3)
        await ed.request("exec.grant", grant(sid3, x3["request_id"], "deny"))
        assert await ended(ed, sid3) == "completed"

    run(env, script, body, project_root=project(env))


@godot
def test_auto_level_runs_project_code_without_asking(env):
    async def body(ed, fake):
        sid = await start(ed, "auto", "验证一下")
        assert await ended(ed, sid, timeout=120) == "completed"
        assert not [m for m, _ in ed.notes if m == "exec.request"]
        assert any(m == "validation.state" and p["state"] == "done" for m, p in ed.notes)

    run(env, [VALIDATE, {"text": "通过。"}], body, project_root=project(env))
