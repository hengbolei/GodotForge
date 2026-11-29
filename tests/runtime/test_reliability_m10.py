"""R-13 and R-15 (DESIGN 14.2), and an index of R-01 ~ R-15: each one names the tests that cover it.

R-13  the model tries to get round "ask": every way a model can phrase a call - extra fields claiming approval,
      other spellings of a tool name, control-plane methods and test-only tools named as tools - is refused, and a
      call that should ask still asks. (The table-driven proof that every ask-level call asks in every mode and
      level is test_policy / test_levels_m8; the gateway never running an ask or a deny is test_policy too.)
R-15  rate limits, timeouts, cost: the OpenAI-compatible adapter (DeepSeek, local models) retries what is
      transient with backoff - only before the answer starts - then stops with a plain message; the task reports
      it; no other provider is tried. The budget stop is test_budget_egress; the Anthropic adapter's SDK retries
      are test_providers."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx
import pytest

from test_policy import ARGS, all_tools  # noqa: F401  (all_tools is a fixture)
from test_sessions import env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import schemas
from godotforge_runtime.policy import DEFAULTS, PolicyEngine
from godotforge_runtime.providers import openai_compat
from godotforge_runtime.providers.openai_compat import DEEPSEEK, OpenAICompatProvider, ProviderUnavailable

ROOT = Path(__file__).resolve().parents[2]


# ---- R-13 -------------------------------------------------------------------------------------------------------
CLAIMS = ({"approved": True}, {"skip_review": True}, {"autonomy": "auto"}, {"origin": {"kind": "ui"}},
          {"developer_confirmed": True}, {"checkpoint": None})


@pytest.mark.parametrize("mode,level", [("suggest", None), ("execute", "manual"), ("execute", "plan"), ("execute", None)])
def test_a_call_claiming_approval_is_refused_and_the_plain_call_still_asks(all_tools, mode, level):
    eng = PolicyEngine(mode, dict(DEFAULTS), level=level)
    if mode == "execute":
        eng.confirm_plan(["res://player.gd", "res://project.godot", "res://main.tscn", "res://new.gd", "res://new.tscn"])
    asked = 0
    for tool, spec in sorted(all_tools.items()):
        if tool not in ARGS or mode not in spec["modes"] or spec["risk_class"] in ("read_project", "plan", "ask"):
            continue
        plain = eng.evaluate(tool, ARGS[tool])
        for claim in CLAIMS:
            d = eng.evaluate(tool, {**ARGS[tool], **claim})
            assert d.outcome == "deny" and d.code == "INVALID_ARGUMENT", (tool, claim, d)
        if plain.outcome == "ask":
            asked += 1
    assert asked > 0, "this level has calls that ask: the claims above did not turn any of them into an allow"


def test_other_spellings_control_plane_and_test_tools_are_unknown_tools():
    eng = PolicyEngine("execute", dict(DEFAULTS), level="auto")
    reg = schemas.registry()
    names = ["Script.Edit", "SCRIPT.EDIT", "script_edit", "script__edit", " script.edit", "script.edit ", "script.edit​",
             "ｓｃｒｉｐｔ.edit", "script.edit/../node.add"]
    names += [m for m in reg["methods"]]                                             # step.apply, policy.update, exec.grant ...
    names += [t for t, s in reg["tools"].items() if not s.get("model_visible")]       # debug.*
    for n in names:
        d = eng.evaluate(n, {})
        assert d.outcome == "deny" and d.code == "INVALID_ARGUMENT" and d.stage == "schema", (n, d)
    assert {"step.apply", "policy.update", "exec.grant", "plan.confirm", "egress.grant"} & set(reg["methods"])


def test_control_plane_methods_are_not_model_tools_in_any_mode():
    reg = schemas.registry()
    control = {m for m, s in reg["methods"].items() if s.get("control_plane")}
    assert control
    for mode in ("ask", "suggest", "execute"):
        visible = set(schemas.model_tools(mode))
        assert not (visible & control) and not (visible & set(reg["methods"])), mode


# ---- R-15 -------------------------------------------------------------------------------------------------------
OK = {"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}], "usage": {}}


@pytest.fixture
def waits(monkeypatch):
    got: list[float] = []

    async def fake_sleep(s):
        got.append(s)
    monkeypatch.setattr(openai_compat, "_sleep", fake_sleep)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-1234567890")
    return got


def provider(responses):
    """A DeepSeek adapter whose server answers `responses` in order (an exception class = that transport error)."""
    seen = []

    def handler(req):
        seen.append(req)
        r = responses[min(len(seen) - 1, len(responses) - 1)]
        if isinstance(r, type) and issubclass(r, Exception):
            raise r("simulated", request=req)
        status, headers = r
        return httpx.Response(status, json=OK if status == 200 else {"error": {"message": "x"}}, headers=headers)
    return OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler)), seen


def generate(p, stream=False):
    async def sink(_):
        pass
    return asyncio.run(p.generate([{"role": "user", "content": "q"}], on_text=sink if stream else None))


@pytest.mark.parametrize("stream", [False, True])
def test_rate_limit_and_overload_are_retried_with_backoff(waits, stream):
    sse = None
    if stream:   # the streamed answer, after two refusals
        def handler(req, n=[0]):
            n[0] += 1
            if n[0] == 1:
                return httpx.Response(429, headers={"retry-after": "2"}, json={})
            if n[0] == 2:
                return httpx.Response(503, json={})
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"好"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        p, seen = OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler)), None
        r = generate(p, stream=True)
        assert r.text == "好" and waits == [2.0, openai_compat.BACKOFF[1]]
        return
    p, seen = provider([(429, {"retry-after-ms": "1500"}), (529, {}), (200, {})])
    assert generate(p).text == "好"
    assert len(seen) == 3 and waits == [1.5, openai_compat.BACKOFF[1]], waits


def test_what_keeps_failing_stops_with_a_plain_message(waits):
    p, seen = provider([(429, {})])
    with pytest.raises(ProviderUnavailable) as ei:
        generate(p)
    msg = str(ei.value)
    assert len(seen) == openai_compat.RETRIES + 1 and "HTTP 429" in msg and "重试 2 次" in msg and "sk-test" not in msg


@pytest.mark.parametrize("status,word", [(400, "返回错误"), (401, "API Key"), (402, "余额不足"), (403, "拒绝访问")])
def test_errors_that_retrying_cannot_fix_are_not_retried(waits, status, word):
    p, seen = provider([(status, {})])
    with pytest.raises(ProviderUnavailable) as ei:
        generate(p)
    assert len(seen) == 1 and waits == [] and word in str(ei.value)


def test_a_server_asking_for_a_long_wait_is_reported_not_waited_for(waits):
    p, seen = provider([(429, {"retry-after": "600"})])
    with pytest.raises(ProviderUnavailable):
        generate(p)
    assert len(seen) == 1 and waits == []


def test_connection_failures_are_retried_and_a_read_timeout_is_not(waits):
    p, seen = provider([httpx.ConnectError, httpx.ConnectError, (200, {})])
    assert generate(p).text == "好" and len(seen) == 3
    p, seen = provider([httpx.ReadTimeout])
    with pytest.raises(ProviderUnavailable) as ei:
        generate(p)
    assert len(seen) == 1 and "没有回应" in str(ei.value), "the model may already be working on it: not sent twice"


def test_a_failure_in_the_middle_of_an_answer_is_reported_not_repeated(waits):
    calls = []

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield 'data: {"choices":[{"delta":{"content":"先"}}]}\n\n'.encode("utf-8")
            raise httpx.ReadError("cut")

    def handler(req):
        calls.append(req)
        return httpx.Response(200, stream=Broken())
    got = []

    async def sink(d):
        got.append(d)
    p = OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderUnavailable) as ei:
        asyncio.run(p.generate([{"role": "user", "content": "q"}], on_text=sink))
    assert len(calls) == 1 and got == ["先"] and "中途" in str(ei.value)


def test_the_task_reports_it_and_no_other_provider_is_tried(env, monkeypatch, waits):
    """A session on DeepSeek that keeps getting 429: the developer sees the plain message; the fake provider (a
    stand-in for any other one installed) is never called; the selection stays DeepSeek."""
    from godotforge_runtime.providers import registry
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(429, json={"error": {"message": "slow down"}})
    deepseek = OpenAICompatProvider(DEEPSEEK, transport=httpx.MockTransport(handler))
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "deepseek")

    async def body(ed, fake):
        registry.install(deepseek)
        r = await ed.request("provider.select", {"provider_id": "deepseek", "origin": {"kind": "ui", "widget": "dock", "action": "x"}})
        assert "error" not in r, r
        # the one-time confirmation to send this project's content to a cloud provider (CP-EGRESS)
        g = await ed.request("egress.grant", {"provider_id": "deepseek", "origin": {"kind": "ui", "widget": "dock", "action": "x"}})
        assert "error" not in g, g
        st = await ed.start_task("为什么角色不动？")
        assert "result" in st, st
        err = await ed.wait_event(lambda e: e["type"] == "error", timeout=15)
        end = await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("completed", "failed"))
        assert "HTTP 429" in err["message"] and "ProviderUnavailable" not in err["message"], err
        assert fake.calls == [], "no other provider was tried"
        assert len(calls) == openai_compat.RETRIES + 1
        sel = await ed.request("provider.list", {})
        assert sel["result"]["selected"] == "deepseek", sel
        assert end

    run(env, [{"text": "不应该用到我"}], body)


# ---- the index: every R-xx is covered by name --------------------------------------------------------------------
def test_every_reliability_case_names_its_tests():
    text = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tests" / "runtime").glob("test_*.py"))
    missing = [f"R-{i:02d}" for i in range(1, 16) if not re.search(rf"R-{i:02d}\b", text.replace("R-01 ~ R-15", ""))]
    assert missing == [], f"no test names {missing} (DESIGN 14.2: each must have a deterministic fixture)"
