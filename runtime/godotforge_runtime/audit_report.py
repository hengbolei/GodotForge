"""Audit report of one session (M5 step 6, A-11; DESIGN 11.4, AGENT.md 10).

Built from what the Runtime already keeps, nothing is recorded only for the report:
  the project database   session, the developer's messages, plans (with their confirmed tests), questions and
                         answers, change groups (steps) with their diffs, execution authorizations, validation reports
  the transaction store  batch transactions (files, candidate hash, outcome)
  the audit log          audit/<date>.jsonl: model calls (provider, model, tokens, cost, egress, redactions), tool calls,
                         the developer's control-plane decisions, budget stops

What is never in it: the model's reasoning (only its final answer), API keys, tokens. The whole report passes the
built-in redaction (keys, e-mail addresses, local paths) before it leaves the Runtime. It is returned as JSON
(common.json AuditReport) and as Markdown for reading."""

from __future__ import annotations

import datetime
import difflib
import json
from pathlib import Path

from . import egress
from .i18n import tr

MAX_DIFF_CHARS = 20000
MAX_TEXT = 2000
DECISION_TEXT = {
    "plan.confirm": "确认计划", "plan.revise": "要求调整计划", "plan.reject": "拒绝计划", "ask.answer": "回答问题",
    "step.apply": "应用修改", "step.reject": "拒绝修改", "step.takeover": "自己来改", "step.skip": "跳过这一步",
    "step.undo": "撤销修改", "txn.approve": "批准批量修改", "txn.discard": "丢弃批量修改", "txn.restore": "恢复批量修改",
    "exec.grant": "执行授权", "validation.run": "运行验证", "validation.cancel": "取消验证", "task.start": "开始任务",
    "task.cancel": "取消任务", "policy.update": "修改策略", "egress.grant": "允许外发", "provider.select": "选择模型",
}


def _clip(s, n=MAX_TEXT) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


def _session_row(store, session_id: str) -> dict | None:
    row = store.conn.execute("SELECT id, mode, state, provider, title, created_at, updated_at FROM sessions WHERE id=?",
                             (session_id,)).fetchone()
    return dict(zip(("id", "mode", "state", "provider", "title", "created_at", "updated_at"), row)) if row else None


def _records(store, kind: str, session_id: str) -> list[dict]:
    rows = store.conn.execute("SELECT id, state, data, updated_at FROM records WHERE kind=? AND session_id=? ORDER BY rowid",
                              (kind, session_id)).fetchall()
    return [{"_id": r[0], "_state": r[1], "_at": r[3], **json.loads(r[2])} for r in rows]


def _steps(store, session_id: str) -> list[dict]:
    rows = store.conn.execute("SELECT step_id FROM steps WHERE session_id=? ORDER BY created_at, rowid", (session_id,)).fetchall()
    return [store.step(r[0]) for r in rows]


def _audit_entries(project_data_dir: Path, session_id: str) -> list[dict]:
    out = []
    d = Path(project_data_dir) / "audit"
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("session_id") == session_id:
                out.append(e)
    return out


def _without_context(text: str) -> str:
    """The developer's words: the editor context the loop puts in front of them (agent/loop.py) is not the requirement."""
    if text.startswith("编辑器上下文：") and "\n\n" in text:   # i18n: keep (agent/loop.py writes it for the model)
        return text.split("\n\n", 1)[1]
    return text


def _lines(s: str) -> list[str]:
    out = s.splitlines(True)
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    return out


def _diff_text(item: dict, blobs) -> str:
    p = item.get("actual") or item.get("proposed") or {}
    if p.get("unified"):
        return p["unified"]
    if p.get("blob_ref") and blobs is not None:
        data = blobs.get(p["blob_ref"])
        if data is not None:
            return data.decode("utf-8", errors="replace")
    a = item.get("arguments") or {}
    if item.get("tool") == "script.edit" and "old_text" in a:
        path = a.get("path", "")
        return "".join(difflib.unified_diff(_lines(str(a["old_text"])), _lines(str(a["new_text"])), f"a/{path}", f"b/{path}"))
    if item.get("tool") == "script.create" and "content" in a:
        return "".join("+" + ln for ln in str(a["content"]).splitlines(True))
    kind = p.get("kind")
    if kind == "property":
        return f"{p.get('scene_path', '')} {p.get('node_path', '')}.{p.get('property', '')}: {json.dumps(p.get('old'), ensure_ascii=False)} → {json.dumps(p.get('new'), ensure_ascii=False)}"
    return json.dumps(p, ensure_ascii=False) if p else ""


def build(store, project_data_dir: Path | None, session_id: str, *, blobs=None, load_txn=None) -> dict | None:
    """The report as a dict (None for an unknown session). load_txn(txn_id) -> the transaction or None."""
    s = _session_row(store, session_id)
    if s is None:
        return None
    msgs = store.messages(session_id)
    # the developer's messages; "[GodotForge] ..." are the Runtime's own reminders to the model, not the developer's
    user_msgs = [_without_context(m.get("content")) for m in msgs if m.get("role") == "user" and isinstance(m.get("content"), str)
                 and not m["content"].startswith("[GodotForge]")]
    finals = [m.get("content") for m in msgs if m.get("role") == "assistant" and m.get("content") and not m.get("tool_calls")]
    requirement = {"text": _clip(user_msgs[0] if user_msgs else s.get("title")), "follow_ups": [_clip(u, 500) for u in user_msgs[1:20]]}

    plans = []
    for p in _records(store, "plan", session_id):
        plans.append({"plan_id": p["_id"], "state": p["_state"], "summary": _clip(p.get("summary"), 500),
                      **({"revision_of": p["revision_of"]} if p.get("revision_of") else {}),
                      "steps": [{"index": st.get("index"), "title": _clip(st.get("title"), 200), "status": st.get("status"),
                                 "files": st.get("files", [])} for st in p.get("steps", [])],
                      "acceptance": [_clip(a, 300) for a in p.get("acceptance", [])],
                      "tests": [{"test_id": t["test_id"], "title": t.get("title", ""), "scene": t.get("scene", ""),
                                 "assertions": [x.get("label", "") for x in t.get("steps", []) if x.get("do") == "assert"]}
                                for t in p.get("tests", [])]})

    questions = []
    for q in _records(store, "question", session_id):
        answer = q.get("answer") or {}
        label = next((o.get("label") for o in q.get("options", []) if o.get("id") == answer.get("option_id")), None)
        questions.append({"question_id": q["_id"], "checkpoint": q.get("checkpoint", ""), "question": _clip(q.get("question"), 1000),
                          "options": [_clip(o.get("label"), 200) for o in q.get("options", [])],
                          **({"recommended": q["recommended"]} if q.get("recommended") else {}),
                          "state": q["_state"],
                          **({"answer": {"option": label, "text": _clip(answer.get("text"), 500)}} if q["_state"] == "ANSWERED" else {})})

    steps = []
    for st in _steps(store, session_id):
        entry = {"step_id": st["step_id"], "title": _clip(st["title"], 200), "state": st["state"], "track": st.get("track", "editor"),
                 **({"plan_step": st["plan_step"]} if st.get("plan_step") else {}),
                 **({"checkpoint": st["policy"]["checkpoint"]} if (st.get("policy") or {}).get("checkpoint") else {}),
                 "items": []}
        for it in st["items"]:
            d = _diff_text(it, blobs)
            entry["items"].append({"tool": it.get("tool", ""), "summary": _clip(it.get("summary"), 300),
                                   "status": it.get("status", ""), "targets": it.get("targets", []),
                                   "diff": d[:MAX_DIFF_CHARS] + (tr("\n…（diff 过长，已截断）") if len(d) > MAX_DIFF_CHARS else "")})
        if st.get("txn_id") and load_txn is not None:
            t = load_txn(st["txn_id"])
            if t is not None:
                entry["transaction"] = {"txn_id": t["txn_id"], "state": t["state"], "candidate_sha256": t.get("candidate_sha256"),
                                        "files": [f.get("path") for f in t.get("files", [])]}
        steps.append(entry)

    execs = [{"request_id": x["_id"], "state": x["_state"], "levels": x.get("levels", []), "summary": _clip(x.get("summary"), 500)}
             for x in _records(store, "exec", session_id)]

    validations = []
    for v in _records(store, "validation", session_id):
        r = v.get("report") or {}
        failed = [{"test_id": t.get("test_id"), "label": a.get("label"), "message": _clip(a.get("message"), 300)}
                  for t in r.get("tests", []) for a in t.get("assertions", []) if a.get("status") != "passed"]
        validations.append({"report_id": v["_id"], "requested_by": v.get("requested_by", ""), "at": v["_at"],
                            "overall_status": r.get("overall_status"), "functional_validation": r.get("functional_validation", False),
                            "levels": {k: x.get("status") for k, x in (r.get("levels") or {}).items()},
                            "failed_assertions": failed[:20],
                            "issues": [{k: i[k] for k in ("level", "kind", "file", "line", "message") if k in i}
                                       for i in r.get("issues", []) if i.get("kind") != "warning"][:20],
                            "test_plan_sha256": r.get("test_plan_sha256"), "engine": (r.get("engine") or {}).get("version"),
                            "summary": _clip(r.get("summary"), 1000)})

    audit = _audit_entries(project_data_dir, session_id) if project_data_dir else []
    calls = [e for e in audit if e.get("kind") == "model_call"]
    by_model: dict[str, dict] = {}
    cost: dict[str, float] = {}
    for c in calls:
        key = f"{c.get('provider', '')}/{c.get('model', '')}"
        m = by_model.setdefault(key, {"provider": c.get("provider", ""), "model": c.get("model", ""), "calls": 0, "tokens_in": 0,
                                      "tokens_out": 0, "cached_in": 0, "egress": set()})
        m["calls"] += 1
        m["tokens_in"] += int(c.get("tokens_in") or 0)
        m["tokens_out"] += int(c.get("tokens_out") or 0)
        m["cached_in"] += int(c.get("cached_in") or 0)
        m["egress"].add(str(c.get("egress", "")))
        if c.get("currency") and c.get("cost"):
            cost[c["currency"]] = round(cost.get(c["currency"], 0.0) + float(c["cost"]), 6)
    redactions: dict[str, int] = {}
    for c in calls:
        for k, n in (c.get("redactions") or {}).items():
            redactions[k] = redactions.get(k, 0) + int(n)
    tools: dict[str, dict] = {}
    for e in audit:
        if e.get("kind") == "tool_call":
            t = tools.setdefault(e.get("tool", ""), {"tool": e.get("tool", ""), "calls": 0, "errors": {}})
            t["calls"] += 1
            if e.get("outcome") not in ("ok", "proposed", None):
                t["errors"][e["outcome"]] = t["errors"].get(e["outcome"], 0) + 1
    decisions = [{"at": e.get("at"), "method": e.get("method"), "what": tr(DECISION_TEXT[e["method"]]) if e.get("method") in DECISION_TEXT else e.get("method"),
                  **{k: e[k] for k in ("plan_id", "step_id", "txn_id", "question_id", "option_id", "action", "request_id",
                                       "decision", "report_id", "reason", "feedback", "text") if k in e}}
                 for e in audit if e.get("kind") == "decision"]

    report = {
        "session": {"session_id": s["id"], "mode": s["mode"], "state": s["state"], "provider": s.get("provider"),
                    "started_at": s["created_at"], "updated_at": s["updated_at"]},
        "requirement": requirement,
        "plans": plans, "questions": questions, "steps": steps, "exec_authorizations": execs, "validations": validations,
        "decisions": decisions,
        "tools": sorted(tools.values(), key=lambda t: -t["calls"]),
        "providers": {"models": [{**m, "egress": sorted(m["egress"])} for m in by_model.values()], "cost": cost,
                      "redactions": redactions, "budget_stops": [{"at": e.get("at"), "reason": e.get("reason")}
                                                                  for e in audit if e.get("kind") == "budget_stop"]},
        "final_answer": _clip(finals[-1] if finals else "", MAX_TEXT),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "notes": [tr("不含模型的推理过程，只有它的最终回答"), tr("已按内置规则脱敏：密钥、邮箱、本机路径")],
    }
    counts: dict[str, int] = {}
    return json.loads(egress.redact_text(json.dumps(report, ensure_ascii=False), egress.BUILTIN, counts))


# ---- Markdown ---------------------------------------------------------------------------------------------
STATUS_ZH = {"passed": "通过", "failed": "失败", "error": "出错", "incomplete": "不完整", "timed_out": "超时", "cancelled": "已取消",
             "skipped": "跳过", "not_run": "未运行"}


def _status(st) -> str:
    return tr(STATUS_ZH[st]) if st in STATUS_ZH else st


def _fence(text: str) -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}diff\n{text.rstrip()}\n{fence}"


def markdown(r: dict) -> str:
    """The report for reading, in the developer's language (i18n.tr; M10)."""
    sep = tr("、")
    s = r["session"]
    out = [tr("# 审计报告：{0}", s['session_id']), "",
           tr("- 模式：{0}　状态：{1}　模型：{2}", s['mode'], s['state'], s.get('provider') or '—'),
           tr("- 开始：{0}　最后更新：{1}　生成：{2}", s['started_at'], s['updated_at'], r['generated_at']), "",
           tr("## 需求"), "", r["requirement"]["text"] or tr("（无）"), ""]
    for f in r["requirement"]["follow_ups"]:
        out.append(tr("- 追问：{0}", f))
    out += ["", tr("## 计划"), ""]
    if not r["plans"]:
        out.append(tr("（没有计划）"))
    for p in r["plans"]:
        out.append(tr("### {0}（{1}{2}）", p['summary'], p['state'], tr("，调整后的版本") if p.get('revision_of') else ''))
        for st in p["steps"]:
            out.append(tr("{0}. {1} — {2}；文件：{3}", st['index'], st['title'], st['status'], sep.join(st['files']) or tr("无")))
        if p["acceptance"]:
            out.append("")
            out += [tr("- 验收：{0}", a) for a in p["acceptance"]]
        for t in p["tests"]:
            out.append(tr("- 功能测试 {0}「{1}」（{2}）：{3}", t['test_id'], t['title'], t['scene'], tr("；").join(t['assertions'])))
        out.append("")
    out += [tr("## 问答"), ""]
    if not r["questions"]:
        out.append(tr("（没有问题）"))
    for q in r["questions"]:
        ans = q.get("answer")
        a = (f"{ans['option'] or ''}{(tr('；') + ans['text']) if ans.get('text') else ''}" if ans else q["state"])
        out.append(tr("- [{0}] {1}\n  - 选项：{2}\n  - 回答：{3}", q['checkpoint'], q['question'], ' / '.join(q['options']), a))
    out += ["", tr("## 步骤与修改"), ""]
    if not r["steps"]:
        out.append(tr("（没有修改）"))
    for st in r["steps"]:
        out.append(tr("### {0}（{1}，{2}）", st['title'], st['state'], tr("批量事务") if st['track'] == 'batch' else tr("编辑器")))
        if st.get("transaction"):
            t = st["transaction"]
            out.append(tr("- 事务 {0}：{1}，候选 Hash {2}", t['txn_id'], t['state'], t.get('candidate_sha256') or '—'))
        for it in st["items"]:
            out.append(tr("- {0}（{1}，{2}）", it['summary'], it['tool'], it['status'] or '—'))
            if it["diff"]:
                out.append(_fence(it["diff"]))
        out.append("")
    out += [tr("## 执行授权与验证"), ""]
    for x in r["exec_authorizations"]:
        out.append(tr("- 执行授权 {0}（{1}）：{2}", x['request_id'], sep.join(x['levels']), x['state']))
    if not r["validations"]:
        out.append(tr("- 没有运行验证：**未做引擎验证**"))
    for v in r["validations"]:
        levels = tr("，").join(f"{k} {_status(st)}" for k, st in v["levels"].items())
        who = tr("开发者发起") if v['requested_by'] == 'developer' else tr("AI发起")
        out.append(tr("- {0} {1}：**{2}**（{3}）", v['at'], who, _status(v['overall_status']), levels)
                   + ("" if v["functional_validation"] else tr("；**未做功能验证**")))
        for a in v["failed_assertions"]:
            out.append(tr("  - 未通过：{0} — {1}", a['label'], a['message']))
        for i in v["issues"][:10]:
            where = f"{i['file']}:{i['line']}" if i.get("line") else i.get("file", "")
            out.append(f"  - {i['level']} {i['kind']} {where} {i['message']}")
    out += ["", tr("## 开发者的决定"), ""]
    if not r["decisions"]:
        out.append(tr("（没有）"))
    for d in r["decisions"]:
        extra = tr("，").join(f"{k}={d[k]}" for k in ("option_id", "action", "decision", "reason", "feedback", "text") if k in d)
        out.append(f"- {d['at']} {d['what']}" + (tr("（{0}）", extra) if extra else ""))
    out += ["", tr("## 工具调用"), ""]
    for t in r["tools"]:
        errs = tr("，").join(f"{k} × {n}" for k, n in t["errors"].items())
        out.append(f"- {t['tool']} × {t['calls']}" + (tr("（失败：{0}）", errs) if errs else ""))
    pv = r["providers"]
    out += ["", tr("## Provider 与费用"), ""]
    for m in pv["models"]:
        out.append(tr("- {0} / {1}：调用 {2} 次，输入 {3} tokens（缓存命中 {4}），输出 {5} tokens，外发方式 {6}",
                      m['provider'], m['model'] or '—', m['calls'], m['tokens_in'], m['cached_in'], m['tokens_out'],
                      sep.join(m['egress'])))
    out.append(tr("- 费用：") + (tr("，").join(f"{v:.4f} {k}" for k, v in pv["cost"].items()) if pv["cost"] else tr("无（本地模型或未计价）")))
    if pv["redactions"]:
        out.append(tr("- 外发前脱敏：") + tr("，").join(f"{k} × {n}" for k, n in pv["redactions"].items()))
    for b in pv["budget_stops"]:
        out.append(tr("- 预算停止：{0} {1}", b['at'], b['reason']))
    out += ["", tr("## AI 的最终回答"), "", r["final_answer"] or tr("（无）"), "", "---", ""]
    out += [f"- {n}" for n in r["notes"]]
    return "\n".join(out) + "\n"
