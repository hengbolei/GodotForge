"""M9 P9-1 live: an external agent driven by DeepSeek, using GodotForge only through MCP (scripts/m9_mcp.ps1 -Live).

Like scripts/m9_mcp_client.py it waits for the MCP configuration the editor copied and starts the bridge exactly as
it says. The difference: a model decides what to call. Its tools are exactly the MCP server's tools/list (converted
to function definitions); it gets no other way to the project. The task is a suggest-mode task: write a script and
submit it for review; the editor suite (the developer) applies it. Checks, the model's calls, tokens and cost go to
m9_client_result.json. The API key comes from the environment of this process only.

Usage: python scripts/m9_mcp_deepseek.py --work <dir>"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "scripts"))

from godotforge_runtime.budget import BudgetMeter  # noqa: E402
from godotforge_runtime.config import project_dir  # noqa: E402
from godotforge_runtime.providers import registry as provider_registry  # noqa: E402
from m9_mcp_client import Mcp, finish  # noqa: E402

NAME = "godotforge-deepseek-agent"
PATH = "res://m9_mcp_test/health.gd"
TASK = (f"在 Godot 工程中新建脚本 {PATH}：extends Node；导出变量 max_health（默认 100）；当前生命值 health 在 _ready 中设为 max_health；"
        "方法 take_damage(amount: int)：扣减生命值，不低于 0，降到 0 时发出信号 died（只发一次）；方法 heal(amount: int)：增加生命值，不超过 max_health。"
        "先看一下编辑器上下文，确认用法属于 Godot 4（不确定时用 api_lookup 查）。写好后用 changes_submit 交给开发者审查，"
        "然后用 changes_status（wait_seconds 设为 30）等待开发者的决定，直到不再是 proposed，最后用一两句话报告结果。")
SYSTEM = ("你是一个外部编程 agent，通过 MCP 使用 GodotForge 操作开发者在 Godot 4 编辑器中打开的工程。"
          "你只能调用提供给你的工具。编辑工具不会直接修改工程，只会加入待提交的修改组；修改必须经开发者审查。")
MAX_TURNS = 25


def to_function(t: dict) -> dict:
    return {"type": "function", "function": {"name": t["name"], "description": t["description"][:1024],
                                             "parameters": t["inputSchema"]}}


async def agent(mcp: Mcp, check, stats: dict) -> None:
    init = mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": NAME, "version": "1"}})
    check("initialize", init["result"]["protocolVersion"] == "2025-06-18")
    mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    tools = mcp.rpc("tools/list")["result"]["tools"]
    functions = [to_function(t) for t in tools]
    provider = provider_registry.get("deepseek")
    ok, why = provider.available()
    if not ok:
        raise RuntimeError(f"DeepSeek 不可用：{why}")
    prof = provider.profile()
    meter = BudgetMeter(None, prof.price)
    stats.update(model=prof.model, tools_offered=len(functions), turns=0, calls=[], tokens_in=0, tokens_out=0, cached_in=0)
    messages = [{"role": "system", "content": SYSTEM + "\n" + init["result"].get("instructions", "")},
                {"role": "user", "content": TASK}]
    for _ in range(MAX_TURNS):
        reply = await provider.generate(messages, functions)
        stats["turns"] += 1
        stats["cost"] = round(stats.get("cost", 0.0) + meter.add(reply.usage), 6)
        stats["currency"] = meter.currency
        stats["tokens_in"] += int(reply.usage.get("prompt_tokens", 0) or 0)
        stats["tokens_out"] += int(reply.usage.get("completion_tokens", 0) or 0)
        stats["cached_in"] += int(reply.usage.get("cache_read_tokens", 0) or 0)
        messages.append(reply.raw_message)
        if not reply.tool_calls:
            stats["final_text"] = reply.text[:1000]
            return
        for call in reply.tool_calls:
            out = mcp.call(call.name, call.arguments if isinstance(call.arguments, dict) else {})
            text = "\n".join(p.get("text", "") for p in out["content"] if p["type"] == "text")
            rec = {"name": call.name, "error": bool(out["isError"])}
            if call.name == "changes_submit" and not out["isError"]:
                stats["step_id"] = out["structuredContent"]["step_id"]
            if call.name == "changes_status" and not out["isError"]:
                rec["state"] = out["structuredContent"]["state"]
                stats["last_state"] = rec["state"]
            stats["calls"].append(rec)
            print(f"  {call.name} {'ERROR ' + text[:160] if out['isError'] else 'ok'}", flush=True)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": text[:30000]})
    stats["final_text"] = "（轮数用完）"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--timeout", type=float, default=150)
    a = ap.parse_args()
    checks: list[dict] = []
    stats: dict = {}

    def check(name, ok, detail=None):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} {'' if detail is None else detail}", flush=True)

    cfg_path = a.work / "m9_mcp_config.json"
    deadline = time.monotonic() + a.timeout
    while not cfg_path.exists() and time.monotonic() < deadline:
        time.sleep(0.3)
    if not cfg_path.exists():
        check("the editor copied the MCP configuration", False)
        return finish(a.work, checks)
    time.sleep(0.3)
    server = json.loads(cfg_path.read_text(encoding="utf-8"))["mcpServers"]["godotforge"]
    project = server["args"][server["args"].index("--project") + 1]
    t0 = time.monotonic()
    with open(a.work / "m9_bridge_stderr.log", "wb") as err:
        mcp = Mcp([server["command"], *server["args"]], err)
        try:
            asyncio.run(agent(mcp, check, stats))
        except Exception as e:
            check("the agent ran to the end", False, f"{type(e).__name__}: {e}"[:300])
        names = [c["name"] for c in stats.get("calls", [])]
        check("the model submitted its change group (changes_submit)", "changes_submit" in names, names)
        check("the model waited for the developer and saw: applied", stats.get("last_state") == "applied", stats.get("last_state"))
        try:
            back = mcp.call("script_read", {"path": PATH})
            text = back["content"][0]["text"] if not back["isError"] else ""
        except Exception as e:
            text = ""
            check("read the applied script back", False, str(e)[:200])
        need = ["max_health", "signal died", "func take_damage", "func heal", "died.emit"]
        check("the applied script does what was asked", all(n in text for n in need), [n for n in need if n not in text])
        mcp.p.stdin.close()
        try:
            code = mcp.p.wait(15)
        except Exception:
            mcp.p.kill()
            code = None
        check("the bridge exits when the client closes stdin", code == 0, code)
    stats["seconds"] = round(time.monotonic() - t0, 1)
    audit = [json.loads(l) for f in sorted((project_dir(project) / "audit").glob("*.jsonl"))
             for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    mine = [e for e in audit if e.get("source") == f"mcp:{NAME}"]
    check("every call of the agent is audited with its source", len(mine) == len(stats.get("calls", [])) + 1,
          {"audited": len(mine), "calls": len(stats.get("calls", [])) + 1})
    check("the developer's 应用 is audited as a decision", any(e.get("kind") == "decision" and e.get("method") == "step.apply" for e in audit))
    (a.work / "m9_live_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in stats.items() if k != "calls"}, ensure_ascii=False), flush=True)
    return finish(a.work, checks)


if __name__ == "__main__":
    sys.exit(main())
