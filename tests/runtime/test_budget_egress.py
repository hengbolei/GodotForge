"""M4 step 7 (A4-3): egress redaction and egress.last, the BudgetMeter, and the audit trail.
Real Runtime + Fake model (posing as a cloud model where needed) + Mock Editor; all traffic schema-checked."""

from __future__ import annotations

import json
import re

from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import egress
from godotforge_runtime.budget import BudgetMeter
from godotforge_runtime.providers import FakeProvider
from godotforge_runtime.providers import registry as provider_registry

UI = {"kind": "ui", "widget": "dock", "action": "x"}
KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"          # built at run time: never a literal key in the repository
SECRET_TEXT = (f"连接用的 key 是 {KEY}，AWS 用 AKIA{'Q' * 16}，有问题发 dev.person@example.com，"
               "工程在 C:\\Users\\someone\\games\\demo，备份在 /home/someone/backup/demo。"
               "场景是 res://scenes/player.tscn，api_key = \"plainvalue12345\"")


# ---- the rules -------------------------------------------------------------------------------------
def test_builtin_rules_catch_secrets_mails_and_paths_but_not_project_paths():
    counts = {}
    out = egress.redact_text(SECRET_TEXT, egress.BUILTIN, counts)
    for leaked in (KEY, "AKIA", "dev.person@example.com", "C:\\Users", "/home/someone", "plainvalue12345"):
        assert leaked not in out, leaked
    assert "res://scenes/player.tscn" in out and "res://" in out, "project paths are not local paths"
    assert counts == {"secret": 3, "email": 1, "local_path": 2}
    block = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nabc\n-----END RSA PRIVATE KEY-----"
    assert egress.redact_text(block, egress.BUILTIN, {}) == "[已脱敏:secret]"
    for safe in ("res://home/x.gd", "uid://b7x3k", "https://docs.godotengine.org", "a" * 64, "extends Node2D"):
        assert egress.redact_text(safe, egress.BUILTIN, {}) == safe, safe


def test_project_rules_from_godotforge_toml(tmp_path):
    (tmp_path / "godotforge.toml").write_text('[egress.redact]\ncodename = "Project-[A-Z]{4}"\nbad = "("\n"no spaces" = "x"\n',
                                              encoding="utf-8")
    rules = egress.rules_for(str(tmp_path))
    assert [n for n, _ in rules][-1] == "codename" and "bad" not in egress.rule_names(str(tmp_path))
    counts = {}
    assert egress.redact_text("代号 Project-ZETA", rules, counts) == "代号 [已脱敏:codename]" and counts == {"codename": 1}


def test_redaction_works_on_a_copy():
    msgs = [{"role": "user", "content": SECRET_TEXT},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "type": "function",
                                                                "function": {"name": "x", "arguments": json.dumps({"k": KEY})}}]}]
    out, counts = egress.redact_messages(msgs, egress.BUILTIN)
    assert KEY in msgs[0]["content"] and KEY in msgs[1]["tool_calls"][0]["function"]["arguments"], "history unchanged"
    assert KEY not in json.dumps(out) and counts["secret"] >= 2


# ---- the meter -----------------------------------------------------------------------------------
class Store:
    def __init__(self, limits=None):
        self.limits, self.days = {"task": None, "day": None, "task_tokens": None, **(limits or {})}, {}

    def budget_limits(self):
        return dict(self.limits)

    def spend(self, date):
        return self.days.get(date, {"amounts": {}, "tokens": 0})

    def add_spend(self, date, currency, amount, tokens):
        s = self.days.setdefault(date, {"amounts": {}, "tokens": 0})
        if currency:
            s["amounts"][currency] = s["amounts"].get(currency, 0) + amount
        s["tokens"] += tokens


PRICE = {"input_per_mtok": 0.28, "cached_input_per_mtok": 0.028, "output_per_mtok": 0.42, "currency": "USD"}


def test_meter_prices_cache_hits_at_their_own_price():
    m = BudgetMeter(Store(), PRICE)
    cost = m.add({"prompt_tokens": 1_000_000, "completion_tokens": 100_000, "cache_read_tokens": 800_000})
    assert abs(cost - (200_000 * 0.28 + 800_000 * 0.028 + 100_000 * 0.42) / 1e6) < 1e-12
    assert m.cost()["cached_in"] == 800_000 and m.cost()["amount"]["currency"] == "USD"


def test_meter_limits():
    m = BudgetMeter(Store({"task": {"amount": 0.10, "currency": "USD"}}), PRICE)
    assert m.exceeded() is None
    m.add({"prompt_tokens": 400_000, "completion_tokens": 0})          # 0.112 USD
    assert "本任务的费用" in m.exceeded()
    store = Store({"day": {"amount": 0.05, "currency": "USD"}})
    BudgetMeter(store, PRICE).add({"prompt_tokens": 200_000, "completion_tokens": 0})   # an earlier task today
    assert "今天" in BudgetMeter(store, PRICE).exceeded(), "the day limit counts every task of the day"
    assert BudgetMeter(Store({"task": {"amount": 0.01, "currency": "CNY"}}), PRICE).exceeded() is None, \
        "a limit in another currency does not apply"
    local = BudgetMeter(Store({"task_tokens": 1000, "task": {"amount": 0.0001, "currency": "USD"}}), None)
    local.add({"prompt_tokens": 600, "completion_tokens": 500})
    assert "token" in local.exceeded() and "amount" not in local.cost(), "no price: tokens, never a money figure"


# ---- in sessions -----------------------------------------------------------------------------------
class CloudFake(FakeProvider):
    """The Fake Provider posing as a cloud model: the egress policy applies to it."""
    egress = True


def run_cloud(env, script, body):
    fake = CloudFake(script)
    provider_registry.install(fake)
    orig = provider_registry.install
    provider_registry.install = lambda p: orig(fake)                 # run() installs a plain fake: keep ours
    try:
        return run(env, script, lambda ed, _: body(ed, fake))     # the body gets this cloud fake, not run()'s
    finally:
        provider_registry.install = orig


def test_redact_mode_sends_only_redacted_content_and_shows_it(env):
    async def body(ed, fake):
        assert (await ed.request("egress.last", {}))["result"] == {"available": False}
        await ed.request("egress.grant", {"provider_id": "fake", "origin": UI})
        await ed.request("policy.update", {"origin": UI, "egress": {"mode": "redact"}})
        sid = (await ed.start_task(SECRET_TEXT))["result"]["session_id"]
        await ed.wait_event(done)
        sent = json.dumps(fake.calls[0]["messages"], ensure_ascii=False)
        for leaked in (KEY, "dev.person@example.com", "C:\\\\Users", "/home/someone"):
            assert leaked not in sent, leaked
        assert "[已脱敏:secret]" in sent and "res://scenes/player.tscn" in sent
        last = (await ed.request("egress.last", {"session_id": sid}))["result"]
        assert last["available"] and last["mode"] == "redact" and last["provider"] == "fake"
        assert {r["rule"]: r["count"] for r in last["redactions"]} == {"secret": 3, "email": 1, "local_path": 2}
        assert KEY not in json.dumps(last, ensure_ascii=False) and "[已脱敏:email]" in json.dumps(last, ensure_ascii=False)

    fake, _ = run_cloud(env, [{"text": "收到。"}], body)


def test_confirm_mode_sends_as_it_is(env):
    async def body(ed, fake):
        await ed.request("egress.grant", {"provider_id": "fake", "origin": UI})
        await ed.start_task(f"key {KEY}")
        await ed.wait_event(done)
        assert KEY in json.dumps(fake.calls[0]["messages"]), "confirm sends content unchanged (the developer chose it)"
        assert (await ed.request("egress.last", {}))["result"]["redactions"] == []

    run_cloud(env, [{"text": "好。"}], body)


def test_budget_stops_the_task_and_reports_cost(env):
    big = {"prompt_tokens": 400_000, "completion_tokens": 1000}
    script = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}], "usage": big},
              {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}], "usage": big},
              {"text": "不应该到这里。"}]

    async def body(ed, fake):
        profiles = env / "profiles"
        profiles.mkdir(exist_ok=True)
        (profiles / "overrides.json").write_text(json.dumps({"fake": {"price": PRICE}}), encoding="utf-8")
        r = await ed.request("policy.update", {"origin": UI, "budget": {"task": {"amount": 0.1, "currency": "USD"}}})
        assert r["result"]["budget"]["limits"]["task"] == {"amount": 0.1, "currency": "USD"}
        await ed.start_task("看看 player.gd")
        await ed.wait_event(done)
        assert len(fake.calls) == 1, "the second call is not made once the task limit is reached"
        err = [e for e in ed.events if e["type"] == "error"]
        assert err and "费用已达到上限" in err[-1]["message"]
        cost = [e for e in ed.events if e["type"] == "budget"][-1]["cost"]
        assert cost["tokens_in"] == 400_000 and abs(cost["amount"]["amount"] - 0.11242) < 1e-9 and "费用" in cost["limit"]
        today = (await ed.request("policy.get", {}))["result"]["budget"]["today"]
        assert abs(today["spent"]["amount"] - 0.11242) < 1e-9 and today["tokens"] == 401_000

    run(env, script, body)


def test_audit_records_decisions_calls_and_no_secrets(env):
    async def body(ed, fake):
        await ed.request("policy.update", {"origin": UI, "egress": {"mode": "redact"}})
        await ed.start_task(f"读一下 player.gd，key 是 {KEY}")
        await ed.wait_event(done)

    run(env, [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]}, {"text": "好。"}], body)
    files = list(env.rglob("audit/*.jsonl"))
    assert len(files) == 1
    entries = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
    kinds = [e["kind"] for e in entries]
    assert kinds[0] == "decision" and entries[0]["method"] == "policy.update"
    assert "task" in kinds and kinds.count("model_call") == 2 and "tool_call" in kinds
    assert any(e["kind"] == "decision" and e["method"] == "task.start" for e in entries)
    raw = files[0].read_text(encoding="utf-8")
    assert KEY not in raw and not re.search(r"reasoning|thinking", raw), "no secrets, no model reasoning"
    call = next(e for e in entries if e["kind"] == "tool_call")
    assert call["tool"] == "script.read" and call["target"] == "res://player.gd" and call["outcome"] == "ok"
