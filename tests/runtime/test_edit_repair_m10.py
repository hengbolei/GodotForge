"""M10: script.edit forgives two slips small models make (local suggest_v1: old_text refused again and again):
script.read's "N<tab>" line-number prefixes copied into old_text, and spaces where the file indents with tabs.
A repair is used only when the repaired old_text occurs exactly once; the editor gets the repaired text, so the
diff the developer reviews is what is applied."""

from __future__ import annotations

from test_sessions import PLAYER_GD, env, run  # noqa: F401  (env is a fixture)
from test_suggest import UI, ask, proposed, review

from godotforge_runtime.agent.suggest import repair_edit

TEXT = "extends Node\n\nfunc _ready():\n\tvar a := 1\n\tprint(a)\n\nfunc other():\n\tprint(a)\n"


def test_line_number_prefixes_are_removed():
    out = repair_edit(TEXT, "4\t\tvar a := 1\n5\t\tprint(a)\n", "\tvar a := 2\n\tprint(a)\n")
    assert out is not None and out[0] == "\tvar a := 1\n\tprint(a)\n" and out[1] == "\tvar a := 2\n\tprint(a)\n"
    assert "行号" in out[2]
    # new_text copied with prefixes too
    assert repair_edit(TEXT, "4\t\tvar a := 1\n", "4\t\tvar a := 3\n")[1] == "\tvar a := 3\n"


def test_spaces_become_tabs_in_a_tab_indented_file():
    out = repair_edit(TEXT, "    var a := 1\n    print(a)\n", "    var a := 2\n")
    assert out is not None and out[0] == "\tvar a := 1\n\tprint(a)\n" and out[1] == "\tvar a := 2\n" and "制表符" in out[2]
    both = repair_edit(TEXT, "4\t    var a := 1\n", "    var a := 5\n")
    assert both is not None and both[0] == "\tvar a := 1\n" and both[1] == "\tvar a := 5\n"


def test_no_guessing_when_the_repair_is_not_unique_or_not_found():
    assert repair_edit(TEXT, "    print(a)\n", "") is None, "two places: never pick one"
    assert repair_edit(TEXT, "4\t\tvar b := 1\n", "") is None, "still not in the file"
    assert repair_edit(TEXT, "4\t\tvar a := 1\nnot numbered\n", "") is None, "only when every line has a number"
    spaces = TEXT.replace("\t", "    ")
    assert repair_edit(spaces, "\tvar a := 1\n", "") is None, "the file uses spaces: tabs are not invented"


def test_a_numbered_old_text_is_proposed_and_applied_as_the_file_has_it(env):
    # PLAYER_GD line 6 is "\tvelocity = Vector2.ZERO"; the model copied script.read's numbered line with spaces
    script = [{"tool_calls": [{"name": "script.edit", "arguments": {
                  "path": "res://player.gd", "old_text": "6\t    velocity = Vector2.ZERO\n", "new_text": ""}}]},
              {"text": "删掉第 6 行。"}]

    async def body(ed, fake):
        sid, state = await ask(ed, "修复角色不动")
        assert state == "waiting"
        [group] = proposed(ed)
        assert "-\tvelocity = Vector2.ZERO\n" in group["items"][0]["proposed"]["unified"]
        told = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]["content"]
        assert "行号" in told and "制表符" in told, "the model is told what was corrected"
        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED" and "velocity = Vector2.ZERO" not in ed.scripts["res://player.gd"]
        assert ed.groups_received[0]["operations"][0]["arguments"]["old_text"] == "\tvelocity = Vector2.ZERO\n"

    run(env, script, body)
    assert PLAYER_GD.count("\tvelocity = Vector2.ZERO\n") == 1
