"""Context selection v1 (ROADMAP A2-4, DESIGN 8.4): fit what a model sees to its profile.

The profile's strategy_hints (providers/profiles.py) decide:
- tools    - "coarse" (large-context models) sees every tool of the mode; "normal" / "fine" drop the
             tools that are rarely needed unless the question mentions what they are for, and in
             ask / suggest mode drop editor.context (the editor context is already in the question).
             A dropped tool is not forbidden: the gateway still accepts a call to any tool of the mode.
- context  - the editor context in the question: only the active scene (never the whole
             open_scenes list), the newest errors with short backtraces;
- history  - earlier turns of a follow-up: tool results from earlier turns are replaced by a short
             note first; if still over budget the oldest turns are dropped. The current question and
             the developer's own words are never cut;
- this run - when the messages of the current run outgrow the budget, the oldest tool results of
             this run (not the latest turn) are replaced by a note telling the model to re-read.
Token counts are estimates (no tokenizer per provider): ASCII ~4 chars per token, other characters
~1 token each. The estimate only has to be in the right range to keep a run inside the budget."""

from __future__ import annotations

import json
import re

ALWAYS = {"scene.inspect", "node.inspect", "script.read", "errors.read", "project.index", "project.refs", "lsp.diagnostics",
          "script.edit", "script.create", "node.add", "node.set_property", "signal.connect", "script.attach"}
ON_DEMAND = {
    "scene.create": re.compile(r"新建场景|创建场景|新场景|\.tscn|scene", re.I),
    "node.reparent": re.compile(r"移到|移动|挪到|父节点|层级|reparent|parent", re.I),
    "resource.assign": re.compile(r"资源|纹理|贴图|图片|形状|材质|音效|音频|字体|texture|shape|material|stream|font|\.tres|\.png|\.wav|\.ogg", re.I),
    "editor.context": re.compile(r"当前编辑器|编辑器状态|选中", re.I),
}
OMITTED_NOTE = "（较少用到的工具没有列出：{names}。需要时可以直接调用，参数按工具名的常规含义给出。）"
STUB = "[较早的工具结果已省略以节省上下文（原 {n} 字符）；需要时请重新调用 {tool}]"


def estimate_tokens(obj) -> int:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    ascii_chars = sum(1 for c in s if ord(c) < 128)
    return ascii_chars // 4 + (len(s) - ascii_chars) + 1


# ---- tools ------------------------------------------------------------------------------
def select_tools(names: list[str], mode: str, hints: dict, question: str) -> tuple[list[str], list[str]]:
    """(offered, omitted) tool names for this run."""
    if hints.get("plan_granularity", "coarse") == "coarse":
        return list(names), []
    offered, omitted = [], []
    for n in names:
        keep = n in ALWAYS or (n in ON_DEMAND and ON_DEMAND[n].search(question or ""))
        if n == "editor.context" and mode == "execute":
            keep = True   # execute mode changes the editor; the context in the question goes stale
        if n not in ALWAYS and n not in ON_DEMAND:
            keep = True   # tools this module does not know about are never hidden
        (offered if keep else omitted).append(n)
    return offered, omitted


# ---- editor context ---------------------------------------------------------------------
def compact_context(ctx: dict, hints: dict) -> dict:
    if not isinstance(ctx, dict):
        return {}
    coarse = hints.get("plan_granularity") == "coarse"
    out = {k: v for k, v in ctx.items() if k not in ("open_scenes", "recent_errors", "selection")}
    others = [s for s in ctx.get("open_scenes") or [] if s and s != ctx.get("active_scene")]
    if others:
        out["other_open_scenes"] = len(others)   # a count only (DESIGN 8.4); scene.inspect can open them
    sel = list(ctx.get("selection") or [])
    out["selection"] = sel[:10] + ([f"...（另有 {len(sel) - 10} 个）"] if len(sel) > 10 else [])
    errors = list(ctx.get("recent_errors") or [])
    keep = errors[-(10 if coarse else 5):]
    out["recent_errors"] = [{**e, "script_backtrace": (e.get("script_backtrace") or [])[:(8 if coarse else 3)]}
                            for e in keep if isinstance(e, dict)]
    if len(errors) > len(keep):
        out["older_errors_omitted"] = len(errors) - len(keep)
    return out


# ---- history and the current run -------------------------------------------------------
def _stub(msg: dict, names: dict[str, str]) -> dict:
    content = msg.get("content") or ""
    if len(content) <= 200:
        return msg
    return {**msg, "content": STUB.format(n=len(content), tool=names.get(msg.get("tool_call_id"), "该工具"))}


def _call_names(messages: list[dict]) -> dict[str, str]:
    names = {}
    for m in messages:
        for c in m.get("tool_calls") or []:
            fn = c.get("function") or {}
            names[c.get("id")] = fn.get("name") or c.get("name") or ""
    return names


def _turns(history: list[dict]) -> list[list[dict]]:
    """Split a history into turns, each starting at a user message."""
    turns: list[list[dict]] = []
    for m in history:
        if m.get("role") == "user" or not turns:
            turns.append([])
        turns[-1].append(m)
    return turns


def fit_history(history: list[dict], budget: int) -> tuple[list[dict], dict]:
    """Earlier turns of the session within `budget` tokens. Returns (history, stats)."""
    stats = {"history_tokens_before": estimate_tokens(history), "stubbed": 0, "dropped_turns": 0}
    if stats["history_tokens_before"] <= budget:
        stats["history_tokens_after"] = stats["history_tokens_before"]
        return list(history), stats
    names = _call_names(history)
    turns = []
    for turn in _turns(history):
        new = []
        for m in turn:
            if m.get("role") == "tool":
                s = _stub(m, names)
                stats["stubbed"] += s is not m
                new.append(s)
            else:
                new.append(m)
        turns.append(new)
    while len(turns) > 1 and estimate_tokens([m for t in turns for m in t]) > budget:
        turns.pop(0)
        stats["dropped_turns"] += 1
    out = [m for t in turns for m in t]
    if stats["dropped_turns"]:
        out.insert(0, {"role": "user", "content": f"[更早的 {stats['dropped_turns']} 轮对话已省略以节省上下文]"})
        out.insert(1, {"role": "assistant", "content": "好的。"})
    stats["history_tokens_after"] = estimate_tokens(out)
    return out, stats


def compact_run(messages: list[dict], first_new: int, budget: int) -> int:
    """In place: if the conversation is over budget, stub this run's oldest tool results, keeping the
    latest turn's results intact. Returns how many were stubbed."""
    if estimate_tokens(messages) <= budget:
        return 0
    last_assistant = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=len(messages))
    names = _call_names(messages)
    n = 0
    for i in range(first_new, last_assistant):
        m = messages[i]
        if m.get("role") == "tool" and not str(m.get("content", "")).startswith("[较早的工具结果已省略"):
            s = _stub(m, names)
            if s is not m:
                messages[i] = s
                n += 1
                if estimate_tokens(messages) <= budget:
                    break
    return n
