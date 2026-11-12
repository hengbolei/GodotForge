"""M0 Provider smoke test (ROADMAP A0-2): tool calling, streaming, cancellation.

Usage: python -m godotforge_runtime.smoke_provider [--report docs/m0/provider_smoke_deepseek.json]
Reads DEEPSEEK_API_KEY from the environment; never prints or stores it."""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

from ..agent import tool_manifest
from ..providers import DEEPSEEK, OpenAICompatProvider

TOOL_PROMPT = [
    {"role": "system", "content": "你是 Godot 编辑器助手，只能通过工具操作场景。属性值必须是带类型的对象。"},
    {"role": "user", "content": "在当前场景根节点下添加一个名为 Hurtbox 的 Area2D 节点。"},
]


FAKE_EDITOR = {
    "editor.context": {"epoch": 2, "active_scene": "res://scenes/player.tscn", "selection": [],
                       "open_scenes": ["res://scenes/player.tscn"], "new_epoch": 2},
    "scene.inspect": {"scene_path": "res://scenes/player.tscn", "new_epoch": 2,
                      "nodes": [{"path": ".", "type": "CharacterBody2D", "owner_ok": True, "script": ""}]},
    "node.inspect": {"node_path": ".", "type": "CharacterBody2D", "properties": {}, "new_epoch": 2},
}


async def run() -> dict:
    p = OpenAICompatProvider(DEEPSEEK)
    report: dict = {"provider": DEEPSEEK.name, "model": DEEPSEEK.model, "base_url": DEEPSEEK.base_url, "checks": {}}
    if not p.available()[0]:
        report["skipped"] = f"{DEEPSEEK.key_env} not set"
        return report

    # 1. Tool calling, multi-turn against a simulated editor (repeat to estimate stability).
    #    Pass = every tool call is well-formed and the model eventually calls node.add correctly.
    runs = []
    for _ in range(5):
        t0 = time.perf_counter()
        messages = list(TOOL_PROMPT)
        trace, ok, malformed = [], False, 0
        try:
            for _turn in range(5):
                r = await p.generate(messages, tool_manifest())
                messages.append(r.raw_message)
                if not r.tool_calls:
                    break
                for c in r.tool_calls:
                    trace.append({"name": c.name, "arguments": c.arguments})
                    if c.parse_error or c.name not in FAKE_EDITOR and c.name != "node.add":
                        malformed += 1
                    if c.name == "node.add" and c.arguments.get("type") == "Area2D" and c.arguments.get("name") == "Hurtbox" \
                            and c.arguments.get("parent_path") in (".", "", "Player", "/root/Player"):
                        ok = True
                        result = {"node_path": "Hurtbox", "new_epoch": 3}
                    else:
                        result = FAKE_EDITOR.get(c.name, {"error": "UNSUPPORTED_OPERATION"})
                    messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result, ensure_ascii=False)})
                if ok:
                    break
            runs.append({"ok": ok and malformed == 0, "turns": len([m for m in messages if m.get("role") == "assistant"]),
                         "malformed_calls": malformed, "ms": round((time.perf_counter() - t0) * 1000), "trace": trace})
        except Exception as e:
            runs.append({"ok": False, "error": f"{type(e).__name__}: {e}", "trace": trace})
    report["checks"]["tool_calling"] = {"passed": sum(r["ok"] for r in runs), "total": len(runs), "runs": runs}

    # 2. Streaming
    t0 = time.perf_counter()
    first = None
    chunks = 0
    try:
        async for _ in p.stream_text([{"role": "user", "content": "用三句话介绍 Godot 的场景树。"}]):
            chunks += 1
            first = first or round((time.perf_counter() - t0) * 1000)
        report["checks"]["streaming"] = {"ok": chunks > 1, "chunks": chunks, "first_token_ms": first,
                                         "total_ms": round((time.perf_counter() - t0) * 1000)}
    except Exception as e:
        report["checks"]["streaming"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # 3. Cancellation: stop after 3 chunks and close the connection
    t0 = time.perf_counter()
    got = 0
    try:
        async for _ in p.stream_text([{"role": "user", "content": "写一篇 800 字的文章，介绍游戏引擎的发展史。"}], max_chunks=3):
            got += 1
        report["checks"]["cancellation"] = {"ok": got == 3, "chunks_before_cancel": got,
                                            "ms_until_closed": round((time.perf_counter() - t0) * 1000)}
    except Exception as e:
        report["checks"]["cancellation"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args()
    report = asyncio.run(run())
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
