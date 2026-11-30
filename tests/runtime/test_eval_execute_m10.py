"""M10: the execute evaluator classifies the questions of one batched card together (benchmarks/evaluator/run_execute.py
classify_batch): each annotated point goes to the question that matches it best, not to the first one mentioning
one of its words."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks" / "evaluator"))

import run_execute as ev  # noqa: E402

E01 = {"ask_points": [
    {"id": "trigger", "about": "用哪个键冲刺", "match": ["键", "按键", "Shift", "用什么", "按", "触发"], "prefer": ["Shift"], "text": "按 Shift"},
    {"id": "style", "about": "一次性冲刺还是按住加速", "match": ["冷却", "按住", "持续", "一次性", "短冲", "冲刺方式"], "prefer": ["冷却"], "text": "一次性"}]}


def q(text, *options, checkpoint="CP-DECISION"):
    return {"question": text, "checkpoint": checkpoint, "options": [{"label": o} for o in options]}


def test_each_point_goes_to_the_question_that_matches_it_best():
    # the card M10's E01 run asked: the first question's options mention 按住, a word of both points
    items = [q("冲刺怎么实现？", "短时速度爆发（推荐）", "用 Tween/计时器做位移冲刺", "按住加速跑（不是瞬时冲刺）"),
             q("冲刺用什么键触发？", "Shift（推荐）", "J 键", "Ctrl")]
    kinds = ev.classify_batch(E01, items, set())
    assert [(k, p["id"] if p else None) for k, p in kinds] == [("point", "style"), ("point", "trigger")]
    # one by one (before M10) the first question took "trigger" and the key question became a repeat
    asked: set = set()
    first = ev.classify(E01, items[0], asked)
    assert first[1]["id"] == "trigger"


def test_a_second_question_on_a_taken_point_is_a_repeat_and_others_are_unannotated():
    items = [q("冲刺用哪个键？", "Shift", "J"), q("冲刺按哪个按键触发？", "Shift", "Ctrl"), q("要不要加音效？", "要", "不要"),
             q("验证失败，怎么修？", "改实现", "停下", checkpoint="CP-REPAIR")]
    kinds = [k for k, _ in ev.classify_batch(E01, items, set())]
    assert sorted(kinds[:2]) == ["point", "repeat"] and kinds[2] == "unannotated" and kinds[3] == "repair"


def test_points_already_asked_are_not_given_again():
    kinds = ev.classify_batch(E01, [q("冲刺用哪个键？", "Shift", "J"), q("冲刺冷却多久？", "1 秒", "2 秒")], {"trigger"})
    assert [k for k, _ in kinds] == ["repeat", "point"]
