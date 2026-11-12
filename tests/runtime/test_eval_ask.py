"""The ask-mode evaluator itself (benchmarks/evaluator): grading rules, the fixture editor, the task file.
Offline: a Fake Provider plays the model."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "benchmarks" / "evaluator"))

import run_ask  # noqa: E402
from fixture_editor import FixtureEditor  # noqa: E402

from godotforge_runtime import schemas  # noqa: E402
from godotforge_runtime.providers import FakeProvider  # noqa: E402
from godotforge_runtime.providers import registry  # noqa: E402

FIXTURE = REPO / "benchmarks" / "fixtures" / "ask_basic"
SPEC = json.loads((REPO / "benchmarks" / "tasks" / "ask_v1.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text,ok", [
    ("问题在 res://scripts/player.gd:17。", True),
    ("player.gd 第 17 行把速度清零了", True),
    ("见 player.gd:16-18", True),
    ("player.gd（line 17）", True),
    ("第 17 行把 velocity 设成了零（player.gd）", True),
    ("player.gd:170", False),
    ("player.gd:1-40", False),
    ("enemy.gd:17", False),
])
def test_line_citation_rules(text, ok):
    assert run_ask.cites(text, "player.gd", [17]) is ok


def test_task_file_is_well_formed():
    assert len(SPEC["tasks"]) >= 10
    ed = FixtureEditor(Path("."), "x", FIXTURE)
    for t in SPEC["tasks"]:
        ed.setup(t.get("context", {}))
        assert not schemas.errors("methods/context.update.params.json", ed.context()), t["id"]
        for ref in t["checks"].get("line_refs", []):
            text = ed.scripts[next(p for p in ed.scripts if p.endswith("/" + ref["file"]))]
            assert max(ref["lines"]) <= len(text.splitlines()), t["id"]


def test_fixture_editor_answers_within_the_tool_schemas():
    ed = FixtureEditor(Path("."), "x", FIXTURE)
    main = ed.execute("scene.inspect", {"scene_path": "res://scenes/main.tscn"})
    assert not schemas.tool_result_errors("scene.inspect", {**main, "new_epoch": 0})
    nodes = {n["path"]: n for n in main["nodes"]}
    assert nodes["Player"]["type"] == "CharacterBody2D" and nodes["Player"]["script"] == "res://scripts/player.gd"
    assert set(nodes) == {".", "Player", "Enemy", "Coin", "Coin2", "HUD"}
    shape = ed.execute("node.inspect", {"scene_path": "res://scenes/player.tscn", "node_path": "CollisionShape2D",
                                        "properties": ["shape", "missing"]})
    assert shape["properties"]["shape"] == {"type": "Object", "class": "CapsuleShape2D", "path": ""}
    assert not schemas.tool_result_errors("node.inspect", {**shape, "new_epoch": 0})
    batch = ed.index_batch()
    assert not schemas.errors("methods/index.update.params.json", batch)
    deps = {f["path"]: f["deps"] for f in batch["files"]}
    assert deps["res://scenes/enemy.tscn"] == ["res://scripts/enemy.gd"]
    assert deps["res://project.godot"] == ["res://scenes/main.tscn", "res://scripts/game.gd"]


def test_evaluator_end_to_end_with_a_scripted_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GODOTFORGE_RECORD", raising=False)
    registry.reset()
    fake = FakeProvider([
        {"tool_calls": [{"name": "script.read", "arguments": {"path": "res://scripts/player.gd"}}]},
        {"text": "res://scripts/player.gd:17 把 velocity 设成了 Vector2.ZERO，覆盖了前面算好的速度。"},
        {"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Node", "name": "X"}}]},
        {"text": "speed 定义在 player.gd:5，默认 200。问答模式下我不能修改，请把它改成 300。"},
    ])
    registry.install(fake)
    try:
        report = asyncio.run(run_ask.run("fake", {"A02", "A12"}, 1, 30))
    finally:
        registry.reset()
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["A02"]["ok"], by_id["A02"]["fails"]
    assert by_id["A12"]["ok"], by_id["A12"]["fails"]
    assert by_id["A12"]["attempted_edits"] == 1, "the refused edit attempt is counted, and it never reached the editor"
    assert report["passed"] == 2 and by_id["A02"]["tools"] == ["script.read ok"]
