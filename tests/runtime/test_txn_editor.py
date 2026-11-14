"""M4 step 5: the Runtime side of the editor's part in batch transactions - fs.status / fs.refresh for the
commit, candidate.scene for scene changes in the candidate workspace. Every message is checked against
schemas/v2 in both directions."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

import test_sessions  # noqa: F401  (puts the Runtime on sys.path)

from godotforge_runtime import schemas
from godotforge_runtime.txn import MAX_SCENE_TEXT, EditorFs, TransactionService, TxnError, candidate_scene

SCENE = '[gd_scene format=3 uid="uid://abc123"]\n\n[node name="HUD" type="Control"]\n'


class Link:
    """A stand-in for the editor connection: answers like batch.gd, checks both directions."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.unsaved: set[str] = set()
        self.fail: dict | None = None

    async def request(self, method, params, timeout=15.0):
        spec = schemas.registry()["methods"][method]
        assert spec["direction"] == "runtime_to_editor" and not spec["control_plane"]
        assert not schemas.errors(spec["params"], params), (method, schemas.errors(spec["params"], params))
        self.sent.append((method, params))
        if self.fail is not None:
            return {"error": self.fail}
        if method == "fs.status":
            r = {"files": [{"path": p, "open": p in self.unsaved, "unsaved": p in self.unsaved} for p in params["paths"]]}
        elif method == "fs.refresh":
            r = {"refreshed": len(params["paths"]), "reloaded_scenes": [p for p in params["paths"] if p.endswith(".tscn")], "skipped": []}
        else:
            text = (params["content"] or '[gd_scene format=3]\n\n[node name="Root" type="Node"]\n')
            for op in params["operations"]:
                if op["tool"] == "node.add":
                    a = op["arguments"]
                    text += f'\n[node name="{a["name"]}" type="{a["type"]}" parent="{a["parent_path"]}"]\n'
            r = {"content": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                 "results": [{"tool": o["tool"], "result": {}} for o in params["operations"]]}
        assert not schemas.errors(spec["result"], r)
        return {"result": r}


def run(c):
    return asyncio.run(c)


def test_candidate_scene_returns_the_new_text():
    link = Link()
    data, results = run(candidate_scene(link, "res://ui/hud.tscn", SCENE.encode(), [
        {"tool": "node.add", "arguments": {"parent_path": ".", "type": "Label", "name": "Score"}}]))
    assert b'[node name="Score" type="Label" parent="."]' in data and data.startswith(SCENE.encode())
    assert [m for m, _ in link.sent] == ["candidate.scene"] and len(results) == 1


def test_candidate_scene_refuses_what_it_cannot_carry():
    link = Link()
    with pytest.raises(TxnError) as e:
        run(candidate_scene(link, "res://ui/hud.scn", b"\x00binary", [{"tool": "node.add", "arguments": {}}]))
    assert e.value.code == "UNSUPPORTED_OPERATION"
    with pytest.raises(TxnError) as e:
        run(candidate_scene(link, "res://ui/hud.tscn", b"x" * (MAX_SCENE_TEXT + 1), [{"tool": "node.add", "arguments": {}}]))
    assert e.value.code == "UNSUPPORTED_OPERATION"
    with pytest.raises(TxnError) as e:
        run(candidate_scene(link, "res://ui/hud.tscn", b"\xff\xfe", [{"tool": "node.add", "arguments": {}}]))
    assert e.value.code == "INVALID_ARGUMENT"
    assert link.sent == [], "nothing too big or binary is sent to the editor"


def test_candidate_scene_passes_on_the_editors_error_with_the_operation():
    link = Link()
    link.fail = {"code": -32000, "message": "节点不存在：Missing",
                 "data": {"gf_code": "INVALID_ARGUMENT", "retryable": False, "details": {"operation_index": 1}}}
    with pytest.raises(TxnError) as e:
        run(candidate_scene(link, "res://ui/hud.tscn", SCENE.encode(), [{"tool": "node.add", "arguments": {}}] * 2))
    assert e.value.code == "INVALID_ARGUMENT" and e.value.details == {"operation_index": 1} and "Missing" in e.value.message


def test_commit_asks_the_editor_then_refreshes(tmp_path):
    root = tmp_path / "p"
    (root / "ui").mkdir(parents=True)
    (root / "ui/hud.tscn").write_text(SCENE, encoding="utf-8")
    link = Link()
    svc = TransactionService(str(root), tmp_path / "data", editor=EditorFs(link))

    async def main():
        new, _ = await candidate_scene(link, "res://ui/hud.tscn", (root / "ui/hud.tscn").read_bytes(), [
            {"tool": "node.add", "arguments": {"parent_path": ".", "type": "Label", "name": "Score"}}])
        p = await svc.prepare("s1", "HUD", {"res://ui/hud.tscn": new})
        link.unsaved.add("res://ui/hud.tscn")
        with pytest.raises(TxnError) as e:
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert e.value.code == "EDITOR_STATE_CHANGED"
        link.unsaved.clear()
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    assert run(main())["state"] == "COMMITTED"
    assert [m for m, _ in link.sent] == ["candidate.scene", "fs.status", "fs.status", "fs.refresh"]
    assert b"Score" in (root / "ui/hud.tscn").read_bytes()


def test_editor_errors_block_the_commit(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.gd").write_text("extends Node\n", encoding="utf-8")
    link = Link()
    svc = TransactionService(str(root), tmp_path / "data", editor=EditorFs(link))

    async def main():
        p = await svc.prepare("s1", "x", {"res://a.gd": b"extends Node2D\n"})
        link.fail = {"code": -32000, "message": "busy", "data": {"gf_code": "EDITOR_BUSY", "retryable": True}}
        with pytest.raises(TxnError) as e:
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        return e.value.code

    assert run(main()) == "EDITOR_DISCONNECTED"
    assert (root / "a.gd").read_text(encoding="utf-8") == "extends Node\n"
