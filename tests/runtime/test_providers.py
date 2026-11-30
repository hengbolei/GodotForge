"""Provider layer v1 (A1-2): capability profiles, credential store, Anthropic adapter.

All offline: the Anthropic adapter is exercised through the official SDK against an
httpx2.MockTransport that replays recorded-shape responses. No key, no network."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import anthropic
import httpx
import httpx2
import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import credentials, logs, schemas  # noqa: E402
from godotforge_runtime.agent import tool_manifest  # noqa: E402
from godotforge_runtime.ipc.server import amain  # noqa: E402
from godotforge_runtime.providers import (ANTHROPIC, DEEPSEEK, AnthropicProvider, FakeProvider,  # noqa: E402
                                          OpenAICompatProvider, ProviderConfig)
from godotforge_runtime.providers import profiles  # noqa: E402
from godotforge_runtime.providers import registry as provider_registry  # noqa: E402
from godotforge_runtime.providers.anthropic import (from_anthropic_response, to_anthropic_messages,  # noqa: E402
                                                    to_anthropic_tools)
from support.mock_editor import MockEditor  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "anthropic"
FAKE_KEY = "sk-ant-test-0000-must-never-appear-anywhere"
PLAYER_GD = "extends CharacterBody2D\n\nvar speed := 200\n\nfunc _physics_process(delta):\n\tvelocity = Vector2.ZERO\n\tmove_and_slide()\n"


def fixture(name: str) -> dict:
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("GODOTFORGE_RECORD", str(tmp_path / "traffic.jsonl"))
    provider_registry.reset()
    yield tmp_path
    provider_registry.reset()


def sse(message: dict, chunk: int = 6) -> bytes:
    """Server-sent events equivalent to one Messages API response (for streaming requests)."""
    out: list[str] = []

    def add(kind: str, data: dict) -> None:
        out.append(f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")

    usage = message["usage"]
    add("message_start", {"type": "message_start", "message": {**message, "content": [], "stop_reason": None,
                                                               "stop_details": None, "usage": {**usage, "output_tokens": 1}}})
    for i, b in enumerate(message["content"]):
        if b["type"] == "text":
            add("content_block_start", {"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}})
            for j in range(0, len(b["text"]), chunk):
                add("content_block_delta", {"type": "content_block_delta", "index": i,
                                            "delta": {"type": "text_delta", "text": b["text"][j:j + chunk]}})
        elif b["type"] == "thinking":
            add("content_block_start", {"type": "content_block_start", "index": i,
                                        "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
            add("content_block_delta", {"type": "content_block_delta", "index": i,
                                        "delta": {"type": "signature_delta", "signature": b["signature"]}})
        elif b["type"] == "tool_use":
            add("content_block_start", {"type": "content_block_start", "index": i,
                                        "content_block": {"type": "tool_use", "id": b["id"], "name": b["name"], "input": {}}})
            raw = json.dumps(b["input"], ensure_ascii=False)
            for part in (raw[:len(raw) // 2], raw[len(raw) // 2:]):
                add("content_block_delta", {"type": "content_block_delta", "index": i,
                                            "delta": {"type": "input_json_delta", "partial_json": part}})
        add("content_block_stop", {"type": "content_block_stop", "index": i})
    add("message_delta", {"type": "message_delta",
                          "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None,
                                    "stop_details": message.get("stop_details")},
                          "usage": usage})
    add("message_stop", {"type": "message_stop"})
    return "".join(out).encode("utf-8")


class Replay:
    """MockTransport handler: answers each request with the next scripted response and records it.
    Streaming requests get the same response as server-sent events."""

    def __init__(self, responses: list[tuple[int, dict, dict]]):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append({"url": str(request.url), "headers": dict(request.headers),
                              "body": json.loads(request.content or b"{}")})
        status, body, headers = self.responses.pop(0)
        if status == 200 and self.requests[-1]["body"].get("stream"):
            return httpx2.Response(200, content=sse(body), headers={"request-id": "req_test", "content-type": "text/event-stream"})
        return httpx2.Response(status, json=body, headers={"request-id": "req_test", **headers})


def anthropic_with(replay: Replay, **kw) -> AnthropicProvider:
    return AnthropicProvider(http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(replay)), **kw)


# ---- capability profiles --------------------------------------------------------------
def test_profiles_declared_defaults_and_hints(env):
    a = profiles.load("anthropic", "claude-opus-5-5")
    assert a.source == "declared" and a.context_limit == 1_000_000 and a.options["effort"] == "medium"
    assert a.strategy_hints() == {"context_budget": 32000, "max_tools_per_step": 8, "plan_granularity": "coarse"}
    local = profiles.load("local", "qwen")
    assert local.strategy_hints()["max_tools_per_step"] == 4 and local.strategy_hints()["context_budget"] == 8192
    # M10: from 64K on, half the context (DeepSeek 16K -> 32K: a quarter compacted a multi-file task's reads away)
    assert profiles.load("deepseek", "deepseek-chat").strategy_hints()["context_budget"] == 32000
    weak = profiles.ModelProfile("x", "y", tool_calling="json_constrained")
    assert weak.strategy_hints()["max_tools_per_step"] == 1


def test_profiles_measured_then_override_layers(env):
    d = profiles.profiles_dir()
    (d / "measured").mkdir()
    (d / "measured" / "local.json").write_text(json.dumps(
        {"model": "qwen", "context_limit": 16384, "tool_calling": "json_constrained", "measured_at": "2026-11-12"}), encoding="utf-8")
    (d / "overrides.json").write_text(json.dumps(
        {"local": {"context_limit": 8192, "provider": "evil", "max_output": -5, "bogus": 1, "options": {"x": 1}}}), encoding="utf-8")
    p = profiles.load("local", "qwen")
    assert p.tool_calling == "json_constrained" and p.measured_at == "2026-11-12"   # from measured
    assert p.context_limit == 8192 and p.options == {"x": 1} and p.source == "override"
    assert p.provider == "local" and p.max_output == 4096                             # invalid fields ignored
    # a measured profile for a different model is not applied (the override still is)
    other = profiles.load("local", "other-model")
    assert other.tool_calling == "native" and other.measured_at is None and other.context_limit == 8192


def test_profiles_survive_corrupt_files(env):
    (profiles.profiles_dir() / "overrides.json").write_text("{not json", encoding="utf-8")
    assert profiles.load("deepseek", "deepseek-chat").source == "declared"


# ---- credentials -----------------------------------------------------------------------
def test_credentials_env_first_and_registered_for_redaction(env, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_TEST_KEY", "plain-secret-value-without-pattern")
    assert credentials.source("GODOTFORGE_TEST_KEY") == "env"
    value = credentials.get("GODOTFORGE_TEST_KEY")
    monkeypatch.delenv("GODOTFORGE_TEST_KEY")      # gone from env: redaction must still know it
    assert logs.redact(f"key={value}") == "key=<redacted>"


def test_credential_names_are_restricted():
    with pytest.raises(ValueError):
        credentials._target("../x")


@pytest.mark.skipif(not credentials.store_available(), reason="OS credential store is Windows-only for now")
def test_windows_credential_store_roundtrip(env):
    name = "GODOTFORGE_TEST_" + uuid.uuid4().hex.upper()
    secret = "store-secret-" + uuid.uuid4().hex
    try:
        assert credentials.source(name) is None and credentials.get(name) is None
        credentials.store_write(name, secret)
        assert credentials.source(name) == "credential_store"
        assert credentials.get(name) == secret
        assert logs.redact(secret) == "<redacted>"
    finally:
        assert credentials.store_delete(name) is True
    assert credentials.source(name) is None and credentials.store_delete(name) is False


def test_provider_unavailable_without_any_credential(env):
    p = AnthropicProvider(ProviderConfig("anthropic", "A", "https://x.invalid", "claude-opus-5-5", "GODOTFORGE_ABSENT_KEY_XYZ"))
    ok, reason = p.available()
    assert not ok and "GODOTFORGE_ABSENT_KEY_XYZ" in reason and p.credential_source() is None


# ---- Anthropic format translation ------------------------------------------------------
def test_tools_translate_from_the_registry_manifest():
    tools = to_anthropic_tools(tool_manifest("ask"))
    assert {t["name"] for t in tools} == {"editor__context", "scene__inspect", "node__inspect", "script__read", "errors__read", "project__index", "project__refs", "skill__load", "lsp__diagnostics",
                                          "runtime__inspect", "runtime__sample", "runtime__capture", "api__lookup"}
    for t in tools:
        assert set(t) == {"name", "description", "input_schema"} and t["input_schema"]["type"] == "object"


def test_messages_translate_and_tool_results_merge():
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "为什么角色不动？"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "errors__read", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "script__read", "arguments": "{\"path\": \"res://player.gd\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{\"errors\": []}"},
        {"role": "tool", "tool_call_id": "c2", "content": "{\"error\": \"NOT_FOUND\", \"message\": \"x\"}"},
        {"role": "assistant", "content": "第 6 行。"},
        {"role": "user", "content": "那怎么改？"},
    ]
    system, out = to_anthropic_messages(msgs)
    assert system == "SYS"
    assert [m["role"] for m in out] == ["user", "assistant", "user", "assistant", "user"]
    assert out[1]["content"][0] == {"type": "tool_use", "id": "c1", "name": "errors__read", "input": {}}
    assert out[1]["content"][1]["input"] == {"path": "res://player.gd"}
    results = out[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["c1", "c2"], "all tool results of one turn go in one user message"
    assert "is_error" not in results[0] and results[1]["is_error"] is True


def test_verbatim_blocks_are_sent_back_unchanged():
    blocks = fixture("tool_use")["content"]
    _, out = to_anthropic_messages([{"role": "user", "content": "q"},
                                    {"role": "assistant", "content": "", "anthropic_content": blocks, "tool_calls": []}])
    assert out[1]["content"] == blocks   # thinking block with its signature, untouched


def test_response_parsing_tool_use_text_usage():
    r = from_anthropic_response(fixture("tool_use"))
    assert [c.name for c in r.tool_calls] == ["errors.read", "script.read"]
    assert r.tool_calls[1].arguments == {"path": "res://player.gd"}
    assert r.raw_message["tool_calls"][1]["function"]["name"] == "script__read"
    assert r.stop_reason == "tool_use"
    assert r.usage == {"prompt_tokens": 2100 + 1800 + 0, "completion_tokens": 90, "cache_read_tokens": 1800, "cache_write_tokens": 0}
    final = from_anthropic_response(fixture("text"))
    assert final.tool_calls == [] and "res://player.gd:6" in final.text


def test_refusal_is_reported_not_silent():
    r = from_anthropic_response(fixture("refusal"))
    assert r.stop_reason == "refusal" and "cyber" in r.text


# ---- Anthropic adapter over HTTP (SDK + MockTransport) ---------------------------------
def test_request_shape_headers_and_fallback(env):
    replay = Replay([(200, fixture("text"), {})])
    p = anthropic_with(replay)
    asyncio.run(p.generate([{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}], tool_manifest("ask")))
    req = replay.requests[0]
    assert req["url"].split("?")[0].endswith("/v1/messages")
    h = req["headers"]
    assert h["authorization"] == f"Bearer {FAKE_KEY}" and "anthropic-version" in h   # SDK 2.x sends the key as a bearer token
    assert "server-side-fallback-2026-07-01" in h["anthropic-beta"]
    b = req["body"]
    assert b["model"] == "claude-opus-5-5" and b["max_tokens"] == 16000 and b["system"] == "SYS"
    assert b["fallbacks"] == "default" and b["output_config"] == {"effort": "medium"}
    assert b["cache_control"] == {"type": "ephemeral"} and b["tool_choice"] == {"type": "auto"}
    assert "thinking" not in b and "temperature" not in b
    assert "pattern" not in json.dumps(b["tools"])


def test_override_disables_fallback_and_changes_effort(env):
    (profiles.profiles_dir() / "overrides.json").write_text(json.dumps(
        {"anthropic": {"options": {"refusal_fallback": False, "effort": "low"}, "max_output": 2048}}), encoding="utf-8")
    replay = Replay([(200, fixture("text"), {})])
    asyncio.run(anthropic_with(replay).generate([{"role": "user", "content": "hi"}]))
    req = replay.requests[0]
    assert "anthropic-beta" not in req["headers"]
    assert "fallbacks" not in req["body"] and req["body"]["output_config"] == {"effort": "low"} and req["body"]["max_tokens"] == 2048


def test_retries_rate_limit_then_succeeds(env):
    err = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    replay = Replay([(429, err, {"retry-after-ms": "1"}), (529, err | {"error": {"type": "overloaded_error", "message": "x"}}, {"retry-after-ms": "1"}),
                     (200, fixture("text"), {})])
    r = asyncio.run(anthropic_with(replay).generate([{"role": "user", "content": "hi"}]))
    assert len(replay.requests) == 3 and "res://player.gd:6" in r.text


def test_bad_request_is_not_retried_and_key_not_in_error(env):
    err = {"type": "error", "error": {"type": "invalid_request_error", "message": "bad tools"}}
    replay = Replay([(400, err, {})])
    with pytest.raises(anthropic.BadRequestError) as ei:
        asyncio.run(anthropic_with(replay).generate([{"role": "user", "content": "hi"}]))
    assert len(replay.requests) == 1 and FAKE_KEY not in str(ei.value)


def test_missing_key_fails_before_any_request(env, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    replay = Replay([])
    p = AnthropicProvider(ProviderConfig("anthropic", "A", "https://x.invalid", "claude-opus-5-5", "GODOTFORGE_ABSENT_KEY_XYZ"),
                          http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(replay)))
    with pytest.raises(RuntimeError):
        asyncio.run(p.generate([{"role": "user", "content": "hi"}]))
    assert replay.requests == []


def test_openai_compat_strips_private_keys_before_sending(env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-1234567890")
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    p = OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler))
    r = asyncio.run(p.generate([{"role": "user", "content": "q"},
                                {"role": "assistant", "content": "a", "anthropic_content": [{"type": "thinking", "thinking": "", "signature": "s"}]},
                                {"role": "user", "content": "q2"}]))
    assert "anthropic_content" not in json.dumps(seen[0]) and seen[0]["max_tokens"] == 8192
    assert r.stop_reason == "stop"


# ---- end to end: Runtime + Mock Editor + Anthropic adapter (offline) -------------------
def run_session(env: Path, providers: list, body):
    for p in providers:
        provider_registry.install(p)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        editor = MockEditor(env, "test")
        editor.scripts["res://player.gd"] = PLAYER_GD
        try:
            await editor.connect()
            await body(editor)
        finally:
            if editor.ws is not None:
                await editor.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())
    raw = (env / "traffic.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(l) for l in raw.splitlines() if l.strip()]
    problems = check_recording(lines)
    assert not problems, "\n".join(problems[:20])
    return raw


def done(e):
    return e["type"] == "session_state" and e.get("message") in ("completed", "failed", "cancelled")


def grant(ed, pid):
    return ed.request("egress.grant", {"provider_id": pid, "origin": {"kind": "ui", "widget": "dock", "action": "allow_egress"}})


def select(ed, pid):
    return ed.request("provider.select", {"provider_id": pid, "origin": {"kind": "ui", "widget": "dock", "action": "pick"}})


def test_ask_session_end_to_end_with_anthropic_adapter(env, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "anthropic")
    replay = Replay([(200, fixture("tool_use"), {}), (200, fixture("text"), {})])

    async def body(ed):
        ed.errors.append({"kind": "warning", "message": "Player doesn't move", "file": "res://player.gd", "line": 6,
                          "function": "_physics_process", "script_backtrace": []})
        refused = await ed.start_task("为什么角色不动？")
        assert refused["error"]["data"]["gf_code"] == "POLICY_REQUIRES_APPROVAL", "cloud egress needs a first confirmation"
        assert replay.requests == []
        assert "error" not in await grant(ed, "anthropic")
        await ed.start_task("为什么角色不动？")
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        assert [t for t, _ in ed.tool_calls] == ["errors.read", "script.read"]
        answer = "".join(e.get("text", "") for e in ed.events if e["type"] == "text_delta")
        assert "res://player.gd:6" in answer
        listed = (await ed.request("provider.list", {}))["result"]
        a = next(p for p in listed["providers"] if p["id"] == "anthropic")
        assert a["available"] and a["credential_source"] == "env" and a["capabilities"]["context_limit"] == 1_000_000

    raw = run_session(env, [anthropic_with(replay)], body)
    second = replay.requests[1]["body"]["messages"]
    # the assistant turn is echoed verbatim (thinking block + signature), results follow in one user turn
    assert second[1]["content"] == fixture("tool_use")["content"]
    assert [b["type"] for b in second[2]["content"]] == ["tool_result", "tool_result"]
    assert "6\t\tvelocity = Vector2.ZERO" in json.loads(second[2]["content"][1]["content"])["text"]
    logs_text = "".join(p.read_text(encoding="utf-8") for p in (env / "logs").glob("*.log"))
    assert FAKE_KEY not in raw and FAKE_KEY not in logs_text


def test_switching_provider_mid_session_keeps_history(env, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "fake")
    fake = FakeProvider([
        {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
        {"text": "speed 在 res://player.gd:3，值为 200。"},
    ])
    replay = Replay([(200, fixture("text"), {})])

    async def body(ed):
        sid = (await ed.start_task("speed 是多少？"))["result"]["session_id"]
        await ed.wait_event(done)
        ed.events.clear()
        assert "error" not in await select(ed, "anthropic")
        assert "error" not in await grant(ed, "anthropic")
        await ed.start_task("那为什么角色不动？", session_id=sid)
        end = await ed.wait_event(done)
        assert end["message"] == "completed"

    run_session(env, [fake, anthropic_with(replay)], body)
    msgs = replay.requests[0]["body"]["messages"]
    # history produced by an OpenAI-format provider, translated for Anthropic
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant", "user"]
    assert msgs[1]["content"][0]["type"] == "tool_use" and msgs[1]["content"][0]["name"] == "script__read"
    assert msgs[2]["content"][0]["type"] == "tool_result"
    assert "res://player.gd:3" in msgs[3]["content"][0]["text"]


def test_provider_list_validates_with_capabilities(env):
    listing = provider_registry.describe("anthropic")
    assert not schemas.errors("methods/provider.list.result.json", listing)
    assert FAKE_KEY not in json.dumps(listing)


def test_local_model_manifest_supplies_the_measured_profile(env):
    p = profiles.load("local", "qwen3.5-4b-q4km")
    assert p.source == "measured" and p.measured_at == "2026-11-12" and p.parallel_tool_calls is False
    assert profiles.load("local", "some-other-model").source == "declared"
    assert profiles.load("local", "../../etc/passwd").source == "declared", "model names never become paths"

def test_openai_compatible_cache_hits_are_reported():
    from godotforge_runtime.providers.openai_compat import _reply
    assert _reply("x", [], {"prompt_tokens": 100, "prompt_cache_hit_tokens": 64}, "stop").usage["cache_read_tokens"] == 64
    assert _reply("x", [], {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 32}}, "stop").usage["cache_read_tokens"] == 32
    assert "cache_read_tokens" not in _reply("x", [], {"prompt_tokens": 100}, "stop").usage
