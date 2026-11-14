"""M4 step 1 (I4-1 / I4-2): batch transactions, editor coordination, egress redact / last, budget, error codes;
control-plane isolation over EVERY control-plane method (R-11)."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

from test_sessions import env, run  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import PROTOCOL_VERSION, schemas  # noqa: E402
from godotforge_runtime.ipc.server import amain  # noqa: E402
from godotforge_runtime.providers import FakeProvider  # noqa: E402
from godotforge_runtime.providers import registry as provider_registry  # noqa: E402
from support.mock_editor import MockEditor  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

UI = {"kind": "ui", "widget": "dock", "action": "x"}
MODEL = {"kind": "model", "widget": "", "action": ""}
H = "a" * 64


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"]
    major, minor = (int(x) for x in PROTOCOL_VERSION.split(".")[:2])
    assert (major, minor) >= (2, 8), "the M4 additions are in 2.8 and later"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_new_methods_and_directions():
    m = schemas.registry()["methods"]
    for name in ("txn.approve", "txn.discard", "txn.restore"):
        assert m[name]["control_plane"] and m[name]["direction"] == "editor_to_runtime", name
    for name in ("txn.proposed", "txn.state"):
        assert m[name]["kind"] == "notification" and m[name]["direction"] == "runtime_to_editor", name
    for name in ("fs.status", "fs.refresh"):
        assert m[name]["kind"] == "request" and m[name]["direction"] == "runtime_to_editor" and not m[name]["control_plane"]
    assert m["egress.last"]["direction"] == "editor_to_runtime" and not m["egress.last"]["control_plane"]
    codes = json.loads((schemas.schemas_dir() / "common.json").read_text(encoding="utf-8"))["$defs"]["ErrorCode"]["enum"]
    assert "IO_ERROR" in codes and len(codes) == len(set(codes))
    doc = (REPO / "docs/design/PROTOCOL.md").read_text(encoding="utf-8")
    assert all(f"`{c}`" in doc for c in codes), "every error code is documented in PROTOCOL section 8"


# ---- R-11: control-plane isolation ------------------------------------------------------------
CONTROL = sorted(n for n, s in schemas.registry()["methods"].items() if s["control_plane"])


def test_every_control_plane_method_requires_a_ui_origin():
    assert len(CONTROL) >= 17
    for name in CONTROL:
        spec = schemas.registry()["methods"][name]
        assert spec["direction"] == "editor_to_runtime" and spec["kind"] == "request", name
        params = schemas.validator(spec["params"]).schema
        assert "origin" in params.get("required", []), name
        assert schemas.errors(spec["params"], {"origin": MODEL}), f"{name}: a non-UI origin must be invalid"


def test_no_model_tool_is_a_control_plane_action():
    tools = set(schemas.registry()["tools"])
    for name in CONTROL:
        assert name not in tools and not any(t.replace("_", ".") == name for t in tools), name
    for t, spec in schemas.registry()["tools"].items():
        assert not t.startswith(("txn.", "step.", "plan.confirm", "plan.revise", "plan.reject", "ask.answer", "policy.",
                                 "egress.", "provider.select", "task.")), t


def test_the_runtime_never_sends_a_control_plane_request():
    """Structural: no code path in the Runtime issues these methods (they only ever come in from the editor UI)."""
    src = "\n".join(p.read_text(encoding="utf-8") for p in (REPO / "runtime/godotforge_runtime").rglob("*.py"))
    for name in CONTROL:
        assert not re.search(r"\.(request|notify)\(\s*[\"']" + re.escape(name) + r"[\"']", src), name


def test_runtime_refuses_every_control_plane_method_without_ui_origin(env):  # noqa: F811
    fake = FakeProvider([])
    provider_registry.install(fake)

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test")
        refused = []
        try:
            await ed.connect()
            for name in CONTROL:
                for origin in (MODEL, None):
                    params = {"session_id": "s1"} if origin is None else {"session_id": "s1", "origin": origin}
                    r = await ed.request(name, params)
                    if r.get("error", {}).get("data", {}).get("gf_code") == "POLICY_DENIED":
                        refused.append(name)
        finally:
            await ed.disconnect()
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)
        assert sorted(set(refused)) == CONTROL and len(refused) == 2 * len(CONTROL)

    asyncio.run(main())


# ---- messages on the wire ------------------------------------------------------------------------
def _flow():
    f = {"path": "res://scenes/hud.tscn", "op": "modify", "before_sha256": H, "after_sha256": "b" * 64}
    out = lambda method, params: {"dir": "out", "msg": {"jsonrpc": "2.0", "method": method, "params": params}}  # noqa: E731
    req_in = lambda rid, method, params: {"dir": "in", "msg": {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}}  # noqa: E731
    req_out = lambda rid, method, params: {"dir": "out", "msg": {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}}  # noqa: E731
    res_out = lambda rid, result: {"dir": "out", "msg": {"jsonrpc": "2.0", "id": rid, "result": result}}  # noqa: E731
    res_in = lambda rid, result: {"dir": "in", "msg": {"jsonrpc": "2.0", "id": rid, "result": result}}  # noqa: E731
    return [
        out("txn.proposed", {"session_id": "s1", "txn_id": "txn-1", "title": "HUD", "candidate_sha256": H, "files": [f]}),
        req_in("e1", "txn.approve", {"session_id": "s1", "txn_id": "txn-1", "origin": UI, "candidate_sha256": H}),
        res_out("e1", {"txn_id": "txn-1", "state": "APPROVED"}),
        req_out("r1", "fs.status", {"paths": ["res://scenes/hud.tscn"]}),
        res_in("r1", {"files": [{"path": "res://scenes/hud.tscn", "open": True, "unsaved": False}]}),
        out("txn.state", {"session_id": "s1", "txn_id": "txn-1", "state": "APPLYING"}),
        req_out("r2", "fs.refresh", {"paths": ["res://scenes/hud.tscn"], "reload_scenes": True}),
        res_in("r2", {"refreshed": 1, "reloaded_scenes": ["res://scenes/hud.tscn"], "skipped": []}),
        out("txn.state", {"session_id": "s1", "txn_id": "txn-1", "state": "COMMITTED", "files": [dict(f, status="applied")]}),
        req_in("e2", "egress.last", {}),
        res_out("e2", {"available": False}),
    ]


def test_checker_accepts_the_m4_flow_and_catches_violations():
    assert not check_recording(_flow())
    broken = _flow()
    broken[1]["msg"]["params"]["origin"] = MODEL                  # a model approves its own transaction
    assert any("txn.approve params" in p for p in check_recording(broken))
    broken = _flow()
    broken[1]["msg"]["params"].pop("candidate_sha256")             # approval not bound to what was shown
    assert any("txn.approve params" in p for p in check_recording(broken))
    broken = _flow()
    broken[3]["dir"], broken[4]["dir"] = "in", "out"               # the editor asking the Runtime for fs.status
    assert any("wrong direction" in p for p in check_recording(broken))


def test_redact_and_budget_settings_are_applied(env):  # noqa: F811
    """Defined in 2.8 (step 1), refused until implemented, implemented in M4 step 7: now accepted and in force."""
    async def body(ed, fake):
        r = await ed.request("policy.update", {"origin": UI, "egress": {"mode": "redact"}})
        assert r["result"]["egress"]["mode"] == "redact" and "secret" in r["result"]["egress"]["redact_rules"]
        r = await ed.request("policy.update", {"origin": UI, "budget": {"day": {"amount": 1, "currency": "USD"}}})
        assert r["result"]["budget"]["limits"]["day"] == {"amount": 1, "currency": "USD"}
        bad = await ed.request("policy.update", {"origin": UI, "budget": {"task": {"amount": 1, "currency": "CNY"}}})
        assert bad["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "one currency for both limits"
        got = (await ed.request("policy.get", {}))["result"]
        assert got["egress"]["mode"] == "redact" and got["budget"]["limits"]["task"] is None

    run(env, [], body)
