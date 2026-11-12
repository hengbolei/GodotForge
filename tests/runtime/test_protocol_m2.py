"""M2 step 1 (I2-1 / I2-2 / I2-3): edit tools, change groups, step.*, blob.get - protocol level."""

from __future__ import annotations

import base64
import copy
import hashlib
import sys
from pathlib import Path

import pytest

from test_sessions import env, run  # noqa: F401  (env is a fixture)

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))

from godotforge_runtime import blobs, schemas  # noqa: E402
from godotforge_runtime.agent import tool_manifest  # noqa: E402
from support.protocol_check import check_recording  # noqa: E402

H, H2 = "a" * 64, "b" * 64
EDIT_TOOLS = {"script.edit", "script.create", "scene.create", "node.reparent", "signal.connect", "script.attach", "resource.assign"}


# ---- registry --------------------------------------------------------------------------
def test_edit_tools_are_offered_in_suggest_and_execute_only():
    # step 1 registered them as "available": false; step 3 implemented them in the editor
    reg = schemas.registry()["tools"]
    for name in EDIT_TOOLS:
        spec = reg[name]
        assert spec.get("available", True) and spec["model_visible"] and spec["modes"] == ["suggest", "execute"]
        assert spec["risk_class"] in {"edit_script", "create_file", "scene_edit"}
    for mode in ("suggest", "execute"):
        offered = {f["function"]["name"].replace("__", ".") for f in tool_manifest(mode)}
        assert EDIT_TOOLS <= offered
    assert not set(schemas.model_tools("ask")) & EDIT_TOOLS, "ask mode stays read-only"


def test_control_plane_flags():
    m = schemas.registry()["methods"]
    for name in ("step.apply", "step.reject", "step.takeover", "step.undo"):
        assert m[name]["control_plane"] and m[name]["direction"] == "editor_to_runtime"
    for name in ("edit.apply", "edit.undo"):
        assert m[name]["direction"] == "runtime_to_editor" and not m[name]["control_plane"]


# ---- blobs -----------------------------------------------------------------------------
def test_blob_store_chunks_and_evicts():
    store = blobs.BlobStore(cap_bytes=100)
    data = bytes(range(60))
    ref = store.put(data)
    assert ref == "blob-" + hashlib.sha256(data).hexdigest() and store.put(data) == ref
    c1 = store.chunk(ref, 0, 50)
    c2 = store.chunk(ref, 50, 50)
    assert base64.b64decode(c1["data_base64"]) + base64.b64decode(c2["data_base64"]) == data
    assert (c1["eof"], c2["eof"], c2["total_size"]) == (False, True, 60)
    for res in (c1, c2):
        assert not schemas.errors("methods/blob.get.result.json", res)
    other = store.put(bytes(60))            # over the cap: the least recently used blob goes
    assert store.get(ref) is None and store.get(other) is not None
    assert store.chunk(ref, 0, 10) is None


def test_large_diffs_go_by_reference():
    store = blobs.BlobStore()
    assert blobs.inline_or_ref(store, "small") == {"unified": "small"}
    big = "x" * (blobs.INLINE_LIMIT + 1)
    ref = blobs.inline_or_ref(store, big)["blob_ref"]
    assert store.get(ref) == big.encode()


def test_blob_get_over_the_protocol(env, monkeypatch):
    from godotforge_runtime.ipc import server
    payload = ("diff line\n" * 20000).encode()

    class Seeded(blobs.BlobStore):
        def __init__(self):
            super().__init__()
            self.put(payload)

    monkeypatch.setattr(server, "BlobStore", Seeded)
    ref = "blob-" + hashlib.sha256(payload).hexdigest()

    async def body(ed, fake):
        got, offset = b"", 0
        while True:
            r = (await ed.request("blob.get", {"blob_ref": ref, "offset": offset, "length": 65536}))["result"]
            got += base64.b64decode(r["data_base64"])
            offset += 65536
            if r["eof"]:
                break
        assert got == payload
        missing = await ed.request("blob.get", {"blob_ref": "blob-" + H, "offset": 0, "length": 10})
        assert missing["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, [], body)


# ---- the checker understands change groups ----------------------------------------------
TEXT = {"kind": "text", "path": "res://player.gd", "before_sha256": H, "after_sha256": H2, "added": 0, "removed": 1,
        "new_file": False, "unified": "@@ -17 +16,0 @@\n-\tvelocity = Vector2.ZERO\n"}
ATTACH = {"kind": "script_attach", "scene_path": "res://player.tscn", "node_path": ".", "old_script": "", "new_script": "res://player.gd"}


def _traffic():
    ops = [{"request_id": "req-1", "tool": "script.edit",
            "arguments": {"path": "res://player.gd", "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": "", "expected_sha256": H}},
           {"request_id": "req-2", "tool": "script.attach", "arguments": {"node_path": ".", "script_path": "res://player.gd"}}]
    results = [{"request_id": "req-1", "tool": "script.edit",
                "result": {"path": "res://player.gd", "before_sha256": H, "after_sha256": H2, "from_line": 17, "to_line": 16,
                           "in_buffer": True, "diff": TEXT, "new_epoch": 3}},
               {"request_id": "req-2", "tool": "script.attach",
                "result": {"node_path": ".", "undo_label": "AI: 修复", "diff": ATTACH, "new_epoch": 3}}]
    return [
        {"dir": "out", "msg": {"jsonrpc": "2.0", "id": "r1", "method": "edit.apply", "params": {
            "group_id": "grp-1", "step_id": "step-1", "undo_label": "AI: 修复", "operations": ops}}},
        {"dir": "in", "msg": {"jsonrpc": "2.0", "id": "r1", "result": {
            "group_id": "grp-1", "results": results, "new_epoch": 3,
            "undo": {"scene_actions": [{"scene_path": "res://player.tscn", "undo_label": "AI: 修复"}],
                     "scripts": [{"path": "res://player.gd", "after_sha256": H2}], "file_ops": []}}}},
    ]


def test_valid_change_group_traffic_passes():
    assert check_recording(_traffic()) == []


@pytest.mark.parametrize("breakage", ["results_out_of_order", "bad_operation_args", "bad_operation_result", "negative_accepted"])
def test_checker_catches_broken_change_groups(breakage):
    lines = copy.deepcopy(_traffic())
    params, result = lines[0]["msg"]["params"], lines[1]["msg"]["result"]
    if breakage == "results_out_of_order":
        result["results"].reverse()
    elif breakage == "bad_operation_args":
        params["operations"][1]["arguments"]["script_path"] = "res://icon.png"
    elif breakage == "bad_operation_result":
        result["results"][0]["result"]["diff"] = ATTACH          # a script.edit must report a text diff
    elif breakage == "negative_accepted":
        params["operations"][0]["request_id"] = "neg-1"
        result["results"][0]["request_id"] = "neg-1"
    assert check_recording(lines), breakage
