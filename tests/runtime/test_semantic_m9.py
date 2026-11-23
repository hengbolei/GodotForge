"""M9 A9-2 (AGENT.md 7.2): the reference graph (project.refs) and the semantic diff of a change group."""

from __future__ import annotations

import asyncio
import sqlite3

from test_index import batch, entry, expected_rev
from test_sessions import env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import schemas, semantic
from godotforge_runtime.agent import runtime_tools, suggest
from godotforge_runtime.storage.index import ProjectIndex

# player.tscn is instanced by main.tscn and level.tscn (level by uid); level.tscn is instanced by world.tscn;
# hud.gd preloads player.tscn; main.tscn references a texture that no longer exists; a cycle a <-> b.
FILES = [
    entry("res://project.godot", ["res://scenes/main.tscn"]),
    entry("res://scenes/player.tscn", ["res://player.gd", "res://art/hero.png"], uid="uid://player1"),
    entry("res://scenes/main.tscn", ["res://scenes/player.tscn", "res://art/gone.png"], uid="uid://main1"),
    entry("res://scenes/level.tscn", ["uid://player1"], uid="uid://level1"),
    entry("res://scenes/world.tscn", ["res://scenes/level.tscn"]),
    entry("res://hud.gd", ["res://scenes/player.tscn"]),
    entry("res://player.gd"),
    entry("res://art/hero.png"),
    entry("res://a.gd", ["res://b.gd"]),
    entry("res://b.gd", ["res://a.gd"]),
    entry("res://secrets/.env.local", ["res://player.gd"]),
]


def _index():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    idx = ProjectIndex(c)
    idx.apply(batch(FILES, revision=expected_rev(FILES)))
    return idx


def test_edge_kinds():
    assert semantic.edge_kind("res://a.tscn", "res://b.tscn") == "instance"
    assert semantic.edge_kind("res://a.tscn", "res://b.gd") == "script"
    assert semantic.edge_kind("res://a.gd", "res://b.tscn") == "scene"
    assert semantic.edge_kind("res://a.tscn", "res://t.png") == "resource"
    assert semantic.edge_kind("res://a.gd", "res://c.cs") == "script"


def test_used_by_direct_transitive_and_uid():
    idx = _index()
    direct = semantic.refs(idx, "res://scenes/player.tscn")
    assert [(r["path"], r["kind"]) for r in direct["refs"]] == [
        ("res://hud.gd", "scene"), ("res://scenes/level.tscn", "instance"), ("res://scenes/main.tscn", "instance")]
    assert direct["exists"] and direct["total"] == 3 and not direct["truncated"]
    deep = semantic.refs(idx, "res://scenes/player.tscn", depth=3)
    world = next(r for r in deep["refs"] if r["path"] == "res://scenes/world.tscn")
    assert world == {"path": "res://scenes/world.tscn", "kind": "instance", "depth": 2, "via": "res://scenes/level.tscn"}
    assert any(r["path"] == "res://project.godot" and r["depth"] == 2 for r in deep["refs"])
    limited = semantic.refs(idx, "res://scenes/player.tscn", depth=3, limit=2)
    assert limited["truncated"] and len(limited["refs"]) == 2 and limited["total"] == 5


def test_uses_marks_broken_references_and_cycles_end():
    idx = _index()
    uses = semantic.refs(idx, "res://scenes/main.tscn", direction="uses")
    assert {r["path"]: r["missing"] for r in uses["refs"]} == {"res://scenes/player.tscn": False, "res://art/gone.png": True}
    cyc = semantic.refs(idx, "res://a.gd", direction="uses", depth=5)
    assert [r["path"] for r in cyc["refs"]] == ["res://b.gd"]
    assert not semantic.refs(idx, "res://nothing.gd")["exists"]


def test_sensitive_files_are_never_listed():
    idx = _index()
    found = semantic.refs(idx, "res://player.gd", depth=5)
    assert all(".env" not in r["path"] for r in found["refs"])
    assert "res://scenes/player.tscn" in [r["path"] for r in found["refs"]]


def test_project_refs_tool_schema_and_registry():
    class Conn:
        epoch = 2

        class store:
            index = None

    Conn.store.index = _index()
    r = asyncio.run(runtime_tools.run("project.refs", Conn(), {"path": "res://scenes/player.tscn", "depth": 2}))
    assert not schemas.tool_result_errors("project.refs", r), schemas.tool_result_errors("project.refs", r)
    assert r["indexed"] and r["revision"] == expected_rev(FILES) and r["total"] == 5
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    Conn.store.index = ProjectIndex(c)
    empty = asyncio.run(runtime_tools.run("project.refs", Conn(), {"path": "res://x.gd"}))
    assert not empty["indexed"] and empty["refs"] == [] and not schemas.tool_result_errors("project.refs", empty)
    assert "project.refs" in schemas.model_tools("ask", None)
    assert schemas.errors("tools/project.refs.args.json", {"path": "res://x.gd", "depth": 6})
    assert schemas.errors("tools/project.refs.args.json", {"path": "res://x.gd", "direction": "both"})


# ---- scripts --------------------------------------------------------------------------------------------------
BEFORE = """@tool
extends CharacterBody2D
class_name Player

signal died
@export var speed := 200
@export_range(0, 10) var jumps := 2
const MAX := 3
var hp := 10  # health
enum State {
\tIDLE,
\tRUN,
}

func _ready():
\thp = MAX

func hurt(n: int) -> void:
\thp -= n
\tif hp <= 0:
\t\tdied.emit()

class Inner:
\tvar x := 1
"""


def test_symbols_of_a_script():
    syms = semantic.gd_symbols(BEFORE)
    assert syms[("extends", "")] == "CharacterBody2D" and syms[("class_name", "")] == "Player"
    kinds = {k for k in syms}
    assert {("signal", "died"), ("export", "speed"), ("export", "jumps"), ("const", "MAX"), ("var", "hp"),
            ("enum", "State"), ("func", "_ready"), ("func", "hurt"), ("class", "Inner")} <= kinds


def test_symbol_changes():
    after = (BEFORE.replace("var hp := 10  # health", "var hp := 10  # hit points")       # comment only: no change
             .replace("\thp -= n\n", "\thp = maxi(hp - n, 0)\n")                            # body changed
             .replace("signal died\n", "signal died\nsignal healed(amount: int)\n")        # added
             .replace("const MAX := 3\n", "")                                              # removed
             .replace("extends CharacterBody2D", "extends Node2D")
             + "\n\nfunc heal(n: int) -> void:\n\thp += n\n\n\n")
    out = semantic.script_changes(BEFORE, after)
    assert out == {"symbols": [
        {"kind": "extends", "name": "Node2D", "change": "changed"},
        {"kind": "signal", "name": "healed", "change": "added"},
        {"kind": "const", "name": "MAX", "change": "removed"},
        {"kind": "func", "name": "heal", "change": "added"},
        {"kind": "func", "name": "hurt", "change": "changed"},
    ]}
    assert semantic.script_changes(BEFORE, BEFORE + "\n# trailing note\n") == {"symbols": []}


def test_new_and_unparsed_scripts():
    new = semantic.script_changes(None, "extends Node\n\nfunc a():\n\tpass\n")
    assert new["symbols"] == [{"kind": "extends", "name": "Node", "change": "added"},
                              {"kind": "func", "name": "a", "change": "added"}]
    assert semantic.script_changes("extends Node\n", "extends Node\nprint('top level')\n") == {"unparsed": True, "symbols": []}
    # strings with # are not comments; a multi-line declaration belongs to its variable
    s = semantic.gd_symbols('var tag := "#a"\nvar arr := [\n\t1,\n]\n')
    t = semantic.gd_symbols('var tag := "#b"\nvar arr := [\n\t1,\n]\n')
    assert s[("var", "tag")] != t[("var", "tag")] and s[("var", "arr")] == t[("var", "arr")]


# ---- the group ------------------------------------------------------------------------------------------------
def _item(tool, proposed, targets, **args):
    return {"item_id": "i", "tool": tool, "status": "proposed", "summary": "s", "arguments": args,
            "targets": targets, "proposed": proposed}


def test_scene_changes_are_grouped_by_scene_and_node():
    S = "res://scenes/player.tscn"
    items = [
        _item("node.add", {"kind": "node_add", "scene_path": S, "node_path": "Hitbox", "type": "Area2D"}, [S]),
        _item("node.set_property", {"kind": "property", "scene_path": S, "node_path": "Hitbox", "property": "monitoring",
                                    "old": None, "new": {"type": "bool", "value": False}}, [S]),
        _item("signal.connect", {"kind": "signal_connect", "scene_path": S, "source_path": "Hitbox", "signal": "body_entered",
                                 "target_path": ".", "method": "_on_hit"}, [S]),
        _item("resource.assign", {"kind": "property", "scene_path": S, "node_path": "Sprite", "property": "texture", "old": None,
                                  "new": {"type": "Object", "class": "Resource", "path": "res://art/hero.png"}}, [S]),
        _item("scene.create", {"kind": "scene_create", "path": "res://ui.tscn", "root_type": "Control", "root_name": "UI"},
              ["res://ui.tscn"]),
    ]
    out = semantic.scene_changes(items)
    assert out[0] == {"path": S, "new": False, "nodes": [
        {"node_path": "Hitbox", "changes": [
            {"what": "added", "type": "Area2D"}, {"what": "property", "property": "monitoring", "value": "false"},
            {"what": "signal", "signal": "body_entered", "target": ".", "method": "_on_hit"}]},
        {"node_path": "Sprite", "changes": [{"what": "property", "property": "texture", "value": "res://art/hero.png"}]}]}
    assert out[1] == {"path": "res://ui.tscn", "new": True, "nodes": [{"node_path": ".", "changes": [{"what": "added", "type": "Control"}]}]}


def test_group_diff_impact_and_schema():
    idx = _index()
    items = [_item("script.edit", {"kind": "text"}, ["res://player.gd"], path="res://player.gd"),
             _item("node.add", {"kind": "node_add", "scene_path": "res://scenes/main.tscn", "node_path": "X", "type": "Node"},
                   ["res://scenes/main.tscn"])]
    sem = semantic.group_diff(items, {"res://player.gd": "extends Node\n"},
                              {"res://player.gd": "extends Node\n\nfunc go():\n\tpass\n"}, idx)
    assert sem["scripts"] == [{"path": "res://player.gd", "new": False,
                               "symbols": [{"kind": "func", "name": "go", "change": "added"}]}]
    paths = [r["path"] for r in sem["impact"]]
    # main.tscn is in the group, so it is not an impact; through player.tscn: hud.gd, level.tscn, then world.tscn
    assert "res://scenes/main.tscn" not in paths and "res://player.gd" not in paths
    assert paths[:2] == ["res://project.godot", "res://scenes/player.tscn"]   # nearest first, then by path
    assert "res://scenes/world.tscn" in paths
    assert next(r for r in sem["impact"] if r["path"] == "res://scenes/world.tscn")["via"] == "res://scenes/level.tscn"
    assert sem["impact_total"] == len(paths) and not any(".env" in p for p in paths)
    assert semantic.impact(None, {"res://player.gd"}) == ([], 0)


def test_card_carries_semantic_only_for_editors_with_the_feature(env):
    script = [
        {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "var speed := 200\n",
                                                               "new_text": "var speed := 200\nsignal died\n"}}]},
        {"text": "已提出修改。"},
    ]

    def body_for(expect: bool):
        async def body(ed, fake):
            await ed.notify("index.update", batch(FILES, revision=expected_rev(FILES)))
            await ed.start_task("加一个 died 信号", mode="suggest")
            await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("waiting", "completed", "failed"), 30)
            card = next(p for m, p in ed.notes if m == "step.proposed")
            if expect:
                sem = card["semantic"]
                assert sem["scripts"] == [{"path": "res://player.gd", "new": False,
                                           "symbols": [{"kind": "signal", "name": "died", "change": "added"}]}]
                assert "res://scenes/player.tscn" in [r["path"] for r in sem["impact"]]
            else:
                assert "semantic" not in card
        return body

    run(env, script, body_for(True))
    run(env, script, body_for(False), protocol_version="2.15.0-m9")
