"""M4 step 4 (A4-1): TransactionService - candidate workspace, snapshot, journal, atomic replace, rollback,
recovery after a crash, and the developer's decision. Fault injection before / after every file
replacement; real locked files on Windows. Covers R-01 to R-06 and R-12 at the service level (R-07 and
R-08: invalid input and paths are refused with the project unchanged)."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
from pathlib import Path

import pytest

import test_sessions  # noqa: F401  (puts the Runtime on sys.path)

from godotforge_runtime import schemas
from godotforge_runtime.blobs import BlobStore
from godotforge_runtime.txn import SimulatedCrash, TransactionService, TxnError

ORIGINAL = {
    "scenes/hud.tscn": b'[gd_scene format=3]\n\n[node name="HUD" type="Control"]\n',
    "scripts/hud.gd": b"extends Control\n\nvar score := 0\n",
    "scripts/player.gd": b"extends CharacterBody2D\n\nvar speed := 200\n",
}
NEW = {
    "res://scenes/hud.tscn": b'[gd_scene format=3]\n\n[node name="HUD" type="Control"]\n\n[node name="Score" type="Label" parent="."]\n',
    "res://scripts/hud.gd": b"extends Control\n\nvar score := 0\n\nfunc add(n: int) -> void:\n\tscore += n\n",
    "res://scripts/player.gd": b"extends CharacterBody2D\n\nvar speed := 300\n",
    "res://ui/coin_counter.gd": b"extends Label\n",            # created; ui/ does not exist yet
}
ORDER = sorted(NEW)          # files are committed in path order


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Faults:
    """fault(point, path): raise the configured error the n-th time a point is reached for a path."""

    def __init__(self):
        self.plan: dict[tuple[str, str | None], BaseException] = {}
        self.hooks: dict[tuple[str, str | None], object] = {}
        self.seen: list[tuple[str, str | None]] = []

    def __call__(self, point, path=None):
        self.seen.append((point, path))
        hook = self.hooks.pop((point, path), None)
        if hook is not None:
            hook()
        err = self.plan.pop((point, path), None)
        if err is not None:
            raise err


class FakeEditor:
    def __init__(self):
        self.unsaved: set[str] = set()
        self.refreshed: list[list[str]] = []
        self.down = False

    async def status(self, paths):
        if self.down:
            raise ConnectionError("editor disconnected")
        r = {"files": [{"path": p, "open": p in self.unsaved, "unsaved": p in self.unsaved} for p in paths]}
        assert not schemas.errors("methods/fs.status.result.json", r)
        return r

    async def refresh(self, paths):
        assert not schemas.errors("methods/fs.refresh.params.json", {"paths": paths, "reload_scenes": True})
        self.refreshed.append(list(paths))
        return {"refreshed": len(paths), "reloaded_scenes": [p for p in paths if p.endswith(".tscn")], "skipped": []}


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "project"
    for rel, data in ORIGINAL.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    (root / "project.godot").write_bytes(b"config_version=5\n")
    data = tmp_path / "data"
    notes = []
    faults, editor = Faults(), FakeEditor()

    async def notify(method, params):
        problems = schemas.errors(schemas.registry()["methods"][method]["params"], params)
        assert not problems, (method, problems)
        notes.append((method, params))

    def make(**kw):
        return TransactionService(str(root), data, editor=kw.get("editor", editor), notify=notify,
                                  blobs=BlobStore(tmp_path / "blobs"), fault=kw.get("fault", faults))

    return {"root": root, "data": data, "notes": notes, "faults": faults, "editor": editor, "make": make}


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)).replace(os.sep, "/"): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def run(coro):
    return asyncio.run(coro)


async def _prepared(svc):
    return await svc.prepare("s1", "HUD 计分", dict(NEW))


# ---- the normal path ----------------------------------------------------------------------------------
def test_prepare_preview_approve_commit(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)

    async def main():
        p = await _prepared(svc)
        assert snapshot(root) == before, "preparing changes nothing in the project"
        assert [f["op"] for f in p["files"]] == ["modify", "modify", "modify", "create"]
        assert p["files"][3]["before_sha256"] is None and p["files"][0]["diff"]["added"] == 2
        cand = world["data"] / "txn" / p["txn_id"] / "candidate"
        assert (cand / "scripts/hud.gd").read_bytes() == NEW["res://scripts/hud.gd"]
        assert not (cand / "project.godot").exists(), "only the files involved are copied"
        r = await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert r["state"] == "COMMITTED"
        return p

    p = run(main())
    after = snapshot(root)
    for path, data in NEW.items():
        assert after[path[len("res://"):]] == data
    assert after["project.godot"] == b"config_version=5\n"
    states = [x["state"] for m, x in world["notes"] if m == "txn.state"]
    assert states == ["PREVIEWED", "APPROVED", "SNAPSHOTTED", "APPLYING", "VERIFYING", "COMMITTED"]
    assert [m for m, _ in world["notes"]][1] == "txn.proposed"
    assert world["editor"].refreshed == [ORDER]
    assert not (world["data"] / "txn" / p["txn_id"] / "journal.json").exists()
    assert not list(root.rglob("*.gf_txn.tmp")), "no temporary file left behind"


def test_discard_changes_nothing(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)

    async def main():
        p = await _prepared(svc)
        assert (await svc.discard(p["txn_id"]))["state"] == "DISCARDED"
        assert (await svc.discard(p["txn_id"]))["state"] == "DISCARDED"       # the same decision again
        with pytest.raises(TxnError) as e:
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert e.value.code == "INVALID_ARGUMENT"

    run(main())
    assert snapshot(root) == before


# ---- R-01: the developer changed a file after it was prepared ---------------------------------------
def test_r01_developer_change_before_commit_wins(world):
    svc, root = world["make"](), world["root"]

    async def main():
        p = await _prepared(svc)
        (root / "scripts/hud.gd").write_bytes(b"# mine\n")
        r = await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert r["state"] == "CONFLICTED" and "scripts/hud.gd" in r["message"]

    run(main())
    assert (root / "scripts/hud.gd").read_bytes() == b"# mine\n"
    assert (root / "scripts/player.gd").read_bytes() == ORIGINAL["scripts/player.gd"], "nothing else was written"
    assert not (root / "ui").exists()


def test_r01_developer_change_during_the_commit_wins(world):
    """The developer saves player.gd while hud.gd is being replaced: stop, roll back, keep their edit."""
    svc, root, f = world["make"](), world["root"], world["faults"]
    f.hooks[("after_replace", "res://scripts/hud.gd")] = lambda: (root / "scripts/player.gd").write_bytes(b"# mine\n")

    async def main():
        p = await _prepared(svc)
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    r = run(main())
    assert r["state"] == "CONFLICTED"
    assert (root / "scripts/player.gd").read_bytes() == b"# mine\n"
    assert (root / "scripts/hud.gd").read_bytes() == ORIGINAL["scripts/hud.gd"]
    assert (root / "scenes/hud.tscn").read_bytes() == ORIGINAL["scenes/hud.tscn"]


def test_candidate_changed_after_preview_is_not_committed(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)

    async def main():
        p = await _prepared(svc)
        (world["data"] / "txn" / p["txn_id"] / "candidate/scripts/hud.gd").write_bytes(b"# tampered\n")
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    assert run(main())["state"] == "CONFLICTED"
    assert snapshot(root) == before


# ---- R-02: unsaved changes in the editor block the commit -----------------------------------------
def test_r02_unsaved_in_editor_blocks_until_saved(world):
    svc, root, ed = world["make"](), world["root"], world["editor"]
    before = snapshot(root)
    ed.unsaved.add("res://scenes/hud.tscn")

    async def main():
        p = await _prepared(svc)
        with pytest.raises(TxnError) as e:
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert e.value.code == "EDITOR_STATE_CHANGED" and "hud.tscn" in e.value.message
        assert svc.load(p["txn_id"])["state"] == "PREVIEWED"
        assert snapshot(root) == before
        ed.unsaved.clear()                              # the developer saves
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    assert run(main())["state"] == "COMMITTED"


def test_r02_editor_unreachable_blocks(world):
    svc, root, ed = world["make"](), world["root"], world["editor"]
    before = snapshot(root)
    ed.down = True

    async def main():
        p = await _prepared(svc)
        with pytest.raises(TxnError) as e:
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        assert e.value.code == "EDITOR_DISCONNECTED"

    run(main())
    assert snapshot(root) == before


# ---- R-03: repeated requests are not applied twice --------------------------------------------------
def test_r03_repeated_and_concurrent_approvals_commit_once(world):
    svc, f = world["make"](), world["faults"]

    async def main():
        p = await _prepared(svc)
        a, b = await asyncio.gather(svc.approve(p["txn_id"], p["candidate_sha256"]),
                                    svc.approve(p["txn_id"], p["candidate_sha256"]))
        c = await svc.approve(p["txn_id"], p["candidate_sha256"])
        return a, b, c

    a, b, c = run(main())
    assert a["state"] == b["state"] == c["state"] == "COMMITTED"
    assert sum(1 for point, _ in f.seen if point == "before_replace") == len(NEW), "each file replaced once"
    assert world["editor"].refreshed == [ORDER]


# ---- R-04: a failure before / after any file replacement -------------------------------------------
@pytest.mark.parametrize("point", ["before_replace", "after_replace"])
@pytest.mark.parametrize("index", range(len(ORDER)))
def test_r04_io_failure_at_every_file_rolls_back(world, point, index):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)
    world["faults"].plan[(point, ORDER[index])] = OSError(errno.EIO, "injected")

    async def main():
        p = await _prepared(svc)
        return await svc.approve(p["txn_id"], p["candidate_sha256"]), p

    r, p = run(main())
    assert r["state"] == "ROLLED_BACK" and r["error"] == "IO_ERROR"
    assert snapshot(root) == before, "every replaced file is back; the created file and folder are gone"
    assert svc.blocking() == []


@pytest.mark.parametrize("point", ["before_replace", "after_replace"])
@pytest.mark.parametrize("index", range(len(ORDER)))
def test_r04_crash_at_every_file_is_recovered_at_start(world, point, index):
    """The Runtime dies in the middle of the commit; the next start finds the journal and rolls back."""
    root = world["root"]
    before = snapshot(root)
    world["faults"].plan[(point, ORDER[index])] = SimulatedCrash()
    svc = world["make"]()

    async def crash():
        p = await _prepared(svc)
        with pytest.raises(SimulatedCrash):
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        return p

    p = run(crash())
    restarted = world["make"](fault=Faults())
    assert restarted.blocking() == [p["txn_id"]]

    async def again():
        other = await restarted.prepare("s1", "别的修改", {"res://scripts/player.gd": b"# other\n"})
        return other

    other = run(again())
    with pytest.raises(TxnError) as e:          # no new commit before recovery
        run(restarted.approve(other["txn_id"], other["candidate_sha256"]))
    assert e.value.code == "RECOVERY_REQUIRED"
    [out] = run(restarted.recover())
    assert out["state"] == "ROLLED_BACK"
    assert snapshot(root) == before
    assert restarted.blocking() == []
    # prepared while the interrupted version was on disk: its "before" no longer matches - refused (R-01)
    expected = "CONFLICTED" if index >= 2 and "res://scripts/player.gd" in ORDER[:index + (point == "after_replace")] else "COMMITTED"
    assert run(restarted.approve(other["txn_id"], other["candidate_sha256"]))["state"] == expected
    fresh = run(restarted.prepare("s1", "恢复之后", {"res://scripts/player.gd": b"# other\n"}))
    assert run(restarted.approve(fresh["txn_id"], fresh["candidate_sha256"]))["state"] == "COMMITTED"


@pytest.mark.parametrize("point", ["snapshot", "journal", "verify"])
def test_r04_crash_at_other_points(world, point):
    root = world["root"]
    before = snapshot(root)
    world["faults"].plan[(point, "res://scenes/hud.tscn" if point == "snapshot" else None)] = SimulatedCrash()
    svc = world["make"]()

    async def crash():
        p = await _prepared(svc)
        with pytest.raises(SimulatedCrash):
            await svc.approve(p["txn_id"], p["candidate_sha256"])

    run(crash())
    run(world["make"](fault=Faults()).recover())
    assert snapshot(root) == before


# ---- R-05 / R-06: recovery when files changed after the transaction wrote them --------------------
def _crash_after(world, path):
    world["faults"].plan[("after_replace", path)] = SimulatedCrash()
    svc = world["make"]()

    async def crash():
        p = await _prepared(svc)
        with pytest.raises(SimulatedCrash):
            await svc.approve(p["txn_id"], p["candidate_sha256"])
        return p

    return run(crash())


def test_r05_later_edit_stops_automatic_recovery_and_keeps_both(world):
    root = world["root"]
    p = _crash_after(world, "res://scripts/hud.gd")       # hud.tscn and hud.gd written, then the crash
    (root / "scripts/hud.gd").write_bytes(b"# edited after the crash\n")
    svc = world["make"](fault=Faults())
    [out] = run(svc.recover())
    assert out["state"] == "RECOVERY_REQUIRED"
    txn = svc.load(p["txn_id"])
    assert [r["path"] for r in txn["recovery"]] == ["res://scripts/hud.gd"]
    assert (root / "scripts/hud.gd").read_bytes() == b"# edited after the crash\n", "the later edit is kept"
    assert (root / "scenes/hud.tscn").read_bytes() == ORIGINAL["scenes/hud.tscn"], "the untouched one is restored"
    kept = world["data"] / txn["recovery"][0]["kept_copy"]
    assert kept.read_bytes() == NEW["res://scripts/hud.gd"], "the transaction's version is kept too"
    assert svc.blocking() == [p["txn_id"]], "the project takes no new commit until the developer decides"
    states = [x for m, x in world["notes"] if m == "txn.state" and x["state"] == "RECOVERY_REQUIRED"]
    assert states and states[-1]["recovery"][0]["path"] == "res://scripts/hud.gd"


def test_r05_edit_to_a_file_the_commit_never_reached_is_left_alone(world):
    root = world["root"]
    _crash_after(world, "res://scenes/hud.tscn")           # only hud.tscn was written
    (root / "scripts/player.gd").write_bytes(b"# mine\n")   # not reached by the commit
    [out] = run(world["make"](fault=Faults()).recover())
    assert out["state"] == "ROLLED_BACK"
    assert (root / "scripts/player.gd").read_bytes() == b"# mine\n"
    assert (root / "scenes/hud.tscn").read_bytes() == ORIGINAL["scenes/hud.tscn"]


def test_r06_developer_keeps_current(world):
    root = world["root"]
    p = _crash_after(world, "res://scripts/hud.gd")
    (root / "scripts/hud.gd").write_bytes(b"# mine\n")
    svc = world["make"](fault=Faults())
    run(svc.recover())
    r = run(svc.restore(p["txn_id"], "keep_current"))
    assert r["state"] == "ROLLED_BACK" and svc.blocking() == []
    assert (root / "scripts/hud.gd").read_bytes() == b"# mine\n"
    assert run(svc.restore(p["txn_id"], "keep_current"))["state"] == "ROLLED_BACK", "the same decision again"


def test_r06_developer_restores_and_the_current_content_is_kept_as_a_copy(world):
    root = world["root"]
    p = _crash_after(world, "res://scripts/hud.gd")
    (root / "scripts/hud.gd").write_bytes(b"# mine\n")
    svc = world["make"](fault=Faults())
    run(svc.recover())
    r = run(svc.restore(p["txn_id"], "restore"))
    assert r["state"] == "ROLLED_BACK"
    assert (root / "scripts/hud.gd").read_bytes() == ORIGINAL["scripts/hud.gd"]
    assert (world["data"] / "txn" / p["txn_id"] / "kept/scripts/hud.gd.current").read_bytes() == b"# mine\n"
    with pytest.raises(TxnError):
        run(svc.restore(p["txn_id"], "keep_current"))      # a different decision after it was made


# ---- R-12: disk full, locked file, failure while saving the snapshot -------------------------------
def test_r12_disk_full_while_writing(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)
    world["faults"].plan[("before_replace", ORDER[2])] = OSError(errno.ENOSPC, "No space left on device")

    async def main():
        p = await _prepared(svc)
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    r = run(main())
    assert r["state"] == "ROLLED_BACK" and r["error"] == "IO_ERROR" and "磁盘空间不足" in r["message"]
    assert snapshot(root) == before


def test_r12_disk_full_while_saving_the_snapshot_touches_nothing(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)
    world["faults"].plan[("snapshot", "res://scripts/hud.gd")] = OSError(errno.ENOSPC, "No space left on device")

    async def main():
        p = await _prepared(svc)
        return await svc.approve(p["txn_id"], p["candidate_sha256"])

    r = run(main())
    assert r["state"] == "ROLLED_BACK" and r["error"] == "IO_ERROR"
    assert snapshot(root) == before and svc.blocking() == []
    assert not any(point == "before_replace" for point, _ in world["faults"].seen)


@pytest.mark.skipif(os.name != "nt", reason="a file held open blocks replacing it only on Windows")
def test_r12_locked_file_rolls_back(world):
    """A real lock: another program holds player.gd open (no delete sharing), so it cannot be replaced."""
    svc, root = world["make"](), world["root"]
    before = snapshot(root)

    async def main():
        p = await _prepared(svc)
        with open(root / "scripts/player.gd", "rb"):
            return await svc.approve(p["txn_id"], p["candidate_sha256"])

    r = run(main())
    assert r["state"] == "ROLLED_BACK" and r["error"] == "IO_ERROR" and "占用" in r["message"]
    assert snapshot(root) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows file locking")
def test_r12_locked_file_during_rollback_needs_the_developer(world):
    """The commit fails on a later file, and an already written file is locked when it should be put back."""
    svc, root = world["make"](), world["root"]
    handle = {}
    world["faults"].hooks[("before_replace", ORDER[2])] = lambda: handle.setdefault("h", open(root / "scripts/hud.gd", "rb"))
    world["faults"].plan[("before_replace", ORDER[2])] = OSError(errno.EIO, "injected")

    async def main():
        p = await _prepared(svc)
        return await svc.approve(p["txn_id"], p["candidate_sha256"]), p

    try:
        r, p = run(main())
    finally:
        handle["h"].close()
    assert r["state"] == "RECOVERY_REQUIRED"
    assert svc.blocking() == [p["txn_id"]]
    assert run(svc.restore(p["txn_id"], "restore"))["state"] == "ROLLED_BACK"
    assert (root / "scripts/hud.gd").read_bytes() == ORIGINAL["scripts/hud.gd"]


# ---- R-07 / R-08: invalid requests change nothing ---------------------------------------------------
def test_invalid_requests_change_nothing(world):
    svc, root = world["make"](), world["root"]
    before = snapshot(root)

    async def main():
        p = await _prepared(svc)
        for bad in ("0" * 64, "", "x"):
            with pytest.raises(TxnError) as e:
                await svc.approve(p["txn_id"], bad)
            assert e.value.code == "INVALID_ARGUMENT"
        for tid in ("txn-nope", "txn-../../x", "../txn-1", "txn-a\\b"):
            with pytest.raises(TxnError):
                await svc.approve(tid, p["candidate_sha256"])
        with pytest.raises(TxnError) as e:
            await svc.restore(p["txn_id"], "explode")
        assert e.value.code == "INVALID_ARGUMENT"
        for path in ("res://../outside.gd", "res://.git/config", "res://addons/godotforge/plugin.gd", "C:/x.gd"):
            with pytest.raises(TxnError) as e:
                await svc.prepare("s1", "x", {path: b"x"})
            assert e.value.code == "PATH_OUTSIDE_PROJECT", path
        with pytest.raises(TxnError):
            await svc.prepare("s1", "x", {})
        with pytest.raises(TxnError):
            await svc.prepare("s1", "x", {"res://a.gd": b"1", "res://A.gd": b"2"})

    run(main())
    assert snapshot(root) == before
