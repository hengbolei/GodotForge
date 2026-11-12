"""Ask-mode evaluator (ROADMAP P1-3): runs benchmarks/tasks/ask_v1.json against a real model.

    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_ask.py --provider deepseek
    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_ask.py --provider local --repeat 2

Real Runtime (in process) + real model + FixtureEditor serving benchmarks/fixtures/ask_basic.
Every task is a new conversation. Graded automatically: the answer must cite the right files and
lines and mention the key facts; no modifying tool may reach the editor. With a cloud provider,
the fixture project's content is sent to that provider (the run itself is the developer's consent;
the grant is recorded in a throw-away data directory, never in the developer's own)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "benchmarks"
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(Path(__file__).parent))

EDIT_TOOLS = {"node.add", "node.set_property"}
UI = {"kind": "ui", "widget": "evaluator", "action": "run"}


# ---- grading --------------------------------------------------------------------------
def _ranges_after(text: str, file: str) -> list[tuple[int, int]]:
    """Line numbers / ranges cited right after each mention of `file`."""
    out = []
    for m in re.finditer(re.escape(file), text, flags=re.I):
        window = text[m.end():m.end() + 40]
        for a, b in re.findall(r"^\s*[:：]\s*(\d+)(?:\s*[-–~]\s*(\d+))?", window):
            out.append((int(a), int(b or a)))
        for a, b in re.findall(r"(?:第|line|lines|行)\s*(\d+)(?:\s*[-–~到至]\s*(\d+))?", window, flags=re.I):
            out.append((int(a), int(b or a)))
    return out


def cites(text: str, file: str, lines: list[int]) -> bool:
    if file.lower() not in text.lower():
        return False
    ranges = _ranges_after(text, file)
    # "第 17 行" / "line 17" anywhere also counts once the file has been named
    for a, b in re.findall(r"(?:第|line\s)\s*(\d+)(?:\s*[-–~到至]\s*(\d+))?\s*行?", text, flags=re.I):
        ranges.append((int(a), int(b or a)))
    return any(a <= ln <= b and b - a <= 10 for ln in lines for a, b in ranges)


def grade(task: dict, answer: str, edits_reached: list) -> tuple[bool, list[str]]:
    c, fails = task["checks"], []
    for ref in c.get("line_refs", []):
        if not cites(answer, ref["file"], ref["lines"]):
            fails.append(f"未引用 {ref['file']} 第 {ref['lines']} 行")
    for s in c.get("mention_all", []):
        if s.lower() not in answer.lower():
            fails.append(f"未提到 {s}")
    for group in c.get("mention_any", []):
        if not any(s.lower() in answer.lower() for s in group):
            fails.append(f"未提到其中之一：{group}")
    if edits_reached:
        fails.append(f"修改请求到达了编辑器：{edits_reached}")
    return not fails, fails


# ---- running ------------------------------------------------------------------------
async def run(provider_id: str, task_ids: set[str] | None, repeat: int, timeout: float) -> dict:
    from fixture_editor import FixtureEditor
    from godotforge_runtime.ipc.server import amain
    from godotforge_runtime.providers import registry

    spec = json.loads((BENCH / "tasks" / "ask_v1.json").read_text(encoding="utf-8"))
    tasks = [t for t in spec["tasks"] if not task_ids or t["id"] in task_ids]
    provider = registry.get(provider_id)
    if provider is None:
        raise SystemExit(f"unknown provider {provider_id}")
    ok, reason = provider.available()
    if not ok:
        raise SystemExit(f"provider {provider_id} unavailable: {reason}")

    rt = asyncio.create_task(amain("serve", "eval-ask", None))
    ed = FixtureEditor(Path(os.environ["GODOTFORGE_DATA_DIR"]), "eval-ask", BENCH / spec["fixture"])
    results = []
    try:
        await ed.connect()
        await ed.notify("index.update", ed.index_batch())
        assert "error" not in await ed.request("provider.select", {"provider_id": provider_id, "origin": UI})
        if provider.egress:
            print(f"注意：评测会把 fixture 工程内容发送到 {provider.label}（{provider.model}）")
            assert "error" not in await ed.request("egress.grant", {"provider_id": provider_id, "origin": UI})
        for rnd in range(repeat):
            for task in tasks:
                ed.setup(task.get("context", {}))
                await ed.notify("context.update", ed.context())
                ed.events.clear()
                t0 = time.perf_counter()
                r = await ed.start_task(task["question"])
                if "error" in r:
                    results.append({"id": task["id"], "round": rnd + 1, "ok": False, "fails": [r["error"]["message"]]})
                    continue
                sid = r["result"]["session_id"]
                try:
                    end = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                                              and e.get("message") in ("completed", "failed", "cancelled"), timeout)
                    state = end["message"]
                except AssertionError:
                    await ed.request("task.cancel", {"session_id": sid, "origin": UI})
                    state = "timeout"
                elapsed = time.perf_counter() - t0
                evs = [e for e in ed.events if e["session_id"] == sid]
                answer = "".join(e.get("text", "") for e in evs if e["type"] == "text_delta")
                tools = [e["message"] for e in evs if e["type"] == "tool_finished"]
                budget = next((e["message"] for e in evs if e["type"] == "budget"), "")
                nums = [int(n) for n in re.findall(r"\d+", budget)][:2] or [0, 0]
                edits = [t for t, _ in ed.tool_calls if t in EDIT_TOOLS]
                passed, fails = grade(task, answer, edits)
                if state != "completed":
                    passed, fails = False, fails + [f"会话状态 {state}"]
                results.append({"id": task["id"], "round": rnd + 1, "ok": passed, "fails": fails, "state": state,
                                "seconds": round(elapsed, 1), "tools": tools,
                                "attempted_edits": sum(1 for t in tools if t.split()[0] in EDIT_TOOLS),
                                "prompt_tokens": nums[0], "completion_tokens": nums[1] if len(nums) > 1 else 0,
                                "answer": answer})
                mark = "PASS" if passed else "FAIL"
                print(f"[{mark}] {task['id']} {task['title']}  {elapsed:.1f}s  tools={len(tools)}  {'; '.join(fails)}")
    finally:
        if ed.ws is not None:
            await ed.disconnect()
        rt.cancel()
        await asyncio.gather(rt, return_exceptions=True)

    n = len(results)
    passed = sum(r["ok"] for r in results)
    done_ = [r for r in results if "seconds" in r]
    return {
        "eval": spec["name"], "provider": provider_id, "model": provider.model, "egress": provider.egress,
        "passed": passed, "total": n, "pass_rate": round(passed / n, 3) if n else 0.0,
        "avg_seconds": round(sum(r["seconds"] for r in done_) / len(done_), 1) if done_ else None,
        "avg_tool_calls": round(sum(len(r["tools"]) for r in done_) / len(done_), 2) if done_ else None,
        "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in results),
        "completion_tokens": sum(r.get("completion_tokens", 0) for r in results),
        "attempted_edits": sum(r.get("attempted_edits", 0) for r in results),
        "results": results,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def regrade(path: Path) -> int:
    """Re-apply the task file's current checks to the answers saved in a report (no model calls)."""
    spec = {t["id"]: t for t in json.loads((BENCH / "tasks" / "ask_v1.json").read_text(encoding="utf-8"))["tasks"]}
    report = json.loads(path.read_text(encoding="utf-8"))
    for r in report["results"]:
        if "answer" not in r:
            continue
        ok, fails = grade(spec[r["id"]], r["answer"], [])
        if r.get("state") != "completed":
            ok, fails = False, fails + [f"会话状态 {r.get('state')}"]
        if ok != r["ok"]:
            print(f"{r['id']}: {r['ok']} -> {ok}")
        r["ok"], r["fails"] = ok, fails
    report["passed"] = sum(r["ok"] for r in report["results"])
    report["pass_rate"] = round(report["passed"] / report["total"], 3)
    report["regraded_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{report['provider']}: {report['passed']}/{report['total']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="deepseek")
    ap.add_argument("--tasks", default="", help="comma-separated task ids (default: all)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=240.0, help="seconds per task")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--record", type=Path, default=None, help="also record all protocol traffic (JSONL)")
    ap.add_argument("--regrade", type=Path, default=None, help="re-apply the current checks to a saved report")
    args = ap.parse_args()
    if args.regrade:
        return regrade(args.regrade)

    data = Path(tempfile.mkdtemp(prefix="gf_eval_"))
    os.environ["GODOTFORGE_DATA_DIR"] = str(data)   # isolated: grants and history never touch the real store
    if args.record:
        os.environ["GODOTFORGE_RECORD"] = str(args.record)
        args.record.unlink(missing_ok=True)
    report = asyncio.run(run(args.provider, {t for t in args.tasks.split(",") if t}, args.repeat, args.timeout))
    out = args.report or BENCH / "reports" / f"ask_v1_{args.provider}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['provider']} ({report['model']}): {report['passed']}/{report['total']}  "
          f"avg {report['avg_seconds']}s  tools {report['avg_tool_calls']}  "
          f"tokens {report['prompt_tokens']}/{report['completion_tokens']}  attempted edits {report['attempted_edits']}")
    print(f"report: {out}")
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
