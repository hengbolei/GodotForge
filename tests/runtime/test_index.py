"""G1-5 Agent side: the project index built from index.update batches, and the project.index tool."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3

import pytest

from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import schemas
from godotforge_runtime.agent import runtime_tools
from godotforge_runtime.storage.index import ProjectIndex, revision_of


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def entry(path, deps=(), uid=None, content=None):
    e = {"path": path, "size": 10, "mtime_ms": 1_700_000_000_000, "sha256": sha(content or path), "deps": list(deps)}
    if uid:
        e["uid"] = uid
    return e


FILES = [
    entry("res://project.godot", ["res://scenes/main.tscn"]),
    entry("res://scenes/main.tscn", ["res://scripts/player.gd", "uid://enemy1"], uid="uid://main1"),
    entry("res://scenes/enemy.tscn", ["res://scripts/enemy.gd"], uid="uid://enemy1"),
    entry("res://scripts/player.gd", ["res://scenes/bullet.tscn"], uid="uid://player1"),
    entry("res://scripts/enemy.gd"),
]


def batch(files, *, scan="scan-1", kind="full", n=1, final=True, removed=(), revision=None):
    msg = {"scan_id": scan, "kind": kind, "batch": n, "final": final, "files": files}
    if final:
        msg["removed"] = list(removed)
        msg["revision"] = revision or "rev-0000000000000000"
    assert not schemas.errors("methods/index.update.params.json", msg), schemas.errors("methods/index.update.params.json", msg)
    return msg


@pytest.fixture
def idx():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return ProjectIndex(conn)


def expected_rev(files):
    return revision_of([(f["path"], f["sha256"]) for f in files])


def test_full_scan_in_batches_then_consistent_revision(idx):
    assert idx.apply(batch(FILES[:3], final=False)) is None
    summary = idx.apply(batch(FILES[3:], n=2, revision=expected_rev(FILES)))
    assert summary == {"revision": expected_rev(FILES), "editor_revision": expected_rev(FILES), "consistent": True,
                       "files": 5, "removed": 0}
    assert idx.consistent() and idx.stored_revision() == expected_rev(FILES)


def test_revision_formula_matches_the_rust_scanner():
    # same input as scan.rs: sorted "path\0sha256\n" lines, first 16 hex digits
    h = hashlib.sha256(b"res://a.gd\0" + b"1" * 64 + b"\nres://b.gd\0" + b"2" * 64 + b"\n").hexdigest()
    assert revision_of([("res://b.gd", "2" * 64), ("res://a.gd", "1" * 64)]) == "rev-" + h[:16]


def test_incremental_updates_and_removals(idx):
    idx.apply(batch(FILES, revision=expected_rev(FILES)))
    changed = entry("res://scripts/enemy.gd", ["res://scenes/bullet.tscn"], content="v2")
    after = [f for f in FILES if f["path"] not in ("res://scripts/enemy.gd", "res://scenes/enemy.tscn")] + [changed]
    s = idx.apply(batch([changed], scan="scan-2", kind="incremental", removed=["res://scenes/enemy.tscn"], revision=expected_rev(after)))
    assert s["consistent"] and s["files"] == 4 and s["removed"] == 1
    assert idx.entry("res://scripts/enemy.gd")["generation"] == "incremental"
    assert idx.query(references="res://scenes/bullet.tscn")["total"] == 2


def test_full_scan_drops_files_that_disappeared_and_interrupted_leftovers(idx):
    idx.apply(batch(FILES, revision=expected_rev(FILES)))
    # an interrupted full scan (editor went away before the final batch) ...
    idx.apply(batch([entry("res://tmp/half.gd")], scan="scan-2", final=False))
    # ... then a complete one without enemy.* and without the leftover
    keep = FILES[:2] + FILES[3:4]
    s = idx.apply(batch(keep, scan="scan-1", revision=expected_rev(keep)))
    assert s["consistent"] and s["files"] == 3
    assert idx.entry("res://tmp/half.gd") is None and idx.entry("res://scripts/enemy.gd") is None


def test_revision_mismatch_is_recorded(idx):
    s = idx.apply(batch(FILES, revision="rev-ffffffffffffffff"))
    assert not s["consistent"] and not idx.consistent()


def test_query_filters_and_resolves_uids(idx):
    idx.apply(batch(FILES, revision=expected_rev(FILES)))
    assert [f["path"] for f in idx.query(path_prefix="res://scenes/")["files"]] == ["res://scenes/enemy.tscn", "res://scenes/main.tscn"]
    assert [f["path"] for f in idx.query(extension="gd")["files"]] == ["res://scripts/enemy.gd", "res://scripts/player.gd"]
    # main.tscn refers to enemy.tscn by uid only: found by path, and the uid is resolved in deps
    users = idx.query(references="res://scenes/enemy.tscn")
    assert [f["path"] for f in users["files"]] == ["res://scenes/main.tscn"]
    assert users["files"][0]["deps"] == ["res://scripts/player.gd", "res://scenes/enemy.tscn"]
    limited = idx.query(limit=2)
    assert limited["total"] == 5 and limited["truncated"] and len(limited["files"]) == 2


def test_prefix_is_literal_not_a_pattern(idx):
    idx.apply(batch([entry("res://a_b/x.gd"), entry("res://axb/y.gd")], revision="rev-0000000000000000"))
    assert [f["path"] for f in idx.query(path_prefix="res://a_b/")["files"]] == ["res://a_b/x.gd"]


def test_schema_rejects_bad_batches():
    bad = [
        {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": True, "files": [entry("res://../x.gd")], "removed": [], "revision": "rev-0000000000000000"},
        {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": True, "files": [{**entry("res://x.gd"), "sha256": "nothex"}], "removed": [], "revision": "rev-0000000000000000"},
        {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": False, "files": [], "revision": "rev-0000000000000000"},
        {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": True, "files": []},
        {"scan_id": "scan-1", "kind": "full", "batch": 1, "final": True, "files": [{**entry("res://x.gd"), "deps": ["C:/evil.gd"]}], "removed": [], "revision": "rev-0000000000000000"},
    ]
    for b in bad:
        assert schemas.errors("methods/index.update.params.json", b), b


# ---- through the Runtime --------------------------------------------------------------
def test_model_queries_the_index_without_touching_the_editor(env):
    script = [{"tool_calls": [{"name": "project.index", "arguments": {"references": "res://scripts/player.gd"}}]},
              {"text": "res://scenes/main.tscn 用到了 player.gd。"}]

    async def body(ed, fake):
        await ed.notify("index.update", batch(FILES[:2], final=False))
        await ed.notify("index.update", batch(FILES[2:], n=2, revision=expected_rev(FILES)))
        await ed.start_task("哪些场景用到了 player.gd？")
        end = await ed.wait_event(done)
        assert end["message"] == "completed"
        assert ed.tool_calls == [], "project.index runs in the Runtime"
        result = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert '"res://scenes/main.tscn"' in result and '"indexed": true' in result
        assert any(e["type"] == "tool_finished" and e["message"] == "project.index ok" for e in ed.events)

    run(env, script, body)


def test_project_index_before_any_scan(env):
    class Conn:
        epoch = 3

        class store:
            index = None

    conn = Conn()
    conn.store.index = ProjectIndex(_mem())
    r = asyncio.run(runtime_tools.run("project.index", conn, {}))
    assert r == {"new_epoch": 3, "indexed": False, "revision": None, "total": 0, "truncated": False, "files": []}
    assert not schemas.tool_result_errors("project.index", r)


def _mem():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return c

def test_runtime_ignores_invalid_index_batches(env, idx):
    from godotforge_runtime.ipc.server import Runtime

    class Conn:
        class store:
            pass

    conn = Conn()
    conn.store.index = idx
    rt = Runtime("serve", "test")
    rt._apply_index(conn, batch(FILES, revision=expected_rev(FILES)))
    rt._apply_index(conn, {"scan_id": "scan-2", "kind": "full", "batch": 1, "final": True,
                           "files": [{"path": "res://../evil.gd"}], "removed": [], "revision": "x"})
    assert idx.count() == 5 and idx.consistent(), "an invalid batch never reaches the store"