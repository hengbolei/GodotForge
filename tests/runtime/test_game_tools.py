"""M6 step 4 (A6-1): game.* and runtime.* through the Runtime - policy, the session's execution authorization,
screenshots and the egress policy, the run in the model's context. Real Runtime + Fake model + Mock Editor (which
answers like the editor's game_tools.gd; the real probe and debugger channel are tested in scripts/m6_runtime.ps1)."""

from __future__ import annotations

import base64
import json

from godotforge_runtime import egress
from godotforge_runtime.agent import game
from godotforge_runtime.providers import anthropic, openai_compat
from test_exec_validation import grant
from test_execute import UI, note, tool_results
from test_sessions import env, run  # noqa: F401  (env is a fixture)

RUN = {"run_id": "run-1a", "state": "running", "scene": "res://scenes/main.tscn", "started_by": "developer", "probe": "connected"}
SAMPLE = {"run_id": "run-1a", "hz": 60.0, "seconds": 0.5, "frames": 30, "truncated": False, "series": [
    {"node_path": "Player", "property": "velocity", "component": "y", "values": [-300.0, -150.0, 0.0, 150.0],
     "min": -300.0, "max": 150.0, "mean": -75.0, "first": -300.0, "last": 150.0}]}
TEMP = {"run_id": "run-1a", "temp_id": "temp-1", "node_path": "Player", "property": "jump_velocity",
        "old": {"type": "float", "value": -300.0}, "new": {"type": "float", "value": -520.0}, "message": "只在这次运行中有效"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SET_TEMP = {"tool_calls": [{"name": "runtime.set_temp", "arguments": {"node_path": "Player", "property": "jump_velocity",
                                                                       "value": {"type": "float", "value": -520.0}, "reason": "跳高一点试试"}}]}


def call(name, **args):
    return {"tool_calls": [{"name": name, "arguments": args}]}


async def start(ed, mode, text="看看跳跃"):
    return (await ed.start_task(text, mode=mode))["result"]["session_id"]


async def ended(ed, sid, timeout=10.0):
    e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                            and e.get("message") in ("completed", "failed", "cancelled"), timeout)
    return e["message"]


# ---- observing the developer's run ------------------------------------------------------------------
def test_ask_mode_samples_the_developers_run_and_knows_it_is_there(env):
    script = [call("runtime.sample", targets=[{"node_path": "Player", "property": "velocity", "component": "y"}], hz=60, seconds=0.5),
              {"text": "起跳速度 -300，下落时 velocity.y 很快回到正值：重力偏大。"}]

    async def body(ed, fake):
        ed.game_replies["runtime.sample"] = SAMPLE
        await ed.notify("game.state", RUN)
        sid = await start(ed, "ask", "跳跃感觉太沉，为什么？")
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert out["series"][0]["first"] == -300.0
        first_user = next(m["content"] for m in fake.calls[0]["messages"] if m["role"] == "user")
        assert '"game"' in first_user and '"observable": true' in first_user and "developer" in first_user
        p = next(x for x in ed.invoke_params if x["tool"] == "runtime.sample")
        assert p.get("session_id") == sid and "base_epoch" not in p, "game tools are not gated by the editor epoch"
        assert not [m for m, _ in ed.notes if m == "exec.request"], "reading is not running code"

    run(env, script, body)


def test_acting_on_the_game_is_execute_mode_only(env):
    async def body(ed, fake):
        await ed.notify("game.state", RUN)
        sid = await start(ed, "suggest")
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 1)[-1]["error"] == "POLICY_DENIED"
        assert not [t for t, _ in ed.tool_calls if t == "runtime.set_temp"]

    run(env, [SET_TEMP, {"text": "建议模式下不能临时调参。"}], body)


# ---- acting on it: the session's execution authorization --------------------------------------------------
def test_set_temp_asks_once_per_session_with_what_it_changes(env):
    async def body(ed, fake):
        ed.game_replies["runtime.set_temp"] = TEMP
        await ed.notify("game.state", RUN)
        sid = await start(ed, "execute")
        x = await note(ed, "exec.request")
        assert x["tool"] == "runtime.set_temp" and "Player.jump_velocity = -520.0" in x["summary"] and "不写磁盘" in x["summary"]
        assert "跳高一点试试" in x["summary"] and not [t for t, _ in ed.tool_calls if t == "runtime.set_temp"], "nothing before the grant"
        await ed.request("exec.grant", grant(sid, x["request_id"]))
        assert await ended(ed, sid) == "completed"
        assert [m for m, _ in ed.notes].count("exec.request") == 1, "the second change is not asked again"
        assert [t for t, _ in ed.tool_calls].count("runtime.set_temp") == 2
        assert tool_results(fake, 1)[-1]["temp_id"] == "temp-1"

    run(env, [SET_TEMP, SET_TEMP, {"text": "已临时调高。"}], body)


def test_a_denied_authorization_touches_nothing(env):
    async def body(ed, fake):
        await ed.notify("game.state", RUN)
        sid = await start(ed, "execute")
        x = await note(ed, "exec.request")
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"
        assert tool_results(fake, 1)[-1]["error"] == "DEVELOPER_DECLINED"
        assert not [t for t, _ in ed.tool_calls if t.startswith(("runtime.", "game."))]

    run(env, [call("game.run", reason="复现跳跃"), {"text": "没有授权。"}], body)


# ---- screenshots and the egress policy ----------------------------------------------------------------------
def _capture_run(env, monkeypatch, send: bool):
    monkeypatch.setattr(game, "image_decision", lambda **kw: (True, "") if send else (False, "外发策略为脱敏：图片无法脱敏，截图没有发送给模型"))
    script = [call("runtime.capture", max_width=320), {"text": "画面上方块在左边。"}]

    async def body(ed, fake):
        ed.game_replies["runtime.capture"] = {"run_id": "run-1a", "width": 320, "height": 180, "bytes": len(PNG), "mime": "image/png",
                                              "png_base64": base64.b64encode(PNG).decode()}
        await ed.notify("game.state", RUN)
        sid = await start(ed, "ask", "截个图看看")
        assert await ended(ed, sid) == "completed"
        out = tool_results(fake, 1)[-1]
        assert "png_base64" not in out and out["blob_ref"], "the PNG is kept for the developer, never in the tool result"
        blob = await ed.request("blob.get", {"blob_ref": out["blob_ref"], "offset": 0, "length": 1000})
        assert base64.b64decode(blob["result"]["data_base64"]) == PNG
        images = [p for m in fake.calls[1]["messages"] if isinstance(m.get("content"), list) for p in m["content"] if p.get("type") == "image"]
        return out, images

    return body, script


def test_a_screenshot_reaches_the_model_only_when_allowed(env, monkeypatch):
    body, script = _capture_run(env, monkeypatch, send=True)

    async def check(ed, fake):
        out, images = await body(ed, fake)
        assert out["delivered"] == "image" and len(images) == 1 and base64.b64decode(images[0]["data"]) == PNG

    run(env, script, check)


def test_a_screenshot_is_withheld_under_redact(env, monkeypatch):
    body, script = _capture_run(env, monkeypatch, send=False)

    async def check(ed, fake):
        out, images = await body(ed, fake)
        assert out["delivered"] == "text_only" and "脱敏" in out["message"] and images == []

    run(env, script, check)


def test_image_decision_rules():
    assert game.image_decision(egress_mode="deny", cloud=True, vision=True)[0] is False
    assert game.image_decision(egress_mode="redact", cloud=True, vision=True)[0] is False
    assert game.image_decision(egress_mode="confirm", cloud=True, vision=False)[0] is False
    assert game.image_decision(egress_mode="confirm", cloud=True, vision=True) == (True, "")
    assert game.image_decision(egress_mode="redact", cloud=False, vision=True) == (True, ""), "a local model: nothing leaves"


def test_providers_and_egress_handle_image_parts():
    msg = game.image_message({"mime": "image/png", "data": "QUJD", "sha256": "x", "bytes": 3}, "run-1a")
    oa = openai_compat.sanitize([msg])[0]["content"]
    assert oa[0]["type"] == "text" and oa[1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    system, out = anthropic.to_anthropic_messages([{"role": "system", "content": "s"}, msg])
    assert out[0]["content"][1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}
    red, counts = egress.redact_messages([{"role": "user", "content": [{"type": "text", "text": "key sk-abcdefghijklmnopqrstu"},
                                                                       {"type": "image", "mime": "image/png", "data": "QUJD"}]}], egress.BUILTIN)
    assert "sk-abc" not in red[0]["content"][0]["text"] and red[0]["content"][1]["data"] == "QUJD" and counts.get("secret") == 1


def test_exec_summaries_say_what_happens():
    assert "主场景" in game.exec_summary("game.run", {})
    s = game.exec_summary("runtime.inject_input", {"steps": [{"do": "press", "keys": ["W", "D"], "frames": 3}]})
    assert "W" in s and "D" in s and "注入按键" in s
    assert "不写磁盘" in game.exec_summary("runtime.set_temp", {"node_path": "P", "property": "speed", "value": {"type": "float", "value": 1}})
    note_ = game.context_note({**RUN, "probe": "absent"})
    assert note_["observable"] is False and game.context_note(None) is None
    assert json.dumps(note_)
