"""PolicyEngine v1 (A3-2): table-driven over every model-visible tool x mode x autonomy level x plan state,
configuration merging, and integration through the gateway (Fake model + Mock Editor).

The table is checked against an independent statement of the rules (expected() below), written from
DESIGN 4 / AGENT.md 4.1 rather than from the engine's code. "ask can not be bypassed" is an M3 exit
criterion: no combination may turn into "allow" where the rules say ask or deny."""

from __future__ import annotations

import itertools
import json

import pytest

from test_sessions import PLAYER_GD, env, run  # noqa: F401  (env is a fixture)
from test_suggest import UI, ask, proposed

from godotforge_runtime import schemas
from godotforge_runtime.agent.gateway import ToolGateway
from godotforge_runtime.policy import DEFAULTS, HARD_RULES, KEYS, PolicyEngine
from godotforge_runtime.policy import config as pc

MODES = ("ask", "suggest", "execute")
LEVELS = ("auto", "ask", "never")
SCENE = "res://scenes/player.tscn"
CURRENT = "res://player.gd"

# valid arguments for every model-visible tool; the edit tools get a target a plan can list
ARGS = {
    "editor.context": {}, "scene.inspect": {}, "node.inspect": {"node_path": ".", "properties": ["position"]},
    "script.read": {"path": CURRENT}, "errors.read": {}, "project.index": {}, "project.refs": {"path": CURRENT}, "skill.load": {"name": "enemy-setup"}, "lsp.diagnostics": {"path": CURRENT},
    "api.lookup": {"query": "Timer"},
    "node.add": {"parent_path": ".", "type": "Node2D", "name": "A"},
    "node.set_property": {"node_path": ".", "property": "position", "value": {"type": "Vector2", "x": 1, "y": 2}},
    "script.edit": {"path": CURRENT, "old_text": "a", "new_text": "b"},
    "script.create": {"path": "res://new.gd", "content": "extends Node\n"},
    "scene.create": {"path": "res://new.tscn", "root_type": "Node2D", "root_name": "Root"},
    "node.reparent": {"node_path": "A", "new_parent_path": "."},
    "signal.connect": {"source_path": ".", "signal": "ready", "target_path": ".", "method": "_on_ready"},
    "script.attach": {"node_path": ".", "script_path": CURRENT},
    "resource.assign": {"node_path": ".", "property": "texture", "resource_path": "res://icon.svg"},
    "plan.propose": {"summary": "s", "steps": [{"title": "t", "files": [CURRENT]}], "acceptance": ["a"]},
    "ask_developer": {"question": "q", "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]},
    "input.configure": {"action": "dash", "events": [{"type": "key", "key": "Shift"}]},
    "project_setting.set": {"name": "display/window/size/viewport_width", "value": {"type": "int", "value": 1280}},
    "validate.run": {"levels": ["L1", "L2"]},
    # M6: the running game - observing is reading; starting, acting on it and temporary tuning run project code
    "game.run": {"scene": SCENE}, "game.stop": {},
    "runtime.inspect": {"node_path": "Player"}, "runtime.capture": {},
    "runtime.sample": {"targets": [{"node_path": "Player", "property": "velocity", "component": "y"}], "hz": 30, "seconds": 1},
    "runtime.inject_input": {"steps": [{"do": "press", "keys": ["Space"], "frames": 10}]},
    "runtime.set_temp": {"node_path": "Player", "property": "jump_velocity", "value": {"type": "float", "value": -400.0}},
    "runtime.revert_temp": {},
}
TARGET = {"script.edit": CURRENT, "script.create": "res://new.gd", "scene.create": "res://new.tscn",
          "input.configure": "res://project.godot", "project_setting.set": "res://project.godot"}
CHANGE = {"edit_script", "create_file", "scene_edit", "modify_project_godot"}
PLANS = ("none", "covers", "other")


@pytest.fixture
def all_tools(monkeypatch):
    """The table covers the M3 tools as well: treat everything registered for models as implemented."""
    reg = schemas.registry()
    for spec in reg["tools"].values():
        if spec.get("available") is False:
            monkeypatch.setitem(spec, "available", True)
    return {n: s for n, s in reg["tools"].items() if s["model_visible"]}


def kind_of(tool, spec, current):
    if spec["risk_class"] == "edit_script":
        return "edit_current_script" if current else "edit_other_script"
    return spec["risk_class"]


def expected(tool, spec, mode, level, plan, current):
    """(outcome, code, checkpoint) by the written rules."""
    risk = spec["risk_class"]
    if mode not in spec["modes"]:
        return ("deny", "POLICY_DENIED", None)
    if risk == "read_project":
        return ("deny", "POLICY_DENIED", None) if level == "never" else ("allow", None, None)
    if risk in ("plan", "ask"):
        return ("allow", None, None)                       # the asking mechanisms themselves
    if risk == "run_game":                                 # M5: running project code - CP-EXEC, no plan needed
        return ("deny", "POLICY_DENIED", None) if level == "never" else ("ask", None, "CP-EXEC")
    assert risk in CHANGE
    if level == "never":
        return ("deny", "POLICY_DENIED", None)
    if mode == "execute":
        if plan == "none":
            return ("deny", "POLICY_REQUIRES_APPROVAL", "CP-PLAN")
        if plan == "other":
            return ("ask", None, "CP-SCOPE")
    if level == "ask" or mode == "suggest":
        return ("ask", None, "CP-IMPACT" if risk == "modify_project_godot" else None)
    return ("allow", None, None)


def test_every_combination_follows_the_rules(all_tools):
    assert set(ARGS) == set(all_tools), "a new model tool needs a row in ARGS (and so a place in this table)"
    checked, by_outcome = 0, {"allow": 0, "ask": 0, "deny": 0}
    for (tool, spec), mode, level, plan, current in itertools.product(all_tools.items(), MODES, LEVELS, PLANS, (True, False)):
        kind = kind_of(tool, spec, current)
        levels = dict(DEFAULTS)
        if kind in KEYS:
            levels[kind] = level
        engine = PolicyEngine(mode, levels)
        engine.active_scene = SCENE
        engine.current_script = CURRENT if current else "res://other.gd"
        target = TARGET.get(tool, SCENE)
        if plan == "covers":
            engine.confirm_plan([target])
        elif plan == "other":
            engine.confirm_plan(["res://something_else.gd"])
        d = engine.evaluate(tool, ARGS[tool])
        want = expected(tool, spec, mode, level if kind in KEYS else "auto", plan, current)
        assert (d.outcome, d.code, d.checkpoint) == want, (tool, mode, level, plan, current, d)
        checked += 1
        by_outcome[d.outcome] += 1
    assert checked == len(all_tools) * 3 * 3 * 3 * 2 == 1728   # 32 model tools (M9: project.refs, skill.load)
    assert all(by_outcome.values()), by_outcome


def test_no_configuration_lets_a_change_skip_the_developer(all_tools):
    """Hard rules: with EVERY level set to auto, suggest mode still asks, execute mode still needs a
    confirmed plan, and a change outside the plan still asks."""
    loosest = {k: "auto" for k in KEYS}
    for tool, spec in all_tools.items():
        if spec["risk_class"] not in CHANGE:
            continue
        assert PolicyEngine("ask", loosest).evaluate(tool, ARGS[tool]).outcome == "deny", tool
        s = PolicyEngine("suggest", loosest)
        s.active_scene = SCENE
        assert s.evaluate(tool, ARGS[tool]).outcome == "ask", tool
        e = PolicyEngine("execute", loosest)
        e.active_scene = SCENE
        d = e.evaluate(tool, ARGS[tool])
        assert (d.outcome, d.checkpoint) == ("deny", "CP-PLAN"), tool
        e.confirm_plan(["res://unrelated.gd"])
        d = e.evaluate(tool, ARGS[tool])
        assert (d.outcome, d.checkpoint) == ("ask", "CP-SCOPE"), tool
        e.confirm_plan([TARGET.get(tool, SCENE)])
        assert e.evaluate(tool, ARGS[tool]).outcome == "allow", f"{tool}: inside the plan, auto level"
        e.clear_plan()
        assert e.evaluate(tool, ARGS[tool]).checkpoint == "CP-PLAN", "a rejected / finished plan no longer covers anything"


def test_schema_path_unknown_and_budget_stages(all_tools):
    e = PolicyEngine("execute", {k: "auto" for k in KEYS})
    e.confirm_plan([CURRENT, "res://.godot/x.gd"])
    assert e.evaluate("script.edit", {"path": CURRENT}).code == "INVALID_ARGUMENT"
    assert e.evaluate("no.such_tool", {}).code == "INVALID_ARGUMENT"
    assert e.evaluate("debug.undo", {}).code == "INVALID_ARGUMENT", "debug tools do not exist for models"
    for bad in ("res://.godot/x.gd", "res://.git/config.gd"):
        d = e.evaluate("script.create", {"path": bad, "content": "x"})
        assert (d.outcome, d.code, d.stage) == ("deny", "PATH_OUTSIDE_PROJECT", "path"), bad
    assert e.evaluate("script.read", {"path": "res://.godot/editor/x.cfg"}).code == "PATH_OUTSIDE_PROJECT"
    assert e.evaluate("script.edit", ARGS["script.edit"]).outcome == "allow"
    e.budget_exceeded = True
    assert e.evaluate("script.edit", ARGS["script.edit"]).code == "BUDGET_EXCEEDED"
    assert e.evaluate("script.read", ARGS["script.read"]).code == "BUDGET_EXCEEDED"


def test_group_policy_for_a_step(all_tools):
    D = PolicyEngine("execute", dict(DEFAULTS))
    D.active_scene = SCENE
    D.confirm_plan([CURRENT])
    inside = D.evaluate("script.edit", ARGS["script.edit"])
    outside = D.evaluate("script.create", ARGS["script.create"])
    D.confirm_plan([CURRENT, "res://project.godot"])
    impact = D.evaluate("input.configure", ARGS["input.configure"])
    assert PolicyEngine.group([inside]) == {"level": "ask"}
    assert PolicyEngine.group([inside, impact])["checkpoint"] == "CP-IMPACT"
    g = PolicyEngine.group([impact, outside, inside])
    assert g["checkpoint"] == "CP-SCOPE" and "res://new.gd" in g["reason"], "scope outranks impact"
    auto = PolicyEngine("execute", {**DEFAULTS, "edit_current_script": "auto"})
    auto.current_script = CURRENT
    auto.confirm_plan([CURRENT])
    assert PolicyEngine.group([auto.evaluate("script.edit", ARGS["script.edit"])]) == {"level": "auto"}


# ---- configuration -----------------------------------------------------------------------
def test_defaults_match_the_design():
    assert DEFAULTS == {"read_project": "auto", "edit_current_script": "ask", "edit_other_script": "ask", "create_file": "ask",
                        "scene_edit": "ask", "modify_project_godot": "ask", "autoload_change": "ask", "delete": "never",
                        "run_game": "ask", "repair_after_failure": "ask"}
    assert HARD_RULES == ["CP-PLAN", "CP-SCOPE", "CP-EGRESS"]
    assert not schemas.errors("methods/policy.result.json", {"egress": {"mode": "confirm", "granted": []}, "autonomy": pc.describe(None)})


@pytest.mark.parametrize("project,user,want", [
    (None, None, "ask"), ("auto", None, "auto"), (None, "auto", "auto"), ("auto", "ask", "ask"), ("ask", "auto", "ask"),
    ("never", "auto", "never"), ("auto", "never", "never"), ("auto", "auto", "auto"), ("never", None, "never")])
def test_the_stricter_layer_wins(project, user, want):
    merged = pc.merge({"scene_edit": project} if project else {}, {"scene_edit": user} if user else {})
    assert merged["scene_edit"] == want
    assert {k: v for k, v in merged.items() if k != "scene_edit"} == {k: v for k, v in DEFAULTS.items() if k != "scene_edit"}


def test_project_and_user_files(env, tmp_path):  # noqa: F811
    root = tmp_path / "proj"
    root.mkdir()
    (root / "godotforge.toml").write_text('# mine\n[egress]\nmode = "deny"\n\n[autonomy]\nscene_edit = "auto"\ndelete = "sometimes"\n'
                                          'fly = "auto"\n\n[other]\nx = 1\n', encoding="utf-8")
    assert pc.load_project(str(root)) == {"scene_edit": "auto"}, "unknown keys and levels are ignored, never fatal"
    d = pc.update(str(root), "project", {"create_file": "never"})
    assert d["project"] == {"create_file": "never", "scene_edit": "auto"} and d["effective"]["create_file"] == "never"
    text = (root / "godotforge.toml").read_text(encoding="utf-8")
    assert text.startswith("# mine\n[egress]") and '[other]\nx = 1' in text, "the rest of the file is kept"
    assert "sometimes" not in text and text.count("[autonomy]") == 1
    d = pc.update(str(root), "user", {"scene_edit": "ask", "edit_current_script": "auto"})
    assert d["user"] == {"edit_current_script": "auto", "scene_edit": "ask"}
    assert d["effective"]["scene_edit"] == "ask" and d["effective"]["edit_current_script"] == "auto"
    with pytest.raises(ValueError):
        pc.update(str(root), "project", {"scene_edit": "always"})
    with pytest.raises(ValueError):
        pc.update(str(tmp_path / "missing"), "project", {"scene_edit": "auto"})
    (root / "godotforge.toml").write_text("[autonomy\nbroken", encoding="utf-8")
    assert pc.effective_levels(str(root))["create_file"] == "ask", "an unreadable file falls back to the built-in defaults"


# ---- integration: through the gateway and the Runtime -----------------------------------------
class _Conn:
    hello: dict = {}
    context = {"active_scene": SCENE, "current_script": {"path": CURRENT}}
    store = None
    invoked: list = []

    async def invoke(self, tool, args, **kw):
        self.invoked.append(tool)
        return {"new_epoch": 1}


def test_gateway_never_executes_an_ask_or_a_deny(all_tools, env):  # noqa: F811
    """Execute mode with the plan rule on: whatever the model calls, a change reaches the editor only
    if the engine allows it outright."""
    import asyncio

    async def main():
        for level in LEVELS:
            for plan in PLANS:
                conn = _Conn()
                conn.invoked = []
                engine = PolicyEngine("execute", {**{k: level for k in KEYS}, "read_project": "auto"})
                if plan != "none":
                    engine.confirm_plan([CURRENT] if plan == "covers" else ["res://x.gd"])
                gw = ToolGateway(conn, "s1", "execute", policy=engine)
                out = await gw.call("1:c1", "script.edit", ARGS["script.edit"])
                executed = conn.invoked == ["script.edit"]
                assert executed == (level == "auto" and plan == "covers"), (level, plan, out)
                if not executed:
                    assert out["error"] in ("POLICY_DENIED", "POLICY_REQUIRES_APPROVAL"), (level, plan, out)

    asyncio.run(main())


def test_never_is_enforced_in_a_session_and_policy_update_is_control_plane(env, tmp_path):  # noqa: F811
    root = tmp_path / "proj"
    root.mkdir()
    edit = {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "var speed := 200",
                                                                 "new_text": "var speed := 1"}},
                           {"name": "script.create", "arguments": {"path": "res://.godot/sneaky.gd", "content": "x"}}]}
    script = [edit, {"text": "策略不允许修改这个脚本。"}, edit, {"text": "已提出修改。"}]

    async def body(ed, fake):
        got = (await ed.request("policy.get", {}))["result"]["autonomy"]
        assert got["effective"] == DEFAULTS and got["project"] == {} and got["hard_rules"] == HARD_RULES
        r = await ed.request("policy.update", {"origin": UI, "autonomy": {"scope": "project", "levels": {"edit_other_script": "never"}}})
        assert r["result"]["autonomy"]["effective"]["edit_other_script"] == "never"
        assert 'edit_other_script = "never"' in (root / "godotforge.toml").read_text(encoding="utf-8")

        _, state = await ask(ed, "把速度改成 1")
        assert state == "completed" and proposed(ed) == [], "nothing was proposed"
        results = [json.loads(m["content"]) for m in fake.calls[1]["messages"] if m["role"] == "tool"]
        assert [r["error"] for r in results] == ["POLICY_DENIED", "PATH_OUTSIDE_PROJECT"]
        assert "never" in results[0]["message"]
        assert ed.scripts["res://player.gd"] == PLAYER_GD and ed.groups_received == []

        # the developer relaxes it again (UI only); the same request is then proposed for review
        r = await ed.request("policy.update", {"origin": UI, "autonomy": {"scope": "project", "levels": {"edit_other_script": "ask"}}})
        assert r["result"]["autonomy"]["effective"]["edit_other_script"] == "ask"
        ed.events.clear()
        _, state = await ask(ed, "把速度改成 1")
        assert state == "waiting" and len(proposed(ed)) == 1 and len(proposed(ed)[0]["items"]) == 1
        assert ed.scripts["res://player.gd"] == PLAYER_GD, "still nothing changed: suggest mode asks"

    run(env, script, body, project_root=str(root).replace("\\", "/"))


def test_no_change_tool_runs_without_review_in_any_mode(all_tools, env):  # noqa: F811
    """Regression (M3 step 5): a change tool whose risk class was not in the review path ran directly in
    suggest mode. Without a proposal path, every 'ask' must be refused - for every change tool, in every
    mode, whatever the levels say (short of an outright allow)."""
    import asyncio

    async def main():
        for tool, spec in all_tools.items():
            if spec["risk_class"] not in CHANGE:
                continue
            for mode in ("suggest", "execute"):
                if mode not in spec["modes"]:
                    continue
                conn = _Conn()
                conn.invoked = []
                engine = PolicyEngine(mode, {**DEFAULTS, "read_project": "auto"})
                engine.active_scene = SCENE
                engine.confirm_plan([TARGET.get(tool, SCENE)])
                gw = ToolGateway(conn, "s1", mode, policy=engine)   # no proposals builder: nothing to review with
                out = await gw.call("1:c1", tool, ARGS[tool])
                assert conn.invoked == [] and out["error"] == "POLICY_REQUIRES_APPROVAL", (tool, mode, out)

    asyncio.run(main())
