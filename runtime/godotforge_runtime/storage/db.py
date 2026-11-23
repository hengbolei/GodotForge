"""Per-project SQLite store: sessions, ordered events (for resume), conversation messages, file index."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .index import ProjectIndex

SCHEMA_VERSION = 1
STEP_META = ("in_run", "plan_id", "plan_step", "policy", "verification", "reason", "source", "semantic")   # optional step fields kept as JSON

_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    provider TEXT,
    title TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    sequence INTEGER NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, sequence)
);
CREATE TABLE IF NOT EXISTS tool_requests (
    request_id TEXT PRIMARY KEY,
    session_id TEXT,
    tool TEXT NOT NULL,
    args_sha256 TEXT NOT NULL,
    state TEXT NOT NULL,          -- started | done | failed | unknown
    outcome TEXT,                 -- JSON: the result, or {"error": ..., "message": ...}
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    step_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    state TEXT NOT NULL,          -- PROPOSED | APPLIED | REJECTED | TAKEN_OVER | UNDONE | PARTIALLY_UNDONE | FAILED | CONFLICTED
    title TEXT NOT NULL,
    meta TEXT,                    -- JSON: optional fields (STEP_META)
    items TEXT NOT NULL,          -- JSON: [{item_id, tool, arguments, summary, status, proposed, actual?, ...}]
    undo TEXT,                    -- JSON: edit.apply result "undo", once applied
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
    kind TEXT NOT NULL,           -- plan | question
    id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    state TEXT NOT NULL,
    data TEXT NOT NULL,           -- JSON
    updated_at TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE TABLE IF NOT EXISTS messages (
    session_id TEXT NOT NULL REFERENCES sessions(id),
    idx INTEGER NOT NULL,
    message TEXT NOT NULL,
    PRIMARY KEY (session_id, idx)
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(_DDL)
        self.conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        if "meta" not in {r[1] for r in self.conn.execute("PRAGMA table_info(steps)")}:   # stores created before M3
            self.conn.execute("ALTER TABLE steps ADD COLUMN meta TEXT")
        self.conn.commit()
        self.index = ProjectIndex(self.conn)

    def close(self) -> None:
        self.conn.close()

    # sessions
    def create_session(self, session_id: str, mode: str, provider: str | None, title: str) -> None:
        now = _now()
        self.conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
                          (session_id, mode, "ACTIVE", provider, title[:200], now, now))
        self.conn.commit()

    def set_state(self, session_id: str, state: str) -> None:
        self.conn.execute("UPDATE sessions SET state=?, updated_at=? WHERE id=?", (state, _now(), session_id))
        self.conn.commit()

    def session(self, session_id: str) -> dict | None:
        row = self.conn.execute("SELECT id, mode, state, provider, title FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(zip(("id", "mode", "state", "provider", "title"), row)) if row else None

    # events
    def append_event(self, session_id: str, type_: str, payload: dict) -> int:
        cur = self.conn.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM events WHERE session_id=?", (session_id,))
        seq = cur.fetchone()[0]
        self.conn.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                          (session_id, seq, type_, json.dumps(payload, ensure_ascii=False), _now()))
        self.conn.commit()
        return seq

    def events_after(self, session_id: str, after: int) -> list[tuple[int, str, dict]]:
        rows = self.conn.execute("SELECT sequence, type, payload FROM events WHERE session_id=? AND sequence>? ORDER BY sequence",
                                 (session_id, after)).fetchall()
        return [(s, t, json.loads(p)) for s, t, p in rows]

    # conversation
    def append_message(self, session_id: str, message: dict) -> None:
        cur = self.conn.execute("SELECT COALESCE(MAX(idx), -1) + 1 FROM messages WHERE session_id=?", (session_id,))
        self.conn.execute("INSERT INTO messages VALUES (?,?,?)",
                          (session_id, cur.fetchone()[0], json.dumps(message, ensure_ascii=False)))
        self.conn.commit()

    # tool requests (A2-1): request_id -> outcome, so a retried call is never executed twice
    def tool_request(self, request_id: str) -> dict | None:
        row = self.conn.execute("SELECT request_id, session_id, tool, args_sha256, state, outcome, attempts FROM tool_requests "
                                "WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        return {"request_id": row[0], "session_id": row[1], "tool": row[2], "args_sha256": row[3], "state": row[4],
                "outcome": json.loads(row[5]) if row[5] else None, "attempts": row[6]}

    def begin_tool_request(self, request_id: str, session_id: str | None, tool: str, args_sha256: str) -> int:
        """Record an attempt; returns the attempt number (1 for the first)."""
        with self.conn:
            self.conn.execute(
                "INSERT INTO tool_requests(request_id, session_id, tool, args_sha256, state, attempts, updated_at) "
                "VALUES (?,?,?,?,'started',1,?) ON CONFLICT(request_id) DO UPDATE SET state='started', "
                "attempts=attempts+1, updated_at=excluded.updated_at", (request_id, session_id, tool, args_sha256, _now()))
        return self.tool_request(request_id)["attempts"]

    def finish_tool_request(self, request_id: str, state: str, outcome: dict) -> None:
        with self.conn:
            self.conn.execute("UPDATE tool_requests SET state=?, outcome=?, updated_at=? WHERE request_id=?",
                              (state, json.dumps(outcome, ensure_ascii=False), _now(), request_id))

    # change groups (A2-2): one row per proposed step
    def save_step(self, step: dict) -> None:
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO steps(step_id, session_id, state, title, items, undo, meta, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(step_id) DO UPDATE SET state=excluded.state, items=excluded.items, undo=excluded.undo, "
                "meta=excluded.meta, updated_at=excluded.updated_at",
                (step["step_id"], step["session_id"], step["state"], step["title"],
                 json.dumps(step["items"], ensure_ascii=False),
                 json.dumps(step["undo"], ensure_ascii=False) if step.get("undo") is not None else None,
                 json.dumps({k: step[k] for k in STEP_META if k in step}, ensure_ascii=False), now, now))

    def step(self, step_id: str) -> dict | None:
        row = self.conn.execute("SELECT step_id, session_id, state, title, items, undo, meta FROM steps WHERE step_id=?",
                                (step_id,)).fetchone()
        if row is None:
            return None
        return {"step_id": row[0], "session_id": row[1], "state": row[2], "title": row[3], "items": json.loads(row[4]),
                "undo": json.loads(row[5]) if row[5] else None, **(json.loads(row[6]) if row[6] else {})}

    def proposed_steps(self, session_id: str) -> list[str]:
        """Change groups of a session still waiting for the developer's review (M7: such a session is busy)."""
        return [r[0] for r in self.conn.execute("SELECT step_id FROM steps WHERE session_id=? AND state='PROPOSED'",
                                                (session_id,))]

    # plans and questions (M3): what a session is waiting for, and what was decided
    def save_record(self, kind: str, id_: str, session_id: str, state: str, data: dict) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO records(kind, id, session_id, state, data, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(kind, id) DO UPDATE SET state=excluded.state, data=excluded.data, updated_at=excluded.updated_at",
                (kind, id_, session_id, state, json.dumps(data, ensure_ascii=False), _now()))

    def record(self, kind: str, id_: str) -> dict | None:
        row = self.conn.execute("SELECT session_id, state, data FROM records WHERE kind=? AND id=?", (kind, id_)).fetchone()
        return None if row is None else {"session_id": row[0], "state": row[1], **json.loads(row[2])}

    def records(self, kind: str, state: str) -> list[dict]:
        rows = self.conn.execute("SELECT session_id, data FROM records WHERE kind=? AND state=? ORDER BY updated_at", (kind, state)).fetchall()
        return [{"session_id": r[0], **json.loads(r[1])} for r in rows]

    # egress policy (A1-4): per project, never per connection
    def egress(self) -> dict:
        rows = dict(self.conn.execute("SELECT key, value FROM meta WHERE key IN ('egress_mode', 'egress_granted')").fetchall())
        return {"mode": rows.get("egress_mode", "confirm"), "granted": json.loads(rows.get("egress_granted", "[]"))}

    def set_egress(self, mode: str | None = None, granted: list[str] | None = None) -> dict:
        with self.conn:
            if mode is not None:
                self.conn.execute("INSERT INTO meta(key, value) VALUES ('egress_mode', ?) "
                                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (mode,))
            if granted is not None:
                self.conn.execute("INSERT INTO meta(key, value) VALUES ('egress_granted', ?) "
                                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(sorted(set(granted))),))
        return self.egress()

    # budget (M4, A4-3): limits per project, spending per day
    def _meta_json(self, key: str, default):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def _set_meta_json(self, key: str, value) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (key, json.dumps(value)))

    # MCP access (M9, docs/design/MCP.md 3): off / read / suggest
    def mcp_access(self) -> str:
        access = self._meta_json("mcp_access", "off")
        return access if access in ("off", "read", "suggest") else "off"

    def set_mcp_access(self, access: str) -> str:
        self._set_meta_json("mcp_access", access)
        return self.mcp_access()

    def budget_limits(self) -> dict:
        return {"task": None, "day": None, "task_tokens": None, **self._meta_json("budget_limits", {})}

    def set_budget_limits(self, changes: dict) -> dict:
        limits = {**self.budget_limits(), **changes}
        self._set_meta_json("budget_limits", limits)
        return limits

    def spend(self, date: str) -> dict:
        """{"amounts": {currency: amount}, "tokens": n} spent on that day (UTC date)."""
        return {"amounts": {}, "tokens": 0, **self._meta_json(f"spend:{date}", {})}

    def add_spend(self, date: str, currency: str | None, amount: float, tokens: int) -> dict:
        s = self.spend(date)
        if currency:
            s["amounts"][currency] = s["amounts"].get(currency, 0.0) + amount
        s["tokens"] += tokens
        self._set_meta_json(f"spend:{date}", s)
        return s

    def messages(self, session_id: str) -> list[dict]:
        rows = self.conn.execute("SELECT message FROM messages WHERE session_id=? ORDER BY idx", (session_id,)).fetchall()
        return [json.loads(r[0]) for r in rows]
