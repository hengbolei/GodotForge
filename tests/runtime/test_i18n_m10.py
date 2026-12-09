"""M10: the developer's language. tr() and its table, session.set_locale (protocol 2.18, feature locale), Runtime text
in English, and the system prompt: unchanged in Chinese, with the English rule in English."""

from __future__ import annotations

import asyncio
import contextvars
import re
import subprocess
import sys
from pathlib import Path

from test_sessions import done, env, run  # noqa: F401  (env is a fixture)

from godotforge_runtime import i18n, schemas
from godotforge_runtime.agent import loop
from godotforge_runtime.i18n_en import EN

ROOT = Path(__file__).resolve().parents[2]
HAN = re.compile(r"[一-鿿]")


class Link:
    locale = "zh"


def _in(source, fn):
    ctx = contextvars.copy_context()

    def go():
        i18n.use(source)
        return fn()
    return ctx.run(go)


def test_tr_follows_the_link_when_it_is_called():
    assert i18n.tr("没有这个会话：{0}", "s1") == "没有这个会话：s1", "no link: Chinese, as before"
    link = Link()
    assert _in(link, lambda: i18n.tr("没有这个会话：{0}", "s1")) == "没有这个会话：s1"
    link.locale = "en"
    assert _in(link, lambda: i18n.tr("没有这个会话：{0}", "s1")) == "no such session: s1"
    assert _in("en", lambda: i18n.tr("模型服务 {0} 在 {1:.0f} 秒内没有回应；请稍后再试，或把任务拆小", "DeepSeek", 60.4)) \
        == "The model service DeepSeek did not respond within 60 seconds; try again later, or split the task"
    assert _in("en", lambda: i18n.tr("没有翻译的文字")) == "没有翻译的文字", "a missing entry shows the source"
    assert _in("fr", i18n.locale) == "zh"


def test_tr_without_arguments_keeps_braces():
    assert _in("en", lambda: i18n.tr("{0} 个问题")) == "{0} questions"


def test_the_table_is_complete_and_english():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "i18n_check.py")], capture_output=True, text=True,
                         encoding="utf-8", cwd=ROOT)
    assert out.returncode == 0, out.stdout[-3000:]
    assert not [k for k, v in EN.items() if HAN.search(v)]


def test_the_audit_report_in_english():
    """M10: the audit report follows the developer's language; their own words and the model's stay as they were."""
    from godotforge_runtime import audit_report
    r = {"session": {"session_id": "s1", "mode": "execute", "state": "completed", "provider": "deepseek",
                     "started_at": "t0", "updated_at": "t1"}, "generated_at": "t2",
         "requirement": {"text": "WASD", "follow_ups": []},
         "plans": [{"summary": "Move", "state": "COMPLETED", "revision_of": "p0",
                    "steps": [{"index": 1, "title": "Edit", "status": "done", "files": ["a.gd", "b.gd"]}],
                    "acceptance": ["moves"], "tests": [{"test_id": "t1", "title": "D", "scene": "m.tscn", "assertions": ["x"]}]}],
         "questions": [{"checkpoint": "CP-CLARIFY", "question": "Speed?", "options": ["fast", "slow"], "state": "ANSWERED",
                        "answer": {"option": "fast", "text": "ok"}}],
         "steps": [{"title": "Edit", "state": "APPLIED", "track": "batch",
                    "transaction": {"txn_id": "x", "state": "COMMITTED", "candidate_sha256": None},
                    "items": [{"summary": "edit", "tool": "script.edit", "status": "applied", "diff": "-a\n+b"}]}],
         "exec_authorizations": [{"request_id": "e1", "levels": ["L3", "L4"], "state": "GRANTED"}],
         "validations": [{"at": "t3", "requested_by": "developer", "overall_status": "failed", "functional_validation": False,
                          "levels": {"L1": "passed", "L4": "not_run"}, "failed_assertions": [{"label": "D", "message": "no"}],
                          "issues": []}],
         "decisions": [{"at": "t4", "what": _in("en", lambda: i18n.tr(audit_report.DECISION_TEXT["plan.confirm"])),
                        "option_id": "o1"}],
         "tools": [{"tool": "script.edit", "calls": 2, "errors": {"conflict": 1}}],
         "providers": {"models": [{"provider": "deepseek", "model": "deepseek-chat", "calls": 3, "tokens_in": 1200,
                                   "cached_in": 1000, "tokens_out": 50, "egress": ["cloud", "redacted"]}],
                       "cost": {}, "redactions": {"api_key": 1}, "budget_stops": [{"at": "t5", "reason": "limit"}]},
         "final_answer": "", "notes": []}
    md = _in("en", lambda: audit_report.markdown(r))
    assert not HAN.search(md), md
    for text in ("# Audit report: s1", "## Steps and changes", "**failed** (L1 passed, L4 not run); **no functional check**",
                 "- t4 Confirmed the plan (option_id=o1)", "1200 tokens in (1000 from cache)", "- Cost: none (a local model, or no price)",
                 "  - Options: fast / slow"):
        assert text in md, text
    assert "# 审计报告：s1" in audit_report.markdown(r), "no link: Chinese, as before"


def test_the_system_prompt():
    zh = _in("zh", lambda: loop.system_language(loop.SYSTEM + "其余"))
    assert zh == loop.SYSTEM + "其余", "Chinese: byte for byte what it was"
    assert loop.ZH_REPLY in loop.SYSTEM
    en = _in("en", lambda: loop.system_language(loop.SYSTEM + "其余"))
    assert loop.ZH_REPLY not in en and en.endswith(loop.EN_RULE) and "Reply to the developer in English" in en


def test_set_locale_round_trip_and_english_errors(env):
    async def body(ed, fake):
        r = await ed.request("session.set_locale", {"locale": "en"})
        assert r["result"] == {"locale": "en"}
        err = await ed.request("session.history", {"session_id": "sess-none"})
        assert err["error"]["message"] == "no such session: sess-none", err
        await ed.start_task("Why doesn't the player move?", mode="ask")
        await ed.wait_event(done, 30)
        r = await ed.request("session.set_locale", {"locale": "zh"})
        assert r["result"] == {"locale": "zh"}
        err = await ed.request("session.history", {"session_id": "sess-none"})
        assert err["error"]["message"] == "没有这个会话：sess-none"

    fake, _ = run(env, [{"text": "res://player.gd:6 sets velocity to ZERO."}], body)
    system = fake.calls[0]["messages"][0]["content"]
    assert system.endswith(loop.EN_RULE) and loop.ZH_REPLY not in system


def test_a_chinese_task_has_the_chinese_prompt(env):
    async def body(ed, fake):
        await ed.start_task("为什么角色不动？", mode="ask")
        await ed.wait_event(done, 30)

    fake, _ = run(env, [{"text": "因为 velocity 被设成了 ZERO。"}], body)
    system = fake.calls[0]["messages"][0]["content"]
    assert system.startswith(loop.SYSTEM) and loop.EN_RULE not in system


def test_older_editors_do_not_get_the_method():
    assert "locale" in schemas.common_features("2.18.0") and "locale" not in schemas.common_features("2.17.0")
    assert schemas.registry()["methods"]["session.set_locale"]["feature"] == "locale"
