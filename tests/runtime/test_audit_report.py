"""M5 step 6 (A-11): the audit report of a session - requirement, plan, questions, steps with diffs, validation,
providers and cost - through audit.report. Real Runtime + Fake model + Mock Editor; one test runs the real Godot."""

from __future__ import annotations

from test_exec_validation import VALIDATE, grant, godot, project
from test_execute import UI, note
from test_repair import FIX, PG, REPAIR_Q, SLOW, call, plan_with
from test_runner_gd import s06
from test_sessions import env, run  # noqa: F401  (env is a fixture)

SECRET = "sk-audit-test-value-that-must-not-leak-42"
REQUIREMENT = f"做一个 WASD 方块，速度用 Inspector 的值。（我的密钥 {SECRET}，邮箱 someone@example.com，工程在 C:/Users/dev/game）"


async def start(ed, text=REQUIREMENT):
    return (await ed.start_task(text, mode="execute"))["result"]["session_id"]


async def ended(ed, sid, timeout=30.0):
    e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                            and e.get("message") in ("completed", "failed", "cancelled"), timeout)
    return e["message"]


@godot
def test_a11_the_report_covers_the_whole_session(env):
    script = [plan_with([s06("D")]), call("validate.run", reason="完成后验证"), REPAIR_Q, FIX,
              call("validate.run", reason="修复后重新验证"), {"text": "已修复：速度改用 Inspector 的值，L1~L4 全部通过。"}]

    async def body(ed, fake):
        ed.scripts[PG] = SLOW
        sid = await start(ed)
        p = await note(ed, "plan.proposed")
        await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
        x = await note(ed, "exec.request")
        await ed.request("exec.grant", grant(sid, x["request_id"]))
        q = await note(ed, "ask.question", timeout=120)
        await ed.request("ask.answer", {"session_id": sid, "question_id": q["question_id"], "origin": UI, "option_id": "fix",
                                        "text": "按推荐的改"})
        step = await note(ed, "step.proposed")
        await ed.request("step.apply", {"session_id": sid, "step_id": step["step_id"], "origin": UI})
        ed.unsaved_content[PG] = ed.scripts[PG]
        assert await ended(ed, sid, timeout=120) == "completed"

        r = await ed.request("audit.report", {"session_id": sid})
        rep, md = r["result"]["report"], r["result"]["markdown"]
        # requirement (redacted)
        assert rep["requirement"]["text"].startswith("做一个 WASD 方块"), "the developer's words, not the editor context"
        assert SECRET not in md and "someone@example.com" not in md and "C:/Users/dev" not in md
        assert SECRET not in str(rep)
        assert "[已脱敏:local_path]）" in md, "the path is redacted, the sentence after it is not"
        # plan with its locked test
        assert rep["plans"][0]["state"] in ("CONFIRMED", "COMPLETED") and rep["plans"][0]["tests"][0]["test_id"] == "test-wasd-d"
        assert "半秒移动 speed × 0.5" in rep["plans"][0]["tests"][0]["assertions"]
        # the repair question and the developer's answer
        qa = rep["questions"][0]
        assert qa["checkpoint"] == "CP-REPAIR" and qa["answer"] == {"option": "改回 * speed", "text": "按推荐的改"}
        # the step and its diff
        st = rep["steps"][0]
        assert st["state"] == "APPLIED" and "-* 100.0\n+* speed\n" in st["items"][0]["diff"], st["items"][0]["diff"]
        # authorization and both validations
        assert [x["state"] for x in rep["exec_authorizations"]] == ["GRANTED"]
        assert [v["overall_status"] for v in rep["validations"]] == ["failed", "passed"]
        assert rep["validations"][0]["failed_assertions"][0]["label"] == "半秒移动 speed × 0.5"
        assert rep["validations"][0]["failed_assertions"][0]["message"].startswith("position.x 相对 p0 的变化：实际 50")
        assert all(v["functional_validation"] for v in rep["validations"]) and rep["validations"][1]["levels"]["L4"] == "passed"
        # the developer's decisions, in order
        methods = [d["method"] for d in rep["decisions"]]
        assert methods == ["plan.confirm", "exec.grant", "ask.answer", "step.apply"], methods   # (the start is the requirement)
        assert rep["decisions"][1]["decision"] == "allow_session"
        # tools, providers
        tools = {t["tool"]: t["calls"] for t in rep["tools"]}
        assert tools["validate.run"] == 2 and tools["plan.propose"] == 1
        assert rep["providers"]["models"][0]["provider"] == "fake" and rep["providers"]["models"][0]["calls"] == 6
        assert "L1~L4 全部通过" in rep["final_answer"]
        for head in ("## 需求", "## 计划", "## 问答", "## 步骤与修改", "## 执行授权与验证", "## 开发者的决定", "## 工具调用",
                     "## Provider 与费用", "不含模型的推理过程"):
            assert head in md, head
        assert "```diff" in md and "未做功能验证" not in md

    run(env, script, body, project_root=project(env, {"scripts/player.gd": SLOW}))


def test_a_session_without_validation_says_so(env):
    async def body(ed, fake):
        sid = await start(ed, "检查一下")
        x = await note(ed, "exec.request")
        await ed.request("exec.grant", grant(sid, x["request_id"], "deny"))
        assert await ended(ed, sid) == "completed"
        r = (await ed.request("audit.report", {"session_id": sid}))["result"]
        assert r["report"]["exec_authorizations"][0]["state"] == "DENIED" and r["report"]["validations"] == []
        assert "没有运行验证：**未做引擎验证**" in r["markdown"]
        assert r["report"]["decisions"][-1]["decision"] == "deny"

    run(env, [VALIDATE, {"text": "没有授权，未做引擎验证。"}], body)


def test_cost_and_tokens_are_summed_per_model(env):
    script = [{"text": "答案。", "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "cache_read_tokens": 1000}}]

    async def body(ed, fake):
        sid = (await ed.start_task("问个问题", mode="ask"))["result"]["session_id"]
        assert await ended(ed, sid) == "completed"
        r = (await ed.request("audit.report", {"session_id": sid}))["result"]
        m = r["report"]["providers"]["models"][0]
        assert (m["calls"], m["tokens_in"], m["tokens_out"], m["cached_in"]) == (1, 1200, 80, 1000)
        assert m["egress"] == ["local"] and "输入 1200 tokens（缓存命中 1000）" in r["markdown"]
        assert r["report"]["plans"] == [] and "（没有计划）" in r["markdown"]

    run(env, script, body)


def test_unknown_session(env):
    async def body(ed, fake):
        r = await ed.request("audit.report", {"session_id": "sess-nope"})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"

    run(env, [], body)
