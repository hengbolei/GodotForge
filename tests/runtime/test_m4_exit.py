"""M4 step 8: exit criteria that need their own test.

R-07  invalid JSON or wrong parameters: refused, the project unchanged, the Runtime keeps working.
A-10  a project with egress "deny": no attempt to reach anything but loopback, whatever the editor tries -
      checked with a Python audit hook on socket.connect / getaddrinfo that also BLOCKS every non-loopback
      attempt (so nothing can leave even if the test fails), with a positive control showing the same hook
      sees the attempt of a cloud model that is allowed.
(The live version with the real DeepSeek adapter and OS-level monitoring is scripts/m4_a10.ps1.)"""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from test_batch import SCENES, THREE, on_disk, project, proposals, setup  # noqa: F401  (project is a fixture)
from test_sessions import env, run  # noqa: F401  (env is a fixture)
from test_suggest import ask

from godotforge_runtime.netaudit import is_loopback

UI = {"kind": "ui", "widget": "dock", "action": "x"}

# ---- the network monitor (one process-wide hook; armed per test) ----------------------------------
_monitor = {"armed": False, "attempts": []}


class Blocked(OSError):
    pass


def _hook(event, args):
    if not _monitor["armed"] or event not in ("socket.connect", "socket.getaddrinfo"):
        return
    host = args[0] if event == "socket.getaddrinfo" else (args[1][0] if isinstance(args[1], tuple) else args[1])
    if not is_loopback(host):
        _monitor["attempts"].append((event, str(host)))
        raise Blocked(f"blocked by the A-10 test: {host}")


sys.addaudithook(_hook)


@pytest.fixture
def monitor():
    _monitor["attempts"].clear()
    _monitor["armed"] = True
    try:
        yield _monitor["attempts"]
    finally:
        _monitor["armed"] = False


# ---- R-07 ----------------------------------------------------------------------------------------
def test_r07_invalid_messages_are_refused_and_change_nothing(env, project):
    before = on_disk(project)

    async def body(ed, fake):
        setup(ed)
        sid, _ = await ask(ed, "加碰撞区")
        [txn] = proposals(ed, "txn.proposed")
        for raw in ("{not json", "[]", "null", '"text"', '{"jsonrpc": "2.0"}', "{" * 5000):
            await ed.ws.send(raw)                                  # ignored: no reply, no change, no crash
        good = {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI, "candidate_sha256": txn["candidate_sha256"]}
        bad_params = [
            {k: v for k, v in good.items() if k != "candidate_sha256"},          # approval not bound to a version
            {**good, "candidate_sha256": 12345},                               # wrong type
            {**good, "candidate_sha256": "0" * 63},                            # not a hash
            {**good, "txn_id": "../../etc"},                                   # not a transaction id
            {**good, "extra": True},                                           # unknown field
            {**good, "session_id": ["s"]},
        ]
        for params in bad_params:
            r = await ed.request("txn.approve", params)
            assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", params
        r = await ed.request("txn.approve", {**good, "origin": {"kind": "model", "widget": "", "action": ""}})
        assert r["error"]["data"]["gf_code"] == "POLICY_DENIED"
        r = await ed.request("step.apply", {"session_id": sid, "step_id": "step-x", "origin": UI, "exclude": "item-1"})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        r = await ed.request("policy.update", {"origin": UI, "egress": {"mode": "open"}})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert on_disk(project) == before, "nothing written"
        assert (await ed.request("policy.get", {}))["result"]["egress"]["mode"] == "confirm", "no setting changed"
        # the Runtime is still fine and the valid request works
        assert (await ed.request("txn.approve", good))["result"]["state"] == "COMMITTED"

    run_negative(env, THREE, body, project_root=str(project).replace("\\", "/"))
    assert all("Hitbox" in t for t in on_disk(project).values())


def run_negative(env, script, body, project_root):
    """run() for a test that sends invalid messages on purpose: the recording check is kept for everything
    the Runtime sends, and the invalid incoming messages are exactly the ones this test sent."""
    from godotforge_runtime.ipc.server import amain
    from godotforge_runtime.providers import FakeProvider
    from godotforge_runtime.providers import registry as provider_registry
    from support.mock_editor import MockEditor
    from support.protocol_check import check_recording
    provider_registry.install(FakeProvider(script))

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test", project_root=project_root)
        try:
            await ed.connect()
            await body(ed, None)
        finally:
            await ed.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())
    lines = [json.loads(x) for x in (env / "traffic.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    problems = check_recording(lines)
    assert not [p for p in problems if "(out)" in p], "the Runtime sent something invalid"
    assert len([p for p in problems if "(in)" in p]) == 6 + 9, problems    # 6 raw frames + 9 invalid requests


# ---- A-10 ----------------------------------------------------------------------------------------
def test_a10_deny_reaches_nothing_but_loopback(env, monitor):
    """deny, the real DeepSeek adapter selected: every way the editor can start work is refused, and the
    Runtime makes no non-loopback network attempt at all."""
    async def body(ed, fake):
        assert (await ed.request("policy.update", {"origin": UI, "egress": {"mode": "deny"}}))["result"]["egress"]["mode"] == "deny"
        r = await ed.request("egress.grant", {"provider_id": "deepseek", "origin": UI})
        assert r["error"]["data"]["gf_code"] == "EGRESS_DENIED"
        await ed.request("provider.select", {"provider_id": "deepseek", "origin": UI})
        for mode in ("ask", "suggest", "execute"):
            r = await ed.start_task("用一句话介绍这个项目", mode=mode)
            assert r["error"]["data"]["gf_code"] == "EGRESS_DENIED", (mode, r)
        listing = (await ed.request("provider.list", {}))["result"]
        assert not next(p for p in listing["providers"] if p["id"] == "deepseek")["available"]
        assert (await ed.request("egress.last", {}))["result"] == {"available": False}
        await asyncio.sleep(0.3)

    run(env, [], body)
    assert monitor == [], f"non-loopback network attempts under deny: {monitor}"


def test_a10_positive_control_the_monitor_sees_a_cloud_call(env, monitor):
    """The same monitor, egress allowed and DeepSeek confirmed: the adapter's attempt to reach the API is seen
    (and blocked here, so nothing is actually sent)."""
    async def body(ed, fake):
        await ed.request("egress.grant", {"provider_id": "deepseek", "origin": UI})
        await ed.request("provider.select", {"provider_id": "deepseek", "origin": UI})
        r = await ed.start_task("你好", mode="ask")
        assert "result" in r
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("completed", "failed"), 20.0)
        last = (await ed.request("egress.last", {}))["result"]
        assert last["available"] and last["provider"] == "deepseek"

    run(env, [], body)
    assert any("deepseek" in host for _, host in monitor), monitor
