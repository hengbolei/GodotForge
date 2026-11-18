"""M7 step 1 (I7-1): tasks started from touchpoints outside the Dock - the touchpoint field of task.start, its
target payload per kind, and SESSION_BUSY when the conversation it continues is still running."""

from __future__ import annotations

import json
from pathlib import Path

from godotforge_runtime import PROTOCOL_VERSION, schemas
from test_execute import note, plan  # noqa: F401
from test_sessions import env, run  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
CASES = {c["name"]: c for c in json.loads((REPO / "tests/contract/fixtures/cases.json").read_text(encoding="utf-8"))}
M7 = {n: c for n, c in CASES.items() if n.startswith("m7 ")}
KINDS = ("scene_tree", "filesystem", "script_code", "inspector_property", "error", "shortcut")


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"] == "2.11.0-m7"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_every_touchpoint_kind_has_a_valid_case_and_task_start_stays_control_plane():
    kinds = {c["instance"]["touchpoint"]["kind"] for c in M7.values() if c["valid"]}
    assert kinds == set(KINDS)
    common = json.loads((schemas.schemas_dir() / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert [b["properties"]["kind"]["const"] for b in common["Touchpoint"]["oneOf"]] == list(KINDS)
    assert common["TouchpointAction"]["enum"] == ["explain", "fix", "change"]
    assert schemas.registry()["methods"]["task.start"]["control_plane"] is True, "a touchpoint is a UI action, never the model's"
    assert schemas.errors(CASES["m7 touchpoint task.start still needs a UI origin"]["schema"],
                          CASES["m7 touchpoint task.start still needs a UI origin"]["instance"])


def test_a_wrong_touchpoint_says_what_is_wrong():
    """The editor builds these, but a mistake must still be readable (the schema error explanation from M6)."""
    wanted = {
        "m7 touchpoint change without the developer's words": "'note' is a required property",
        "m7 touchpoint unknown kind": 'kind 只能是 "scene_tree" / "filesystem" / "script_code" / "inspector_property" / "error" / "shortcut" 之一',
        "m7 touchpoint unknown action": 'action 只能是 "explain" / "fix" / "change" 之一（实际 "delete"）',
        "m7 touchpoint scene tree without nodes": "should be non-empty",
        "m7 touchpoint file outside res": "does not match",
        "m7 touchpoint Inspector property with neither node nor resource": "需要以下字段组合之一：scene + node / resource",
        "m7 touchpoint field from another kind": "'nodes' was unexpected",
    }
    for name, text in wanted.items():
        c = M7[name]
        errs = "\n".join(schemas.errors(c["schema"], c["instance"]))
        assert c["valid"] is False and text in errs, (name, errs)
        assert "not valid under any of the given schemas" not in errs, (name, errs)


def test_session_busy_is_a_documented_retryable_code():
    codes = json.loads((schemas.schemas_dir() / "common.json").read_text(encoding="utf-8"))["$defs"]["ErrorCode"]["enum"]
    assert "SESSION_BUSY" in codes
    assert "`SESSION_BUSY`" in (REPO / "docs/design/PROTOCOL.md").read_text(encoding="utf-8")


def test_a_touchpoint_task_runs_in_the_conversation_and_a_busy_one_is_refused(env):
    """A task with a touchpoint is accepted like any other; continuing a conversation whose task still runs (here:
    waiting for its plan to be confirmed) is refused with SESSION_BUSY, retryable - the touchpoint says "busy"."""
    script = [plan(), {"text": "unused"}]
    ui = {"kind": "ui", "widget": "touchpoint", "action": "scene_tree.explain"}

    async def body(ed, fake):
        tp = {"kind": "scene_tree", "action": "explain", "scene": "res://scenes/player.tscn", "nodes": ["."]}
        r = await ed.request("task.start", {"text": "改一下速度", "mode": "execute", "origin": ui, "context": ed.context(),
                                             "touchpoint": {**tp, "action": "change", "note": "改一下速度"}})
        sid = r["result"]["session_id"]
        await note(ed, "plan.proposed")
        again = await ed.request("task.start", {"text": "解释这个节点", "mode": "ask", "origin": ui, "context": ed.context(),
                                                 "session_id": sid, "touchpoint": tp})
        assert again["error"]["data"]["gf_code"] == "SESSION_BUSY" and again["error"]["data"]["retryable"] is True
        await ed.request("task.cancel", {"session_id": sid, "origin": {"kind": "ui", "widget": "dock", "action": "cancel"}})

    run(env, script, body)
    entries = [json.loads(line) for f in env.rglob("audit/*.jsonl") for line in f.read_text(encoding="utf-8").splitlines()]
    starts = [e for e in entries if e["kind"] == "decision" and e["method"] == "task.start"]
    assert [e.get("touchpoint") for e in starts] == ["scene_tree.change", "scene_tree.explain"], "the audit says where each task came from"
