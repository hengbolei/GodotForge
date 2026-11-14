"""M4 step 3: one change group may change scenes other than the active one (the editor opens them when
the group is applied). Fake model + Mock Editor; every message is checked against schemas/v2."""

from __future__ import annotations

from test_sessions import env, run  # noqa: F401  (env is a fixture)
from test_suggest import ask, proposed, review

ENEMY = "res://scenes/enemy.tscn"


def _enemy(ed):
    ed.other_scenes[ENEMY] = {".": {"name": "Enemy", "type": "CharacterBody2D", "props": {}}}


def test_group_across_two_scenes_applies_and_undoes_each(env):
    script = [{"tool_calls": [
        {"name": "scene.inspect", "arguments": {"scene_path": ENEMY}},
        {"name": "node.add", "arguments": {"parent_path": ".", "type": "Area2D", "name": "Hurtbox"}},
        {"name": "node.add", "arguments": {"scene_path": ENEMY, "parent_path": ".", "type": "Area2D", "name": "Hitbox"}},
        {"name": "node.set_property", "arguments": {"scene_path": ENEMY, "node_path": "Hitbox", "property": "position",
                                                    "value": {"type": "Vector2", "x": 8, "y": 0}}}]},
        {"text": "玩家和敌人各加了一个碰撞区。"}]

    async def body(ed, fake):
        _enemy(ed)
        sid, state = await ask(ed, "给玩家和敌人都加碰撞区")
        assert state == "waiting"
        inspected = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert '"Enemy"' in inspected, "the model can read a scene that is not open"
        [group] = proposed(ed)
        items = group["items"]
        assert [i["proposed"]["scene_path"] for i in items] == ["res://scenes/player.tscn", ENEMY, ENEMY]
        assert items[2]["proposed"]["old"] is None, "a node proposed in the same group has no current value"
        assert ENEMY not in ed.open_tabs and "Hitbox" not in ed.other_scenes[ENEMY], "nothing opened or changed before review"

        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED" and not any(i.get("mismatch") for i in r["items"])
        assert "已在编辑器中打开" in r["message"] and ENEMY in r["message"]
        assert ENEMY in ed.open_tabs and ed.other_scenes[ENEMY]["Hitbox"]["props"]["position"]["x"] == 8
        assert "Hurtbox" in ed.nodes
        [apply] = ed.groups_received
        assert {o["arguments"].get("scene_path", "") for o in apply["operations"]} == {"", ENEMY}

        r = (await review(ed, "step.undo", sid, group["step_id"]))["result"]
        assert r["state"] == "UNDONE" and {i["status"] for i in r["items"]} == {"undone"}
        assert "Hitbox" not in ed.other_scenes[ENEMY] and "Hurtbox" not in ed.nodes

    run(env, script, body)


def test_only_the_scene_changed_since_is_left_alone_on_undo(env):
    """Two scenes, the developer edits one of them afterwards: only that scene's part is skipped."""
    script = [{"tool_calls": [
        {"name": "node.add", "arguments": {"parent_path": ".", "type": "Area2D", "name": "Hurtbox"}},
        {"name": "node.add", "arguments": {"scene_path": ENEMY, "parent_path": ".", "type": "Area2D", "name": "Hitbox"}}]},
        {"text": "好。"}]

    async def body(ed, fake):
        _enemy(ed)
        sid, _ = await ask(ed, "加碰撞区")
        step_id = proposed(ed)[0]["step_id"]
        await review(ed, "step.apply", sid, step_id)
        ed.other_scenes[ENEMY]["Mine"] = {"name": "Mine", "type": "Node", "props": {}}    # the developer's own change
        r = (await review(ed, "step.undo", sid, step_id))["result"]
        assert r["state"] == "PARTIALLY_UNDONE"
        by_scene = {i["proposed"]["scene_path"]: i["status"] for i in r["items"]}
        assert by_scene == {"res://scenes/player.tscn": "undone", ENEMY: "skipped"}
        assert "Mine" in ed.other_scenes[ENEMY] and "Hurtbox" not in ed.nodes

    run(env, script, body)


def test_unknown_scene_is_answered_at_once(env):
    script = [{"tool_calls": [{"name": "node.add", "arguments": {"scene_path": "res://scenes/nope.tscn", "parent_path": ".",
                                                                 "type": "Node2D", "name": "X"}}]},
              {"text": "那个场景不存在。"}]

    async def body(ed, fake):
        await ask(ed, "改一个不存在的场景")
        told = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]["content"]
        assert "INVALID_ARGUMENT" in told and "nope.tscn" in told
        assert proposed(ed) == [] and ed.groups_received == []

    run(env, script, body)


def test_a_scene_created_in_the_group_can_be_filled_in_it(env):
    script = [{"tool_calls": [
        {"name": "scene.create", "arguments": {"path": "res://scenes/coin.tscn", "root_type": "Area2D", "root_name": "Coin"}},
        {"name": "node.add", "arguments": {"scene_path": "res://scenes/coin.tscn", "parent_path": ".", "type": "Sprite2D", "name": "Sprite"}}]},
        {"text": "新建了金币场景。"}]

    async def body(ed, fake):
        await ask(ed, "做一个金币场景")
        [group] = proposed(ed)
        assert [i["tool"] for i in group["items"]] == ["scene.create", "node.add"]
        assert group["items"][1]["proposed"]["scene_path"] == "res://scenes/coin.tscn"

    run(env, script, body)
