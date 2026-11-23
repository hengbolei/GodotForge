"""M6 step 1 (I6-1): the running game - game.run / game.stop, runtime.* tools, game.state, probe messages."""

from __future__ import annotations

import json
from pathlib import Path

from godotforge_runtime import PROTOCOL_VERSION, schemas
from godotforge_runtime.policy import PolicyEngine

REPO = Path(__file__).resolve().parents[2]
CASES = {c["name"]: c for c in json.loads((REPO / "tests/contract/fixtures/cases.json").read_text(encoding="utf-8"))}
OBSERVE = ("runtime.inspect", "runtime.sample", "runtime.capture")
ACT = ("game.run", "game.stop", "runtime.inject_input", "runtime.set_temp", "runtime.revert_temp")


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"] == "2.17.0-m9"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_runtime_tools_are_offered_by_mode():
    """Registered unavailable in step 1, offered from step 4 on: observing in every mode, acting in execute mode."""
    tools = schemas.registry()["tools"]
    for name in OBSERVE + ACT:
        spec = tools[name]
        assert spec["executor"] == "editor" and spec["available"] is True, name
    assert all(n in schemas.model_tools(m) for n in OBSERVE for m in ("ask", "suggest", "execute"))
    assert all(n in schemas.model_tools("execute") and n not in schemas.model_tools("ask") for n in ACT)
    # observing the developer's run is reading; starting the game, input, temporary tuning run project code
    assert all(tools[n]["risk_class"] == "read_project" and tools[n]["modes"] == ["ask", "suggest", "execute"] for n in OBSERVE)
    assert all(tools[n]["risk_class"] == "run_game" and tools[n]["modes"] == ["execute"] for n in ACT)
    assert "node.set_property" in tools["runtime.set_temp"]["description"], "temporary tuning says how to write it back"


def test_game_state_comes_from_the_editor():
    m = schemas.registry()["methods"]["game.state"]
    assert m["direction"] == "editor_to_runtime" and m["kind"] == "notification" and not m["control_plane"]


def test_policy_observing_reads_acting_asks_cp_exec(monkeypatch):
    for name in OBSERVE + ACT:
        monkeypatch.setitem(schemas.registry()["tools"][name], "available", True)
    sample = {"targets": [{"node_path": "Player", "property": "velocity", "component": "y"}]}
    for mode in ("ask", "suggest", "execute"):
        assert PolicyEngine(mode).evaluate("runtime.sample", sample).outcome == "allow", mode
    assert PolicyEngine("ask", {"read_project": "never"}).evaluate("runtime.sample", sample).outcome == "deny"
    temp = {"node_path": "Player", "property": "jump_velocity", "value": {"type": "float", "value": -500.0}}
    d = PolicyEngine("execute").evaluate("runtime.set_temp", temp)
    assert d.outcome == "ask" and d.checkpoint == "CP-EXEC"
    assert PolicyEngine("execute", {"run_game": "never"}).evaluate("game.run", {}).code == "POLICY_DENIED"
    for mode in ("ask", "suggest"):
        assert PolicyEngine(mode).evaluate("runtime.set_temp", temp).outcome == "deny", "acting on the game is execute mode only"


def test_scene_arguments_pass_the_path_policy(monkeypatch):
    """Found while adding game.run: the path stage did not look at "scene" (validate.run has had it since M5)."""
    monkeypatch.setitem(schemas.registry()["tools"]["game.run"], "available", True)
    for tool in ("validate.run", "game.run"):
        d = PolicyEngine("execute", enforce_plan=False).evaluate(tool, {"scene": "res://.git/x.tscn"})
        assert d.outcome == "deny" and d.code == "PATH_OUTSIDE_PROJECT", tool


def test_tool_arguments_cannot_carry_code_or_new_resources():
    for name in ("m6 runtime.inject_input code smuggled", "m6 runtime.set_temp new resource is not offered",
                 "m6 runtime.sample too fast", "m6 runtime.sample nine targets", "m6 game.run scene outside res"):
        c = CASES[name]
        assert c["valid"] is False and schemas.errors(c["schema"], c["instance"]), name


def test_probe_messages_are_defined():
    doc = json.loads((REPO / "schemas/v2/probe.json").read_text(encoding="utf-8"))
    assert {"inspect", "sample", "inject_input", "capture", "set_temp", "revert_temp", "pause", "step",
            "hello", "reply", "chunk"} <= set(doc["$defs"])
    assert "never writes to disk" in doc["description"] and "godotforge:" in doc["description"]
    assert not schemas.errors("probe.json#/$defs/sample", CASES["m6 probe sample"]["instance"])


def test_game_state_reaches_the_runtime(tmp_path, monkeypatch):
    """The editor reports runs (the developer's own too). (A malformed one is ignored with a warning - not sent here: the
    recording checker would rightly flag it.)"""
    import test_sessions
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GODOTFORGE_DEFAULT_PROVIDER", "fake")
    monkeypatch.setenv("GODOTFORGE_RECORD", str(tmp_path / "traffic.jsonl"))
    state = {"run_id": "run-1a", "state": "running", "scene": "res://main.tscn", "started_by": "developer", "probe": "connected"}

    async def body(ed, fake):
        await ed.notify("game.state", state)
        await ed.notify("game.state", {**state, "state": "stopped"})
        r = await ed.request("policy.get", {})
        assert "result" in r, "the connection is still fine"

    _, lines = test_sessions.run(tmp_path, [], body)
    sent = [l["msg"]["params"] for l in lines if l["dir"] == "in" and l["msg"].get("method") == "game.state"]
    assert [s["state"] for s in sent] == ["running", "stopped"]


# ---- M6 step 8 (models CI): a test step with a mistake says what the mistake is ---------------------------
def _plan_with(step: dict) -> dict:
    return {"summary": "s", "acceptance": ["a"], "steps": [{"title": "t", "files": ["res://player.gd"]}],
            "tests": [{"test_id": "test-x", "title": "x", "scene": "res://player.tscn", "steps": [step]}]}


def test_a_wrong_test_step_names_its_mistake_not_any_of_the_given_schemas():
    """A model proposed a plan 23 times with the same mistake in a test step: the only message was "... is not
    valid under any of the given schemas". The errors of the step kind it meant are reported instead."""
    cases = {
        "press with an action": ({"do": "press", "action": "dash", "frames": 3}, ["'action' was unexpected", "'keys' is a required property"]),
        "wait in seconds": ({"do": "wait", "seconds": 0.2}, ["'seconds' was unexpected", "'frames' is a required property"]),
        "a wrong op": ({"do": "assert", "id": "a", "label": "l", "node": ".", "property": "velocity", "op": "gte", "expect": 1},
                       ["steps/0/op: 'gte' is not one of"]),
        "no label": ({"do": "assert", "id": "a", "node": ".", "property": "velocity", "op": "eq", "expect": 1},
                     ["'label' is a required property"]),
        "an unknown kind": ({"do": "click", "frames": 1}, ['do 只能是 "wait" / "press" / "record" / "assert" 之一（实际 "click"）']),
    }
    for name, (step, wanted) in cases.items():
        errs = schemas.tool_args_errors("plan.propose", _plan_with(step))
        text = "\n".join(errs)
        assert errs and "not valid under any of the given schemas" not in text, (name, errs)
        for w in wanted:
            assert w in text, (name, errs)
    assert schemas.tool_args_errors("plan.propose", _plan_with({"do": "wait", "frames": 2})) == []