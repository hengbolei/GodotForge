"""M4 step 6: track selection and batch transactions in sessions - real Runtime + Fake model + Mock Editor on a
real project folder. A large change group becomes a transaction (txn.proposed), the developer approves the
version shown (txn.approve with its hash) or discards it, and the session goes on from the outcome.
Every message is checked against schemas/v2 by the harness."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from test_execute import UI, ended, note, start, tool_results
from test_sessions import env, run  # noqa: F401  (env is a fixture)
from test_suggest import ask, proposed

from godotforge_runtime.agent.suggest import choose_track
from godotforge_runtime.txn import TransactionService

SCENES = {"res://scenes/enemy.tscn": "Enemy", "res://scenes/boss.tscn": "Boss", "res://scenes/coin.tscn": "Coin"}


def scene_text(name: str) -> str:
    return f'[gd_scene format=3 uid="uid://{name.lower()}1"]\n\n[node name="{name}" type="Node2D"]\n'


def add(scene, name="Hitbox"):
    return {"name": "node.add", "arguments": {"scene_path": scene, "parent_path": ".", "type": "Area2D", "name": name}}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    for path, name in SCENES.items():
        f = root / path[len("res://"):]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(scene_text(name), encoding="utf-8")
    return root


def on_disk(root: Path) -> dict[str, str]:
    return {p: (root / p[len("res://"):]).read_text(encoding="utf-8") for p in SCENES}


def setup(ed):
    for path, name in SCENES.items():
        ed.other_scenes[path] = {".": {"name": name, "type": "Node2D", "props": {}}}


def proposals(ed, method):
    return [p for m, p in ed.notes if m == method]


THREE = [{"tool_calls": [add(s) for s in SCENES]}, {"text": "三个场景都加了 Hitbox。"}]


# ---- track selection -----------------------------------------------------------------------------
def _item(tool, targets, **a):
    return {"tool": tool, "targets": targets, "arguments": a}


def test_choose_track():
    scene = lambda s: _item("node.add", [s])                                    # noqa: E731
    assert choose_track([scene("res://a.tscn"), scene("res://b.tscn")]) == "editor"
    assert choose_track([scene("res://a.tscn"), scene("res://b.tscn"), scene("res://c.tscn")]) == "batch"
    six = [_item("script.edit", [f"res://s{i}.gd"], path=f"res://s{i}.gd") for i in range(6)]
    assert choose_track(six) == "batch" and choose_track(six[:5]) == "editor"
    big = [scene("res://a.tscn"), scene("res://b.tscn"), scene("res://c.tscn")]
    assert choose_track(big + [_item("input.configure", ["res://project.godot"])]) == "editor", "project.godot stays in the editor"
    assert choose_track(big[:2] + [scene("res://c.scn")]) == "editor", "binary scenes stay in the editor"
    attach = [_item("script.create", ["res://n.gd"], path="res://n.gd"), _item("script.attach", ["res://a.tscn"], script_path="res://n.gd")]
    assert choose_track(big + attach) == "editor", "a script created in the group cannot be attached before the commit"


# ---- suggest mode --------------------------------------------------------------------------------
def test_large_group_becomes_a_transaction_and_commits_on_approval(env, project):
    before = on_disk(project)

    async def body(ed, fake):
        setup(ed)
        sid, state = await ask(ed, "给敌人、Boss 和金币都加碰撞区")
        assert state == "waiting"
        assert proposed(ed) == [], "no step.proposed card: it is a transaction"
        [txn] = proposals(ed, "txn.proposed")
        assert sorted(f["path"] for f in txn["files"]) == sorted(SCENES) and {f["op"] for f in txn["files"]} == {"modify"}
        assert all(f["diff"]["added"] >= 1 for f in txn["files"])
        assert on_disk(project) == before, "nothing is written before the approval"
        assert [m for m, _ in ed.batch_requests] == ["candidate.scene"] * 3
        assert ed.groups_received == [], "nothing goes through the editor's Undo track"

        r = await ed.request("txn.approve", {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI,
                                             "candidate_sha256": txn["candidate_sha256"]})
        assert r["result"]["state"] == "COMMITTED"
        after = on_disk(project)
        assert all('[node name="Hitbox" type="Area2D" parent="."]' in after[p] for p in SCENES)
        assert all(after[p].startswith(before[p]) for p in SCENES), "the scene text, uid line included, is kept"
        assert [m for m, _ in ed.batch_requests][3:] == ["fs.status", "fs.refresh"]
        st = await note(ed, "step.state")
        assert st["state"] == "APPLIED" and {i["status"] for i in st["items"]} == {"applied"}
        states = [p["state"] for m, p in ed.notes if m == "txn.state"]
        assert states[:1] == ["PREVIEWED"] and states[-1] == "COMMITTED"

        again = await ed.request("txn.approve", {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI,
                                                 "candidate_sha256": txn["candidate_sha256"]})
        assert again["result"]["state"] == "COMMITTED", "a repeated approval answers with the outcome"
        assert [m for m, _ in ed.batch_requests].count("fs.refresh") == 1

        ed.events.clear()
        await ask(ed, "好了吗？", sid)
        notes = " ".join(m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "user")
        assert "批量事务" in notes and "已提交" in notes, "the model learns the outcome"

    run(env, THREE + [{"text": "好了。"}], body, project_root=str(project).replace("\\", "/"))


def test_unsaved_scene_blocks_until_saved(env, project):
    async def body(ed, fake):
        setup(ed)
        sid, _ = await ask(ed, "加碰撞区")
        [txn] = proposals(ed, "txn.proposed")
        ed.unsaved.add("res://scenes/boss.tscn")
        params = {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI, "candidate_sha256": txn["candidate_sha256"]}
        r = await ed.request("txn.approve", params)
        assert r["error"]["data"]["gf_code"] == "EDITOR_STATE_CHANGED" and "boss.tscn" in r["error"]["message"]
        assert "Hitbox" not in on_disk(project)["res://scenes/boss.tscn"]
        assert not [p for m, p in ed.notes if m == "step.state"], "the group is still waiting"
        ed.unsaved.clear()
        assert (await ed.request("txn.approve", params))["result"]["state"] == "COMMITTED"

    run(env, THREE, body, project_root=str(project).replace("\\", "/"))


def test_discard_and_wrong_approvals_change_nothing(env, project):
    before = on_disk(project)

    async def body(ed, fake):
        setup(ed)
        sid, _ = await ask(ed, "加碰撞区")
        [txn] = proposals(ed, "txn.proposed")
        base = {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI}
        r = await ed.request("txn.approve", {**base, "candidate_sha256": "0" * 64})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "approval is bound to the version shown"
        r = await ed.request("txn.approve", {**base, "session_id": "sess-other", "candidate_sha256": txn["candidate_sha256"]})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", "only the session's own transaction"
        r = await ed.request("step.apply", {"session_id": sid, "step_id": (await note(ed, "txn.proposed")).get("step_id", "step-x"), "origin": UI})
        assert "error" in r
        assert (await ed.request("txn.discard", base))["result"]["state"] == "DISCARDED"
        assert (await note(ed, "step.state"))["state"] == "REJECTED"
        r = await ed.request("txn.approve", {**base, "candidate_sha256": txn["candidate_sha256"]})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, THREE, body, project_root=str(project).replace("\\", "/"))
    assert on_disk(project) == before


def test_small_group_stays_in_the_editor(env, project):
    script = [{"tool_calls": [add("res://scenes/enemy.tscn"), add("res://scenes/boss.tscn")]}, {"text": "好。"}]

    async def body(ed, fake):
        setup(ed)
        await ask(ed, "加碰撞区")
        assert len(proposed(ed)) == 1 and proposals(ed, "txn.proposed") == []

    run(env, script, body, project_root=str(project).replace("\\", "/"))


def test_candidate_failure_falls_back_to_the_editor_track(env, project):
    """The editor cannot build a candidate (here: an operation the candidate does not support): the group is
    reviewed and applied in the editor as before, never lost."""
    script = [{"tool_calls": [add(s) for s in SCENES] + [{"name": "node.reparent", "arguments": {
        "scene_path": "res://scenes/coin.tscn", "node_path": "Hitbox", "new_parent_path": "."}}]}, {"text": "好。"}]

    async def body(ed, fake):
        setup(ed)
        await ask(ed, "加碰撞区")
        assert proposals(ed, "txn.proposed") == [] and len(proposed(ed)) == 1

    run(env, script, body, project_root=str(project).replace("\\", "/"))


# ---- execute mode --------------------------------------------------------------------------------
def test_execute_mode_batch_step_waits_even_at_auto(env, project):
    plan = {"tool_calls": [{"name": "plan.propose", "arguments": {"summary": "加碰撞区", "steps": [
        {"title": "三个场景加 Hitbox", "files": list(SCENES)}], "acceptance": ["都有 Hitbox"]}}]}
    script = [plan, {"tool_calls": [add(s) for s in SCENES]}, {"text": "完成。"}]

    async def body(ed, fake):
        setup(ed)
        await ed.request("policy.update", {"origin": UI, "autonomy": {"scope": "project", "levels": {"scene_edit": "auto"}}})
        sid = await start(ed, "给三个场景加碰撞区")
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        txn = await note(ed, "txn.proposed")
        assert txn["plan_id"] == p["plan_id"] and txn["plan_step"] == 1
        await asyncio.sleep(0.3)
        assert "Hitbox" not in on_disk(project)["res://scenes/enemy.tscn"], "auto does not approve a transaction"
        r = await ed.request("txn.approve", {"session_id": sid, "txn_id": txn["txn_id"], "origin": UI,
                                             "candidate_sha256": txn["candidate_sha256"]})
        assert r["result"]["state"] == "COMMITTED"
        assert await ended(ed, sid) == "completed"
        results = tool_results(fake, 2)[-3:]                    # the three node.add calls (before them: the plan)
        assert all(x.get("applied") is True for x in results), results
        final = await note(ed, "plan.state", lambda s: s["state"] == "COMPLETED")
        assert final["steps"][0]["status"] == "done"

    run(env, script, body, project_root=str(project).replace("\\", "/"))


# ---- recovery when the editor connects ------------------------------------------------------------
def test_interrupted_commit_is_recovered_when_the_editor_connects(env, project):
    """A transaction whose commit was interrupted (journal left on disk) is rolled back as soon as an editor
    connects, before any session runs."""
    from godotforge_runtime.config import project_dir
    from godotforge_runtime.txn import SimulatedCrash
    root = str(project).replace("\\", "/")
    before = on_disk(project)

    def crash(point, path=None):
        if point == "after_replace" and path == "res://scenes/coin.tscn":
            raise SimulatedCrash()

    svc = TransactionService(root, project_dir(root), fault=crash)

    async def interrupted():
        p = await svc.prepare("s0", "x", {s: b"changed\n" for s in SCENES})
        with pytest.raises(SimulatedCrash):
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        return p

    p = asyncio.run(interrupted())
    assert on_disk(project) != before

    async def body(ed, fake):
        await note(ed, "txn.state", lambda s: s["txn_id"] == p["txn_id"] and s["state"] == "ROLLED_BACK")
        assert on_disk(project) == before

    run(env, [], body, project_root=root)
