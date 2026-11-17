"""M5 step 1 (I5-1): validation, declarative test plans, execution authorization (CP-EXEC), CP-REPAIR questions."""

from __future__ import annotations

import json
from pathlib import Path

from test_sessions import env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import PROTOCOL_VERSION, schemas
from godotforge_runtime.policy import PolicyEngine
from support.protocol_check import check_recording

REPO = Path(__file__).resolve().parents[2]
UI = {"kind": "ui", "widget": "dock", "action": "x"}
MODEL = {"kind": "model", "widget": "", "action": ""}
CASES = {c["name"]: c for c in json.loads((REPO / "tests/contract/fixtures/cases.json").read_text(encoding="utf-8"))}


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"] == "2.9.0-m5"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_new_methods_and_directions():
    m = schemas.registry()["methods"]
    for name in ("exec.grant", "validation.run", "validation.cancel"):
        assert m[name]["control_plane"] and m[name]["direction"] == "editor_to_runtime" and m[name]["kind"] == "request", name
    # the validation copy reads what is unsaved in the editor (M5 step 3): a plain editor request, not control plane
    assert m["fs.unsaved"]["direction"] == "runtime_to_editor" and m["fs.unsaved"]["kind"] == "request" and not m["fs.unsaved"]["control_plane"]
    # the audit report (M5 step 6) is read-only: not control plane, like egress.last
    assert m["audit.report"]["direction"] == "editor_to_runtime" and m["audit.report"]["kind"] == "request" and not m["audit.report"]["control_plane"]
    for name in ("exec.request", "validation.state"):
        assert m[name]["kind"] == "notification" and m[name]["direction"] == "runtime_to_editor" and not m[name]["control_plane"]


def test_validate_run_is_offered_in_execute_mode_only():
    """Registered as unavailable in step 1, offered from step 4 on (when it works) - in execute mode only."""
    spec = schemas.registry()["tools"]["validate.run"]
    assert spec["risk_class"] == "run_game" and spec["modes"] == ["execute"] and spec["available"] is True
    assert "validate.run" in schemas.model_tools("execute")
    assert all("validate.run" not in schemas.model_tools(mode) for mode in ("ask", "suggest"))
    assert "CP-REPAIR" in spec["description"], "the tool tells the model to ask before repairing"


def test_running_project_code_always_asks_cp_exec(monkeypatch):
    """The policy stage for run_game: never -> denied; anything else -> CP-EXEC (the session grant is applied by
    the caller). Checked with the tool treated as available."""
    monkeypatch.setitem(schemas.registry()["tools"]["validate.run"], "available", True)
    for level in ("auto", "ask"):
        e = PolicyEngine("execute", {"run_game": level})
        d = e.evaluate("validate.run", {"levels": ["L1"]})
        assert d.outcome == "ask" and d.checkpoint == "CP-EXEC", level
    assert PolicyEngine("execute", {"run_game": "never"}).evaluate("validate.run", {}).code == "POLICY_DENIED"
    for mode in ("ask", "suggest"):
        assert PolicyEngine(mode).evaluate("validate.run", {}).outcome == "deny", mode


def test_test_plans_cannot_carry_code():
    """A test plan is data the protected runner interprets: no field can hold code, and the model cannot ask for
    CP-EXEC itself (that checkpoint is the Runtime's)."""
    for name in ("m5 test step unknown kind", "m5 test step code smuggled into a press", "m5 validate.run inline test is not accepted",
                 "m5 ask_developer CP-EXEC is not the model's", "m5 exec.grant from the model", "m5 exec.grant forever is not offered"):
        c = CASES[name]
        assert c["valid"] is False and schemas.errors(c["schema"], c["instance"]), name
    assert not schemas.errors(CASES["m5 test plan S-06"]["schema"], CASES["m5 test plan S-06"]["instance"])


def test_control_plane_decisions_need_something_to_decide(env):  # noqa: F811
    """exec.grant without a pending request, cancel of an unknown validation, validation.run without a project:
    answered honestly (step 1 refused them as unimplemented; step 4 implements them)."""
    async def body(ed, fake):
        r = await ed.request("exec.grant", {"session_id": "s1", "request_id": "exec-1", "origin": UI, "decision": "allow_session"})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        r = await ed.request("validation.run", {"origin": UI, "levels": ["L1"]})
        assert r["error"]["data"]["gf_code"] == "UNSUPPORTED_OPERATION", "the mock editor's project folder does not exist"
        # (a non-UI origin is refused for every control-plane method, these included: test_protocol_m4 R-11)

    run(env, [], body)


# ---- messages on the wire ------------------------------------------------------------------------
def _flow():
    report = CASES["m5 validation report failed"]["instance"]
    out = lambda method, params: {"dir": "out", "msg": {"jsonrpc": "2.0", "method": method, "params": params}}  # noqa: E731
    req_in = lambda rid, method, params: {"dir": "in", "msg": {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}}  # noqa: E731
    res_out = lambda rid, result: {"dir": "out", "msg": {"jsonrpc": "2.0", "id": rid, "result": result}}  # noqa: E731
    return [
        out("exec.request", {"session_id": "s1", "request_id": "exec-1", "summary": "运行验证", "levels": ["L1", "L2", "L3", "L4"]}),
        req_in("e1", "exec.grant", {"session_id": "s1", "request_id": "exec-1", "origin": UI, "decision": "allow_session"}),
        res_out("e1", {"request_id": "exec-1", "state": "GRANTED"}),
        out("validation.state", {"session_id": "s1", "report_id": "val-1a", "state": "running", "level": "L2"}),
        out("validation.state", {"session_id": "s1", "report_id": "val-1a", "state": "done", "report": report}),
        req_in("e2", "validation.run", {"origin": UI, "levels": ["L4"]}),
        res_out("e2", {"report_id": "val-2b"}),
    ]


def test_checker_accepts_the_m5_flow_and_catches_violations():
    assert not check_recording(_flow())
    broken = _flow()
    broken[1]["msg"]["params"]["origin"] = MODEL                 # the model grants itself execution
    assert any("exec.grant params" in p for p in check_recording(broken))
    broken = _flow()
    broken[4]["msg"]["params"]["report"].pop("functional_validation")   # a report that hides whether L4 ran
    assert any("validation.state params" in p for p in check_recording(broken))
    broken = _flow()
    broken[0]["dir"] = "in"                                      # the editor cannot ask for execution
    assert any("wrong direction" in p for p in check_recording(broken))
