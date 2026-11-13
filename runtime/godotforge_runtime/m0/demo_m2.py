"""M2 step 3 checks in the real editor, driven over the protocol (part of the M0 round trip run).

Change groups through edit.apply: every edit tool in one group; save, close and reopen (owner and
references survive); all-or-nothing on failure; edit.undo, including parts changed since."""

from __future__ import annotations

import hashlib
import shutil
import time
import uuid
from pathlib import Path

from ..ipc.connection import ToolError

PROBE = "res://m2_test/probe.gd"
PROBE_TEXT = "extends Node\n\nvar hp := 3\n\n\nfunc _ready() -> void:\n\tprint(hp)\n"
HURT = "res://m2_test/hurt.gd"
HURT_TEXT = "extends Area2D\n\n\nfunc _on_body_entered(body: Node2D) -> void:\n\tpass\n"
BOX = "res://m2_test/box.tres"
BOX_TEXT = '[gd_resource type="RectangleShape2D" format=3]\n\n[resource]\nsize = Vector2(8, 8)\n'


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare(root: Path) -> None:
    """Files the checks start from (the editor loads them from disk)."""
    d = root / "m2_test"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir()
    (d / "probe.gd").write_text(PROBE_TEXT, encoding="utf-8", newline="\n")
    (d / "box.tres").write_text(BOX_TEXT, encoding="utf-8", newline="\n")


async def run_checks(conn, scene: str, step, expect_error) -> None:
    root = Path(conn.hello.get("project", {}).get("root", "."))
    op_n = 0

    def op(tool, args, negative=False):
        nonlocal op_n
        op_n += 1
        return {"request_id": f"{'neg' if negative else 'req'}-m2-{op_n}", "tool": tool, "arguments": args}

    async def apply(group: str, label: str, ops: list) -> dict:
        msg = await conn.request("edit.apply", {"group_id": group, "step_id": "step-" + group[4:], "undo_label": label,
                                                "operations": ops, "base_epoch": conn.epoch})
        if "error" in msg:
            d = msg["error"]["data"]
            raise ToolError(d["gf_code"], msg["error"]["message"] + f" {d.get('details', {})}")
        conn.epoch = msg["result"]["new_epoch"]
        return msg["result"]

    async def undo(group: str, info: dict) -> dict:
        msg = await conn.request("edit.undo", {"group_id": group, "undo": info})
        conn.epoch = msg["result"]["new_epoch"]
        return msg["result"]

    async def inspect():
        return {n["path"]: n for n in (await conn.invoke("scene.inspect", {"scene_path": scene}, base_epoch=None))["nodes"]}

    async def read(path):
        return await conn.invoke("script.read", {"path": path}, base_epoch=None)

    # ---- G1: every edit tool in one group --------------------------------------------
    g1_ops = [
        op("script.create", {"path": HURT, "content": HURT_TEXT}),
        op("node.add", {"parent_path": ".", "type": "Area2D", "name": "Hurtbox2"}),
        op("node.add", {"parent_path": "Hurtbox2", "type": "CollisionShape2D", "name": "Shape"}),
        op("resource.assign", {"node_path": "Hurtbox2/Shape", "property": "shape", "resource_path": BOX}),
        op("node.set_property", {"node_path": "Hurtbox2", "property": "position", "value": {"type": "Vector2", "x": 5, "y": 6}}),
        op("script.attach", {"node_path": "Hurtbox2", "script_path": HURT}),
        op("signal.connect", {"source_path": "Hurtbox2", "signal": "body_entered", "target_path": "Hurtbox2",
                              "method": "_on_body_entered"}),
        op("node.reparent", {"node_path": "Hurtbox2", "new_parent_path": "Hurtbox"}),
        op("script.edit", {"path": PROBE, "old_text": "var hp := 3\n", "new_text": "var hp := 10\n", "expected_sha256": sha(PROBE_TEXT)}),
    ]
    g1 = await step("edit.apply: every edit tool in one group", apply("grp-m2-1", "AI: M2 组 1", g1_ops), lambda r: (
        [x["tool"] for x in r["results"]] == [o["tool"] for o in g1_ops]
        and [x["result"]["diff"]["kind"] for x in r["results"]] == ["text", "node_add", "node_add", "property", "property",
                                                                       "script_attach", "signal_connect", "node_move", "text"]
        and r["undo"]["scene_actions"] == [{"scene_path": scene, "undo_label": "AI: M2 组 1"}]
        and [s["path"] for s in r["undo"]["scripts"]] == [PROBE]
        and [f["path"] for f in r["undo"]["file_ops"]] == [HURT]))
    nodes = (await step("group 1 landed in the scene", inspect(), lambda n: (
        n.get("Hurtbox/Hurtbox2", {}).get("owner_ok") and n["Hurtbox/Hurtbox2"]["script"] == HURT
        and n.get("Hurtbox/Hurtbox2/Shape", {}).get("owner_ok") and "Hurtbox2" not in n))).get("result")
    await step("script edit is in the editor buffer (unsaved), disk untouched", read(PROBE), lambda r: (
        r["from_buffer"] and "3\tvar hp := 10" in r["text"]
        and (root / "m2_test/probe.gd").read_text(encoding="utf-8") == PROBE_TEXT))

    await step("script.read serves res://project.godot (input map, autoloads)", read("res://project.godot"),
               lambda r: "[application]" in r["text"] and r["line_count"] > 3)

    # ---- M3: project.godot tools (scripts/m0_roundtrip.ps1 restores project.godot byte for byte) --------
    pg = root / "project.godot"
    pg_before = pg.read_text(encoding="utf-8")
    pg_ops = [op("input.configure", {"action": "gf_test_dash", "events": [{"type": "key", "key": "Shift"},
                                                                            {"type": "mouse_button", "button": "right"}]}),
              op("project_setting.set", {"name": "display/window/size/viewport_width", "value": {"type": "int", "value": 1280}})]
    pg_r = (await step("edit.apply: input action + project setting, saved to project.godot", apply("grp-m2-pg", "AI: M3 project.godot", pg_ops),
                       lambda r: [x["result"]["diff"]["kind"] for x in r["results"]] == ["input_action", "project_setting"]
                       and r["results"][0]["result"]["diff"]["events_after"] == ["Shift", "鼠标右键"]
                       and r["results"][0]["result"]["created"] is True
                       and r["results"][1]["result"]["new"] == {"type": "int", "value": 1280}
                       and [s["name"] for s in r["undo"]["project_settings"]] == ["input/gf_test_dash", "display/window/size/viewport_width"]
                       and "gf_test_dash" in pg.read_text(encoding="utf-8") and "viewport_width=1280" in pg.read_text(encoding="utf-8")))
    pg_undo = (pg_r.get("result") or {}).get("undo", {"scene_actions": [], "scripts": [], "file_ops": []})
    await expect_error("edit.apply: an unknown key name is refused before project.godot changes",
                       apply("grp-m2-pg-bad", "AI: bad", [op("input.configure", {"action": "gf_test_bad",
                                                                                 "events": [{"type": "key", "key": "NoSuchKey"}]})]),
                       "INVALID_ARGUMENT")

    async def pg_text():
        return pg.read_text(encoding="utf-8")
    await step("project.godot untouched by the refused group", pg_text(), lambda t: "gf_test_bad" not in t)
    await step("edit.undo: both settings restored (the action is gone, the width is back)", undo("grp-m2-pg", pg_undo),
               lambda r: [p["status"] for p in r["parts"]] == ["undone"] and "gf_test_dash" not in pg.read_text(encoding="utf-8")
               and "viewport_width=1280" not in pg.read_text(encoding="utf-8"))
    pg.write_text(pg_before, encoding="utf-8")

    # ---- exit criterion 4: save, close, reopen ---------------------------------------
    await step("save the scene", conn.invoke("debug.scene_save", {}), lambda r: r["error"] == 0)
    await step("close the scene", conn.invoke("debug.scene_close", {}), lambda r: r["error"] == 0)
    await step("reopen the scene", conn.invoke("debug.scene_open", {"scene_path": scene}, base_epoch=None),
               lambda r: r["active_scene"] == scene)
    text = (root / scene.removeprefix("res://")).read_text(encoding="utf-8")
    await step("after reopening: nodes, owners, script, shape and signal are intact", inspect(), lambda n: (
        n.get("Hurtbox/Hurtbox2", {}).get("owner_ok") and n["Hurtbox/Hurtbox2"]["script"] == HURT
        and n.get("Hurtbox/Hurtbox2/Shape", {}).get("owner_ok")
        and '[connection signal="body_entered" from="Hurtbox/Hurtbox2" to="Hurtbox/Hurtbox2" method="_on_body_entered"]' in text
        and 'path="res://m2_test/box.tres"' in text and 'path="res://m2_test/hurt.gd"' in text))
    await step("shape resource still assigned after reopening", conn.invoke("node.inspect", {
        "scene_path": scene, "node_path": "Hurtbox/Hurtbox2/Shape", "properties": ["shape"]}, base_epoch=None),
        lambda r: r["properties"]["shape"] == {"type": "Object", "class": "RectangleShape2D", "path": BOX})

    # ---- exit criterion 3: all or nothing ----------------------------------------------
    before = await inspect()
    await expect_error("edit.apply: a later operation fails -> earlier ones rolled back", apply("grp-m2-2", "AI: M2 组 2", [
        op("script.create", {"path": "res://m2_test/never.gd", "content": "extends Node\n"}),
        op("node.add", {"parent_path": ".", "type": "Node2D", "name": "Temp"}),
        op("node.set_property", {"node_path": "Missing", "property": "position", "value": {"type": "Vector2", "x": 1, "y": 1}}, True),
    ]), "INVALID_ARGUMENT")
    await step("nothing of the failed group remains", inspect(), lambda n: (
        n == before and not (root / "m2_test/never.gd").exists()))
    await expect_error("edit.apply: a stale script hash is refused before anything changes", apply("grp-m2-3", "AI: M2 组 3", [
        op("node.add", {"parent_path": ".", "type": "Node2D", "name": "Temp"}),
        op("script.edit", {"path": PROBE, "old_text": "var hp := 10\n", "new_text": "var hp := 99\n",
                           "expected_sha256": sha(PROBE_TEXT)}, True),
    ]), "EDITOR_STATE_CHANGED")
    await step("still nothing changed", inspect(), lambda n: n == before)

    # ---- edits that build on earlier ones in the same group (suggest mode produces these) ----
    buf = (await read(PROBE))["sha256"]
    await step("edit.apply: second edit of a script builds on the first; edit of a script created in the group",
               apply("grp-m2-7", "AI: M2 组 7", [
                   op("script.edit", {"path": PROBE, "old_text": "var hp := 10\n", "new_text": "var hp := 12\n", "expected_sha256": buf}),
                   op("script.edit", {"path": PROBE, "old_text": "var hp := 12\n", "new_text": "var hp := 13\n"}),
                   op("script.create", {"path": "res://m2_test/fresh.gd", "content": "extends Node\n\nvar n := 1\n"}),
                   op("script.edit", {"path": "res://m2_test/fresh.gd", "old_text": "var n := 1\n", "new_text": "var n := 2\n"}),
               ]), lambda r: [s["path"] for s in r["undo"]["scripts"]] == [PROBE, "res://m2_test/fresh.gd"])
    await step("both edits landed in the buffer", read(PROBE), lambda r: "3\tvar hp := 13" in r["text"])
    await step("the created script was edited in its buffer", read("res://m2_test/fresh.gd"),
               lambda r: r["from_buffer"] and "3\tvar n := 2" in r["text"])
    g7_undo = (await read(PROBE))["sha256"]
    await apply("grp-m2-8", "AI: M2 组 8", [   # back to "var hp := 10" for the checks below
        op("script.edit", {"path": PROBE, "old_text": "var hp := 13\n", "new_text": "var hp := 10\n", "expected_sha256": g7_undo})])

    # ---- edit.undo -------------------------------------------------------------------
    buf10 = (await read(PROBE))["sha256"]
    g4 = (await step("edit.apply: group to undo", apply("grp-m2-4", "AI: M2 组 4", [
        op("node.add", {"parent_path": ".", "type": "Node2D", "name": "Temp2"}),
        op("script.edit", {"path": PROBE, "old_text": "var hp := 10\n", "new_text": "var hp := 20\n", "expected_sha256": buf10}),
        op("script.create", {"path": "res://m2_test/tmp.gd", "content": "extends Node\n"}),
    ]))).get("result")
    if g4:
        await step("edit.undo: every part undone", undo("grp-m2-4", g4["undo"]), lambda r: (
            sorted((p["kind"], p["status"]) for p in r["parts"]) == [("file", "undone"), ("scene", "undone"), ("script", "undone")]))
        await step("after undo: node gone, buffer restored, file deleted", inspect(), lambda n: "Temp2" not in n)
        await step("buffer back to the text before the group", read(PROBE), lambda r: (
            r["sha256"] == buf10 and not (root / "m2_test/tmp.gd").exists()))
    g5 = (await step("edit.apply: group whose script is changed afterwards", apply("grp-m2-5", "AI: M2 组 5", [
        op("node.add", {"parent_path": ".", "type": "Node2D", "name": "Temp3"}),
        op("script.edit", {"path": PROBE, "old_text": "var hp := 10\n", "new_text": "var hp := 30\n", "expected_sha256": buf10}),
    ]))).get("result")
    if g5:
        later = (await read(PROBE))["sha256"]
        await step("a later change to the same script (stands in for the developer)", apply("grp-m2-6", "AI: M2 组 6", [
            op("script.edit", {"path": PROBE, "old_text": "var hp := 30\n", "new_text": "var hp := 31\n", "expected_sha256": later})]))
        u5 = await step("edit.undo: scene part undone, changed script skipped (never overwritten)", undo("grp-m2-5", g5["undo"]),
                        lambda r: {p["kind"]: p["status"] for p in r["parts"]} == {"scene": "undone", "script": "skipped"})
        await step("the later change is still there", read(PROBE), lambda r: "3\tvar hp := 31" in r["text"])
        await step("the same edit.undo resent: the earlier reply, nothing undone twice", undo("grp-m2-5", g5["undo"]),
                   lambda r: u5.get("result") is not None and r["parts"] == u5["result"]["parts"])
