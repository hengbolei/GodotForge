"""Scripted M0 round trip (no model): exercises protocol, tool execution,
EditorUndoRedoManager integration, editor_epoch conflict detection, and
scene persistence (owner) on a throwaway scene."""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path

from .. import schemas
from ..agent import runtime_tools
from ..ipc.connection import EditorConnection, ToolError

SCENE = "res://scenes/m0_roundtrip.tscn"


async def run_demo(conn: EditorConnection) -> dict:
    steps: list[dict] = []
    ok_all = True

    async def step(name: str, coro, check=None):
        nonlocal ok_all
        t0 = time.perf_counter()
        rec: dict = {"step": name}
        try:
            result = await coro
            rec["result"] = result
            rec["ok"] = bool(check(result)) if check else True
        except ToolError as e:
            rec["error"] = {"gf_code": e.gf_code, "message": e.message}
            rec["ok"] = False
        except Exception as e:   # a check that cannot even evaluate is a failed step, not a crash
            rec["error"] = {"gf_code": "CHECK_FAILED", "message": f"{type(e).__name__}: {e}"}
            rec["ok"] = False
        rec["roundtrip_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        ok_all = ok_all and rec["ok"]
        steps.append(rec)
        return rec

    async def expect_error(name: str, coro, code: str):
        nonlocal ok_all
        t0 = time.perf_counter()
        rec: dict = {"step": name, "expected_error": code}
        try:
            rec["result"] = await coro
            rec["ok"] = False
        except ToolError as e:
            rec["error"] = {"gf_code": e.gf_code, "message": e.message}
            rec["ok"] = e.gf_code == code
        rec["roundtrip_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        ok_all = ok_all and rec["ok"]
        steps.append(rec)

    def pos(r, x, y):
        p = r["properties"]["position"]
        return abs(p["x"] - x) < 1e-4 and abs(p["y"] - y) < 1e-4

    await step("editor.context", conn.invoke("editor.context", {}, base_epoch=None))
    await step("debug.scene_open", conn.invoke("debug.scene_open", {"scene_path": SCENE}, base_epoch=None),
               lambda r: r["active_scene"] == SCENE)
    await step("scene.inspect", conn.invoke("scene.inspect", {"scene_path": SCENE}),
               lambda r: r["nodes"][0]["type"] == "CharacterBody2D")
    await step("node.add Hurtbox", conn.invoke("node.add", {
        "scene_path": SCENE, "parent_path": ".", "type": "Area2D", "name": "Hurtbox"},
        undo_label="AI: 添加 Hurtbox"), lambda r: r["node_path"] == "Hurtbox")
    await step("node.set_property position=(16,0)", conn.invoke("node.set_property", {
        "scene_path": SCENE, "node_path": "Hurtbox", "property": "position",
        "value": {"type": "Vector2", "x": 16, "y": 0}}, undo_label="AI: 移动 Hurtbox"))
    await step("node.inspect expect (16,0)", conn.invoke("node.inspect", {
        "scene_path": SCENE, "node_path": "Hurtbox", "properties": ["position"]}), lambda r: pos(r, 16, 0))
    await step("debug.undo (set_property)", conn.invoke("debug.undo", {}), lambda r: r["undone"] is True)
    await step("node.inspect expect (0,0) after undo", conn.invoke("node.inspect", {
        "scene_path": SCENE, "node_path": "Hurtbox", "properties": ["position"]}), lambda r: pos(r, 0, 0))

    stale = (conn.epoch or 0) - 1
    await expect_error("stale base_epoch rejected", conn.invoke("node.set_property", {
        "scene_path": SCENE, "node_path": "Hurtbox", "property": "position",
        "value": {"type": "Vector2", "x": 99, "y": 99}}, base_epoch=stale, negative_test=True), "EDITOR_STATE_CHANGED")
    await expect_error("invalid type rejected", conn.invoke("node.add", {
        "scene_path": SCENE, "parent_path": ".", "type": "NotARealClass", "name": "X"}, negative_test=True), "INVALID_ARGUMENT")
    await expect_error("wrong value type rejected", conn.invoke("node.set_property", {
        "scene_path": SCENE, "node_path": "Hurtbox", "property": "position",
        "value": {"type": "bool", "value": True}}, negative_test=True), "INVALID_ARGUMENT")

    await step("node.set_property position=(12,4)", conn.invoke("node.set_property", {
        "scene_path": SCENE, "node_path": "Hurtbox", "property": "position",
        "value": {"type": "Vector2", "x": 12, "y": 4}}, undo_label="AI: 移动 Hurtbox"))
    # ---- M2 idempotency: the editor answers a resent request_id from memory ----------
    dup_args = {"scene_path": SCENE, "node_path": "Hurtbox", "property": "position", "value": {"type": "Vector2", "x": 12, "y": 4}}
    before = conn.epoch
    first = await step("set_property with a fixed request_id", conn.invoke(
        "node.set_property", dup_args, request_id="req-m2-dedupe-1", undo_label="AI: 移动 Hurtbox"))
    applied_epoch = conn.epoch
    await step("same request_id again: earlier outcome, not applied twice", conn.invoke(
        "node.set_property", dup_args, request_id="req-m2-dedupe-1", base_epoch=before),
        lambda r: first.get("result") is not None and r == first["result"] and conn.epoch == applied_epoch)
    await step("editor epoch did not move on the resend", conn.invoke("editor.context", {}, base_epoch=None),
               lambda r: r["epoch"] == applied_epoch)
    await expect_error("same request_id with different arguments rejected", conn.invoke(
        "node.set_property", {**dup_args, "value": {"type": "Vector2", "x": 1, "y": 1}}, request_id="req-m2-dedupe-1"),
        "INVALID_ARGUMENT")

    await step("debug.scene_save", conn.invoke("debug.scene_save", {}), lambda r: r["error"] == 0)

    # ---- M2 step 3: change groups in the real editor ------------------------------------
    from . import demo_m2
    demo_m2.prepare(Path(conn.hello.get("project", {}).get("root", ".")))
    await demo_m2.run_checks(conn, SCENE, step, expect_error)

    # ---- M1 read-only tools, against the real editor --------------------------------
    await step("editor.context has M1 fields", conn.invoke("editor.context", {}, base_epoch=None),
               lambda r: "current_script" in r and isinstance(r.get("recent_errors"), list))
    await step("script.read plugin.cfg", conn.invoke("script.read", {"path": "res://addons/godotforge/plugin.cfg"}, base_epoch=None),
               lambda r: r["line_count"] > 0 and r["text"].startswith("1\t") and len(r["sha256"]) == 64 and not r["from_buffer"])
    await step("script.read line range", conn.invoke("script.read", {"path": "res://addons/godotforge/plugin.cfg",
                                                                     "from_line": 3, "to_line": 4}, base_epoch=None),
               lambda r: r["from_line"] == 3 and r["to_line"] == 4 and r["text"].startswith("3\t"))
    # Defence in depth: the GDScript side rejects these even though the Runtime's schema check would too.
    await expect_error("script.read outside project rejected by editor",
                       conn.invoke("script.read", {"path": "res://../secret.gd"}, base_epoch=None, negative_test=True), "PATH_OUTSIDE_PROJECT")
    await expect_error("script.read binary extension rejected by editor",
                       conn.invoke("script.read", {"path": "res://icon.png"}, base_epoch=None, negative_test=True), "INVALID_ARGUMENT")
    # Saving a scene in headless mode always logs one renderer error (M0 finding) - a real error to capture.
    await step("errors.read captures the engine error from the headless save",
               conn.invoke("errors.read", {"limit": 10}, base_epoch=None),
               lambda r: any("is null" in e["message"] for e in r["errors"]) and all("script_backtrace" in e for e in r["errors"]))

    # Verify persistence on disk (owner set correctly => node is serialized).
    root = Path(conn.hello.get("project", {}).get("root", "."))
    text = (root / "scenes" / "m0_roundtrip.tscn").read_text(encoding="utf-8")

    # ---- M1 IndexScanner (Rust EditorHost) ------------------------------------------
    index = conn.store.index if conn.store is not None else None
    disk_sha = hashlib.sha256((root / "scenes" / "m0_roundtrip.tscn").read_bytes()).hexdigest()

    async def wait_for(pred, timeout=15.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return True
            await asyncio.sleep(0.1)
        return False

    t0 = time.perf_counter()
    ok = index is not None and await wait_for(lambda: index.scans_completed["full"] >= 1)
    steps.append({"step": "index: full scan received from the editor", "ok": ok,
                  "files": index.count() if index else 0, "scanner_stats": index.last_stats if index else None,
                  "wait_ms": round((time.perf_counter() - t0) * 1000, 1)})
    ok_all = ok_all and ok
    ok = index is not None and await wait_for(
        lambda: (e := index.entry(SCENE)) is not None and e["sha256"] == disk_sha and e["generation"] == "incremental")
    steps.append({"step": "index: saved scene re-hashed by an incremental scan", "ok": ok,
                  "entry": index.entry(SCENE) if index else None, "disk_sha256": disk_sha})
    ok_all = ok_all and ok
    if index is not None:
        refs = await runtime_tools.run("project.index", conn, {"references": "res://addons/godotforge/ipc_client.gd"})
        cfg_refs = await runtime_tools.run("project.index", conn, {"references": "res://addons/godotforge/plugin.cfg"})
        gds = await runtime_tools.run("project.index", conn, {"path_prefix": "res://addons/godotforge/", "extension": "gd", "limit": 3})
        ok = (not schemas.tool_result_errors("project.index", refs)
              and [f["path"] for f in refs["files"]] == ["res://addons/godotforge/plugin.gd"]
              and "res://project.godot" in [f["path"] for f in cfg_refs["files"]]
              and gds["truncated"] and len(gds["files"]) == 3 and index.stored_revision() == index.revision()
              and index.consistent()   # the Rust scanner and the Runtime compute the same revision
              and not any(f["path"].endswith((".import", ".uid")) or "/.godot/" in f["path"] for f in gds["files"]))
        steps.append({"step": "index: project.index finds references and filters", "ok": ok,
                      "references_ipc_client": refs["files"], "references_plugin_cfg": [f["path"] for f in cfg_refs["files"]],
                      "gd_total": gds["total"], "revision": refs["revision"]})
        ok_all = ok_all and ok
    disk_ok = '[node name="Hurtbox" type="Area2D" parent="."' in text and "Vector2(12, 4)" in text
    steps.append({"step": "scene file contains Hurtbox at (12,4)", "ok": disk_ok, "file_excerpt": text[-300:]})
    ok_all = ok_all and disk_ok

    tool_ms = [s["roundtrip_ms"] for s in steps if "roundtrip_ms" in s]
    return {
        "ok": ok_all,
        "godot_version": conn.hello.get("godot_version"),
        "steps": steps,
        "latency_ms": {"min": min(tool_ms), "max": max(tool_ms), "avg": round(sum(tool_ms) / len(tool_ms), 2)},
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
