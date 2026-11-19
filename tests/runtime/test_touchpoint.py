"""M7 step 2 (A7-1): tasks from touchpoints in the Runtime - the target opens the question, the mode fits the
action, and the task takes the same path as one from the Dock (review, Undo, busy). Fake model + Mock Editor;
every message is checked against schemas/v2 by the harness."""

from __future__ import annotations

from godotforge_runtime.agent import touchpoint as tp
from test_sessions import PLAYER_GD, done, env, run  # noqa: F401  (env is a fixture)
from test_suggest import proposed, review, waiting

SCENE = "res://scenes/player.tscn"
CODE = {"kind": "script_code", "action": "fix", "path": "res://player.gd", "from_line": 5, "to_line": 7,
        "text": "func _physics_process(delta):\n\tvelocity = Vector2.ZERO\n\tmove_and_slide()\n"}


def ui(t):
    return {"kind": "ui", "widget": "touchpoint", "action": f"{t['kind']}.{t['action']}"}


async def start(ed, t, text, mode, sid=None):
    params = {"text": text, "mode": mode, "origin": ui(t), "context": ed.context(), "touchpoint": t}
    if sid:
        params["session_id"] = sid
    return await ed.request("task.start", params)


def first_question(fake) -> str:
    return next(m["content"] for m in fake.calls[0]["messages"] if m["role"] == "user")


# ---- the target as the model sees it ---------------------------------------------------------------
def test_every_kind_describes_its_target():
    err = {"kind": "script", "message": "Invalid call. Nonexistent function 'jump'", "file": "res://player.gd", "line": 12,
           "function": "_physics_process", "script_backtrace": [{"file": "res://player.gd", "line": 12, "function": "_physics_process"}]}
    cases = {
        "scene_tree": ({"kind": "scene_tree", "action": "explain", "scene": SCENE, "nodes": ["Player", "Player/Hurtbox"]},
                       ["场景树中右键", f"场景 {SCENE} 中的节点：Player、Player/Hurtbox", "只读，不提出修改"]),
        "filesystem": ({"kind": "filesystem", "action": "explain", "paths": ["res://a.gd", "res://b.tscn"]}, ["文件：res://a.gd、res://b.tscn"]),
        "script_code": (CODE, ["脚本 res://player.gd 第 5–7 行", "```gdscript\n5\tfunc _physics_process(delta):\n6\t\tvelocity = Vector2.ZERO\n7\t\tmove_and_slide()\n```",
                               "先读取需要的内容，再提出修改"]),
        "inspector_property": ({"kind": "inspector_property", "action": "change", "note": "跳高一点", "scene": SCENE, "node": "Player",
                                "property": "jump_velocity", "value": "-320.0"},
                               [f"场景 {SCENE} 中的节点 Player 的属性 jump_velocity，当前值 -320.0", "开发者的话：跳高一点"]),
        "resource": ({"kind": "inspector_property", "action": "explain", "resource": "res://glow.tres", "property": "energy", "value": "2"},
                     ["资源 res://glow.tres 的属性 energy，当前值 2"]),
        "error": ({"kind": "error", "action": "fix", "error": err}, ["报错（script）：Invalid call. Nonexistent function 'jump'",
                                                                  "位置：res://player.gd:12（_physics_process）", "调用栈：res://player.gd:12"]),
        "shortcut": ({"kind": "shortcut", "action": "change", "note": "改用信号"}, ["用快捷键选择了“改这个”", "当前脚本与选区"]),
    }
    for name, (t, wanted) in cases.items():
        text = tp.describe(t)
        assert text.startswith("[触点]"), name
        for w in wanted:
            assert w in text, (name, w, text)
    assert tp.describe(None) == ""


def test_the_mode_must_fit_the_action():
    assert tp.mode_error({"action": "explain"}, "ask") is None
    assert tp.mode_error({"action": "explain"}, "suggest") is not None, "an explanation never edits"
    assert tp.mode_error({"action": "fix"}, "ask") is not None, "a fix is proposed for review, not described"
    assert tp.mode_error({"action": "change"}, "execute") is None and tp.mode_error({"action": "fix"}, "suggest") is None
    assert tp.mode_error(None, "execute") is None


# ---- sessions ---------------------------------------------------------------------------------------
def test_explain_from_the_scene_tree_opens_the_question_with_the_target(env):
    t = {"kind": "scene_tree", "action": "explain", "scene": SCENE, "nodes": ["Player"]}

    async def body(ed, fake):
        r = await start(ed, t, "解释 Player", "ask")
        sid = r["result"]["session_id"]
        end = await ed.wait_event(lambda e: e["session_id"] == sid and done(e))
        assert end["message"] == "completed"
        q = first_question(fake)
        assert q.startswith("[触点] 开发者在场景树中右键选择了“解释”") and f"场景 {SCENE} 中的节点：Player" in q
        assert q.index("[触点]") < q.index("编辑器上下文：") < q.index("解释 Player"), "target first, then the editor context, then the words"
        tools = set(fake.calls[0]["tools"])
        assert "node__inspect" in tools and not {"node__add", "node__set_property", "script__edit"} & tools, "ask mode: read tools only"

    run(env, [{"text": "Player 是玩家角色的根节点。"}], body)


def test_a_mode_that_does_not_fit_the_action_is_refused(env):
    t = {"kind": "scene_tree", "action": "explain", "scene": SCENE, "nodes": ["Player"]}

    async def body(ed, fake):
        r = await start(ed, t, "解释 Player", "suggest")
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT" and "explain" in r["error"]["message"]
        assert fake.calls == [], "refused before any model call"

    run(env, [], body)


def test_fix_from_code_is_reviewed_like_any_change_and_busy_while_waiting(env):
    """The same review path as the Dock: nothing changes before review, one change group, Undo; while the group
    waits, another touchpoint in this conversation is refused (SESSION_BUSY); the Dock may still follow up."""
    script = [{"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": ""}}]},
              {"text": "第 6 行把速度清零了，删掉它。"},
              {"text": "好的。"}]

    async def body(ed, fake):
        r = await start(ed, CODE, "修复选中的代码", "suggest")
        sid = r["result"]["session_id"]
        end = await ed.wait_event(lambda e: e["session_id"] == sid and waiting(e))
        assert end["message"] == "waiting" and ed.scripts["res://player.gd"] == PLAYER_GD, "nothing before review"
        assert "```gdscript\n5\tfunc _physics_process(delta):" in first_question(fake)
        [group] = proposed(ed)
        again = await start(ed, {"kind": "shortcut", "action": "explain"}, "解释", "ask", sid=sid)
        assert again["error"]["data"]["gf_code"] == "SESSION_BUSY" and again["error"]["data"]["retryable"] is True
        assert "等待审查" in again["error"]["message"]
        assert (await review(ed, "step.apply", sid, group["step_id"]))["result"]["state"] == "APPLIED"
        assert "velocity = Vector2.ZERO" not in ed.scripts["res://player.gd"]
        follow = await ed.start_task("谢谢", mode="ask", session_id=sid)
        assert follow["result"]["session_id"] == sid, "after the review the conversation goes on"
        await ed.wait_event(lambda e: e["session_id"] == sid and done(e))

    run(env, script, body)


def test_the_dock_can_still_follow_up_while_a_group_waits(env):
    """Unchanged Dock behaviour (M2): a follow-up while a change group waits is allowed - only touchpoints,
    which cannot see the Dock, are told the conversation is busy."""
    script = [{"tool_calls": [{"name": "script.edit", "arguments": {"path": "res://player.gd",
                                                                   "old_text": "\tvelocity = Vector2.ZERO\n", "new_text": ""}}]},
              {"text": "删掉第 6 行。"},
              {"text": "第 6 行把速度清零了。"}]

    async def body(ed, fake):
        r = await start(ed, CODE, "修复选中的代码", "suggest")
        sid = r["result"]["session_id"]
        await ed.wait_event(lambda e: e["session_id"] == sid and waiting(e))
        follow = await ed.start_task("为什么要删？", mode="ask", session_id=sid)
        assert follow["result"]["session_id"] == sid
        await ed.wait_event(lambda e: e["session_id"] == sid and done(e))

    run(env, script, body)
