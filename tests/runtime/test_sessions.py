"""Deterministic session tests: real Runtime (in-process) + Mock Editor + Fake Provider.

No Godot, no network model. Every message of every test is also checked against schemas/v2."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime.ipc.server import amain  # noqa: E402
from godotforge_runtime.providers import FakeProvider  # noqa: E402
from godotforge_runtime.providers import registry as provider_registry  # noqa: E402
from godotforge_runtime.storage import Store  # noqa: E402
from godotforge_runtime.config import project_dir  # noqa: E402
from support.mock_editor import MockEditor  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

PLAYER_GD = "extends CharacterBody2D\n\nvar speed := 200\n\nfunc _physics_process(delta):\n\tvelocity = Vector2.ZERO\n\tmove_and_slide()\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "fake")
    monkeypatch.setenv("GODOTFORGE_RECORD", str(tmp_path / "traffic.jsonl"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-value-that-must-not-leak-123")
    provider_registry.reset()
    yield tmp_path
    provider_registry.reset()


def run(env: Path, script: list[dict], body):
    """Start the Runtime in-process with a Fake Provider, run body(editor, fake), then check all traffic."""
    fake = FakeProvider(script)
    provider_registry.install(fake)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        editor = MockEditor(env, "test")
        editor.scripts["res://player.gd"] = PLAYER_GD
        try:
            await editor.connect()
            await body(editor, fake)
        finally:
            if editor.ws is not None:
                await editor.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())
    lines = [json.loads(l) for l in (env / "traffic.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    problems = check_recording(lines)
    assert not problems, "\n".join(problems[:20])
    return fake, lines


def done(e):
    return e["type"] == "session_state" and e.get("message") in ("completed", "failed", "cancelled")


# ---------------------------------------------------------------------------------------
def test_ask_session_reads_code_and_answers(env):
    script = [
        {"tool_calls": [{"name": "errors.read", "arguments": {}}, {"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
        {"text": "res://player.gd:6 把 velocity 设成了 ZERO，所以角色不动。"},
    ]

    async def body(ed, fake):
        ed.errors.append({"kind": "warning", "message": "Player doesn't move", "file": "res://player.gd", "line": 6,
                          "function": "_physics_process", "script_backtrace": []})
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        assert [t for t, _ in ed.tool_calls] == ["errors.read", "script.read"]
        answer = "".join(e.get("text", "") for e in ed.events if e["type"] == "text_delta")
        assert "res://player.gd:6" in answer
        # the model saw only read tools, and the script text with line numbers
        assert set(fake.calls[0]["tools"]) == {"editor__context", "scene__inspect", "node__inspect", "script__read", "errors__read", "project__index"}
        tool_msgs = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"]
        assert "6\t\tvelocity = Vector2.ZERO" in json.loads(tool_msgs[1]["content"])["text"]

    run(env, script, body)


def test_ask_mode_blocks_edit_tools_before_the_editor(env):
    script = [
        {"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Area2D", "name": "Hurtbox"}}]},
        {"text": "问答模式下不能修改。"},
    ]

    async def body(ed, fake):
        await ed.start_task("顺便帮我加个 Hurtbox")
        await ed.wait_event(done)
        assert ed.tool_calls == [], "edit tool must never reach the editor in ask mode"
        assert "Hurtbox" not in ed.nodes
        refusal = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert "POLICY_DENIED" in refusal

    run(env, script, body)


def test_edit_modes_are_refused_in_m1(env):
    async def body(ed, fake):
        r = await ed.start_task("加个节点", mode="execute")
        assert r["error"]["data"]["gf_code"] == "POLICY_DENIED"

    run(env, [], body)


def test_control_plane_requires_ui_origin(env):
    async def body(ed, fake):
        for method, params in [
            ("task.start", {"text": "x", "mode": "ask", "context": ed.context()}),
            ("provider.select", {"provider_id": "fake"}),
            ("task.cancel", {"session_id": "s"}),
        ]:
            r = await ed.request(method, {**params, "origin": {"kind": "model", "widget": "", "action": ""}})
            assert r["error"]["data"]["gf_code"] == "POLICY_DENIED", method

    # These requests are deliberately invalid (origin.kind must be "ui"), so skip the traffic check for them.
    fake = FakeProvider([])
    provider_registry.install(fake)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test")
        await ed.connect()
        await body(ed, fake)
        await ed.disconnect()
        rt.cancel()
        await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())


def test_cancel_stops_the_session(env):
    script = [{"delay": 5.0, "text": "too late"}]

    async def body(ed, fake):
        sid = (await ed.start_task("慢慢想"))["result"]["session_id"]
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "running")
        await asyncio.sleep(0.2)
        r = await ed.request("task.cancel", {"session_id": sid, "origin": {"kind": "ui", "widget": "dock", "action": "cancel"}})
        assert r["result"] == {"cancelled": True, "state": "CANCELLED"}
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "cancelled")
        assert not any(e["type"] == "text_delta" for e in ed.events)

    run(env, script, body)
    store = Store(project_dir("C:/mock/project") / "state.sqlite")
    assert store.conn.execute("SELECT state FROM sessions").fetchone()[0] == "CANCELLED"
    store.close()


def test_resume_after_disconnect_mid_session(env):
    script = [
        {"text": "第一段"},
    ]
    # first turn answers immediately but the session keeps going: a second task on the same session later.
    script = [{"tool_calls": [{"name": "editor.context", "arguments": {}}]},
              {"delay": 1.0, "text": "断线期间产生的回答"}]

    async def body(ed, fake):
        sid = (await ed.start_task("问个问题"))["result"]["session_id"]
        await ed.wait_event(lambda e: e["type"] == "tool_started")
        await ed.disconnect()                     # editor goes away while the model is still thinking
        await asyncio.sleep(1.5)                  # the answer is produced while nobody is connected
        seen_before = ed.resume_seq
        await ed.connect()                        # reconnect with resume(session, last sequence)
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        texts = [e["text"] for e in ed.events if e["type"] == "text_delta"]
        assert "".join(texts) == "断线期间产生的回答", "missed (streamed) events replayed exactly once"
        seqs = [e["sequence"] for e in ed.events if e["session_id"] == sid]
        assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)) and seqs[0] == 1, seqs
        assert seqs == list(range(1, seqs[-1] + 1)), "no gaps after resume"
        assert seen_before >= 1

    run(env, script, body)


def test_tool_call_while_editor_is_gone_fails_cleanly(env):
    script = [{"delay": 0.5, "tool_calls": [{"name": "scene.inspect", "arguments": {}}]},
              {"text": "编辑器断开了，稍后再试。"}]

    async def body(ed, fake):
        await ed.start_task("看看场景")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "running")
        await ed.disconnect()
        await asyncio.sleep(1.5)
        await ed.connect()
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        tool_result = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert "EDITOR_DISCONNECTED" in tool_result

    run(env, script, body)


def test_follow_up_question_keeps_history(env):
    script = [{"text": "speed 是 200。"}, {"text": "改成 300 会更快。"}]

    async def body(ed, fake):
        sid = (await ed.start_task("speed 是多少？"))["result"]["session_id"]
        await ed.wait_event(done)
        ed.events.clear()
        await ed.start_task("那改成 300 呢？", session_id=sid)
        await ed.wait_event(done)
        second = fake.calls[1]["messages"]
        contents = [m.get("content", "") for m in second]
        assert any("speed 是多少" in c for c in contents) and "speed 是 200。" in contents

    run(env, script, body)


def test_provider_list_and_select_without_leaking_keys(env):
    async def body(ed, fake):
        r = (await ed.request("provider.list", {}))["result"]
        ids = {p["id"]: p for p in r["providers"]}
        assert {"deepseek", "local", "fake"} <= set(ids)
        assert r["selected"] == "fake"
        assert ids["deepseek"]["egress"] is True and ids["fake"]["egress"] is False
        assert "sk-test-value-that-must-not-leak-123" not in json.dumps(r)
        bad = await ed.request("provider.select", {"provider_id": "nope", "origin": {"kind": "ui", "widget": "dock", "action": "pick"}})
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        ok = await ed.request("provider.select", {"provider_id": "deepseek", "origin": {"kind": "ui", "widget": "dock", "action": "pick"}})
        assert ok["result"] == {"selected": "deepseek"}

    run(env, [], body)
    import logging
    files = [h.baseFilename for h in logging.getLogger("godotforge").handlers if hasattr(h, "baseFilename")]
    assert files, "runtime must log to a file"
    for f in files:
        assert "sk-test-value-that-must-not-leak-123" not in Path(f).read_text(encoding="utf-8")
