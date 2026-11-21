"""Past conversations (M8, protocol 2.13, feature conversations; docs/design/FRONTEND.md 4):
session.list and session.history, end to end (real Runtime + Mock Editor + Fake Provider, all traffic schema-checked)
and on the store directly (old sessions without turn records, cards, touchpoints, the waiting flag)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import conversations  # noqa: E402
from godotforge_runtime.config import project_dir  # noqa: E402
from godotforge_runtime.storage import Store  # noqa: E402

from test_sessions import env, run, done  # noqa: E402,F401  (fixture and helpers)


def _ended(sid):
    return lambda e: e["session_id"] == sid and done(e)


def test_list_and_history_end_to_end(env):
    script = [
        {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
        {"text": "第 6 行把 velocity 设成了 ZERO。"},
        {"text": "因为每帧都覆盖了速度。"},
        {"text": "第二个对话的回答。"},
    ]

    async def body(ed, fake):
        a = (await ed.start_task("为什么角色不动？"))["result"]["session_id"]
        await ed.wait_event(_ended(a))
        ed.events.clear()
        await ed.start_task("再解释一下", session_id=a)
        await ed.wait_event(_ended(a))
        ed.events.clear()
        b = (await ed.start_task("第二个问题"))["result"]["session_id"]
        await ed.wait_event(_ended(b))
        # make the order certain (updated_at has one-second resolution): A is the older one
        side = Store(project_dir(ed.project_root) / "state.sqlite")
        side.conn.execute("UPDATE sessions SET updated_at='2000-01-01T00:00:00Z' WHERE id=?", (a,))
        side.conn.commit()
        side.close()

        r = (await ed.request("session.list", {}))["result"]
        assert [s["session_id"] for s in r["sessions"]] == [b, a] and r["next"] is None
        assert r["sessions"][1]["title"] == "为什么角色不动？"
        assert all(s["state"] == "COMPLETED" and not s["waiting"] and not s["running"] for s in r["sessions"])

        p1 = (await ed.request("session.list", {"limit": 1}))["result"]
        assert [s["session_id"] for s in p1["sessions"]] == [b] and p1["next"]
        p2 = (await ed.request("session.list", {"limit": 1, "before": p1["next"]}))["result"]
        assert [s["session_id"] for s in p2["sessions"]] == [a] and p2["next"] is None

        h = (await ed.request("session.history", {"session_id": a}))["result"]
        assert h["title"] == "为什么角色不动？" and h["state"] == "COMPLETED" and not h["truncated"]
        said = [(i["kind"], i["text"]) for i in h["items"] if i["kind"] != "note"]
        assert said == [
            ("user", "为什么角色不动？"),
            ("tool", "script.read ok"),          # as task.event tool_finished carries it to the live chat
            ("assistant", "第 6 行把 velocity 设成了 ZERO。"),
            ("user", "再解释一下"),
            ("assistant", "因为每帧都覆盖了速度。"),
        ], h["items"]
        costs = [i for i in h["items"] if i["kind"] == "note"]
        assert len(costs) == 2 and all(n["tone"] == "info" and n["text"].startswith("tokens") for n in costs)   # one per turn, as live
        assert h["items"][2]["kind"] == "assistant" and h["items"][3]["kind"] == "note"   # the cost after its answer
        assert "编辑器上下文" not in json.dumps(h, ensure_ascii=False)   # never the prompt

        bad = await ed.request("session.history", {"session_id": "sess-none"})
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, script, body)


def _store(tmp_path) -> Store:
    return Store(tmp_path / "state.sqlite")


def test_history_of_a_conversation_saved_before_turns_were_recorded(tmp_path):
    s = _store(tmp_path)
    s.create_session("old", "ask", "fake", "编辑器上下文：{\"scene\": \"x\"}\n\n旧的问题")
    s.append_message("old", {"role": "user", "content": "编辑器上下文：{\"scene\": \"x\"}\n\n旧的问题"})
    s.append_message("old", {"role": "assistant", "content": "旧的回答"})
    s.append_message("old", {"role": "user", "content": "[开发者审查] 只是备注"})   # not the developer's words to the AI
    s.append_event("old", "session_state", {"message": "running"})
    s.append_event("old", "text_delta", {"text": "旧的"})
    s.append_event("old", "text_delta", {"text": "回答"})
    s.append_event("old", "text_done", {})
    h = conversations.history(s, "old")
    assert [(i["kind"], i["text"]) for i in h["items"]] == [("user", "旧的问题"), ("assistant", "旧的回答")]
    assert h["title"] == "旧的问题"
    listed = conversations.list_sessions(s)["sessions"]
    assert listed[0]["title"] == "旧的问题"
    s.close()


def test_cards_notes_and_touchpoints_in_history(tmp_path):
    s = _store(tmp_path)
    s.create_session("c", "execute", "fake", "加冲刺")
    conversations.record_turn(s, "c", "加冲刺", None)
    s.append_event("c", "session_state", {"message": "running"})
    s.save_record("question", "q1", "c", "ANSWERED", {"question": "冲刺多快？", "options": [
        {"id": "a", "label": "两倍"}, {"id": "b", "label": "三倍"}], "answer": {"option_id": "a"}})
    s.save_record("plan", "p1", "c", "COMPLETED", {"summary": "加冲刺", "steps": []})
    s.save_step({"step_id": "st1", "session_id": "c", "state": "APPLIED", "title": "冲刺脚本", "items": []})
    s.save_record("exec", "x1", "c", "GRANTED", {"summary": "验证"})
    s.save_record("validation", "v1", "c", "passed", {"report": {"overall_status": "passed", "summary": "L1~L4 通过"}})
    s.append_event("c", "step_state", {"message": "你在两步之间改了 player.gd"})
    s.append_event("c", "budget", {"message": "tokens 输入 10 / 输出 5"})
    s.append_event("c", "session_state", {"message": "cancelled"})
    conversations.record_turn(s, "c", "解释节点 Player", {"kind": "scene_tree", "action": "explain"})
    h = conversations.history(s, "c")
    kinds = [(i["kind"], i["text"]) for i in h["items"]]
    assert kinds[0] == ("user", "加冲刺")
    assert ("card", "✓ 冲刺多快？ → 两倍") in kinds
    assert ("card", "📋 计划（已完成）：加冲刺") in kinds
    assert ("card", "✓ 修改组：冲刺脚本（已应用）") in kinds
    assert ("card", "✓ 已允许运行项目代码") in kinds
    assert ("card", "✓ 验证通过：L1~L4 通过") in kinds
    notes = [i for i in h["items"] if i["kind"] == "note"]
    assert [(n["text"], n["tone"]) for n in notes] == [("你在两步之间改了 player.gd", "warning"),
                                                       ("tokens 输入 10 / 输出 5", "info"), ("已取消", "warning")]
    last = h["items"][-1]
    assert last == {"kind": "user", "text": "解释节点 Player", "touchpoint": "scene_tree"}   # said after everything
    s.close()


def test_waiting_flag_and_batch_question_line(tmp_path):
    s = _store(tmp_path)
    s.create_session("w", "execute", "fake", "加二段跳")
    s.save_record("question", "q", "w", "ASKED", {"question": "", "questions": [
        {"id": "h", "question": "多高？", "options": [{"id": "x", "label": "一样高"}]},
        {"id": "f", "question": "特效？", "options": [{"id": "y", "label": "不要"}]}]})
    s.create_session("d", "execute", "fake", "已完成的")
    s.set_state("d", "COMPLETED")
    listed = {r["session_id"]: r for r in conversations.list_sessions(s, running={"d"})["sessions"]}
    assert listed["w"]["waiting"] and not listed["w"]["running"]
    assert not listed["d"]["waiting"] and listed["d"]["running"]
    h = conversations.history(s, "w")
    assert ("card", "？2 个问题") in [(i["kind"], i["text"]) for i in h["items"]]
    s.save_record("question", "q", "w", "ANSWERED", {"question": "", "questions": [
        {"id": "h", "question": "多高？", "options": [{"id": "x", "label": "一样高"}]},
        {"id": "f", "question": "特效？", "options": [{"id": "y", "label": "不要"}]}],
        "answer": {"answers": [{"id": "h", "option_id": "x"}, {"id": "f", "option_id": None, "text": "要一点灰尘"}]}})
    h = conversations.history(s, "w")
    assert ("card", "✓ 2 个问题 → 一样高；要一点灰尘") in [(i["kind"], i["text"]) for i in h["items"]]
    s.close()


def test_history_keeps_the_newest_lines_when_too_long(tmp_path, monkeypatch):
    s = _store(tmp_path)
    s.create_session("long", "ask", "fake", "很多")
    conversations.record_turn(s, "long", "很多", None)
    for i in range(30):
        s.append_event("long", "tool_finished", {"message": f"script.read res://{i}.gd ok"})
    monkeypatch.setattr(conversations, "MAX_ITEMS", 10)
    h = conversations.history(s, "long")
    assert h["truncated"] and len(h["items"]) == 10 and h["items"][-1]["text"] == "script.read res://29.gd ok"
    s.close()
