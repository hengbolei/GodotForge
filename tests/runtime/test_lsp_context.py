"""A2-3 LspClient and post-apply verification; A2-4 context selection.
Session tests: real Runtime + Mock Editor + Fake Provider + mock GDScript language server; every
message is checked against schemas/v2 by the harness."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from test_sessions import PLAYER_GD, env, run  # noqa: F401  (env is a fixture)
from test_suggest import UI, ask, proposed, review
from support.mock_lsp import MockLsp

from godotforge_runtime import lsp as lsp_mod
from godotforge_runtime.agent import context as ctxsel
from godotforge_runtime.agent.verify import describe

BROKEN = PLAYER_GD.replace("\tmove_and_slide()\n", "\tundefined_call()\n\tmove_and_slide()\n")


def tool_results(fake, call_index):
    return [json.loads(m["content"]) for m in fake.calls[call_index]["messages"] if m["role"] == "tool"]


# ---- LspClient ----------------------------------------------------------------------------
def test_client_reports_diagnostics_and_ignores_the_publish_on_close():
    async def main():
        server = MockLsp()
        port = await server.start()
        c = lsp_mod.LspClient("C:/mock/project", port)
        try:
            found = await c.diagnostics("res://a.gd", "extends Node\nfunc f():\n\tundefined_call()\n")
            assert [(d["line"], d["column"], d["severity"]) for d in found] == [(3, 2, "error"), (3, 2, "error")]
            # the server re-publishes the disk version on didClose; the next check must not see that
            assert await c.diagnostics("res://a.gd", "extends Node\n") == []
            assert await c.diagnostics("res://my dir/b.gd", "extends Node\n") == []
        finally:
            await c.close()
            await server.stop()
        inits = [m for m in server.received if m.get("method") == "initialize"]
        assert len(inits) == 1 and inits[0]["params"]["rootUri"] == "file:///C:/mock/project"
        assert [d["uri"] for d in server.opened()] == ["file:///C:/mock/project/a.gd", "file:///C:/mock/project/a.gd",
                                                       "file:///C:/mock/project/my%20dir/b.gd"]
        assert sum(1 for m in server.received if m.get("method") == "textDocument/didClose") == 3

    asyncio.run(main())


def test_client_reconnects_after_the_connection_drops():
    async def main():
        server = MockLsp()
        port = await server.start()
        c = lsp_mod.LspClient("C:/mock/project", port)
        try:
            await c.diagnostics("res://a.gd", "extends Node\n")
            c._writer.close()   # e.g. the editor restarted its language server
            await asyncio.sleep(0.05)
            assert await c.diagnostics("res://a.gd", "undefined_call()\n") != []
            assert server.connections == 2
        finally:
            await c.close()
            await server.stop()

    asyncio.run(main())


def test_unreachable_server_is_reported_and_not_retried_at_once():
    async def main():
        server = MockLsp()
        port = await server.start()
        await server.stop()   # nothing listens on this port any more
        c = lsp_mod.LspClient("C:/mock/project", port)
        with pytest.raises(lsp_mod.LspUnavailable):
            await c.diagnostics("res://a.gd", "extends Node\n")
        t0 = time.monotonic()
        with pytest.raises(lsp_mod.LspUnavailable):
            await c.diagnostics("res://a.gd", "extends Node\n")
        assert time.monotonic() - t0 < 0.2, "within the back-off window the answer is immediate"

    asyncio.run(main())


def test_root_uri_forms():
    assert lsp_mod.root_uri("D:/Projects/My Game/") == "file:///D:/Projects/My%20Game"
    assert lsp_mod.root_uri("D:\\p\\g") == "file:///D:/p/g"
    assert lsp_mod.root_uri("/home/dev/game/") == "file:///home/dev/game"
    with pytest.raises(ValueError):
        lsp_mod.LspClient("C:/p").uri("C:/p/a.gd")


# ---- the lsp.diagnostics tool ------------------------------------------------------------------
def test_ask_mode_checks_the_editor_text(env):
    script = [{"tool_calls": [{"name": "lsp.diagnostics", "arguments": {"path": "res://player.gd"}}]},
              {"text": "res://player.gd:7 调用了不存在的函数。"}]

    async def body(ed, fake):
        ed.scripts["res://player.gd"] = BROKEN
        await ed.start_task("这个脚本有错吗？")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "completed")
        [r] = tool_results(fake, 1)
        assert r["available"] is True and r["source"] == "editor"
        assert r["error_count"] == 1, "the server's duplicate report is counted once"
        assert r["diagnostics"][0]["line"] == 7 and "undefined_call" in r["diagnostics"][0]["message"]
        assert ed.lsp.opened()[-1]["text"] == BROKEN

    run(env, script, body, lsp=True)


def test_without_a_language_server_the_tool_says_not_checked(env):
    script = [{"tool_calls": [{"name": "lsp.diagnostics", "arguments": {"path": "res://player.gd"}},
                              {"name": "lsp.diagnostics", "arguments": {"path": "res://missing.gd"}}]},
              {"text": "无法检查。"}]

    async def body(ed, fake):
        await ed.start_task("检查一下")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "completed")
        r, missing = tool_results(fake, 1)
        assert r["available"] is False and "没有检查" in r["message"] and "error_count" not in r
        assert missing["error"] == "INVALID_ARGUMENT" and "不存在" in missing["message"]

    run(env, script, body)


def test_suggest_mode_checks_the_proposed_text(env):
    script = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
              {"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "\tmove_and_slide()\n",
                                                                   "new_text": "\tundefined_call()\n\tmove_and_slide()\n"}}]},
              {"tool_calls": [{"name": "lsp.diagnostics", "arguments": {"path": "res://player.gd"}}]},
              {"text": "提出了修改。"}]

    async def body(ed, fake):
        await ask(ed, "加一个调用")
        r = tool_results(fake, 3)[-1]
        assert r["source"] == "proposal" and r["error_count"] == 1
        assert ed.lsp.opened()[-1]["text"] == BROKEN, "the text after the proposal was checked"
        assert ed.scripts["res://player.gd"] == PLAYER_GD, "and nothing was written"

    run(env, script, body, lsp=True)


# ---- verification after applying --------------------------------------------------------------
FIX = [{"tool_calls": [{"name": "script.read", "arguments": {"path": "res://player.gd"}}]},
       {"tool_calls": [
           {"name": "script.edit", "arguments": {"path": "res://player.gd", "old_text": "\tundefined_call()\n", "new_text": ""}},
           {"name": "script.create", "arguments": {"path": "res://helper.gd", "content": "extends Node\n\nfunc f():\n\tvar unused = 1\n"}}]},
       {"text": "删掉了不存在的调用，并新建了辅助脚本。"},
       {"text": "好的。"}]


def test_apply_reports_errors_before_and_after(env):
    async def body(ed, fake):
        ed.scripts["res://player.gd"] = BROKEN
        sid, _ = await ask(ed, "修复报错")
        [group] = proposed(ed)
        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED"
        v = r["verification"]
        assert v["available"] is True
        by = {s["path"]: s for s in v["scripts"]}
        assert by["res://player.gd"]["errors_before"] == 1 and by["res://player.gd"]["errors_after"] == 0
        assert by["res://helper.gd"]["errors_before"] is None and by["res://helper.gd"]["warnings_after"] == 1
        assert any(m == "step.state" and p.get("verification") == v for m, p in ed.notes)
        assert "应用前 1 个错误，应用后 0 个错误" in describe(v)

        ed.events.clear()   # or the follow-up's wait matches the first turn's "waiting"
        await ask(ed, "好了吗？", sid)
        notes = [m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "user"]
        assert any("[开发者审查]" in n and "验证：" in n and "应用后 0 个错误" in n for n in notes), notes

    run(env, FIX, body, lsp=True)


def test_apply_without_a_language_server_is_applied_but_not_verified(env):
    async def body(ed, fake):
        ed.scripts["res://player.gd"] = BROKEN
        sid, _ = await ask(ed, "修复报错")
        [group] = proposed(ed)
        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED"
        assert r["verification"]["available"] is False and r["verification"]["scripts"] == []
        assert "未能验证" in describe(r["verification"])

    run(env, FIX, body)


def test_scene_only_group_has_no_verification(env):
    script = [{"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Marker"}}]},
              {"text": "加了节点。"}]

    async def body(ed, fake):
        sid, _ = await ask(ed, "加个节点")
        [group] = proposed(ed)
        r = (await review(ed, "step.apply", sid, group["step_id"]))["result"]
        assert r["state"] == "APPLIED" and "verification" not in r
        assert ed.lsp.opened() == []

    run(env, script, body, lsp=True)


# ---- A2-4 context selection --------------------------------------------------------------------
SUGGEST_TOOLS = ["editor.context", "scene.inspect", "node.inspect", "script.read", "errors.read", "project.index",
                 "lsp.diagnostics", "node.add", "node.set_property", "script.edit", "script.create", "scene.create",
                 "node.reparent", "signal.connect", "script.attach", "resource.assign"]
NORMAL = {"context_budget": 8192, "max_tools_per_step": 4, "plan_granularity": "normal"}
COARSE = {"context_budget": 32000, "max_tools_per_step": 8, "plan_granularity": "coarse"}


def test_tool_selection_by_profile_and_question():
    assert ctxsel.select_tools(SUGGEST_TOOLS, "suggest", COARSE, "修复") == (SUGGEST_TOOLS, [])
    offered, omitted = ctxsel.select_tools(SUGGEST_TOOLS, "suggest", NORMAL, "修复角色不动")
    assert omitted == ["editor.context", "scene.create", "node.reparent", "resource.assign"]
    assert "script.edit" in offered and "lsp.diagnostics" in offered
    _, omitted = ctxsel.select_tools(SUGGEST_TOOLS, "suggest", NORMAL, "给 Sprite 换一张纹理，再把它移到 Body 下")
    assert omitted == ["editor.context", "scene.create"]
    _, omitted = ctxsel.select_tools(SUGGEST_TOOLS, "execute", NORMAL, "修复")
    assert "editor.context" not in omitted, "execute mode changes the editor: the context tool stays"
    _, omitted = ctxsel.select_tools(SUGGEST_TOOLS + ["future.tool"], "suggest", NORMAL, "x")
    assert "future.tool" not in omitted


def test_editor_context_is_trimmed():
    err = {"kind": "script", "message": "boom", "file": "res://a.gd", "line": 3, "function": "f",
           "script_backtrace": [{"file": "res://a.gd", "line": i, "function": "f"} for i in range(10)]}
    ctx = {"epoch": 4, "active_scene": "res://main.tscn", "open_scenes": ["res://main.tscn", "res://old.tscn", "res://x.tscn", ""],
           "selection": [f"N{i}" for i in range(14)], "recent_errors": [dict(err, line=i) for i in range(12)]}
    out = ctxsel.compact_context(ctx, NORMAL)
    assert "open_scenes" not in out and out["other_open_scenes"] == 2
    assert len(out["selection"]) == 11 and "另有 4 个" in out["selection"][-1]
    assert [e["line"] for e in out["recent_errors"]] == [7, 8, 9, 10, 11] and out["older_errors_omitted"] == 7
    assert all(len(e["script_backtrace"]) == 3 for e in out["recent_errors"])
    assert len(ctxsel.compact_context(ctx, COARSE)["recent_errors"]) == 10


def _turn(i, size):
    call = {"id": f"c{i}", "type": "function", "function": {"name": "script__read", "arguments": "{}"}}
    return [{"role": "user", "content": f"问题 {i}"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size},
            {"role": "assistant", "content": f"回答 {i}"}]


def test_history_is_stubbed_then_trimmed_never_the_words():
    small = _turn(1, 100)
    assert ctxsel.fit_history(small, 1000)[0] == small

    hist = _turn(1, 40_000) + _turn(2, 40_000)
    out, stats = ctxsel.fit_history(hist, 3000)
    assert stats["stubbed"] == 2 and stats["dropped_turns"] == 0
    assert [m["content"] for m in out if m["role"] in ("user", "assistant") and m["content"]] == ["问题 1", "回答 1", "问题 2", "回答 2"]
    assert out[2]["content"].startswith("[较早的工具结果已省略") and "script__read" in out[2]["content"]

    many = [m for i in range(40) for m in _turn(i, 50)]
    out, stats = ctxsel.fit_history(many, 400)
    assert stats["dropped_turns"] > 0 and out[0]["content"].startswith(f"[更早的 {stats['dropped_turns']} 轮")
    assert out[-1]["content"] == "回答 39", "the newest turns are kept"
    assert stats["history_tokens_after"] <= 400 + 50


def test_run_compaction_keeps_the_latest_results():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    for i in range(3):
        msgs += _turn(i, 30_000)[1:3]
    msgs.append({"role": "assistant", "content": "", "tool_calls": []})
    n = ctxsel.compact_run(msgs, 2, 12_000)
    assert n == 2
    tools = [m["content"] for m in msgs if m["role"] == "tool"]
    assert tools[0].startswith("[较早") and tools[1].startswith("[较早") and tools[2] == "x" * 30_000
    assert ctxsel.compact_run(msgs, 2, 10**9) == 0


def test_an_omitted_tool_can_still_be_called(env):
    script = [{"tool_calls": [{"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Holder"}},
                              {"name": "node.add", "arguments": {"parent_path": ".", "type": "Node2D", "name": "Item"}},
                              {"name": "node.reparent", "arguments": {"node_path": "Item", "new_parent_path": "Holder"}}]},
              {"text": "好了。"}]

    async def body(ed, fake):
        await ask(ed, "整理一下节点")
        offered = set(fake.calls[0]["tools"])
        assert "node__reparent" not in offered
        system = fake.calls[0]["messages"][0]["content"]
        assert "node.reparent" in system, "the model is told which tools were left out"
        [group] = proposed(ed)
        assert [i["tool"] for i in group["items"]] == ["node.add", "node.add", "node.reparent"]

    run(env, script, body)


def test_session_trace_records_the_selection(env):
    script = [{"text": "好的"}]

    async def body(ed, fake):
        await ed.start_task("你好")
        await ed.wait_event(lambda e: e["type"] == "session_state" and e.get("message") == "completed")
        user = fake.calls[0]["messages"][-1]["content"]
        assert '"other_open_scenes"' not in user and "open_scenes" not in user

    run(env, script, body)
