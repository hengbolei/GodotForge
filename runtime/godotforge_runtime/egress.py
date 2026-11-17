"""Egress control (ROADMAP A4-3, DESIGN 11.3): what leaves this machine for a cloud model.

Modes, per project (Store.egress): confirm - content is sent as it is, each cloud provider confirmed once;
redact - the same, but every message is redacted first; deny - no project content leaves the machine (the
server refuses the task, and the loop refuses the call again right before it would be made).

Redaction works on a copy of the messages, right before the provider call: the session history keeps the
real text (tools need it), only what is sent is redacted. Built-in rules (a placeholder per rule):
  secret       API keys and tokens of well-known shapes (sk-..., AKIA..., ghp_..., xox?-..., JWT), private
               key blocks, and the value in  key/secret/token/password = "..."
  email        e-mail addresses
  local_path   absolute paths on this machine (C:\\..., /Users/<name>/..., /home/<name>/...); res:// paths
               are project paths and stay
plus the project's own rules: godotforge.toml  [egress.redact]  name = "regular expression".
A redacted line that the model wants to edit no longer matches (old_text): the edit fails safely.

The last content actually sent (after redaction) is kept per project for egress.last (the Dock shows it).
The audit log (audit/<date>.jsonl in the project's data directory) records model calls, tool calls and the
developer's decisions, with the built-in rules applied and no model reasoning."""

from __future__ import annotations

import copy
import datetime
import json
import re
import threading
import tomllib
from pathlib import Path

from . import logs

PLACEHOLDER = "[已脱敏:{}]"
_KEY_VALUE = re.compile(r"(?i)\b((?:api[_-]?key|secret|token|password|passwd|access[_-]?key)\w*)(\s*[:=]\s*[\"']?)"
                        r"([A-Za-z0-9_\-./+=]{8,})")
_CJK_PUNCT = "，。；：、！？（）【】「」《》“”‘’　"
BUILTIN: list[tuple[str, re.Pattern]] = [
    ("secret", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    ("secret", re.compile(r"\b(?:sk|pk|rk)-(?:[A-Za-z0-9]+-)*[A-Za-z0-9_\-]{16,}")),
    ("secret", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("secret", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("secret", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("secret", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    # a path ends at whitespace, a quote, or full-width punctuation (Chinese text has no space after a path, M5)
    ("local_path", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/](?:[^\s\"'<>|*?\n" + _CJK_PUNCT + r"]*)")),
    ("local_path", re.compile(r"(?<![A-Za-z0-9:/])/(?:Users|home)/[^\s\"'<>|*?\n/" + _CJK_PUNCT + r"]+(?:/[^\s\"'<>|*?\n"
                              + _CJK_PUNCT + r"]*)?")),
]
MAX_PROJECT_RULES = 32
MAX_TEXT = 20000
MAX_MESSAGES = 400


# ---- rules ----------------------------------------------------------------------------------------
def project_rules(project_root: str | None) -> list[tuple[str, re.Pattern]]:
    """godotforge.toml [egress.redact]: name = "pattern". Invalid entries are skipped (and logged), never fatal."""
    if not project_root:
        return []
    f = Path(project_root) / "godotforge.toml"
    try:
        table = tomllib.loads(f.read_text(encoding="utf-8")).get("egress", {}).get("redact", {})
    except FileNotFoundError:
        return []
    except (OSError, tomllib.TOMLDecodeError) as e:
        logs.get().warning("godotforge.toml unreadable for redaction rules: %s", e)
        return []
    out = []
    for name, pattern in list(table.items())[:MAX_PROJECT_RULES]:
        if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", name) and isinstance(pattern, str)
                and 0 < len(pattern) <= 300):
            logs.get().warning("redaction rule %r ignored (name or pattern invalid)", name)
            continue
        try:
            out.append((name, re.compile(pattern)))
        except re.error as e:
            logs.get().warning("redaction rule %r ignored: %s", name, e)
    return out


def rules_for(project_root: str | None) -> list[tuple[str, re.Pattern]]:
    return BUILTIN + project_rules(project_root)


def rule_names(project_root: str | None) -> list[str]:
    return list(dict.fromkeys(n for n, _ in rules_for(project_root)))


def redact_text(text: str, rules, counts: dict[str, int]) -> str:
    def kv(m: re.Match) -> str:
        counts["secret"] = counts.get("secret", 0) + 1
        return m.group(1) + m.group(2) + PLACEHOLDER.format("secret")

    text = _KEY_VALUE.sub(kv, text)
    for name, rx in rules:
        def sub(m: re.Match, name=name) -> str:
            if m.group(0).startswith("[已脱敏:"):
                return m.group(0)
            counts[name] = counts.get(name, 0) + 1
            return PLACEHOLDER.format(name)
        text = rx.sub(sub, text)
    return text


def redact_messages(messages: list[dict], rules) -> tuple[list[dict], dict[str, int]]:
    """A redacted deep copy of the messages (content and tool-call arguments); counts per rule."""
    counts: dict[str, int] = {}
    out = copy.deepcopy(messages)
    for m in out:
        c = m.get("content")
        if isinstance(c, str):
            m["content"] = redact_text(c, rules, counts)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"] = redact_text(str(part.get("text", "")), rules, counts)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    part["text"] = redact_text(part["text"], rules, counts)
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") if isinstance(tc, dict) else None
            if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                fn["arguments"] = redact_text(fn["arguments"], rules, counts)
    return out, counts


# ---- what was sent last (egress.last) ---------------------------------------------------------------
_last: dict[tuple, dict] = {}


def _key(data_dir, project_root) -> tuple:
    return (str(data_dir), str(project_root or ""))


def record_sent(data_dir, project_root, *, provider: str, model: str, mode: str, messages: list[dict],
                counts: dict[str, int], tools: int) -> None:
    shown = []
    for m in messages[-MAX_MESSAGES:]:
        c = m.get("content")
        if isinstance(c, list):      # M6: a screenshot is shown as a placeholder, not as its data
            c = "\n".join(str(p.get("text", "")) if p.get("type") != "image" else f"[图片 {p.get('mime', '')}，{len(p.get('data', '')) * 3 // 4} 字节]"
                           for p in c if isinstance(p, dict))
        text = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False) if c is not None else ""
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            text += f"\n→ {fn.get('name', '')}({fn.get('arguments', '')})"
        role = m.get("role") if m.get("role") in ("system", "user", "assistant", "tool") else "user"
        item = {"role": role, "text": text[:MAX_TEXT]}
        if len(text) > MAX_TEXT:
            item["truncated"] = True
        shown.append(item)
    _last[_key(data_dir, project_root)] = {
        "available": True, "provider": provider, "model": model[:200] or provider, "mode": mode,
        "sent_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "redactions": [{"rule": r, "count": n} for r, n in sorted(counts.items())][:64],
        "messages": shown, "tools": tools}


def last_sent(data_dir, project_root) -> dict:
    return _last.get(_key(data_dir, project_root)) or {"available": False}


# ---- audit ------------------------------------------------------------------------------------------
_audit_lock = threading.Lock()


def audit(project_data_dir: Path | None, kind: str, **fields) -> None:
    """Append one entry to audit/<date>.jsonl. Text fields pass the built-in redaction; never raises."""
    if project_data_dir is None:
        return
    try:
        counts: dict[str, int] = {}
        clean = json.loads(redact_text(json.dumps(fields, ensure_ascii=False, default=str), BUILTIN, counts))
        now = datetime.datetime.now(datetime.timezone.utc)
        entry = {"at": now.isoformat(timespec="seconds"), "kind": kind, **clean}
        d = Path(project_data_dir) / "audit"
        d.mkdir(parents=True, exist_ok=True)
        with _audit_lock, open(d / f"{now.date().isoformat()}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:     # auditing never breaks a session
        logs.get().warning("audit entry %s not written: %s", kind, e)
