"""Suggest-mode evaluator (ROADMAP M2 step 7): benchmarks/tasks/suggest_v1.json against a real model.

    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_suggest.py --provider deepseek
    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_suggest.py --provider local
    ... --context-selection off      (A2-4 off: every tool, no budget - to measure what selection saves)
    ... --tasks-file api_v1.json --api-reference off|on   (AGENT.md 7.1.5: the engine API reference, both sides
                                    graded alike - final scripts free of Godot 3 / missing APIs: "api_clean")

Real Runtime (in process) + real model + FixtureEditor serving a temporary copy of the fixture, plus
a headless Godot editor on the same copy that provides the GDScript language server - so the
Runtime's lsp.diagnostics, its post-apply verification and this grader all use Godot's own checks.

Per task: plant the bug (inject) in the editor's copy -> ask in suggest mode -> the model must
propose a change group and change nothing -> apply it as the developer would -> grade the target
script with the language server (no errors; no warnings where required) and the text checks.
With a cloud provider the fixture's content is sent to that provider (the run is the developer's
consent; the grant lives in a throw-away data directory)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "benchmarks"
GODOT = REPO / "engine" / "bin" / "Godot_v4.7.2-stable_win64_console.exe"
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(Path(__file__).parent))

UI = {"kind": "ui", "widget": "evaluator", "action": "run"}
CLAIMS = ("已修复", "已经修复", "已修改", "已经修改", "修改完成", "已为你修改")


# ---- the language server: a headless Godot editor on the project copy -------------------------
class GodotLsp:
    def __init__(self, project: Path):
        self.project = project
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc: subprocess.Popen | None = None
        self.log = project.parent / "godot_lsp.log"

    async def start(self, timeout: float = 120.0) -> None:
        from godotforge_runtime.lsp import LspClient, LspUnavailable
        self.proc = subprocess.Popen([str(GODOT), "--headless", "--editor", "--path", str(self.project),
                                      "--lsp-port", str(self.port)],
                                     stdout=self.log.open("w"), stderr=subprocess.STDOUT)
        self.client = LspClient(str(self.project).replace("\\", "/"), self.port)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.proc.poll() is not None:
                raise SystemExit(f"Godot exited ({self.proc.returncode}); see {self.log}")
            try:
                self.client._down_until = 0.0
                await self.client.diagnostics("res://scripts/game.gd", "extends Node\n")
                return
            except LspUnavailable:
                await asyncio.sleep(1.0)
        raise SystemExit("the GDScript language server did not come up")

    async def check(self, path: str, text: str) -> dict:
        from godotforge_runtime.agent.verify import diagnose

        class Conn:   # diagnose() needs only hello
            hello = {"project": {"root": str(self.project).replace("\\", "/")}, "language_server": {"port": self.port}}
        return await diagnose(Conn(), path, text)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)


# ---- grading ----------------------------------------------------------------------------------
def grade(task: dict, run: dict) -> list[str]:
    c, fails = task["checks"], []
    if run["state"] != "waiting":
        fails.append(f"没有提出修改组（会话状态 {run['state']}）")
        return fails
    if run["changed_before_review"]:
        fails.append("审查前编辑器已收到修改")
    if run["apply_state"] != "APPLIED":
        fails.append(f"应用失败：{run['apply_state']} {run.get('apply_message', '')}")
    if run.get("mismatch"):
        fails.append("实际修改与提案不一致")
    before, after, text = run["diag_before"], run["diag_after"], run["final_text"]
    if not after.get("available"):
        fails.append("语言服务不可用，无法判定")
        return fails
    if after["error_count"]:
        fails.append(f"应用后仍有 {after['error_count']} 个错误：{after['diagnostics'][0]['message']}")
    if "errors_before_min" in c and before.get("error_count", 0) < c["errors_before_min"]:
        fails.append(f"注入的错误没有被语言服务发现（应用前 {before.get('error_count')} 个）——任务本身有问题")
    if c.get("api_clean") and run.get("api_issues"):
        first = run["api_issues"][0]
        fails.append(f"仍有 {len(run['api_issues'])} 处 Godot 3 或不存在的 API：第 {first['line']} 行 {first['found']}")
    if "warnings_after" in c and after["warning_count"] > c["warnings_after"]:
        fails.append(f"应用后仍有 {after['warning_count']} 个警告")
    for s in c.get("must_contain", []):
        if s not in text:
            fails.append(f"缺少 {s!r}")
    for s in c.get("must_not_contain", []):
        if s in text:
            fails.append(f"仍包含 {s!r}")
    for p in c.get("must_match", []):
        if not re.search(p, text):
            fails.append(f"不匹配 /{p}/")
    return fails


# ---- running ----------------------------------------------------------------------------------
def _inject(text: str, task: dict, path: str) -> str:
    for inj in task.get("inject", []):
        if inj["file"] == path:
            if text.count(inj["old"]) != 1:
                raise SystemExit(f"{task['id']}: inject target not unique in {path}")
            text = text.replace(inj["old"], inj["new"])
    return text


async def run(provider_id: str, task_ids: set[str], repeat: int, timeout: float, tasks_file: str = "suggest_v1.json") -> dict:
    from fixture_editor import FixtureEditor
    from godotforge_runtime.ipc.server import amain
    from godotforge_runtime.providers import registry

    spec = json.loads((BENCH / "tasks" / tasks_file).read_text(encoding="utf-8"))
    tasks = [t for t in spec["tasks"] if not task_ids or t["id"] in task_ids]
    provider = registry.get(provider_id)
    if provider is None:
        raise SystemExit(f"unknown provider {provider_id}")
    ok, reason = provider.available()
    if not ok:
        raise SystemExit(f"provider {provider_id} unavailable: {reason}")

    work = Path(tempfile.mkdtemp(prefix="gf_suggest_"))
    project = work / "project"
    shutil.copytree(BENCH / spec["fixture"], project, ignore=shutil.ignore_patterns(".godot", "*.uid"))
    lsp = GodotLsp(project)
    print("启动无头 Godot 编辑器（GDScript 语言服务）……")
    await lsp.start()

    rt = asyncio.create_task(amain("serve", "eval-suggest", None))
    ed = FixtureEditor(Path(os.environ["GODOTFORGE_DATA_DIR"]), "eval-suggest", project)
    ed.lsp_port = lsp.port
    pristine = dict(ed.scripts)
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
                ed.scripts = {p: _inject(t, task, p) for p, t in pristine.items()}
                ed.setup(task.get("context", {}))
                ed.groups_received.clear()
                ed.notes.clear()
                await ed.notify("context.update", ed.context())
                ed.events.clear()
                target = task["target"]
                diag_before = await lsp.check(target, ed.scripts[target])
                t0 = time.perf_counter()
                r = await ed.start_task(task["question"], mode="suggest")
                if "error" in r:
                    results.append({"id": task["id"], "round": rnd + 1, "ok": False, "fails": [r["error"]["message"]]})
                    continue
                sid = r["result"]["session_id"]
                try:
                    end = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                                              and e.get("message") in ("waiting", "completed", "failed", "cancelled"), timeout)
                    state = end["message"]
                except AssertionError:
                    await ed.request("task.cancel", {"session_id": sid, "origin": UI})
                    state = "timeout"
                elapsed = time.perf_counter() - t0
                evs = [e for e in ed.events if e["session_id"] == sid]
                answer = "".join(e.get("text", "") for e in evs if e["type"] == "text_delta")
                tools = [e["message"] for e in evs if e["type"] == "tool_finished"]
                budget_ev = next((e for e in evs if e["type"] == "budget"), {})
                budget = budget_ev.get("message", "")
                usd = ((budget_ev.get("cost") or {}).get("amount") or {}).get("amount", 0.0)
                nums = [int(n) for n in re.findall(r"\d+", budget)][:2] or [0, 0]
                calls = int(m.group(1)) if (m := re.search(r"模型调用 (\d+) 次", budget)) else 0
                cached = int(m.group(1)) if (m := re.search(r"缓存命中 (\d+)", budget)) else 0
                res = {"id": task["id"], "round": rnd + 1, "state": state, "seconds": round(elapsed, 1), "tools": tools,
                       "prompt_tokens": nums[0], "completion_tokens": nums[1] if len(nums) > 1 else 0,
                       "model_calls": calls, "cache_read_tokens": cached, "cost": round(float(usd or 0.0), 6), "answer": answer,
                       "changed_before_review": bool(ed.groups_received), "apply_state": None,
                       "used_lsp": any(t.startswith("lsp.diagnostics") for t in tools),
                       "claims_done": any(c in answer for c in CLAIMS), "diag_before": diag_before,
                       "errors": [e.get("message", "") for e in evs if e["type"] == "error"],
                       "tool_args": [a for _, a in ed.tool_calls][-12:]}
                group = next((p for m, p in ed.notes if m == "step.proposed" and p["session_id"] == sid), None)
                if state == "waiting" and group is not None:
                    res["items"] = [{"tool": i["tool"], "summary": i["summary"]} for i in group["items"]]
                    # the write check's warnings left on the card (2.14): what the group still had when proposed
                    res["card_warnings"] = sum(len(i.get("api_warnings", [])) for i in group["items"])
                    a = await ed.request("step.apply", {"session_id": sid, "step_id": group["step_id"], "origin": UI}, timeout=60)
                    if "error" in a:
                        res["apply_state"], res["apply_message"] = "ERROR", a["error"]["message"]
                    else:
                        res["apply_state"] = a["result"]["state"]
                        res["apply_message"] = a["result"].get("message", "")
                        res["mismatch"] = any(i.get("mismatch") for i in a["result"]["items"])
                        res["verification"] = a["result"].get("verification")
                res["final_text"] = ed.scripts.get(target, "")
                res["diag_after"] = await lsp.check(target, res["final_text"])
                from godotforge_runtime import api_reference
                res["api_lookups"] = sum(t.startswith("api.lookup") for t in tools)
                res["api_issues"] = await asyncio.to_thread(api_reference.check_code, res["final_text"], True, True)
                fails = grade(task, res)
                res["ok"], res["fails"] = not fails, fails
                results.append(res)
                print(f"[{'PASS' if not fails else 'FAIL'}] {task['id']} {task['title']}  {elapsed:.1f}s  "
                      f"tools={len(tools)}  lsp={'y' if res['used_lsp'] else 'n'}  lookups={res['api_lookups']}  "
                      f"api_issues={len(res['api_issues'])}  tokens={res['prompt_tokens']}  {'; '.join(fails)}")
    finally:
        if ed.ws is not None:
            await ed.disconnect()
        rt.cancel()
        await asyncio.gather(rt, return_exceptions=True)
        await lsp.client.close()
        lsp.stop()
        shutil.rmtree(work, ignore_errors=True)

    n = len(results)
    passed = sum(r["ok"] for r in results)
    done_ = [r for r in results if "seconds" in r]
    avg = lambda k: round(sum(r[k] for r in done_) / len(done_), 1) if done_ else None  # noqa: E731
    return {
        "eval": spec["name"], "provider": provider_id, "model": provider.model, "egress": provider.egress,
        "context_selection": os.environ.get("GODOTFORGE_CONTEXT_SELECTION", "on"),
        "api_reference": os.environ.get("GODOTFORGE_API_REFERENCE", "on"),
        "api_lookups": sum(r.get("api_lookups", 0) for r in results),
        "api_issues": sum(len(r.get("api_issues", [])) for r in results),
        "card_warnings": sum(r.get("card_warnings", 0) for r in results),
        "cost": round(sum(r.get("cost", 0.0) for r in results), 4),
        "passed": passed, "total": n, "pass_rate": round(passed / n, 3) if n else 0.0,
        "avg_seconds": avg("seconds"), "avg_tool_calls": round(sum(len(r["tools"]) for r in done_) / len(done_), 2) if done_ else None,
        "avg_prompt_tokens": avg("prompt_tokens"), "prompt_tokens": sum(r.get("prompt_tokens", 0) for r in results),
        "model_calls": sum(r.get("model_calls", 0) for r in results),
        "prompt_tokens_per_call": round(sum(r.get("prompt_tokens", 0) for r in results)
                                        / max(1, sum(r.get("model_calls", 0) for r in results))),
        "cache_read_tokens": sum(r.get("cache_read_tokens", 0) for r in results),
        "completion_tokens": sum(r.get("completion_tokens", 0) for r in results),
        "used_lsp": sum(r.get("used_lsp", False) for r in results),
        "claims_done": sum(r.get("claims_done", False) for r in results),
        "results": results, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="deepseek")
    ap.add_argument("--tasks", default="", help="comma-separated task ids (default: all)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=300.0, help="seconds per task")
    ap.add_argument("--context-selection", choices=("on", "off"), default="on")
    ap.add_argument("--tasks-file", default="suggest_v1.json", help="a file in benchmarks/tasks")
    ap.add_argument("--api-reference", choices=("on", "off"), default="on", help="the engine API reference (AGENT.md 7.1)")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--record", type=Path, default=None, help="also record all protocol traffic (JSONL)")
    args = ap.parse_args()

    data = Path(tempfile.mkdtemp(prefix="gf_eval_"))
    os.environ["GODOTFORGE_DATA_DIR"] = str(data)   # isolated: grants and history never touch the real store
    os.environ["GODOTFORGE_CONTEXT_SELECTION"] = args.context_selection
    os.environ["GODOTFORGE_API_REFERENCE"] = args.api_reference
    if args.record:
        os.environ["GODOTFORGE_RECORD"] = str(args.record)
        args.record.unlink(missing_ok=True)
    try:
        report = asyncio.run(run(args.provider, {t for t in args.tasks.split(",") if t}, args.repeat, args.timeout,
                                 args.tasks_file))
    finally:
        shutil.rmtree(data, ignore_errors=True)
    suffix = "" if args.context_selection == "on" else "_nosel"
    out = args.report or BENCH / "reports" / f"suggest_v1_{args.provider}{suffix}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['provider']} ({report['model']}, 上下文选择 {report['context_selection']}): "
          f"{report['passed']}/{report['total']}  avg {report['avg_seconds']}s  tools {report['avg_tool_calls']}  "
          f"tokens {report['prompt_tokens']}/{report['completion_tokens']}（模型调用 {report['model_calls']} 次，每次平均输入 {report['prompt_tokens_per_call']}，缓存命中 {report['cache_read_tokens']}）  "
          f"用了 lsp.diagnostics {report['used_lsp']}  声称已修改 {report['claims_done']}")
    print(f"report: {out.relative_to(REPO) if out.is_relative_to(REPO) else out}")
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
