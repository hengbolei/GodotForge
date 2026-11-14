"""A1-4 minimum egress control: per-project switch + first-time confirmation per cloud provider."""

from __future__ import annotations

from test_providers import FAKE_KEY, Replay, anthropic_with, fixture  # noqa: F401
from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime.providers import FakeProvider

UI = {"kind": "ui", "widget": "dock", "action": "x"}


async def select(ed, pid):
    return await ed.request("provider.select", {"provider_id": pid, "origin": UI})


async def policy(ed, **egress):
    return await ed.request("policy.update", {"egress": egress, "origin": UI})


def _eg(result: dict) -> dict:
    """The egress state without the (read-only) list of redaction rules in force (M4)."""
    return {k: v for k, v in result["egress"].items() if k != "redact_rules"}

def test_cloud_provider_needs_confirmation_once_per_project(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    replay = Replay([(200, fixture("text"), {}), (200, fixture("text"), {})])

    async def body(ed, fake):
        assert _eg((await ed.request("policy.get", {}))["result"]) == {"mode": "confirm", "granted": []}
        listing = (await ed.request("provider.list", {}))["result"]["providers"]
        cloud = {p["id"]: p for p in listing if p["egress"]}
        assert cloud["anthropic"]["egress_granted"] is False
        assert all("egress_granted" not in p for p in listing if not p["egress"])
        # the local / test provider never needs a confirmation
        await ed.start_task("本地问题")
        assert (await ed.wait_event(done))["message"] == "completed"
        await select(ed, "anthropic")
        r = await ed.start_task("云端问题")
        assert r["error"]["data"]["gf_code"] == "POLICY_REQUIRES_APPROVAL" and "Anthropic" in r["error"]["message"]
        assert replay.requests == [], "nothing was sent before the confirmation"
        # a model / non-UI origin cannot grant itself egress
        bad = await ed.request("egress.grant", {"provider_id": "anthropic", "origin": {"kind": "model", "widget": "", "action": ""}})
        assert bad["error"]["data"]["gf_code"] == "POLICY_DENIED"
        ok = await ed.request("egress.grant", {"provider_id": "anthropic", "origin": UI})
        assert _eg(ok["result"]) == {"mode": "confirm", "granted": ["anthropic"]}
        ed.events.clear()
        await ed.start_task("云端问题")
        assert (await ed.wait_event(done))["message"] == "completed"
        assert len(replay.requests) == 1
        # remembered: after reconnecting, no new confirmation
        await ed.disconnect()
        await ed.connect()
        listing = (await ed.request("provider.list", {}))["result"]["providers"]
        assert next(p for p in listing if p["id"] == "anthropic")["egress_granted"] is True
        ed.events.clear()
        await ed.start_task("再问一次")
        assert (await ed.wait_event(done))["message"] == "completed"

    run(env, [{"text": "本地回答"}], lambda ed, fake: _with(ed, fake, body, replay))


async def _with(ed, fake, body, replay):
    from godotforge_runtime.providers import registry
    registry.install(anthropic_with(replay))
    await body(ed, fake)


def test_project_switch_denies_all_cloud_providers(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    replay = Replay([])

    async def body(ed, fake):
        await ed.request("egress.grant", {"provider_id": "anthropic", "origin": UI})
        r = await policy(ed, mode="deny")
        assert _eg(r["result"]) == {"mode": "deny", "granted": ["anthropic"]}
        listing = (await ed.request("provider.list", {}))["result"]["providers"]
        a = next(p for p in listing if p["id"] == "anthropic")
        assert a["available"] is False and a["unavailable_reason"] == "本项目已禁止外发"
        await select(ed, "anthropic")
        r = await ed.start_task("问题")
        assert r["error"]["data"]["gf_code"] == "EGRESS_DENIED"
        g = await ed.request("egress.grant", {"provider_id": "anthropic", "origin": UI})
        assert g["error"]["data"]["gf_code"] == "EGRESS_DENIED", "no confirmation while the project switch is on"
        # the local / test provider still works
        await select(ed, "fake")
        await ed.start_task("本地问题")
        assert (await ed.wait_event(done))["message"] == "completed"
        # revoke, then switch back: the confirmation is needed again
        await policy(ed, mode="confirm", granted=[])
        await select(ed, "anthropic")
        r = await ed.start_task("问题")
        assert r["error"]["data"]["gf_code"] == "POLICY_REQUIRES_APPROVAL"
        assert replay.requests == []
        local = await ed.request("egress.grant", {"provider_id": "fake", "origin": UI})
        assert local["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "only cloud providers take a grant"
        bad = await policy(ed, granted=["nope"])
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, [{"text": "本地回答"}], lambda ed, fake: _with(ed, fake, body, replay))


def test_policy_is_per_project(env, tmp_path):
    from godotforge_runtime.storage import Store
    a, b = Store(tmp_path / "a.sqlite"), Store(tmp_path / "b.sqlite")
    a.set_egress(mode="deny", granted=["deepseek"])
    assert b.egress() == {"mode": "confirm", "granted": []}
    a.close()
    assert Store(tmp_path / "a.sqlite").egress() == {"mode": "deny", "granted": ["deepseek"]}, "persisted"