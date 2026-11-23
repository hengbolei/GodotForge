"""Execute mode (M3 step 3, A3-1): plan, questions, step reviews - real Runtime + Fake model + Mock Editor.
Every message of every test is checked against schemas/v2 by the harness (run())."""

from __future__ import annotations

import asyncio
import json

from test_sessions import PLAYER_GD, env, run  # noqa: F401  (env is a fixture)

UI = {"kind": "ui", "widget": "dock", "action": "x"}
P = "res://player.gd"
READ = {"tool_calls": [{"name": "script.read", "arguments": {"path": P}}]}
QUESTION = {"tool_calls": [{"name": "ask_developer", "arguments": {
    "question": "速度改成多少？", "options": [{"id": "fast", "label": "300", "pros": "更灵活"}, {"id": "slow", "label": "250"}],
    "recommended": "fast", "checkpoint": "CP-DECISION"}}]}


def plan(files=(P,), summary="调整速度"):
    return {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": summary, "steps": [{"title": "改速度", "files": list(files)}], "acceptance": ["速度变快"]}}]}


def edit(old="var speed := 200", new="var speed := 300", path=P):
    return {"name": "script.edit", "arguments": {"path": path, "old_text": old, "new_text": new}}


async def note(ed, method, pred=lambda p: True, timeout=30.0):
    """The newest notification of `method` matching pred (waits for it). The limit is generous: ci.ps1 runs test
    files side by side, and a step after a validation run or a Runtime restart can take over 10 s under that load."""
    for _ in range(int(timeout * 20)):
        hits = [p for m, p in ed.notes if m == method and pred(p)]
        if hits:
            return hits[-1]
        await asyncio.sleep(0.05)
    raise AssertionError(f"no {method} within {timeout}s; notes: {[m for m, _ in ed.notes]}")


async def start(ed, text="把速度改快一点"):
    r = await ed.start_task(text, mode="execute")
    return r["result"]["session_id"]


async def ended(ed, sid, timeout=30.0):
    e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                            and e.get("message") in ("completed", "failed", "cancelled"), timeout)
    return e["message"]


def tool_results(fake, call):
    # (older results may have been replaced by a stub to save context: agent/context.py compact_run)
    return [json.loads(m["content"]) for m in fake.calls[call]["messages"] if m["role"] == "tool"
            and not m["content"].startswith("[较早的工具结果已省略")]


# ---- the whole flow ------------------------------------------------------------------------------
def test_question_plan_reviewed_step_and_summary(env):
    script = [READ, QUESTION, plan(), {"tool_calls": [edit()]}, {"text": "已把 res://player.gd:3 的速度改为 300。"}]

    async def body(ed, fake):
        sid = await start(ed)
        q = await note(ed, "ask.question")
        assert q["checkpoint"] == "CP-DECISION" and [o["id"] for o in q["options"]] == ["fast", "slow"]
        assert ed.groups_received == [] and ed.scripts[P] == PLAYER_GD
        assert (await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI,
                                                "option_id": "fast", "text": "就 300"}))["result"]["state"] == "ANSWERED"
        assert (await note(ed, "ask.state"))["state"] == "ANSWERED"

        p = await note(ed, "plan.proposed")
        assert p["steps"][0]["files"] == [P] and p["steps"][0]["status"] == "pending"
        assert ed.groups_received == [], "nothing before the plan is confirmed"
        assert (await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI}))["result"]["state"] == "CONFIRMED"

        step = await note(ed, "step.proposed")
        assert step["plan_id"] == p["plan_id"] and step["plan_step"] == 1 and step["policy"] == {"level": "ask"}
        assert ed.scripts[P] == PLAYER_GD, "a confirmed plan is not an approval of each change"
        r = await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        assert r["result"]["state"] == "APPLIED"
        assert await ended(ed, sid) == "completed"
        assert "var speed := 300" in ed.scripts[P]

        answer = tool_results(fake, 2)[-1]
        assert answer["option_id"] == "fast" and answer["text"] == "就 300", "the model gets the developer's own answer"
        assert tool_results(fake, 3)[-1]["decision"] == "confirmed"
        assert tool_results(fake, 4)[-1]["applied"] is True, "the step's outcome comes back as the tool result"
        final = await note(ed, "plan.state", lambda s: s["state"] == "COMPLETED")
        assert final["steps"][0]["status"] == "done"
        states = [e.get("message") for e in ed.events if e["session_id"] == sid and e["type"] == "session_state"]
        assert states.count("waiting") == 3, states   # question, plan, step

    run(env, script, body)


def test_a_step_done_in_two_replies_stays_in_the_plan(env):
    # seen with DeepSeek: the plan's only step was done in two replies; the second group belongs to it too
    script = [plan(), {"tool_calls": [edit()]}, {"tool_calls": [edit("\tvelocity = Vector2.ZERO\n", "")]}, {"text": "完成。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        for i in range(2):
            step = await note(ed, "step.proposed", lambda s, i=i: len([1 for m, _ in ed.notes if m == "step.proposed"]) == i + 1)
            assert step["plan_step"] == 1 and step["plan_id"] == p["plan_id"]
            await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert "var speed := 300" in ed.scripts[P] and "velocity = Vector2.ZERO" not in ed.scripts[P]

    run(env, script, body)


def test_no_change_before_a_confirmed_plan(env):
    script = [{"tool_calls": [edit(), {"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "A"}}]},
              {"text": "需要先提出计划。"}]

    async def body(ed, fake):
        sid = await start(ed)
        assert await ended(ed, sid) == "completed"
        results = tool_results(fake, 1)
        assert [(r["error"], r.get("checkpoint")) for r in results] == [("POLICY_REQUIRES_APPROVAL", "CP-PLAN")] * 2
        assert ed.groups_received == [] and ed.tool_calls == [] and not [m for m, _ in ed.notes if m == "step.proposed"]

    run(env, script, body)


def test_revise_then_reject(env):
    script = [plan(), plan(summary="调整速度（只改 player.gd）"), {"tool_calls": [edit()]}, {"text": "好的，不做了。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p1 = await note(ed, "plan.proposed")
        r = await ed.request("plan.revise", {"session_id": sid, "plan_id": p1["plan_id"], "origin": UI, "feedback": "别动 HUD"})
        assert r["result"]["state"] == "REVISION_REQUESTED"
        p2 = await note(ed, "plan.proposed", lambda p: p["plan_id"] != p1["plan_id"])
        assert p2["revision_of"] == p1["plan_id"]
        out = tool_results(fake, 1)[-1]
        assert out["decision"] == "revision_requested" and out["feedback"] == "别动 HUD"
        # the old plan's id is no longer waited for
        r = await ed.request("plan.confirm", {"session_id": sid, "plan_id": p1["plan_id"], "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        await ed.request("plan.reject", {"session_id": sid, "plan_id": p2["plan_id"], "origin": UI, "reason": "以后再说"})
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 2)[-1]
        assert out["decision"] == "rejected" and out["feedback"] == "以后再说"
        assert tool_results(fake, 3)[-1]["checkpoint"] == "CP-PLAN", "after a rejection, changes are refused again"
        assert ed.groups_received == [] and ed.scripts[P] == PLAYER_GD

    run(env, script, body)


def test_change_outside_the_plan_is_flagged(env):
    script = [plan(files=["res://hud.gd"]), {"tool_calls": [edit()]}, {"text": "完成。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        step = await note(ed, "step.proposed")
        assert step["policy"]["checkpoint"] == "CP-SCOPE" and P in step["policy"]["reason"]
        await ed.request("step.reject", {"session_id": sid, "step_id": step["step_id"], "origin": UI, "reason": "不在计划里"})
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 2)[-1]
        assert out["error"] == "DEVELOPER_DECLINED" and "不在计划里" in out["message"]
        assert ed.scripts[P] == PLAYER_GD

    run(env, script, body)


def test_skip_and_take_over(env):
    two_steps = {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "两处", "acceptance": ["a"],
        "steps": [{"title": "改速度", "files": [P]}, {"title": "删掉清零", "files": [P]}]}}]}
    script = [two_steps, {"tool_calls": [edit()]}, {"tool_calls": [edit("\tvelocity = Vector2.ZERO\n", "")]}, {"text": "都没有应用。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        s1 = await note(ed, "step.proposed")
        r = await ed.request("step.skip", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        assert r["result"]["state"] == "SKIPPED"
        s2 = await note(ed, "step.proposed", lambda s: s["step_id"] != s1["step_id"])
        assert s2["plan_step"] == 2
        await ed.request("step.takeover", {"session_id": sid, "step_id": s2["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 2)[-1]["skipped"] is True
        assert tool_results(fake, 3)[-1]["taken_over"] is True
        final = await note(ed, "plan.state", lambda s: s["state"] == "COMPLETED")
        assert [s["status"] for s in final["steps"]] == ["skipped", "skipped"]
        assert ed.groups_received == [] and ed.scripts[P] == PLAYER_GD
        # skipping is only for a step a running session waits for
        r = await ed.request("step.skip", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, script, body)


def test_auto_level_applies_inside_the_plan_without_waiting(env, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    script = [plan(), {"tool_calls": [edit()]}, {"text": "完成。"}]

    async def body(ed, fake):
        await ed.request("policy.update", {"origin": UI, "autonomy": {"scope": "project", "levels": {"edit_other_script": "auto"}}})
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        step = await note(ed, "step.proposed")
        assert step["policy"] == {"level": "auto"}
        assert (await note(ed, "step.state"))["state"] == "APPLIED"
        assert "var speed := 300" in ed.scripts[P] and tool_results(fake, 2)[-1]["applied"] is True
        states = [e.get("message") for e in ed.events if e["session_id"] == sid and e["type"] == "session_state"]
        assert states.count("waiting") == 1, "only the plan waited"

    run(env, script, body, project_root=str(root).replace("\\", "/"))


def test_question_survives_an_editor_reconnect(env):
    script = [QUESTION, {"text": "好的，用 250。"}]

    async def body(ed, fake):
        sid = await start(ed)
        q = await note(ed, "ask.question")
        await ed.disconnect()
        ed.notes.clear()
        ed.resume_session, ed.resume_seq = sid, max(e["sequence"] for e in ed.events if e["session_id"] == sid)
        await ed.connect()
        again = await note(ed, "ask.question")
        assert again == q, "the same card, same id, shown again"
        await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI, "option_id": "slow"})
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 1)[-1]["option_id"] == "slow"

    run(env, script, body)


def test_cancel_while_waiting_closes_the_cards(env):
    script = [plan(), {"text": "不会到这里"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        r = await ed.request("task.cancel", {"session_id": sid, "origin": UI})
        assert r["result"]["cancelled"] is True
        assert (await note(ed, "plan.state"))["state"] == "ABANDONED"
        r = await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "a cancelled session's plan cannot be confirmed"
        assert len(fake.calls) == 1

    run(env, script, body)


def test_answers_are_checked(env):
    script = [{"tool_calls": [{"name": "ask_developer", "arguments": {
        "question": "选哪个？", "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], "allow_free_text": False}}]},
        {"text": "好的。"}]

    async def body(ed, fake):
        sid = await start(ed)
        q = await note(ed, "ask.question")
        base = {"session_id": sid, "question_id": q["question_id"], "origin": UI}
        assert (await ed.request("ask.answer", {**base, "option_id": "c"}))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert (await ed.request("ask.answer", {**base, "text": "都不要"}))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert (await ed.request("ask.answer", {**base, "question_id": "q-other", "option_id": "a"}))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert (await ed.request("ask.answer", {**base, "option_id": "b"}))["result"]["state"] == "ANSWERED"
        assert (await ed.request("ask.answer", {**base, "option_id": "a"}))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "answered once"
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 1)[-1]["option_id"] == "b"

    run(env, script, body)


def test_plan_and_question_are_execute_mode_only(env):
    script = [plan(), QUESTION, {"text": "好的"}]

    async def body(ed, fake):
        r = await ed.start_task("调整速度", mode="suggest")
        sid = r["result"]["session_id"]
        await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state" and e.get("message") == "completed")
        assert tool_results(fake, 1)[-1]["error"] == "POLICY_DENIED"
        assert tool_results(fake, 2)[-1]["error"] == "POLICY_DENIED"
        assert not [m for m, _ in ed.notes if m in ("plan.proposed", "ask.question")]

    run(env, script, body)


def test_developer_change_between_steps_is_noticed_and_not_overwritten(env):
    """S-04: after step 1 the model asks a question; while the card waits, the developer edits player.gd by
    hand. Before the next model call the Runtime sees it and tells the model (and the Dock); the step-1
    change made by the Runtime itself is not reported. A proposal built on the stale text fails instead of
    overwriting the developer's edit; after re-reading, the model goes on."""
    two_steps = {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "两处", "acceptance": ["a"], "steps": [{"title": "改速度", "files": [P]}, {"title": "删掉清零", "files": [P]}]}}]}
    stale = edit("var speed := 300\n\nfunc", "var speed := 400\n\nfunc")      # the text as it was before the developer's edit
    script = [READ, two_steps, {"tool_calls": [edit()]}, QUESTION, {"tool_calls": [stale]}, READ,
              {"tool_calls": [edit("\tvelocity = Vector2.ZERO\n", "")]}, {"text": "完成。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        s1 = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        q = await note(ed, "ask.question")
        assert "developer_changed_files" not in json.loads(fake.calls[3]["messages"][-1]["content"]), \
            "the Runtime's own change (step 1) is not the developer's"
        ed.scripts[P] = ed.scripts[P].replace("var speed := 300\n", "var speed := 300  # 开发者：别再改了\n")
        await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI, "option_id": "fast"})
        s2 = await note(ed, "step.proposed", lambda s: s["step_id"] != s1["step_id"])
        await ed.request("step.apply", {"session_id": sid, "step_id": s2["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        told = json.loads(fake.calls[4]["messages"][-1]["content"])
        assert told["option_id"] == "fast" and told["developer_changed_files"] == [P] and "重新读取" in told["note_from_runtime"]
        stale_result = json.loads(fake.calls[5]["messages"][-1]["content"])
        assert stale_result["error"] == "INVALID_ARGUMENT", "a proposal on the stale text fails"
        assert "# 开发者：别再改了" in ed.scripts[P] and "var speed := 400" not in ed.scripts[P], "the developer's edit stays"
        assert "velocity = Vector2.ZERO" not in ed.scripts[P], "and the model went on with step 2"
        notes = [e["message"] for e in ed.events if e["session_id"] == sid and e["type"] == "step_state"]
        assert len(notes) == 1 and "检测到你修改了 res://player.gd" in notes[0]

    run(env, script, body)

def test_a_model_that_stops_early_is_reminded_of_the_plan(env):
    # seen with DeepSeek (execute eval v2): after step 1 of 2 it answered "下一步：…" with no tool call
    two_steps = {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "两处", "acceptance": ["a"], "steps": [{"title": "改速度", "files": [P]}, {"title": "删掉清零", "files": [P]}]}}]}
    script = [two_steps, {"tool_calls": [edit()]}, {"text": "第 1 步完成。下一步：删掉清零。"},
              {"tool_calls": [edit("\tvelocity = Vector2.ZERO\n", "")]}, {"text": "两步都完成了。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        s1 = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        s2 = await note(ed, "step.proposed", lambda s: s["step_id"] != s1["step_id"])
        await ed.request("step.apply", {"session_id": sid, "step_id": s2["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        reminder = fake.calls[3]["messages"][-1]
        assert reminder["role"] == "user" and "第 2 步没有执行" in reminder["content"]
        assert "velocity = Vector2.ZERO" not in ed.scripts[P]
        notes = [e["message"] for e in ed.events if e["session_id"] == sid and e["type"] == "step_state"]
        assert any("已提醒 AI 继续" in n for n in notes)
        final = await note(ed, "plan.state", lambda s: s["state"] == "COMPLETED")
        assert [s["status"] for s in final["steps"]] == ["done", "done"]

    run(env, script, body)


def test_plan_steps_without_titles_are_accepted(env):
    # seen with Qwen3.5-4B: every step had files and detail but no title, and the model repeated the call
    untitled = {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "改分值", "acceptance": ["25"], "steps": [{"files": [P], "detail": "把 speed 从 200 改为 300，其他不变"}, {"files": []}]}}]}

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        assert [s["title"] for s in p["steps"]] == ["把 speed 从 200 改为 300，其他不变", "第 2 步"]
        await ed.request("plan.reject", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"

    run(env, [untitled, {"text": "好的"}], body)


def test_a_truncated_reply_is_not_run_and_may_be_retried_once(env):
    cut = {"tool_calls": [edit()], "stop_reason": "length"}

    async def body(ed, fake):
        sid = await start(ed)
        assert await ended(ed, sid) == "failed"
        first = tool_results(fake, 1)[-1]
        assert first["error"] == "INVALID_ARGUMENT" and "缩短" in first["message"], "told to try again, shorter"
        assert len(fake.calls) == 2, "one retry, then the run stops"
        assert ed.groups_received == [] and ed.scripts[P] == PLAYER_GD, "a cut-off call is never run"

    run(env, [cut, cut, {"text": "不会到这里"}], body)


def test_an_empty_last_answer_after_the_plan_is_done_is_not_a_failure(env):
    # seen with Qwen3.5-4B: the plan's step applied, then a reply with no text and no call (all in its thinking)
    script = [plan(), {"tool_calls": [edit()]}, {"text": ""}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        s1 = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        notes = [e["message"] for e in ed.events if e["session_id"] == sid and e["type"] == "step_state"]
        assert any("没有给出总结" in n for n in notes)

    run(env, script, body)


def test_an_empty_answer_with_steps_left_gets_a_reminder(env):
    two_steps = {"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "两处", "acceptance": ["a"], "steps": [{"title": "改速度", "files": [P]}, {"title": "删掉清零", "files": [P]}]}}]}
    script = [two_steps, {"tool_calls": [edit()]}, {"text": ""}, {"tool_calls": [edit("\tvelocity = Vector2.ZERO\n", "")]}, {"text": "完成"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        s1 = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": s1["step_id"], "origin": UI})
        s2 = await note(ed, "step.proposed", lambda s: s["step_id"] != s1["step_id"])
        await ed.request("step.apply", {"session_id": sid, "step_id": s2["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert "第 2 步没有执行" in fake.calls[3]["messages"][-1]["content"]

    run(env, script, body)


def test_work_on_a_done_step_does_not_complete_the_next_one(env):
    # seen with DeepSeek (S-03 live): step 2 (the scene) was done, the next reply changed the scene again, and that
    # group was credited to step 3 (player.gd) - the plan "completed" without step 3 ever being done
    steps = {"tool_calls": [{"name": "plan.propose", "arguments": {"summary": "x", "acceptance": ["a"], "steps": [
        {"title": "场景加节点", "files": ["res://scenes/player.tscn"]}, {"title": "改脚本", "files": [P]}]}}]}
    add = {"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Marker"}}]}
    prop = {"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Marker2"}}]}
    script = [steps, add, prop, {"text": "好了。"}, {"tool_calls": [edit()]}, {"text": "两步都完成了。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        seen = []
        for _ in range(3):
            s = await note(ed, "step.proposed", lambda s: s["step_id"] not in seen)
            seen.append(s["step_id"])
            assert s["plan_step"] == (1 if len(seen) < 3 else 2), (len(seen), s["plan_step"])
            await ed.request("step.apply", {"session_id": sid, "step_id": s["step_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert "第 2 步没有执行" in fake.calls[4]["messages"][-1]["content"], "the model was reminded of the script step"
        assert "var speed := 300" in ed.scripts[P]

    run(env, script, body)


def test_a_plan_step_without_files_is_not_reminded_about(env):
    """Found in the M6 live run: a step that lists no files (a check, "already done") has nothing to apply; reminding
    the model that it was "not executed" only made it explain itself."""
    script = [{"tool_calls": [{"name": "plan.propose", "arguments": {
        "summary": "只核对", "steps": [{"title": "核对数值", "files": []}], "acceptance": ["数值正确"]}}]},
        {"text": "核对完毕，没有需要修改的文件。"}]

    async def body(ed, fake):
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        assert await ended(ed, sid) == "completed"
        assert len(fake.calls) == 2, "no reminder about a step with nothing to apply"

    run(env, script, body)
