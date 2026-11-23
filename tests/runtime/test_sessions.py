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
from support.mock_lsp import MockLsp  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

PLAYER_GD = "extends CharacterBody2D\n\nvar speed := 200\n\nfunc _physics_process(delta):\n\tvelocity = Vector2.ZERO\n\tmove_and_slide()\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "fake")
    monkeypatch.setenv("GODOTFORGE_RECORD", str(tmp_path / "traffic.jsonl"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-value-that-must-not-leak-123")
    monkeypatch.setenv("GODOTFORGE_API_WARMUP", "0")   # no background reference build per test
    provider_registry.reset()
    yield tmp_path
    provider_registry.reset()


def run(env: Path, script: list[dict], body, lsp: bool = False, project_root: str | None = None,
        protocol_version: str | None = None):
    """Start the Runtime in-process with a Fake Provider, run body(editor, fake), then check all traffic.
    lsp: also start a mock GDScript language server (editor.lsp) and report its port in the handshake."""
    fake = FakeProvider(script)
    provider_registry.install(fake)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        editor = MockEditor(env, "test", protocol_version=protocol_version,
                            **({"project_root": project_root} if project_root else {}))
        editor.scripts["res://player.gd"] = PLAYER_GD
        editor.lsp = MockLsp() if lsp else None
        if editor.lsp is not None:
            editor.lsp_port = await editor.lsp.start()
        try:
            await editor.connect()
            await body(editor, fake)
        finally:
            if editor.ws is not None:
                await editor.disconnect()
            if editor.lsp is not None:
                await editor.lsp.stop()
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
        # (the fake profile is a 32k-context "normal" model: editor.context is left out, the context is in the question)
        assert set(fake.calls[0]["tools"]) == {"scene__inspect", "node__inspect", "script__read", "errors__read",
                                               "project__index", "project__refs", "lsp__diagnostics",
                                               "runtime__inspect", "runtime__sample", "runtime__capture",   # M6: read the running game
                                               "api__lookup"}   # M8: the engine API reference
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


def test_unknown_mode_is_refused(env):
    async def body(ed, fake):
        r = await ed.request("task.start", {"text": "x", "mode": "autopilot", "origin": {"kind": "ui", "widget": "dock", "action": "send"},
                                             "context": ed.context()})
        assert "error" in r

    # deliberately invalid request: no traffic check
    fake = FakeProvider([])
    provider_registry.install(fake)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test")
        await ed.connect()
        try:
            await body(ed, fake)
        finally:
            await ed.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())


def test_control_plane_requires_ui_origin(env):
    async def body(ed, fake):
        for method, params in [
            ("task.start", {"text": "x", "mode": "ask", "context": ed.context()}),
            ("provider.select", {"provider_id": "fake"}),
            ("task.cancel", {"session_id": "s"}),
            ("step.apply", {"session_id": "s", "step_id": "step-x"}),
            ("step.reject", {"session_id": "s", "step_id": "step-x"}),
            ("step.takeover", {"session_id": "s", "step_id": "step-x"}),
            ("step.undo", {"session_id": "s", "step_id": "step-x"}),
            ("egress.grant", {"provider_id": "deepseek"}),
            ("policy.update", {"egress": {"mode": "confirm"}}),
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


def test_tool_call_waits_for_the_editor_to_come_back(env):
    # M2 (ToolGateway): a call made while the editor is away is retried after it reconnects
    script = [{"delay": 0.5, "tool_calls": [{"name": "scene.inspect", "arguments": {}}]},
              {"text": "场景里只有 Player。"}]

    async def body(ed, fake):
        await ed.start_task("看看场景")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "running")
        await ed.disconnect()
        await asyncio.sleep(1.5)
        await ed.connect()
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        tool_result = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert "CharacterBody2D" in tool_result and "error" not in tool_result

    run(env, script, body)


def test_tool_call_while_editor_stays_gone_fails_cleanly(env, monkeypatch):
    from godotforge_runtime.agent import gateway
    monkeypatch.setattr(gateway, "RECONNECT_WAIT", 0.5)
    script = [{"delay": 0.5, "tool_calls": [{"name": "scene.inspect", "arguments": {}}]},
              {"text": "编辑器断开了，稍后再试。"}]

    async def body(ed, fake):
        await ed.start_task("看看场景")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "running")
        await ed.disconnect()
        await asyncio.sleep(2.0)
        await ed.connect()
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        tool_result = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert "EDITOR_DISCONNECTED" in tool_result and "重新读取" in tool_result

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


def test_lost_reply_is_retried_without_executing_twice(env):
    # ToolGateway idempotency: the editor executes a tool.invoke but the reply is lost with the connection.
    # The gateway waits for the editor, resends with the same request_id, and the editor answers from
    # memory: executed once, and the model gets the real result. (Since M3 a model's edits never travel
    # as tool.invoke - they are change groups, resent with the same group_id: test_suggest - so a read
    # tool carries this test; the mechanism is the same for every tool.invoke.)
    script = [{"tool_calls": [{"name": "scene.inspect", "arguments": {}}]},
              {"text": "场景里只有 Player。"}]

    async def body(ed, fake):
        ed.drop_reply_once.add("scene.inspect")
        await ed.start_task("场景里有什么？")
        for _ in range(100):                          # the mock closed the socket after executing
            if ed.ws.close_code is not None:
                break
            await asyncio.sleep(0.05)
        await ed.connect()
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        assert [t for t, _ in ed.tool_calls] == ["scene.inspect", "scene.inspect"], "resent once"
        assert [t for t, _ in ed.executions] == ["scene.inspect"], "executed once"
        result = json.loads([m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"])
        assert [n["path"] for n in result["nodes"]] == ["."]

    run(env, script, body)


def test_completed_tool_call_is_answered_from_the_record(env, tmp_path):
    # The same model call (same session + call id) is never executed twice, even by a new gateway.
    from godotforge_runtime.agent.gateway import ToolGateway
    from godotforge_runtime.storage import Store

    class Conn:
        store = Store(tmp_path / "s.sqlite")
        epoch = 0
        n = 0

        async def invoke(self, tool, args, **kw):
            Conn.n += 1
            return {"scene_path": "res://a.tscn", "nodes": [], "new_epoch": 0}

    async def go():
        a = await ToolGateway(Conn(), "s1", "ask").call("call_1", "scene.inspect", {})
        b = await ToolGateway(Conn(), "s1", "ask").call("call_1", "scene.inspect", {})
        c = await ToolGateway(Conn(), "s1", "ask").call("call_1", "scene.inspect", {"scene_path": "res://b.tscn"})
        return a, b, c

    a, b, c = asyncio.run(go())
    assert a == b and Conn.n == 1
    assert c["error"] == "INVALID_ARGUMENT", "a reused id with different arguments is refused"

def test_models_cannot_reach_debug_or_unavailable_tools(tmp_path):
    from godotforge_runtime.agent.gateway import ToolGateway

    class Conn:
        calls = []

        async def invoke(self, tool, args, **kw):
            Conn.calls.append(tool)
            return {"new_epoch": 0}

    async def go():
        gw = ToolGateway(Conn(), "s", "execute")
        return [await gw.call(f"c{i}", name, {}) for i, name in enumerate(["debug.undo", "debug.scene_save", "made.up"])]

    for r in asyncio.run(go()):
        assert r["error"] == "INVALID_ARGUMENT" and "unknown tool" in r["message"]
    assert Conn.calls == []

def test_reused_provider_call_ids_are_still_distinct_calls(env):
    # Some OpenAI-compatible servers number tool calls per turn ("call_0" every time). Two different
    # calls with the same provider id must both execute, not be answered from the first's record.
    from godotforge_runtime.providers import FakeProvider
    from godotforge_runtime.providers.base import Reply, ToolCall

    class SameIds(FakeProvider):
        async def generate(self, messages, tools=None, **kw):
            r = await super().generate(messages, tools, **kw)
            for c in r.tool_calls:
                c.id = "call_0"
            if r.tool_calls:
                r.raw_message["tool_calls"][0]["id"] = "call_0"
            return r

    from godotforge_runtime.providers import registry

    async def body(ed, fake):
        registry.install(SameIds([   # replaces the harness' Fake (same id "fake")
            {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd", "from_line": 1, "to_line": 2}}]},
            {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd", "from_line": 1, "to_line": 2}}]},
            {"text": "读了两次。"}]))
        await ed.start_task("读两次")
        assert (await ed.wait_event(done))["message"] == "completed"
        assert [t for t, _ in ed.executions] == ["script.read", "script.read"]

    run(env, [], lambda ed, fake: body(ed, fake))