"""Past conversations (M8, protocol 2.13, feature `conversations`; docs/design/FRONTEND.md 4).

session.list    this project's conversations, most recently updated first, paged.
session.history one conversation as lines the Dock can show again: the developer's words, the AI's answers, tool
                lines, notes and the cards' one-line outcomes - never the prompts or tool results in full.

Built from what the Runtime already stores per project (storage/db.py): sessions, task events, card records, steps.
The developer's words are recorded per task as a `turn` record (kind "turn") anchored to the event sequence at the
time, so they fall exactly between the right answers. Conversations saved before that have no turn records: their
words come from the stored user messages (the editor context in front of them removed), first message first.
Cards are placed by time (one-second resolution) among the events. Nothing here leaves this machine.
"""

from __future__ import annotations

import json

from .i18n import tr

MAX_ITEMS = 2000
MAX_TEXT = 8000

PLAN_STATE = {"PROPOSED": "待确认", "CONFIRMED": "执行中", "REVISION_REQUESTED": "已要求调整", "REJECTED": "已拒绝",
              "COMPLETED": "已完成", "ABANDONED": "已放弃"}
STEP_STATE = {"PROPOSED": "待审查", "APPLIED": "已应用", "REJECTED": "已拒绝", "TAKEN_OVER": "你自己修改",
              "UNDONE": "已撤销", "PARTIALLY_UNDONE": "部分撤销", "FAILED": "应用失败，项目没有变化",
              "CONFLICTED": "内容已变化，未应用", "SKIPPED": "已跳过"}
STEP_MARK = {"APPLIED": "✓", "REJECTED": "✗", "UNDONE": "↶", "SKIPPED": "↷", "TAKEN_OVER": "✎", "FAILED": "✗"}
VALIDATION_STATUS = {"passed": "验证通过", "failed": "验证失败", "error": "验证出错", "incomplete": "验证不完整",
                     "timed_out": "验证超时", "cancelled": "验证已取消"}
WAITING_RECORDS = {"plan": "PROPOSED", "question": "ASKED", "exec": "ASKED"}


# ---- the developer's words --------------------------------------------------------------------------
def record_turn(store, session_id: str, text: str, touchpoint: dict | None) -> None:
    """At task.start: what the developer said, and after which event it goes."""
    n = store.conn.execute("SELECT COUNT(*) FROM records WHERE kind='turn' AND session_id=?", (session_id,)).fetchone()[0]
    after = store.conn.execute("SELECT COALESCE(MAX(sequence), 0) FROM events WHERE session_id=?", (session_id,)).fetchone()[0]
    data = {"text": text[:MAX_TEXT], "after_sequence": int(after)}
    if touchpoint and touchpoint.get("kind"):
        data["touchpoint"] = str(touchpoint["kind"])[:40]
    store.save_record("turn", f"{session_id}:{n + 1}", session_id, "SAID", data)


def without_context(text: str) -> str:
    """A stored user message without the editor context (and touchpoint note) agent/loop.py puts in front of it."""
    i = text.find("编辑器上下文：")   # i18n: keep (agent/loop.py writes it, in Chinese)
    if i >= 0:
        j = text.find("\n\n", i)
        return text[j + 2:] if j >= 0 else ""
    return text


# ---- session.list ------------------------------------------------------------------------------------
def list_sessions(store, *, limit: int = 50, before: str | None = None, running: set[str] | frozenset = frozenset()) -> dict:
    limit = max(1, min(int(limit), 200))
    sql = "SELECT id, mode, state, provider, title, created_at, updated_at FROM sessions"
    args: list = []
    if before:
        at, _, sid = before.partition("|")
        sql += " WHERE (updated_at < ?) OR (updated_at = ? AND id < ?)"
        args += [at, at, sid]
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
    rows = store.conn.execute(sql, (*args, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    waiting = _waiting_sessions(store, [r[0] for r in rows])
    out = []
    for sid, mode, state, provider, title, created, updated in rows:
        out.append({"session_id": sid, "title": without_context(title or "")[:200].strip(), "mode": mode,
                    "state": state, "waiting": sid in waiting or state == "WAITING_FOR_DEVELOPER",
                    "running": sid in running, "provider": provider, "created_at": created, "updated_at": updated})
        if str(provider or "").startswith("mcp:"):   # M9: a session an MCP client drove (its provider column is the source)
            out[-1]["source"] = provider[:80]
    nxt = f"{rows[-1][6]}|{rows[-1][0]}" if more and rows else None
    return {"sessions": out, "next": nxt}


def _waiting_sessions(store, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    found: set[str] = set()
    for kind, state in WAITING_RECORDS.items():
        found |= {r[0] for r in store.conn.execute(
            f"SELECT DISTINCT session_id FROM records WHERE kind=? AND state=? AND session_id IN ({marks})",
            (kind, state, *ids)).fetchall()}
    found |= {r[0] for r in store.conn.execute(
        f"SELECT DISTINCT session_id FROM steps WHERE state='PROPOSED' AND session_id IN ({marks})", ids).fetchall()}
    return found


# ---- session.history ---------------------------------------------------------------------------------
def history(store, session_id: str) -> dict | None:
    row = store.conn.execute("SELECT id, state, title FROM sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        return None
    entries: list[tuple] = []   # (time, order, sequence, item): events by sequence; cards by time; turns by sequence
    events = store.conn.execute("SELECT sequence, type, payload, created_at FROM events WHERE session_id=? ORDER BY sequence",
                                (session_id,)).fetchall()
    answer: list[str] = []
    answer_at = ("", 0)

    def close_answer():
        if answer:
            entries.append((answer_at[0], 1, answer_at[1], {"kind": "assistant", "text": "".join(answer)[:MAX_TEXT]}))
            answer.clear()

    for seq, type_, payload, at in events:
        p = json.loads(payload)
        msg = str(p.get("message", ""))
        if type_ == "text_delta":
            if not answer:
                answer_at = (at, seq)
            answer.append(str(p.get("text", "")))
            continue
        close_answer()
        item = None
        if type_ == "tool_finished":
            item = {"kind": "tool", "text": msg}
        elif type_ in ("step_state", "error"):
            item = {"kind": "note", "text": msg, "tone": "warning"}
        elif type_ == "budget":
            item = {"kind": "note", "text": msg, "tone": "info"}
        elif type_ == "session_state" and msg in ("cancelled", "failed"):
            item = {"kind": "note", "text": tr("已取消") if msg == "cancelled" else tr("未完成"), "tone": "warning"}
        if item is not None:
            item["text"] = item["text"][:MAX_TEXT]
            entries.append((at, 1, seq, item))
    close_answer()

    turns = store.conn.execute("SELECT data, updated_at FROM records WHERE kind='turn' AND session_id=? ORDER BY rowid",
                               (session_id,)).fetchall()
    if turns:
        for data, at in turns:
            d = json.loads(data)
            item = {"kind": "user", "text": str(d.get("text", ""))[:MAX_TEXT]}
            if d.get("touchpoint"):
                item["touchpoint"] = d["touchpoint"]
            # just after the event it was said after: sequence + 0.5 sorts it between that event and the next
            entries.append((None, 0, int(d.get("after_sequence", 0)) + 0.5, item))
    else:   # saved before turns were recorded: the first message first, follow-ups after everything
        said = [without_context(str(m.get("content", ""))) for m in store.messages(session_id)
                if m.get("role") == "user" and isinstance(m.get("content"), str) and not str(m["content"]).startswith("[")]
        if not said and row[2]:
            said = [without_context(row[2])]
        for i, text in enumerate(said):
            entries.append((None, 0, 0.5 if i == 0 else 10 ** 9 + i, {"kind": "user", "text": text[:MAX_TEXT]}))

    for at, text in _card_lines(store, session_id):
        entries.append((at, 2, None, {"kind": "card", "text": text[:MAX_TEXT]}))

    items = [e[3] for e in _ordered(entries, events)]
    truncated = len(items) > MAX_ITEMS
    if truncated:
        items = items[-MAX_ITEMS:]
    return {"session_id": session_id, "title": without_context(row[2] or "")[:200].strip(), "state": row[1],
            "items": items, "truncated": truncated}


def _ordered(entries: list[tuple], events) -> list[tuple]:
    """Events and turns by sequence; a card after the last event at or before its time (seconds)."""
    seq_at = [(s, at) for s, _t, _p, at in events]

    def seq_for_time(at: str) -> float:
        last = 0
        for s, t in seq_at:
            if t <= at:
                last = s
            else:
                break
        return last + 0.25   # right after that event, before a turn said after it (+0.5)

    keyed = []
    for i, (at, order, seq, item) in enumerate(entries):
        key = seq if seq is not None else seq_for_time(at)
        keyed.append((key, i, (at, order, seq, item)))
    keyed.sort(key=lambda k: (k[0], k[1]))
    return [k[2] for k in keyed]


def _card_lines(store, session_id: str) -> list[tuple[str, str]]:
    """(time, one-line outcome) for each card of the session, worded as the Dock's cards word their summary()."""
    out: list[tuple[str, str]] = []
    rows = store.conn.execute("SELECT kind, state, data, updated_at FROM records WHERE session_id=? AND kind IN "
                              "('plan','question','exec','validation') ORDER BY rowid", (session_id,)).fetchall()
    for kind, state, data, at in rows:
        d = json.loads(data)
        if kind == "plan":
            out.append((at, tr("📋 计划（{0}）：{1}", tr(PLAN_STATE.get(state, state)), d.get('summary', ''))))
        elif kind == "question":
            out.append((at, _question_line(state, d)))
        elif kind == "exec":
            out.append((at, {"GRANTED": tr("✓ 已允许运行项目代码"), "DENIED": tr("✗ 没有允许运行项目代码"),
                             "CANCELLED": tr("✗ 运行请求已取消")}.get(state, tr("▶ 运行项目代码：") + str(d.get("summary", ""))[:60])))
        elif kind == "validation":
            r = d.get("report", {})
            status = str(r.get("overall_status", state))
            out.append((at, ("✓ " if status == "passed" else "✗ ") + tr(VALIDATION_STATUS.get(status, status))
                        + tr("：") + str(r.get("summary", ""))[:80]))
    for step_id, state, title, at in store.conn.execute(
            "SELECT step_id, state, title, updated_at FROM steps WHERE session_id=? ORDER BY created_at, rowid", (session_id,)):
        out.append((at, tr("{0} 修改组：{1}（{2}）", STEP_MARK.get(state, '·'), title, tr(STEP_STATE.get(state, state)))))
    return out


def _question_line(state: str, d: dict) -> str:
    items = d.get("questions") or []
    title = tr("{0} 个问题", len(items)) if items else str(d.get("question", ""))
    if state != "ANSWERED":
        return tr("？{0}", title) if state == "ASKED" else tr("✗ {0}（已取消）", title)
    answer = d.get("answer", {}) or {}

    def label(q: dict, option_id) -> str:
        for o in q.get("options", []):
            if option_id is not None and str(o.get("id")) == str(option_id):
                return str(o.get("label", ""))
        return ""

    if items:
        by_id = {str(a.get("id")): a for a in answer.get("answers", [])}
        parts = []
        for q in items:
            a = by_id.get(str(q.get("id")), {})
            parts.append(label(q, a.get("option_id")) or str(a.get("text", "")))
        said = tr("；").join(p for p in parts if p)
    else:
        lab = label(d, answer.get("option_id"))
        text = str(answer.get("text", ""))
        said = lab + (tr("；") if lab and text else "") + text
    return f"✓ {title} → {said or tr('已回答')}"
