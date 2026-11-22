"""Engine API reference and the write check (AGENT.md 7.1, ROADMAP A9-4): built from the pinned engine
(engine/bin) with --doctool; api.lookup; the engine's own 3->4 converter on new code. Needs the pinned Godot."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import api_reference, schemas  # noqa: E402
from godotforge_runtime.validation import godot_binary  # noqa: E402

from test_sessions import env, run  # noqa: E402,F401  (fixture and helper)

pytestmark = pytest.mark.skipif(godot_binary() is None, reason="needs the pinned Godot in engine/bin")
# the official class reference (dist/cache/godot-docs-<tag>.zip, toolchain.lock.json godot.docs); not committed
HAS_DOCS = api_reference.docs_zip("4.7.2") is not None
needs_docs = pytest.mark.skipif(not HAS_DOCS, reason="needs dist/cache/godot-docs-4.7.2-stable.zip (scripts/pack_godot_docs.py)")

GODOT3 = ('extends KinematicBody2D\n'
          'export var speed = 200\n'
          'func _physics_process(d):\n'
          '\tvar v = Vector2.ZERO\n'
          '\tv = move_and_slide(v, Vector2.UP)\n'
          '\tif Input.is_action_down("jump"):\n'
          '\t\tyield(get_tree().create_timer(1.0), "timeout")\n'
          '\tvar s = "Input.fake_call"  # Input.also_fake\n')
GODOT4 = ('extends CharacterBody2D\n\n@export var speed := 200.0\n\n'
          'func _physics_process(_delta: float) -> void:\n'
          '\tvelocity.x = Input.get_axis("ui_left", "ui_right") * speed\n'
          '\tif Input.is_action_just_pressed("ui_accept") and is_on_floor():\n'
          '\t\tvelocity.y = -400.0\n'
          '\tmove_and_slide()\n'
          '\tawait get_tree().create_timer(1.0).timeout\n'
          '\tposition = position.lerp(Vector2.ONE, 0.5)\n')


@pytest.fixture(scope="module")
def ref(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("GODOTFORGE_DATA_DIR", str(tmp_path_factory.mktemp("apiref")))
    api_reference._open.clear()
    r = api_reference.reference()
    yield r
    mp.undo()


def test_reference_is_built_from_the_engine(ref):
    assert ref is not None and ref.version.startswith("4.7.2")
    assert int(ref.meta["classes"]) > 900 and int(ref.meta["members"]) > 20000
    assert ref.meta["descriptions"] == ("1" if HAS_DOCS else "0")   # official texts, merged by --doctool
    assert ref.chain("CharacterBody2D")[:3] == ["CharacterBody2D", "PhysicsBody2D", "CollisionObject2D"]


def test_lookup_class_member_global_and_keywords(ref):
    t = api_reference.lookup("Timer")
    assert t["found"] and "signal timeout()" in t["text"] and "wait_time: float = 1.0" in t["text"]
    m = api_reference.lookup("CharacterBody2D.move_and_slide")
    assert m["found"] and m["text"].startswith("CharacterBody2D.move_and_slide() -> bool")
    inherited = api_reference.lookup("CharacterBody2D.position")
    assert inherited["found"] and "Node2D.position: Vector2" in inherited["text"] and "继承自 Node2D" in inherited["text"]
    g = api_reference.lookup("lerp")
    assert g["found"] and "全局函数" in g["text"]
    k = api_reference.lookup("one way collision")
    assert k["found"] and "CollisionShape2D.one_way_collision: bool" in k["text"]
    assert ("只含签名" in m["text"]) == (not HAS_DOCS)            # says when the texts are missing
    assert len(api_reference.lookup("Node")["text"]) <= api_reference.MAX_TEXT + 60   # brief stays short
    assert len(api_reference.lookup("Node", "full")["text"]) > api_reference.MAX_TEXT


@needs_docs
def test_official_texts_deprecations_and_search_by_meaning(ref):
    m = api_reference.lookup("CharacterBody2D.move_and_slide")
    assert "Moves the body based on velocity" in m["text"]      # [member velocity] -> velocity
    assert "[" not in m["text"].split("\n")[1]                  # no class-reference markup left
    assert "A countdown timer." in api_reference.lookup("Timer")["text"]
    assert "Linearly interpolates" in api_reference.lookup("lerp")["text"]
    dep = api_reference.lookup("NavigationMeshGenerator.bake")
    assert dep["found"] and "已弃用：" in dep["text"]
    cam = api_reference.lookup("camera follow player smoothly")
    assert "Camera2D.position_smoothing_enabled" in cam["text"]   # words from the descriptions, stemmed
    assert "FileAccess" in api_reference.lookup("save game to file")["text"]
    w = api_reference.check_code("extends Node\nfunc _ready():\n\tNavigationMeshGenerator.bake(null, self)\n")
    assert any(x["found"] == "NavigationMeshGenerator.bake" and "已弃用" in x["suggestion"] for x in w), w


def test_markup_is_cleaned_for_the_model():
    src = ("Moves along [member velocity] (see [method Node._physics_process]); a [CharacterBody2D] uses [code]delta[/code].\n"
           "[codeblocks]\n[gdscript]\nvar x = 1\n[/gdscript]\n[csharp]\nint x = 1;\n[/csharp]\n[/codeblocks]\n"
           "[b]Note:[/b] [url=https://example.invalid]docs[/url] [lb]x[rb]")
    out = api_reference.clean(src)
    assert out.startswith("Moves along velocity (see Node._physics_process); a CharacterBody2D uses `delta`.")
    assert "var x = 1" in out and "int x" not in out and "Note: docs [x]" in out


def test_without_the_docs_the_reference_has_signatures_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GODOTFORGE_GODOT_DOCS", str(tmp_path / "missing.zip"))
    saved = dict(api_reference._open)
    api_reference._open.clear()
    try:
        r = api_reference.reference()
        assert r is not None and r.meta["descriptions"] == "0" and r.meta["docs"] == ""
        assert "只含签名" in api_reference.lookup("Timer")["text"]
    finally:
        api_reference._open.clear()
        api_reference._open.update(saved)


def test_lookup_misses_name_the_closest_and_godot4_names(ref):
    k = api_reference.lookup("KinematicBody2D")
    assert not k["found"] and "KinematicBody2D → CharacterBody2D" in k["text"]
    li = api_reference.lookup("Vector2.linear_interpolate")
    assert not li["found"] and "linear_interpolate → lerp" in li["text"]
    down = api_reference.lookup("Input.is_action_down")
    assert not down["found"] and "Input.is_action_pressed" in down["suggestions"]
    none = api_reference.lookup("NoSuchThingAtAll")
    assert not none["found"] and "没有" in none["text"]


def test_lookup_says_when_the_editor_runs_another_version(ref, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_GODOT_VERSION", "4.6.1.stable.official")
    assert api_reference.lookup("Timer")["text"].startswith("注意：参考来自 Godot 4.7.2")
    monkeypatch.setenv("GODOTFORGE_GODOT_VERSION", "4.7.2.stable.official.ed1daf0bf")
    assert not api_reference.lookup("Timer")["text"].startswith("注意")
    # what the editor reports in session.hello (Engine.get_version_info().string) is the same engine
    assert not api_reference.lookup("Timer", editor="4.7.2-stable (official)")["text"].startswith("注意")
    assert api_reference.lookup("Timer", editor="4.6-stable (official)")["text"].startswith("注意")


def test_lookup_without_an_engine(monkeypatch):
    monkeypatch.setattr(api_reference, "_godot", lambda: None)
    r = api_reference.lookup("Timer")
    assert not r["found"] and "不可用" in r["text"] and r["engine_version"] == ""


def test_write_check_finds_godot3_habits_and_missing_members(ref):
    w = api_reference.check_code(GODOT3)
    got = {(x["line"], x["source"]) for x in w}
    assert (1, "godot_3to4") in got and (2, "godot_3to4") in got and (5, "godot_3to4") in got and (7, "godot_3to4") in got
    assert any(x["found"] == "Input.is_action_down" and "is_action_pressed" in x["suggestion"] for x in w)
    assert not any("fake" in x["found"] for x in w)            # strings and comments are not code
    assert [x["line"] for x in w] == sorted(x["line"] for x in w)


def test_write_check_is_quiet_on_godot4_code_and_can_be_off(ref, monkeypatch):
    assert api_reference.check_code(GODOT4) == []
    # a chain continued with "\": the engine's converter reads ".set_trans" as Godot 3's parent call (DeepSeek eval A04)
    chained = ('extends Area2D\n\nfunc _collect() -> void:\n\tvar tween := create_tween()\n'
               '\ttween.tween_property(self, "scale", Vector2.ZERO, 0.2) \\\n'
               '\t\t.set_trans(Tween.TRANS_QUAD) \\\n\t\t.set_ease(Tween.EASE_IN)\n')
    assert api_reference.check_code(chained) == []
    monkeypatch.setenv("GODOTFORGE_API_CHECK", "off")
    assert api_reference.check_code(GODOT3 + "\n# changed\n") == []


def test_result_schema_and_registry(ref):
    spec = schemas.registry()["tools"]["api.lookup"]
    assert spec["executor"] == "runtime" and spec["risk_class"] == "read_project" and spec["model_visible"]
    assert set(spec["modes"]) == {"ask", "suggest", "execute"} and "feature" not in spec   # never reaches the editor
    for q in ("Timer", "KinematicBody2D", "Input.is_action_down"):
        problems = [e.message for e in schemas.validator(spec["result"]).iter_errors({"new_epoch": 0, **api_reference.lookup(q)})]
        assert not problems, problems


def test_sessions_use_lookup_and_get_write_warnings(env):
    script = [
        {"tool_calls": [{"name": "api.lookup", "arguments": {"query": "CharacterBody2D.move_and_slide"}}]},
        {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
        {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "\tmove_and_slide()\n",
                                                               "new_text": "\tvelocity = move_and_slide(velocity, Vector2.UP)\n"}}]},
        {"text": "已提出修改。"},
    ]

    async def body(ed, fake):
        await ed.start_task("修一下移动", mode="suggest")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("waiting", "completed", "failed"), 30)
        assert "api__lookup" in fake.calls[0]["tools"]
        tool_msgs = [json.loads(m["content"]) for m in fake.calls[-1]["messages"] if m["role"] == "tool"]
        assert tool_msgs[0]["found"] and "move_and_slide() -> bool" in tool_msgs[0]["text"]
        warned = tool_msgs[2]
        assert any("move_and_slide" in w["found"] for w in warned["api_warnings"]), warned
        assert "api.lookup" in warned["api_note"]
        # the change-group card shows them too (2.14): on the item, for the line the edit wrote
        card = next(p for m, p in ed.notes if m == "step.proposed")
        schemas.validator("methods/step.proposed.params.json").validate(card)
        cw = card["items"][0]["api_warnings"]
        assert any("move_and_slide" in w["found"] and w["line"] > 0 for w in cw), cw

    run(env, script, body)


def test_card_warnings_only_for_what_the_group_leaves_behind(env):
    """A later edit in the same group that fixes the habit leaves no warning on the card; lines the AI did not
    touch are not checked."""
    bad = "\tvelocity = move_and_slide(velocity, Vector2.UP)\n"
    good = "\tmove_and_slide()\n"
    script = [
        {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
        {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": good, "new_text": bad}}]},
        {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": bad, "new_text": good}}]},
        {"text": "已提出修改。"},
    ]

    async def body(ed, fake):
        await ed.start_task("修一下移动", mode="suggest")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("waiting", "completed", "failed"), 30)
        card = next(p for m, p in ed.notes if m == "step.proposed")
        assert all("api_warnings" not in i for i in card["items"]), card["items"]

    run(env, script, body)


def test_changed_lines_and_old_editors():
    from godotforge_runtime.agent import suggest
    assert suggest._changed_lines(None, "a\nb\n") == {1, 2}
    assert suggest._changed_lines("a\nb\nc\n", "a\nB\nc\nd\n") == {2, 4}
    assert suggest._changed_lines("a\n", "a\n") == set()
    item = {"item_id": "item-1", "tool": "script.edit", "summary": "s", "status": "proposed",
            "api_warnings": [{"line": 1, "found": "x", "suggestion": "y", "source": "reference"}]}

    class Conn:
        features = {"execute", "suggest"}   # an editor before 2.14
    assert "api_warnings" not in suggest.card_item(item, Conn())
    Conn.features = {"api_reference"}
    assert suggest.card_item(item, Conn())["api_warnings"] == item["api_warnings"]


def _lookups(fake) -> list[dict]:
    return [json.loads(m["content"]) for m in fake.calls[-1]["messages"] if m["role"] == "tool"]


def test_classes_the_reference_does_not_know_come_from_the_editor(env):
    """2.14: GDExtension / plugin classes from the editor's ClassDB; class_name scripts by path (not loaded)."""
    queries = ["GfIndexScanner", "GfIndexScanner.scan_full", "GfIndexScanner.nope", "PlayerStats", "NoSuchClassAnywhere", "Timer"]
    script = [{"tool_calls": [{"name": "api.lookup", "arguments": {"query": q}} for q in queries]}, {"text": "好的。"}]

    async def body(ed, fake):
        ed.classdb["GfIndexScanner"] = {"kind": "engine_class", "inherits": "RefCounted", "api_type": "extension",
                                        "methods": ["scan_full(root: String) -> Dictionary"], "properties": [],
                                        "signals": [], "constants": []}
        ed.classdb["PlayerStats"] = {"kind": "script_class", "inherits": "Resource", "script_path": "res://stats.gd"}
        await ed.start_task("查一下这些类")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("completed", "failed"), 60)
        r = _lookups(fake)
        assert r[0]["found"] and "来自GDExtension" in r[0]["text"] and "scan_full(root: String)" in r[0]["text"]
        assert r[1]["found"] and r[1]["text"].startswith("GfIndexScanner.scan_full(root: String) -> Dictionary")
        assert not r[2]["found"] and "本类中没有 nope" in r[2]["text"]
        assert r[3]["found"] and "res://stats.gd" in r[3]["text"] and "script.read" in r[3]["text"]
        assert not r[4]["found"]
        assert r[5]["found"] and "class Timer" in r[5]["text"]
        # asked only for what the reference does not have; Timer never left the Runtime
        assert ed.classdb_requests == ["GfIndexScanner", "GfIndexScanner", "GfIndexScanner", "PlayerStats", "NoSuchClassAnywhere"]

    run(env, script, body)


def test_an_editor_without_api_reference_is_not_asked(env):
    script = [{"tool_calls": [{"name": "api.lookup", "arguments": {"query": "GfIndexScanner"}}]}, {"text": "好的。"}]

    async def body(ed, fake):
        await ed.start_task("查一下")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") in ("completed", "failed"), 60)
        assert ed.classdb_requests == [] and not _lookups(fake)[0]["found"]

    run(env, script, body, protocol_version="2.13.0-m8")


def test_constructors_are_not_reported(ref):
    assert api_reference.check_code("extends Node\nfunc _ready():\n\tvar t := Timer.new()\n\tadd_child(t)\n", True, True) == []


def test_the_off_switch_removes_tool_rule_and_check(ref, monkeypatch):
    from godotforge_runtime.agent.loop import tool_manifest
    names = lambda: {t["function"]["name"] for t in tool_manifest("suggest")}  # noqa: E731
    assert "api__lookup" in names()
    monkeypatch.setenv("GODOTFORGE_API_REFERENCE", "off")
    assert "api__lookup" not in names()
    assert api_reference.check_code(GODOT3 + "\n# off\n") == []
    assert api_reference.check_code(GODOT3 + "\n# off\n", True, True)   # the benchmark grades both sides alike
