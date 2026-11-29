"""G1-4 Runtime side: streamed answers, cancel mid-stream, model choice across reconnects.

Same harness as test_sessions.py (real Runtime + Mock Editor + Fake Provider, every message
schema-checked), plus adapter-level streaming tests over mock transports."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from test_providers import FAKE_KEY, Replay, anthropic_with, fixture  # noqa: F401  (shared helpers)
from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime.agent import tool_manifest
from godotforge_runtime.agent.loop import TextStream
from godotforge_runtime.providers import DEEPSEEK, OpenAICompatProvider

LONG = "角色不动是因为 res://player.gd:6 每一帧都把 velocity 重置为 Vector2.ZERO。" * 6


def deltas(ed, sid=None):
    return [e["text"] for e in ed.events if e["type"] == "text_delta" and (sid is None or e["session_id"] == sid)]


# ---- loop: coalescing ------------------------------------------------------------------
class _Sink:
    def __init__(self):
        self.events = []

    async def event(self, sid, type_, **kw):
        self.events.append((type_, kw.get("text")))


def test_text_stream_coalesces_and_completes():
    sink = _Sink()

    async def go():
        s = TextStream(sink, "s")
        for ch in LONG:                       # one character at a time, as a fast model would
            await s(ch)
        await s.finish(LONG + "\n（输出达到长度上限，已截断）")

    asyncio.run(go())
    texts = [t for k, t in sink.events if k == "text_delta"]
    assert "".join(texts) == LONG + "\n（输出达到长度上限，已截断）", "nothing lost, suffix added once"
    assert len(texts) <= len(LONG) // TextStream.FLUSH_CHARS + 3, "fragments are coalesced"
    assert sink.events[-1] == ("text_done", None)


# ---- sessions ------------------------------------------------------------------------
def test_answer_arrives_as_several_deltas_with_tool_and_budget_events(env):
    script = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
              {"text": LONG, "chunk": 3}]

    async def body(ed, fake):
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        parts = deltas(ed)
        assert len(parts) > 1 and "".join(parts) == LONG
        kinds = [e["type"] for e in ed.events]
        assert kinds.index("tool_started") < kinds.index("tool_finished") < kinds.index("text_delta")
        assert next(e for e in ed.events if e["type"] == "tool_finished")["message"] == "script.read ok"
        assert any(e["type"] == "budget" and "tokens" in e["message"] for e in ed.events)

    run(env, script, body)


def test_cancel_mid_stream_keeps_partial_text_and_session_usable(env):
    script = [{"text": LONG, "chunk": 2, "chunk_delay": 0.02},
              {"text": "好的，换个问题。"}]

    async def body(ed, fake):
        sid = (await ed.start_task("详细解释一下"))["result"]["session_id"]
        await ed.wait_event(lambda e: e["type"] == "text_delta")
        r = await ed.request("task.cancel", {"session_id": sid, "origin": {"kind": "ui", "widget": "dock", "action": "cancel"}})
        assert r["result"] == {"cancelled": True, "state": "CANCELLED"}
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "cancelled")
        partial = "".join(deltas(ed, sid))
        assert 0 < len(partial) < len(LONG) and LONG.startswith(partial), "streaming stopped where it was cancelled"
        n = len(ed.events)
        await asyncio.sleep(0.3)
        assert not any(e["type"] == "text_delta" for e in ed.events[n:]), "no text after cancel"
        # the same conversation continues
        ed.events.clear()
        await ed.start_task("算了，换个问题", session_id=sid)
        end = await ed.wait_event(done)
        assert end["message"] == "completed" and "".join(deltas(ed)) == "好的，换个问题。"
        history = fake.calls[-1]["messages"]
        assert history[1]["content"].endswith("详细解释一下"), "the cancelled question is kept"
        assert history[2]["role"] == "assistant" and history[2]["content"].startswith(partial.strip())
        assert "取消" in history[2]["content"]

    run(env, script, body)


def test_truncated_tool_call_is_never_executed(env):
    # cut off twice: the first time the model may try again (M3 step 7), the second time the run stops
    cut = {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}], "stop_reason": "max_tokens"}
    script = [cut, cut]

    async def body(ed, fake):
        await ed.start_task("看看脚本")
        end = await ed.wait_event(done)
        assert end["message"] == "failed"
        assert ed.tool_calls == []
        assert any(e["type"] == "error" and "长度上限" in e["message"] for e in ed.events)

    run(env, script, body)


def test_provider_choice_survives_reconnect(env):
    async def body(ed, fake):
        pick = {"kind": "ui", "widget": "dock", "action": "pick"}
        assert (await ed.request("provider.select", {"provider_id": "deepseek", "origin": pick}))["result"] == {"selected": "deepseek"}
        await ed.disconnect()
        await ed.connect()
        assert (await ed.request("provider.list", {}))["result"]["selected"] == "deepseek"

    run(env, [], body)


# ---- adapters ------------------------------------------------------------------------
def test_anthropic_streaming_request_and_deltas(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    replay = Replay([(200, fixture("text"), {})])
    got: list[str] = []

    async def sink(d):
        got.append(d)

    r = asyncio.run(anthropic_with(replay).generate([{"role": "user", "content": "q"}], tool_manifest("ask"), on_text=sink))
    body = replay.requests[0]["body"]
    assert body["stream"] is True and body["max_tokens"] == 64000
    assert all(t["eager_input_streaming"] is True for t in body["tools"])
    assert len(got) > 1 and "".join(got) == r.text == fixture("text")["content"][1]["text"]
    assert r.usage["cache_read_tokens"] == 1800 and r.stop_reason == "end_turn"


def test_anthropic_streaming_tool_use_is_reassembled(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    replay = Replay([(200, fixture("tool_use"), {})])

    async def sink(d):
        pass

    r = asyncio.run(anthropic_with(replay).generate([{"role": "user", "content": "q"}], tool_manifest("ask"), on_text=sink))
    assert [c.name for c in r.tool_calls] == ["errors.read", "script.read"]
    assert r.tool_calls[1].arguments == {"path": "res://player.gd"}
    assert r.raw_message["anthropic_content"][0]["signature"] == fixture("tool_use")["content"][0]["signature"]


def test_openai_compat_streaming_joins_tool_call_fragments(env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-1234567890")
    chunks = [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "先看"}}]},
        {"choices": [{"index": 0, "delta": {"content": "脚本。"}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_a", "type": "function",
                                                            "function": {"name": "script__read", "arguments": "{\"pa"}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "th\": \"res://player.gd\"}"}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 30}},
    ]
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})

    got: list[str] = []

    async def sink(d):
        got.append(d)

    r = asyncio.run(OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler)).generate(
        [{"role": "user", "content": "q"}], tool_manifest("ask"), on_text=sink))
    assert seen[0]["stream"] is True and seen[0]["stream_options"] == {"include_usage": True}
    assert got == ["先看", "脚本。"] and r.text == "先看脚本。"
    assert [(c.id, c.name, c.arguments) for c in r.tool_calls] == [("call_a", "script.read", {"path": "res://player.gd"})]
    assert r.stop_reason == "tool_calls" and r.usage == {"prompt_tokens": 120, "completion_tokens": 30}


def test_openai_compat_streaming_http_error_raises(env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-1234567890")
    transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"error": {"message": "bad key"}}))

    async def sink(d):
        pass

    from godotforge_runtime.providers.openai_compat import ProviderUnavailable
    with pytest.raises(ProviderUnavailable) as ei:   # R-15: a plain message, not retried (401 is not transient)
        asyncio.run(OpenAICompatProvider(DEEPSEEK, transport=transport).generate([{"role": "user", "content": "q"}], on_text=sink))
    assert "HTTP 401" in str(ei.value) and "API Key" in str(ei.value) and "sk-test" not in str(ei.value)


def test_env_fake_provider_is_one_instance(env, monkeypatch, tmp_path):
    # Regression (found by the Dock test): the registry rebuilt the env Fake on every lookup,
    # so its script restarted from the first turn on each model call.
    from godotforge_runtime.providers import registry
    script = tmp_path / "fake.json"
    script.write_text('[{"text": "a"}, {"text": "b"}]', encoding="utf-8")
    monkeypatch.setenv("GODOTFORGE_FAKE_SCRIPT", str(script))
    registry.reset()
    assert registry.get("fake") is registry.get("fake")
    first = asyncio.run(registry.get("fake").generate([]))
    second = asyncio.run(registry.get("fake").generate([]))
    assert (first.text, second.text) == ("a", "b")

def test_slow_availability_check_does_not_block_the_runtime(env):
    # Regression (found by the round-trip latency): probing an unreachable local endpoint took
    # 0.3 s on the event loop, stalling every other message while provider.list ran.
    import time
    from godotforge_runtime.providers import FakeProvider
    from godotforge_runtime.providers import registry

    class Slow(FakeProvider):
        id = "slow"

        def available(self):
            time.sleep(0.6)
            return False, "unreachable"

    registry.install(Slow())

    async def body(ed, fake):
        async def timed(coro):
            t0 = time.perf_counter()
            await coro
            return time.perf_counter() - t0

        listing, quick = await asyncio.gather(
            timed(ed.request("provider.list", {})),
            timed(ed.request("task.cancel", {"session_id": "none", "origin": {"kind": "ui", "widget": "dock", "action": "cancel"}})))
        assert listing >= 0.5 and quick < 0.3, (listing, quick)

    run(env, [], body)

def test_empty_final_answer_is_a_failure_not_silence(env):
    # Found by eval v1: a local reasoning model returned no text after six tool calls and the
    # session was reported "completed" with nothing shown.
    # M10: one reminder first (the answer may be in the unshown thinking); a second empty reply is the failure.
    script = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]}, {"text": ""}, {"text": ""}]

    async def body(ed, fake):
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done)
        assert end["message"] == "failed"
        assert any(e["type"] == "error" and e["message"] == "模型没有给出回答" for e in ed.events)
        assert len(fake.calls) == 3 and "回答没有显示出来" in fake.calls[2]["messages"][-1]["content"]

    run(env, script, body)


def test_an_empty_final_answer_gets_one_reminder_then_the_answer_shows(env):
    script = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]}, {"text": ""},
              {"text": "res://player.gd:6 把 velocity 设成了 ZERO。"}]

    async def body(ed, fake):
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        assert "res://player.gd:6" in "".join(e.get("text", "") for e in ed.events if e["type"] == "text_delta")
        assert not any(e["type"] == "error" for e in ed.events)

    run(env, script, body)


def test_the_main_scene_is_in_the_context(env, tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="P"\nrun/main_scene="res://scenes/main.tscn"\n\n'
                                        '[editor]\n\nrun/main_scene="res://not/this.tscn"\n', encoding="utf-8")

    async def body(ed, fake):
        await ed.start_task("这个游戏的主场景里有什么？")
        await ed.wait_event(done)
        q = fake.calls[0]["messages"][-1]["content"]
        assert '"main_scene": "res://scenes/main.tscn"' in q, q[:400]

    run(env, [{"text": "好。"}], body, project_root=str(proj).replace("\\", "/"))

def test_provider_list_reports_the_selection_at_reply_time(env):
    # Regression (found by the live S-01 test): provider.list captured the selection when the
    # request arrived; a provider.select handled while the list was built made the reply stale and
    # the Dock snapped back to the old provider.
    import time
    from godotforge_runtime.providers import FakeProvider
    from godotforge_runtime.providers import registry

    class Slow(FakeProvider):
        id = "slow"

        def available(self):
            time.sleep(0.4)
            return True, ""

    registry.install(Slow())

    async def body(ed, fake):
        pick = {"kind": "ui", "widget": "dock", "action": "pick"}
        listing = asyncio.create_task(ed.request("provider.list", {}))
        await asyncio.sleep(0.1)
        assert "error" not in await ed.request("provider.select", {"provider_id": "deepseek", "origin": pick})
        assert (await listing)["result"]["selected"] == "deepseek"

    run(env, [], body)