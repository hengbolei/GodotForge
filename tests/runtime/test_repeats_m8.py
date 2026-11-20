"""M8 (S-05 on the local model): identical reads with identical results are not sent to the model again, and a
model that keeps repeating them is stopped with a reason instead of spending the whole call budget."""

from __future__ import annotations

import json

from godotforge_runtime.agent.repeats import STOP_AFTER, RepeatGuard
from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

READ = {"name": "script.read", "arguments": {"path": "res://player.gd"}}


def _tool_results(call: dict) -> list[str]:
    return [m["content"] for m in call["messages"] if m["role"] == "tool"]


def test_a_model_that_keeps_reading_the_same_file_is_stopped(env):
    script = [{"tool_calls": [READ]} for _ in range(STOP_AFTER + 1)] + [{"text": "不会走到这里"}]

    async def body(ed, fake):
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done, timeout=20)
        assert end["message"] == "failed"
        errors = [e["message"] for e in ed.events if e["type"] == "error"]
        assert any("反复进行同样的调用" in m for m in errors), errors
        assert len(fake.calls) == STOP_AFTER + 1, "stopped right after the limit, not at the 30-call cap"
        results = _tool_results(fake.calls[-1])
        assert "extends" in results[0], "the first read is shown in full"
        assert all(json.loads(r).get("unchanged") for r in results[1:]), "repeats get the short note"
        assert "直接回答" in json.loads(results[1])["note_from_runtime"], "with what to do next in ask mode"

    run(env, script, body)


def test_a_different_read_or_a_write_is_not_a_repeat(env):
    other = {"name": "script.read", "arguments": {"path": "res://player.gd", "start_line": 1}}
    script = [{"tool_calls": [READ]}, {"tool_calls": [other]}, {"tool_calls": [READ]}, {"text": "因为速度被清零。"}]

    async def body(ed, fake):
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done, timeout=20)
        assert end["message"] == "completed"
        results = _tool_results(fake.calls[-1])
        assert not json.loads(results[1]).get("unchanged"), "other arguments: a different read"
        assert json.loads(results[2]).get("unchanged"), "the same read again: the note"

    run(env, script, body)


def test_a_changed_or_compacted_result_is_passed_through():
    g = RepeatGuard("execute")
    first = json.dumps({"path": "res://a.gd", "text": "v1"})
    messages = [{"role": "tool", "content": first}]
    g.remember("script.read", {"path": "res://a.gd"}, first, 0, first)
    changed = json.dumps({"path": "res://a.gd", "text": "v2"})
    assert g.content_for("script.read", {"path": "res://a.gd"}, changed, messages) == changed, "the developer edited it"
    note = g.content_for("script.read", {"path": "res://a.gd"}, first, messages)
    assert json.loads(note)["unchanged"] and "plan.propose" in note
    messages[0]["content"] = '{"stub": "compacted"}'
    assert g.content_for("script.read", {"path": "res://a.gd"}, first, messages) == first, "no longer visible: shown again"
    edit = json.dumps({"proposed": True})
    assert g.content_for("script.edit", {"path": "res://a.gd"}, edit, messages) == edit, "only read-only tools"
    assert g.count == 1 and not g.should_stop()


def test_the_same_failing_call_is_told_not_to_retry_unchanged():
    """Execute eval E02 on Qwen3.5-4B: plan.propose with a test missing its title, sent unchanged about 20 times."""
    g = RepeatGuard("execute")
    args = {"title": "HUD", "steps": [], "tests": [{"test_id": "t1"}]}
    err = json.dumps({"error": "INVALID_ARGUMENT", "message": "参数不符合 Schema", "details": ["tests/0: 'title' is a required property"]},
                     ensure_ascii=False)
    messages = [{"role": "tool", "content": err}]
    g.remember("plan.propose", args, err, 0, err)
    again = json.loads(g.content_for("plan.propose", args, err, messages))
    assert again["error"] == "INVALID_ARGUMENT" and again["details"], "the error and its reason stay"
    assert "不要原样重试" in again["note_from_runtime"]
    fixed = {**args, "tests": [{"test_id": "t1", "title": "生命值显示"}]}
    assert g.content_for("plan.propose", fixed, err, messages) == err, "different arguments: not a repeat"
    ok = json.dumps({"plan_id": "p1"})
    assert g.content_for("plan.propose", args, ok, messages) == ok, "a success is never rewritten"
    assert g.count == 1
