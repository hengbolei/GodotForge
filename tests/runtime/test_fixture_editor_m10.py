"""M10: the evaluation's FixtureEditor applies scene edits to the .tscn text, so a model reading the scene after
an edit sees what it was told was applied (as in the real editor). Before, the edit was only recorded and the
model chased a node that never appeared (execute_v2 E02 / E04). Whether Godot loads the result is graded in every
evaluation run (L1~L2 on the changed files); here, the text and what scene.inspect reads back."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks" / "evaluator"))

from fixture_editor import FixtureEditor, TscnText  # noqa: E402

FIX = ROOT / "benchmarks" / "fixtures" / "ask_basic"
HUD = "res://scenes/hud.tscn"


@pytest.fixture
def ed(tmp_path):
    e = FixtureEditor(tmp_path, "t", FIX)
    e.setup({"active_scene": "res://scenes/main.tscn"})
    return e


def nodes(ed, scene=HUD):
    return ed.scene(scene)


def test_node_add_and_properties_show_up_in_the_scene(ed):
    ed.scene_op("node.add", {"scene_path": HUD, "parent_path": ".", "type": "Label", "name": "HealthLabel"})
    ed.scene_op("node.set_property", {"scene_path": HUD, "node_path": "HealthLabel", "property": "text",
                                      "value": {"type": "String", "value": '生命："3"'}})
    ed.scene_op("node.set_property", {"scene_path": HUD, "node_path": "HealthLabel", "property": "position",
                                      "value": {"type": "Vector2", "x": 16, "y": 44}})
    ed.scene_op("node.set_property", {"scene_path": HUD, "node_path": "HealthLabel", "property": "position",
                                      "value": {"type": "Vector2", "x": 20, "y": 44}})     # set again: replaced
    n = nodes(ed)
    assert n["HealthLabel"]["type"] == "Label"
    assert n["HealthLabel"]["props"]["text"] == {"type": "String", "value": '生命：\\"3\\"'}
    assert n["HealthLabel"]["props"]["position"] == {"type": "Vector2", "x": 20.0, "y": 44.0}
    assert ed.scripts[HUD].count("position = ") == 1
    assert "ScoreLabel" in n, "the existing nodes are kept"


def test_nested_nodes_scripts_resources_signals_and_reparent(ed):
    op = ed.scene_op
    op("node.add", {"scene_path": HUD, "parent_path": ".", "type": "Control", "name": "GameOver"})
    op("node.add", {"scene_path": HUD, "parent_path": "GameOver", "type": "Button", "name": "Restart"})
    op("node.set_property", {"scene_path": HUD, "node_path": "GameOver", "property": "visible", "value": {"type": "bool", "value": False}})
    op("script.attach", {"scene_path": HUD, "node_path": "GameOver", "script_path": "res://scripts/game.gd"})
    op("signal.connect", {"scene_path": HUD, "source_path": "GameOver/Restart", "signal": "pressed", "target_path": "GameOver",
                          "method": "_on_restart_pressed"})
    op("node.set_property", {"scene_path": HUD, "node_path": "GameOver/Restart", "property": "shape_hint",
                             "value": {"type": "Resource", "class": "RectangleShape2D", "properties": {"size": {"type": "Vector2", "x": 8, "y": 8}}}})
    op("node.add", {"scene_path": HUD, "parent_path": ".", "type": "Control", "name": "Panel"})
    op("node.reparent", {"scene_path": HUD, "node_path": "GameOver", "new_parent_path": "Panel"})
    n = nodes(ed)
    assert {"Panel/GameOver", "Panel/GameOver/Restart"} <= set(n) and "GameOver" not in n
    assert n["Panel/GameOver"]["script"] == "res://scripts/game.gd"
    text = ed.scripts[HUD]
    assert '[ext_resource type="Script" path="res://scripts/game.gd" id="ext_ai1"]' in text
    assert text.index("[ext_resource") < text.index("[sub_resource") < text.index("[node")
    assert '[connection signal="pressed" from="Panel/GameOver/Restart" to="Panel/GameOver" method="_on_restart_pressed"]' in text
    assert text.rstrip().endswith("]"), "connections stay at the end"


@pytest.mark.parametrize("tool,args,code", [
    ("node.add", {"scene_path": HUD, "parent_path": "Nope", "type": "Label", "name": "X"}, "NODE_NOT_FOUND"),
    ("node.add", {"scene_path": HUD, "parent_path": ".", "type": "Label", "name": "ScoreLabel"}, "INVALID_ARGUMENT"),
    ("node.set_property", {"scene_path": HUD, "node_path": "Nope", "property": "text", "value": {"type": "int", "value": 1}}, "NODE_NOT_FOUND"),
    ("node.add", {"scene_path": "res://scenes/none.tscn", "parent_path": ".", "type": "Label", "name": "X"}, "INVALID_ARGUMENT"),
])
def test_impossible_edits_fail_like_the_editor(ed, tool, args, code):
    before = dict(ed.scripts)
    with pytest.raises(ValueError) as ei:
        ed.scene_op(tool, args)
    assert ei.value.args[0] == code and ed.scripts == before


def test_the_active_scene_is_the_default_target(ed):
    ed.scene_op("node.add", {"parent_path": ".", "type": "Timer", "name": "RestartTimer"})
    assert "RestartTimer" in nodes(ed, "res://scenes/main.tscn")


def test_values_are_written_as_godot_writes_them():
    t = TscnText('[gd_scene format=3]\n\n[node name="A" type="Node2D"]\n')
    for v, want in [({"type": "int", "value": 3}, "3"), ({"type": "float", "value": 2}, "2.0"),
                    ({"type": "bool", "value": True}, "true"), ({"type": "Color", "r": 1, "g": 0, "b": 0}, "Color(1.0, 0.0, 0.0, 1.0)"),
                    ({"type": "PackedVector2Array", "items": [{"x": 0, "y": 1}]}, "PackedVector2Array(0.0, 1.0)")]:
        assert t._value(v) == want
