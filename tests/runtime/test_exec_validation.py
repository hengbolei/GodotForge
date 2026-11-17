"""M5 step 4 (A5-1, G5-1): execution authorization (CP-EXEC) and validation through the protocol.

Real Runtime + Fake model + Mock Editor. Tests marked `godot` run the real pinned Godot on a copy of
tests/fixtures/m5_runner as the project; the others never start an engine."""

from __future__ import annotations

import shutil

import pytest

from test_execute import UI, note, tool_results
from test_recovery import restart
from test_runner_gd import FIXTURE, GODOT
from test_sessions import env, run  # noqa: F401  (env is a fixture)

godot = pytest.mark.skipif(not GODOT.exists(), reason="pinned Godot binary not installed")
VALIDATE = {"tool_calls": [{"name": "validate.run", "arguments": {"reason": "修改完成后检查"}}]}


def project(env, extra: dict[str, str] | None = None) -> str:
    p = env / "game"
    shutil.copytree(FIXTURE, p)
    for rel, text in (extra or {}).items():
        (p / rel).write_text(text, encoding="utf-8")
    return str(p)


async def start(ed, text="验证一下"):
    return (await ed.start_task(text, mode="execute"))["result"]["session_id"]


async def ended(ed, sid, timeout=10.0):
    e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                            and e.get("message") in ("completed", "failed", "cancelled"), timeout)
    return e["message"]


def grant(sid, req, decision="allow_session"):
    return {"session_id": sid, "request_id": req, "origin": UI, "decision": decision}


# ---- authorization ---------------------------------------------------------------------------------
def test_first_validation_asks_and_a_denial_runs_nothing(env):
    async def body(ed, fake):
        sid = await start(ed)
        x = await note(ed, "exec.request")
        assert x["session_id"] == sid and x["levels"] == ["L1", "L2", "L3"] and "tests" not in x
        assert "你的工程不受影响" in x["summary"] and "修改完成后检查" in x["summary"]
        r = await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert r["result"] == {"request_id": x["request_id"], "state": "DENIED"}
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["error"] == "DEVELOPER_DECLINED" and "没有运行验证" in out["message"]
        assert not [m for m, _ in ed.notes if m == "validation.state"], "nothing ran"
        r = await ed.request("exec.grant", grant(sid, x["request_id"]))
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "decided once"

    run(env, [VALIDATE, {"text": "没有授权，未做引擎验证。"}], body)


def test_a_grant_must_name_the_waiting_request(env):
    async def body(ed, fake):
        sid = await start(ed)
        x = await note(ed, "exec.request")
        for wrong in (grant(sid, "exec-other"), grant("sess-other", x["request_id"])):
            assert (await ed.request("exec.grant", wrong))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"

    run(env, [VALIDATE, {"text": "好。"}], body)


def test_tests_that_were_never_confirmed_are_refused_before_asking(env):
    script = [{"tool_calls": [{"name": "validate.run", "arguments": {"levels": ["L4"], "tests": ["test-made-up"]}}]},
              {"text": "没有这个测试。"}]

    async def body(ed, fake):
        sid = await start(ed)
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["error"] == "INVALID_ARGUMENT" and "test-made-up" in out["message"]
        assert not [m for m, _ in ed.notes if m == "exec.request"], "nothing to authorize"

    run(env, script, body)


def test_cancel_while_waiting_for_authorization(env):
    async def body(ed, fake):
        sid = await start(ed)
        x = await note(ed, "exec.request")
        assert (await ed.request("task.cancel", {"session_id": sid, "origin": UI}))["result"]["cancelled"] is True
        assert (await ed.request("exec.grant", grant(sid, x["request_id"])))["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert len(fake.calls) == 1

    run(env, [VALIDATE, {"text": "不会到这里"}], body)


def test_the_authorization_card_survives_a_runtime_restart(env):
    async def before(ed):
        sid = await start(ed)
        return sid, await note(ed, "exec.request")

    async def after(ed, fake, value):
        sid, x = value
        again = await note(ed, "exec.request")
        assert again == x, "the same card, same request id, from the new Runtime"
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 1)[-1]["error"] == "DEVELOPER_DECLINED"

    restart(env, [VALIDATE, {"text": "未验证。"}], before, after)


# ---- validation runs (real Godot) ---------------------------------------------------------------
@godot
def test_allow_session_runs_validation_and_is_not_asked_again_until_a_new_session(env):
    script = [VALIDATE, VALIDATE, {"text": "L1~L3 通过；未做功能验证。"},
              VALIDATE, {"text": "未验证。"}]

    async def body(ed, fake):
        sid = await start(ed)
        x = await note(ed, "exec.request")
        assert (await ed.request("exec.grant", grant(sid, x["request_id"])))["result"]["state"] == "GRANTED"
        assert await ended(ed, sid, timeout=120) == "completed"
        asks = [p for m, p in ed.notes if m == "exec.request"]
        assert len(asks) == 1, "the second validation in the session was not asked again"
        done = [p for m, p in ed.notes if m == "validation.state" and p["state"] == "done"]
        assert len(done) == 2 and all(d["session_id"] == sid for d in done)
        assert any(m == "validation.state" and p["state"] == "running" for m, p in ed.notes)
        for out in (tool_results(fake, 1)[-1], tool_results(fake, 2)[-1]):
            rep = out["report"]
            assert rep["overall_status"] == "passed" and rep["functional_validation"] is False, rep["summary"]
            assert list(rep["levels"]) == ["L1", "L2", "L3"] and "未做功能验证" in out["message"]
        # a new session asks again: there is no "always"
        sid2 = await start(ed, "再验证一次")
        x2 = await note(ed, "exec.request", lambda p: p["session_id"] == sid2)
        await ed.request("exec.grant", grant(sid2, x2["request_id"], "deny"))
        assert await ended(ed, sid2) == "completed"

    run(env, script, body, project_root=project(env))


@godot
def test_a_failing_validation_tells_the_model_to_ask_cp_repair(env):
    broken = (FIXTURE / "scripts/player.gd").read_text(encoding="utf-8").replace("move_and_slide()", "move_and_slide(")

    async def body(ed, fake):
        sid = await start(ed)
        x = await note(ed, "exec.request")
        await ed.request("exec.grant", grant(sid, x["request_id"]))
        assert await ended(ed, sid, timeout=120) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["report"]["overall_status"] == "failed" and "CP-REPAIR" in out["message"]
        issue = next(i for i in out["report"]["issues"] if i["kind"] == "parse_error")
        assert issue["file"] == "res://scripts/player.gd" and issue["line"] == 8

    run(env, [VALIDATE, {"text": "验证失败。"}], body, project_root=project(env, {"scripts/player.gd": broken}))


@godot
def test_the_developers_validation_run_and_cancel_from_the_dock(env):
    hang = "extends Node\n\nfunc _ready() -> void:\n\twhile true:\n\t\tpass\n"
    scene = ('[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://scripts/hang.gd" id="1"]\n\n'
             '[node name="Hang" type="Node"]\nscript = ExtResource("1")\n')

    async def body(ed, fake):
        # a plain run: the click is the authorization for this one run; no card
        r = await ed.request("validation.run", {"origin": UI, "levels": ["L1", "L2", "L3"]})
        rid = r["result"]["report_id"]
        done = await note(ed, "validation.state", lambda p: p["report_id"] == rid and p["state"] == "done", timeout=120)
        assert done["report"]["overall_status"] == "passed" and done["report"]["report_id"] == rid
        assert not [m for m, _ in ed.notes if m == "exec.request"]
        assert (await ed.request("validation.cancel", {"origin": UI, "report_id": rid}))["result"]["state"] == "FINISHED"
        # a hanging scene, cancelled from the Dock
        r = await ed.request("validation.run", {"origin": UI, "levels": ["L3"], "scene": "res://scenes/hang.tscn"})
        rid2 = r["result"]["report_id"]
        await note(ed, "validation.state", lambda p: p["report_id"] == rid2 and p.get("level") == "L3"
                   and "运行" in p.get("message", ""), timeout=60)
        busy = await ed.request("validation.run", {"origin": UI, "levels": ["L1"]})
        assert busy["error"]["data"]["gf_code"] == "EDITOR_BUSY", "one validation at a time"
        assert (await ed.request("validation.cancel", {"origin": UI, "report_id": rid2}))["result"]["state"] == "CANCELLED"
        done = await note(ed, "validation.state", lambda p: p["report_id"] == rid2 and p["state"] == "done", timeout=30)
        assert done["report"]["overall_status"] == "cancelled" and done["report"]["cancelled"] is True

    run(env, [], body, project_root=project(env, {"scripts/hang.gd": hang, "scenes/hang.tscn": scene}))
