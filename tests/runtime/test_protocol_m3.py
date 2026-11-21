"""M3 step 1 (I3-1 / I3-2): plans, questions, step.skip, autonomy policy, project.godot tools - protocol level."""

from __future__ import annotations

import sys
from pathlib import Path

from test_sessions import env, run  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import PROTOCOL_VERSION, schemas  # noqa: E402
from godotforge_runtime.agent import tool_manifest  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

UI = {"kind": "ui", "widget": "dock", "action": "x"}
NEW_TOOLS = {"plan.propose": "plan", "ask_developer": "ask", "input.configure": "modify_project_godot",
             "project_setting.set": "modify_project_godot"}
CONTROL = ("plan.confirm", "plan.revise", "plan.reject", "ask.answer", "step.skip")
NOTES = ("plan.proposed", "plan.state", "ask.question", "ask.state")
AUTONOMY_KEYS = {"read_project", "edit_current_script", "edit_other_script", "create_file", "scene_edit",
                 "modify_project_godot", "autoload_change", "delete", "run_game", "repair_after_failure"}


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"] == "2.13.0-m8"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_new_tools_are_offered_in_their_modes():
    reg = schemas.registry()["tools"]
    for name, risk in NEW_TOOLS.items():
        assert reg[name]["risk_class"] == risk and reg[name]["model_visible"] and reg[name].get("available", True), name
    assert reg["plan.propose"]["modes"] == reg["ask_developer"]["modes"] == ["execute"], "planning and asking belong to execute mode"
    assert reg["plan.propose"]["executor"] == reg["ask_developer"]["executor"] == "runtime", "never sent to the editor"
    project = {"input.configure", "project_setting.set"}
    for mode in ("ask", "suggest", "execute"):
        offered = {f["function"]["name"].replace("__", ".") for f in tool_manifest(mode)}
        want = {"ask": set(), "suggest": project, "execute": set(NEW_TOOLS)}[mode]
        assert offered & set(NEW_TOOLS) == want, mode


def test_developer_decisions_are_control_plane_and_never_model_tools():
    m = schemas.registry()["methods"]
    for name in CONTROL:
        assert m[name]["control_plane"] and m[name]["direction"] == "editor_to_runtime" and m[name]["kind"] == "request"
        assert "origin" in schemas.validator(m[name]["params"]).schema["required"]
    for name in NOTES:
        assert m[name]["direction"] == "runtime_to_editor" and m[name]["kind"] == "notification"
    # confirming a plan, answering a question, applying a step or changing autonomy is not something a model can call
    tools = set(schemas.registry()["tools"])
    assert not {t for t in tools if t.startswith(("plan.confirm", "ask.answer", "step.", "policy.", "egress."))}


def test_autonomy_keys_match_the_design_and_cover_every_edit_risk_class():
    import json
    common = json.loads((schemas.schemas_dir() / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert set(common["AutonomyLevels"]["properties"]) == AUTONOMY_KEYS
    assert common["AutonomyLevel"]["enum"] == ["auto", "ask", "never"]
    # every risk class of a model-visible tool maps to an autonomy key (edit_script splits into current / other)
    mapped = AUTONOMY_KEYS | {"edit_script", "plan", "ask"}
    for name, spec in schemas.registry()["tools"].items():
        if spec["model_visible"]:
            assert spec["risk_class"] in mapped, name


def test_ask_developer_can_only_raise_model_checkpoints():
    ok = {"question": "q", "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
    assert not schemas.tool_args_errors("ask_developer", ok)
    for cp in ("CP-PLAN", "CP-SCOPE", "CP-EGRESS", "CP-EXEC"):
        assert schemas.tool_args_errors("ask_developer", {**ok, "checkpoint": cp}), f"{cp} is decided by the PolicyEngine"


def _flow():
    """A plan / question / skipped-step exchange as it will look on the wire."""
    steps = [{"index": 1, "title": "实现冲刺", "files": ["res://scripts/player.gd"], "status": "pending"}]
    out = lambda method, params: {"dir": "out", "msg": {"jsonrpc": "2.0", "method": method, "params": params}}  # noqa: E731
    req = lambda rid, method, params: {"dir": "in", "msg": {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}}  # noqa: E731
    res = lambda rid, result: {"dir": "out", "msg": {"jsonrpc": "2.0", "id": rid, "result": result}}  # noqa: E731
    return [
        out("ask.question", {"session_id": "s1", "question_id": "q-1", "checkpoint": "CP-DECISION", "question": "用什么触发冲刺？",
                             "options": [{"id": "shift", "label": "Shift"}, {"id": "space", "label": "空格"}], "allow_free_text": True}),
        req("e1", "ask.answer", {"session_id": "s1", "question_id": "q-1", "origin": UI, "option_id": "shift"}),
        res("e1", {"question_id": "q-1", "state": "ANSWERED"}),
        out("ask.state", {"session_id": "s1", "question_id": "q-1", "state": "ANSWERED"}),
        out("plan.proposed", {"session_id": "s1", "plan_id": "plan-1", "summary": "冲刺", "steps": steps, "acceptance": ["能冲刺"]}),
        req("e2", "plan.revise", {"session_id": "s1", "plan_id": "plan-1", "origin": UI, "feedback": "冲刺要有冷却"}),
        res("e2", {"plan_id": "plan-1", "state": "REVISION_REQUESTED"}),
        out("plan.proposed", {"session_id": "s1", "plan_id": "plan-2", "summary": "冲刺（带冷却）", "steps": steps, "acceptance": ["能冲刺"],
                              "revision_of": "plan-1"}),
        req("e3", "plan.confirm", {"session_id": "s1", "plan_id": "plan-2", "origin": UI}),
        res("e3", {"plan_id": "plan-2", "state": "CONFIRMED"}),
        out("plan.state", {"session_id": "s1", "plan_id": "plan-2", "state": "CONFIRMED", "steps": [dict(steps[0], status="running")]}),
        out("step.proposed", {"session_id": "s1", "step_id": "step-a1", "title": "实现冲刺", "plan_id": "plan-2", "plan_step": 1,
                              "policy": {"level": "ask"}, "undo_scope": {"scene": False, "script": True, "files": False},
                              "items": [{"item_id": "item-1", "tool": "script.edit", "summary": "修改 player.gd", "status": "proposed"}]}),
        req("e4", "step.skip", {"session_id": "s1", "step_id": "step-a1", "origin": UI}),
        res("e4", {"step_id": "step-a1", "state": "SKIPPED"}),
        out("step.state", {"session_id": "s1", "step_id": "step-a1", "state": "SKIPPED"}),
        out("plan.state", {"session_id": "s1", "plan_id": "plan-2", "state": "COMPLETED", "steps": [dict(steps[0], status="skipped")]}),
    ]


def test_checker_accepts_the_m3_flow_and_catches_its_violations():
    assert not check_recording(_flow())

    broken = _flow()
    broken[1]["msg"]["params"]["origin"] = {"kind": "model", "widget": "", "action": ""}   # the model answers itself
    assert any("ask.answer params" in p for p in check_recording(broken))

    broken = _flow()
    broken[8]["dir"], broken[9]["dir"] = "out", "in"                                        # the Runtime confirms its own plan
    assert any("wrong direction" in p for p in check_recording(broken))

    broken = _flow()
    broken[5]["msg"]["params"].pop("feedback")                                              # "revise" without saying what
    assert any("plan.revise params" in p for p in check_recording(broken))

    broken = _flow()
    broken[13]["msg"]["result"]["state"] = "IGNORED"
    assert any("step.skip result" in p for p in check_recording(broken))


def test_runtime_requires_ui_origin_for_the_new_decisions(env):  # noqa: F811
    """The origin gate comes from the registry, so it already holds before the handlers exist (M3 step 3)."""
    async def body(ed, fake):
        for method, extra in (("plan.confirm", {"plan_id": "plan-1"}), ("plan.revise", {"plan_id": "plan-1", "feedback": "x"}),
                              ("plan.reject", {"plan_id": "plan-1"}), ("ask.answer", {"question_id": "q-1", "option_id": "a"}),
                              ("step.skip", {"step_id": "step-1"})):
            r = await ed.request(method, {"session_id": "s1", **extra, "origin": {"kind": "model", "widget": "", "action": ""}})
            assert r["error"]["data"]["gf_code"] == "POLICY_DENIED", method
            r = await ed.request(method, {"session_id": "s1", **extra})
            assert r["error"]["data"]["gf_code"] == "POLICY_DENIED", method

    # deliberately invalid requests: the traffic check would (rightly) flag them, so run without it
    import asyncio

    from godotforge_runtime.ipc.server import amain
    from godotforge_runtime.providers import FakeProvider
    from godotforge_runtime.providers import registry as provider_registry
    from support.mock_editor import MockEditor

    provider_registry.install(FakeProvider([]))

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test")
        try:
            await ed.connect()
            await body(ed, None)
        finally:
            await ed.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())


def test_project_godot_changes_are_proposed_never_executed_in_suggest_mode(env):  # noqa: F811
    # regression (M3 step 5): the modify_project_godot risk class was missing from the edit tools, and the
    # gateway let an "ask" through when no plan rule applied - input.configure ran without review
    script = [{"tool_calls": [{"name": "plan.propose", "arguments": {"summary": "x", "steps": [{"title": "s", "files": []}], "acceptance": ["a"]}},
                              {"name": "input.configure", "arguments": {"action": "dash", "events": [{"type": "key", "key": "Shift"}]}},
                              {"name": "project_setting.set", "arguments": {"name": "display/window/size/viewport_width",
                                                                           "value": {"type": "int", "value": 1280}}}]},
              {"text": "好的"}]

    async def body(ed, fake):
        import json
        before = ed.scripts["res://project.godot"]
        r = await ed.start_task("加冲刺", mode="suggest")
        sid = r["result"]["session_id"]
        await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state" and e.get("message") in ("completed", "waiting", "failed"))
        results = [json.loads(m["content"]) for m in fake.calls[1]["messages"] if m["role"] == "tool"]
        assert results[0]["error"] == "POLICY_DENIED", "plan.propose is for execute mode"
        assert results[1].get("proposed") and results[2].get("proposed"), results
        assert [t for t, _ in ed.tool_calls] == ["script.read"], "the proposal only read project.godot"
        assert ed.groups_received == [] and ed.scripts["res://project.godot"] == before, "nothing ran"
        [group] = [p for m, p in ed.notes if m == "step.proposed"]
        kinds = [i["proposed"]["kind"] for i in group["items"]]
        assert kinds == ["input_action", "project_setting"] and group["undo_scope"]["files"] is True
        assert group["items"][1]["proposed"]["old"] == {"type": "Variant", "repr": "1152"}, "the current value, read from project.godot"

        r = await ed.request("step.apply", {"session_id": sid, "step_id": group["step_id"], "origin": UI})
        assert r["result"]["state"] == "APPLIED" and not any(i.get("mismatch") for i in r["result"]["items"]), r
        assert "dash=" in ed.scripts["res://project.godot"] and "viewport_width=1280" in ed.scripts["res://project.godot"]
        r = await ed.request("step.undo", {"session_id": sid, "step_id": group["step_id"], "origin": UI})
        assert r["result"]["state"] == "UNDONE" and ed.scripts["res://project.godot"] == before

    run(env, script, body)


def test_project_godot_undo_does_not_overwrite_later_changes(env):  # noqa: F811
    script = [{"tool_calls": [{"name": "project_setting.set", "arguments": {"name": "display/window/size/viewport_width",
                                                                           "value": {"type": "int", "value": 1280}}}]},
              {"text": "好的"}]

    async def body(ed, fake):
        r = await ed.start_task("改窗口宽度", mode="suggest")
        sid = r["result"]["session_id"]
        await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state" and e.get("message") == "waiting")
        [group] = [p for m, p in ed.notes if m == "step.proposed"]
        await ed.request("step.apply", {"session_id": sid, "step_id": group["step_id"], "origin": UI})
        ed.scripts["res://project.godot"] += "\n[rendering]\nmine=1\n"   # the developer changes project.godot afterwards
        r = await ed.request("step.undo", {"session_id": sid, "step_id": group["step_id"], "origin": UI})
        assert r["result"]["state"] == "PARTIALLY_UNDONE" and "mine=1" in ed.scripts["res://project.godot"]
        assert "project.godot" in r["result"]["message"]

    run(env, script, body)
