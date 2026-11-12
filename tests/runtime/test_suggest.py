"""Suggest mode (A2-2): proposals, change groups, and the developer's review - Fake model + Mock Editor.
Every message of every test is checked against schemas/v2 by the harness."""

from __future__ import annotations

import asyncio
import base64
import hashlib

from test_sessions import PLAYER_GD, done, env, run  # noqa: F401  (env is a fixture)

UI = {"kind": "ui", "widget": "dock", "action": "review"}
READ = {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]}


def sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def waiting(e):
    return e["type"] == "session_state" and e.get("message") in ("waiting", "completed", "failed")


def proposed(ed):
    return [p for m, p in ed.notes if m == "step.proposed"]


async def ask(ed, text, sid=None):
    r = await ed.start_task(text, mode="suggest", session_id=sid)
    sid = r["result"]["session_id"]
    end = await ed.wait_event(lambda e: e["session_id"] == sid and waiting(e))
    return sid, end["message"]


async def review(ed, method, sid, step_id, **extra):
    return await ed.request(method, {"session_id": sid, "step_id": step_id, "origin": UI, **extra})


# ---------------------------------------------------------------------------------------
def test_proposal_waits_for_the_developer_then_applies(env):
    script = [READ,
              {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": ""}}]},
              {"text": "删掉 res://player.gd:6 的 velocity = Vector2.ZERO。"},
              {"text": "好的。"}]

    async def body(ed, fake):
        sid, state = await ask(ed, "修复角色不动")
        assert state == "waiting"
        assert ed.groups_received == [] and ed.scripts["res://player.gd"] == PLAYER_GD, "nothing changes before review"
        [group] = proposed(ed)
        [item] = group["items"]
        assert item["status"] == "proposed" and item["proposed"]["kind"] == "text"
        assert "-\tvelocity = Vector2.ZERO\n" in item["proposed"]["unified"] and item["proposed"]["removed"] == 1
        assert group["undo_scope"] == {"scene": False, "script": True, "files": False}
        told = [m for m in fake.calls[2]["messages"] if m["role"] == "tool"][-1]["content"]
        assert '"proposed": true' in told and "没有改动" in told

        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED" and r["items"][0]["status"] == "applied" and r["items"][0]["mismatch"] is False
        assert "velocity = Vector2.ZERO" not in ed.scripts["res://player.gd"]
        [apply] = ed.groups_received
        assert apply["operations"][0]["arguments"]["expected_sha256"] == sha(PLAYER_GD)
        assert apply["undo_label"].startswith("AI: 修复角色不动")
        assert any(m == "step.state" and p["state"] == "APPLIED" for m, p in ed.notes)

        ed.events.clear()
        await ask(ed, "还有别的问题吗？", sid)
        notes = [m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "user"]
        assert any("[开发者审查]" in n and "已应用" in n for n in notes), "the model learns the outcome"

    run(env, script, body)


def test_group_builds_on_itself_and_items_can_be_excluded(env):
    script = [READ,
              {"tool_calls": [
                  {"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "var speed := 200", "new_text": "var speed := 300"}},
                  {"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "var speed := 300", "new_text": "var speed := 400"}},
                  {"name": "node.add", "arguments": {"parent_path": ".", "type": "Area2D", "name": "Hurtbox"}},
                  {"name": "node.set_property", "arguments": {"node_path": "Hurtbox", "property": "position",
                                                              "value": {"type": "Vector2", "x": 0, "y": -16}}}]},
              {"text": "改了速度，加了 Hurtbox。"}]

    async def body(ed, fake):
        sid, _ = await ask(ed, "调整一下")
        [group] = proposed(ed)
        assert [i["tool"] for i in group["items"]] == ["script.edit", "script.edit", "node.add", "node.set_property"]
        assert group["items"][3]["proposed"]["old"] is None, "a node proposed in the same group has no current value"
        r = (await review(ed, "step.apply", sid, group["step_id"], exclude=["item-4"]))["result"]
        assert [i["status"] for i in r["items"]] == ["applied", "applied", "applied", "excluded"]
        assert not any(i.get("mismatch") for i in r["items"])
        ops = ed.groups_received[0]["operations"]
        assert "expected_sha256" in ops[0]["arguments"] and "expected_sha256" not in ops[1]["arguments"]
        assert "var speed := 400" in ed.scripts["res://player.gd"]
        assert "Hurtbox" in ed.nodes and ed.nodes["Hurtbox"]["props"] == {}

    run(env, script, body)


def test_invalid_proposal_is_answered_at_once_and_corrected(env):
    script = [{"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "6\t\tvelocity = Vector2.ZERO", "new_text": ""}}]},
              {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": ""}}]},
              {"text": "已提出修改。"}]

    async def body(ed, fake):
        await ask(ed, "修复")
        first = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]["content"]
        assert "INVALID_ARGUMENT" in first and "行号" in first
        [group] = proposed(ed)
        assert len(group["items"]) == 1

    run(env, script, body)


def test_reject_and_takeover_change_nothing(env):
    edit = {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                "old_text": "var speed := 200", "new_text": "var speed := 1"}}]}
    script = [edit, {"text": "改成 1。"}, edit, {"text": "改成 1。"}, {"text": "好。"}]

    async def body(ed, fake):
        sid, _ = await ask(ed, "改速度")
        r = (await review(ed, "step.reject", sid, proposed(ed)[0]["step_id"], reason="太慢了"))["result"]
        assert r["state"] == "REJECTED"
        ed.events.clear()
        await ask(ed, "再试一次", sid)
        r = (await review(ed, "step.takeover", sid, proposed(ed)[1]["step_id"]))["result"]
        assert r["state"] == "TAKEN_OVER"
        assert ed.groups_received == [] and ed.scripts["res://player.gd"] == PLAYER_GD
        again = await review(ed, "step.apply", sid, proposed(ed)[1]["step_id"])
        assert again["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "a decided group cannot be applied"
        ed.events.clear()
        await ask(ed, "那算了", sid)
        notes = " ".join(m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "user")
        assert "被拒绝" in notes and "太慢了" in notes and "自己修改" in notes

    run(env, script, body)


def test_undo_restores_and_only_once(env):
    script = [{"tool_calls": [
        {"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "var speed := 200", "new_text": "var speed := 250"}},
        {"name": "script.create", "arguments": {"path": "res://hurtbox.gd", "content": "extends Area2D\n"}}]},
        {"text": "完成。"}]

    async def body(ed, fake):
        sid, _ = await ask(ed, "改")
        step_id = proposed(ed)[0]["step_id"]
        assert proposed(ed)[0]["undo_scope"] == {"scene": False, "script": True, "files": True}
        await review(ed, "step.apply", sid, step_id)
        assert "res://hurtbox.gd" in ed.scripts
        r = (await review(ed, "step.undo", sid, step_id))["result"]
        assert r["state"] == "UNDONE" and {i["status"] for i in r["items"]} == {"undone"}
        assert ed.scripts["res://player.gd"] == PLAYER_GD and "res://hurtbox.gd" not in ed.scripts
        again = await review(ed, "step.undo", sid, step_id)
        assert again["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, script, body)


def test_developer_change_before_apply_is_a_conflict(env):
    script = [{"tool_calls": [{"name": "script.edit", "arguments": {
        "path": "res://player.gd", "old_text": "var speed := 200", "new_text": "var speed := 250"}}]}, {"text": "完成。"}]

    async def body(ed, fake):
        sid, _ = await ask(ed, "改")
        ed.scripts["res://player.gd"] = PLAYER_GD.replace("move_and_slide()", "move_and_slide()  # 开发者的修改")
        r = (await review(ed, "step.apply", sid, proposed(ed)[0]["step_id"]))["result"]
        assert r["state"] == "CONFLICTED" and r["items"][0]["status"] == "failed"
        assert "开发者的修改" in ed.scripts["res://player.gd"] and "250" not in ed.scripts["res://player.gd"]

    run(env, script, body)


def test_execute_mode_is_still_closed(env):
    # (review requests from a non-UI origin are refused: test_sessions.test_control_plane_requires_ui_origin)
    async def body(ed, fake):
        r = await ed.start_task("直接改", mode="execute")
        assert r["error"]["data"]["gf_code"] == "POLICY_DENIED"

    run(env, [], body)


def test_large_diff_goes_by_blob(env):
    # script.edit texts are capped at 20,000 characters by the Schema, so only a new file (up to 200 KB)
    # can produce a diff over the 64 KB inline limit
    big = "extends Node\n" + "".join(f"var value_{i} := {i}  # generated\n" for i in range(3000))   # ~110 KB

    async def body(ed, fake):
        fake.script.extend([{"tool_calls": [{"name": "script.create", "arguments": {"path": "res://big.gd", "content": big}}]},
                            {"text": "完成。"}])
        await ask(ed, "生成")
        item = proposed(ed)[0]["items"][0]["proposed"]
        assert "unified" not in item and item["blob_ref"].startswith("blob-") and item["new_file"]
        got, offset = b"", 0
        while True:
            r = (await ed.request("blob.get", {"blob_ref": item["blob_ref"], "offset": offset, "length": 65536}))["result"]
            got += base64.b64decode(r["data_base64"])
            offset += 65536
            if r["eof"]:
                break
        text = got.decode()
        assert text.startswith("--- res://big.gd") and "+var value_2999 := 2999  # generated" in text

    run(env, [], body)
