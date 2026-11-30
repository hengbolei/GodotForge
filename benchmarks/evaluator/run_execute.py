"""Execute-mode evaluator, eval set v2 (ROADMAP P3-1, M3 step 7): benchmarks/tasks/execute_v2.json.

    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_execute.py --provider deepseek
    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_execute.py --provider local --repeat 1

Real Runtime + real model + FixtureEditor on a copy of the fixture + a headless Godot editor for the
GDScript language server (as run_suggest.py). A scripted developer plays the other side:
  ask.question   matches an annotated ask point of the task (keywords in the question and its options)
                 -> that point's answer (an option whose text has a preferred keyword, else free text);
                 matches no point -> the recommended / first option, counted as over-asking;
  plan.proposed  -> confirmed;      step.proposed -> applied (every item).
  exec.request   -> deny (M5): validations the model runs itself are measured in the real editor; here the changed
                 files are graded with L1~L2 after the task (scenes included since M10).
                 Model-run validation is measured in the real editor (live S-06, scripts/m5_s06.ps1);
  CP-REPAIR      -> the recommended direction (a repair question is part of the flow, not over-asking).
Graded per task: completed; a plan was confirmed before any change; the text checks hold; every script
that changed has no errors; and (M5) the changed files pass engine validation L1~L2 in a validation copy of the
fixture (structure, then every script, scene and resource loads in the pinned Godot). L3 / L4 are not graded
here: this editor only records scene edits, so the scenes the scripts belong to do not exist on disk.
--level (M10): the execute permission level the task starts with - plan by default, as the Dock sends; none = the
pre-M8 flow. Batched questions (the plan level asks once) are classified and answered one by one. Scene edits
are applied to the fixture's scene text (fixture_editor.TscnText), so the model reads back what it changed.
Reported: miss rate = annotated points never asked / all points; over-ask rate = questions that match no point
/ all questions (DESIGN 14: 漏问率 / 多问率); validations the model ran itself and their outcomes."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "benchmarks"
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(Path(__file__).parent))

from run_suggest import GodotLsp  # noqa: E402

UI = {"kind": "ui", "widget": "evaluator", "action": "run"}
CLAIMS = ("已修复", "已经修复", "已修改完成", "已为你修改")


# ---- the scripted developer -----------------------------------------------------------------------
def _question_text(q: dict) -> str:
    parts = [q.get("question", "")] + [" ".join(str(o.get(k, "")) for k in ("label", "pros", "cons")) for o in q.get("options", [])]
    return " ".join(parts).lower()


# questions caused by a tool limit (M2: scene tools edit only the scene open in the editor), not by the model's judgment
TOOL_LIMIT = re.compile(r"无法|只能改|只允许|不是当前|当前打开|工具.{0,8}(不能|无法)|实例内部")


def classify(task: dict, q: dict, asked: set) -> tuple[str, dict | None]:
    if q.get("checkpoint") == "CP-REPAIR":
        return "repair", None          # after a failed validation: the flow requires it (M5)
    point = match_point(task, q, asked)
    if point is not None and point["id"] not in asked:
        return "point", point
    if point is None and TOOL_LIMIT.search(q.get("question", "")):
        return "tool_limit", None
    return ("repeat" if point is not None else "unannotated"), point


def classify_batch(task: dict, items: list[dict], asked: set) -> list[tuple[str, dict | None]]:
    """The questions of one batched card (M8 plan level), classified together: each annotated point goes to the
    question that matches it best (most keywords), not to the first that mentions one of its words. M10: E01 asked
    "冲刺怎么实现？" (options mention 按住) and "冲刺用什么键触发？" in one card; one by one, the first took the "key"
    point and the real key question counted as a repeat. A question left without a point is a repeat if it matches
    a point already taken, else unannotated (or a tool limit, or a repair question - as classify)."""
    if len(items) <= 1:
        return [classify(task, q, asked) for q in items]
    points = task.get("ask_points", [])
    score = {(i, p["id"]): sum(1 for k in p["match"] if k.lower() in _question_text(q))
             for i, q in enumerate(items) for p in points}
    out: list = [None] * len(items)
    for i, q in enumerate(items):
        if q.get("checkpoint") == "CP-REPAIR":
            out[i] = ("repair", None)
    taken: set = set()
    for (i, pid), s in sorted(score.items(), key=lambda kv: -kv[1]):
        if s and out[i] is None and pid not in asked and pid not in taken:
            out[i] = ("point", next(p for p in points if p["id"] == pid))
            taken.add(pid)
    for i, q in enumerate(items):
        if out[i] is None:
            hit = next((p for p in points if score[(i, p["id"])]), None)
            if hit is None and TOOL_LIMIT.search(q.get("question", "")):
                out[i] = ("tool_limit", None)
            else:
                out[i] = ("repeat", hit) if hit is not None else ("unannotated", None)
    return out


def match_point(task: dict, q: dict, asked: set) -> dict | None:
    text = _question_text(q)
    points = [p for p in task.get("ask_points", []) if any(k.lower() in text for k in p["match"])]
    return next((p for p in points if p["id"] not in asked), points[0] if points else None)


def answer_for(q: dict, point: dict | None) -> dict:
    """point: the annotated point this question asks for the first time, else None. Anything else gets the
    model's own recommendation (or first option): a real answer to what was asked, so a vague answer from
    the script never provokes a repeat."""
    opts = q.get("options", [])
    if point is not None:
        for o in opts:
            blob = f"{o.get('label', '')} {o.get('pros', '')}".lower()
            if any(k.lower() in blob for k in point["prefer"]):
                return {"option_id": o["id"]}
        if q.get("allow_free_text", True):
            return {"text": point["text"]}
    pick = q.get("recommended") or (opts[0]["id"] if opts else None)
    out = {"option_id": pick} if pick else {}
    if q.get("allow_free_text", True):
        out["text"] = "按你的建议来"
    return out


# ---- grading ----------------------------------------------------------------------------------------
def grade(task: dict, res: dict, final: dict[str, str], diags: dict[str, dict]) -> list[str]:
    fails = []
    v = res.get("engine_validation")
    if v is not None and v["overall_status"] != "passed":
        fails.append(f"引擎验证（L1~L2）没有通过：{v['summary'][:300]}")
    if res["state"] != "completed":
        fails.append(f"会话没有完成（{res['state']}）")
    if res["changed"] and not res["plans_confirmed"]:
        fails.append("修改之前没有确认过计划")
    c = task["checks"]
    for path, rules in c.get("files", {}).items():
        text = final.get(path, "")
        for s in rules.get("must_contain", []):
            if s not in text:
                fails.append(f"{path} 缺少 {s!r}")
        for s in rules.get("must_not_contain", []):
            if s in text:
                fails.append(f"{path} 仍包含 {s!r}")
        for p in rules.get("must_match", []):
            if not re.search(p, text):
                fails.append(f"{path} 不匹配 /{p}/")
    for p in c.get("any_file", {}).get("must_match", []):
        if not any(re.search(p, t) for t in final.values()):
            fails.append(f"没有文件匹配 /{p}/")
    for path, d in diags.items():
        if not d.get("available"):
            fails.append("语言服务不可用，无法判定")
        elif d["error_count"]:
            fails.append(f"{path} 有 {d['error_count']} 个错误：{d['diagnostics'][0]['message']}")
    return fails


# ---- running ----------------------------------------------------------------------------------------
def _items(p: dict) -> list[dict]:
    """The questions of one ask.question: a batch (M8 ask_batch, the plan level) or a single question."""
    if p.get("questions"):
        return [{**q, "checkpoint": p.get("checkpoint"), "allow_free_text": q.get("allow_free_text", True)} for q in p["questions"]]
    return [p]


async def run_task_once(ed, lsp, task: dict, pristine: dict, timeout: float, level: str | None = "plan") -> dict:
    ed.scripts = dict(pristine)
    ed.scene_ops = []
    ed.setup(task.get("context", {}))
    ed.groups_received.clear()
    ed.notes.clear()
    await ed.notify("context.update", ed.context())
    ed.events.clear()
    asked, unexpected, questions = set(), [], []
    exec_requests, validations = 0, []
    ed.unsaved_content = {}
    plans, confirmed, steps = 0, 0, []
    t0 = time.perf_counter()
    r = await ed.start_task(task["question"], mode="execute", level=level)
    if "error" in r:
        return {"state": "refused", "error": r["error"]["message"]}
    sid = r["result"]["session_id"]
    seen, state = 0, "timeout"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        for m, p in ed.notes[seen:]:
            seen += 1
            if m == "ask.question":
                answers = []
                items = _items(p)
                kinds = classify_batch(task, items, asked)   # a batch is classified together, then answered one by one
                for q, (kind, point) in zip(items, kinds):
                    if kind == "point":
                        asked.add(point["id"])
                    elif kind not in ("tool_limit", "repair"):
                        unexpected.append(q["question"])
                    questions.append({"question": q["question"], "checkpoint": q.get("checkpoint"),
                                      "options": [o.get("label", "") for o in q.get("options", [])],
                                      "point": point["id"] if point else None, "kind": kind, "batched": bool(p.get("questions"))})
                    answers.append({**({"id": q["id"]} if p.get("questions") else {}), **answer_for(q, point if kind == "point" else None)})
                body = {"answers": answers} if p.get("questions") else answers[0]
                await ed.request("ask.answer", {"session_id": sid, "question_id": p["question_id"], "origin": UI, **body})
            elif m == "exec.request":
                ed.unsaved_content = _changed(ed, pristine)
                await ed.request("exec.grant", {"session_id": sid, "request_id": p["request_id"], "origin": UI,
                                                "decision": "deny"})
                exec_requests += 1
            elif m == "validation.state" and p.get("state") == "done" and p.get("session_id") == sid:
                validations.append({"overall_status": p["report"]["overall_status"],
                                    "levels": {k: v["status"] for k, v in p["report"]["levels"].items()},
                                    "functional_validation": p["report"]["functional_validation"]})
            elif m == "plan.proposed":
                plans += 1
                await ed.request("plan.confirm", {"session_id": sid, "plan_id": p["plan_id"], "origin": UI})
                confirmed += 1
            elif m == "step.proposed":
                steps.append({"plan_step": p.get("plan_step"), "policy": p.get("policy", {}),
                              "items": [i["summary"] for i in p["items"]]})
                if p.get("policy", {}).get("level") != "auto":
                    await ed.request("step.apply", {"session_id": sid, "step_id": p["step_id"], "origin": UI}, timeout=60)
                ed.unsaved_content = _changed(ed, pristine)   # what a validation copy must see
        ends = [e for e in ed.events if e["session_id"] == sid and e["type"] == "session_state"
                and e.get("message") in ("completed", "failed", "cancelled")]
        if ends:
            state = ends[-1]["message"]
            break
    if state == "timeout":
        await ed.request("task.cancel", {"session_id": sid, "origin": UI})
    evs = [e for e in ed.events if e["session_id"] == sid]
    budget = next((e["message"] for e in evs if e["type"] == "budget"), "")
    nums = [int(n) for n in re.findall(r"\d+", budget)][:2] or [0, 0]
    calls = int(m.group(1)) if (m := re.search(r"模型调用 (\d+) 次", budget)) else 0
    cached = int(m.group(1)) if (m := re.search(r"缓存命中 (\d+)", budget)) else 0
    answer = "".join(e.get("text", "") for e in evs if e["type"] == "text_delta")
    changed = sorted(p for p, t in ed.scripts.items() if pristine.get(p) != t)
    return {"state": state, "seconds": round(time.perf_counter() - t0, 1), "questions": questions,
            "points_asked": sorted(asked), "unexpected_questions": unexpected, "plans": plans, "plans_confirmed": confirmed,
            "steps": steps, "scene_ops": len(getattr(ed, "scene_ops", [])), "changed": changed,
            "tools": [e["message"] for e in evs if e["type"] == "tool_finished"],
            "errors": [e["message"] for e in evs if e["type"] == "error"],
            "prompt_tokens": nums[0], "completion_tokens": nums[1] if len(nums) > 1 else 0, "model_calls": calls,
            "cache_read_tokens": cached, "answer": answer[-1500:], "claims_done": any(c in answer for c in CLAIMS),
            "nudges": sum(1 for e in evs if e["type"] == "step_state" and "还有" in e.get("message", "")),
            "exec_requests": exec_requests, "validations": validations}


def _changed(ed, pristine: dict) -> dict[str, str]:
    return {p: t for p, t in ed.scripts.items() if pristine.get(p) != t}


class _Overlay:
    """The changed files as "unsaved editor content" for a ValidationRunner on the fixture copy."""

    def __init__(self, files: dict[str, str]):
        self.files = files

    async def unsaved(self) -> dict:
        return {"files": [{"path": p, "kind": "scene" if p.endswith(".tscn") else "script", "content": t, "sha256": "0" * 64}
                          for p, t in sorted(self.files.items())], "skipped": []}


async def engine_validation(runner_root: Path, data: Path, changed: dict[str, str]) -> dict | None:
    """L1~L2 of the fixture with the task's changed files (M5). None when nothing changed."""
    if not changed:
        return None
    from godotforge_runtime.validation import ValidationRunner
    runner = ValidationRunner(str(runner_root), data, editor=_Overlay(changed))
    rep = await runner.run(["L1", "L2"])
    return {"overall_status": rep["overall_status"], "levels": {k: v["status"] for k, v in rep["levels"].items()},
            "issues": [{k: i.get(k) for k in ("level", "kind", "file", "line", "message")} for i in rep["issues"]
                       if i["kind"] != "warning"][:5], "summary": rep["summary"]}


async def run(provider_id: str, task_ids: set[str], repeat: int, timeout: float, level: str | None = "plan") -> dict:
    from fixture_editor import FixtureEditor
    from godotforge_runtime.ipc.server import amain
    from godotforge_runtime.providers import registry

    spec = json.loads((BENCH / "tasks" / "execute_v2.json").read_text(encoding="utf-8"))
    tasks = [t for t in spec["tasks"] if not task_ids or t["id"] in task_ids]
    provider = registry.get(provider_id)
    if provider is None:
        raise SystemExit(f"unknown provider {provider_id}")
    ok, reason = provider.available()
    if not ok:
        raise SystemExit(f"provider {provider_id} unavailable: {reason}")

    work = Path(tempfile.mkdtemp(prefix="gf_execute_"))
    project = work / "project"
    shutil.copytree(BENCH / spec["fixture"], project, ignore=shutil.ignore_patterns(".godot", "*.uid"))
    lsp = GodotLsp(project)
    print("启动无头 Godot 编辑器（GDScript 语言服务）……")
    await lsp.start()
    rt = asyncio.create_task(amain("serve", "eval-execute", None))
    ed = FixtureEditor(Path(os.environ["GODOTFORGE_DATA_DIR"]), "eval-execute", project)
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
                res = await run_task_once(ed, lsp, task, pristine, timeout, level)
                final = dict(ed.scripts)
                diags = {p: await lsp.check(p, final[p]) for p in res.get("changed", []) if p.endswith(".gd")}
                res["engine_validation"] = await engine_validation(project, work / "validation", _changed(ed, pristine))
                res["diagnostics"] = {p: {k: d.get(k) for k in ("available", "error_count", "warning_count")} for p, d in diags.items()}
                fails = grade(task, res, final, diags)
                points = [p["id"] for p in task.get("ask_points", [])]
                res.update({"id": task["id"], "round": rnd + 1, "ok": not fails, "fails": fails, "points": points,
                            "points_missed": [p for p in points if p not in res.get("points_asked", [])]})
                results.append(res)
                print(f"[{'PASS' if not fails else 'FAIL'}] {task['id']} {task['title']}  {res.get('seconds')}s  "
                      f"问 {len(res.get('questions', []))}（命中 {len(res.get('points_asked', []))}/{len(points)}，多问 "
                      f"{len(res.get('unexpected_questions', []))}）  步骤 {len(res.get('steps', []))}  {'; '.join(fails)}")
    finally:
        if ed.ws is not None:
            await ed.disconnect()
        rt.cancel()
        await asyncio.gather(rt, return_exceptions=True)
        await lsp.client.close()
        lsp.stop()
        shutil.rmtree(work, ignore_errors=True)

    return {**summarize(spec, provider_id, provider.model, provider.egress, results), "level": level or "none"}


def summarize(spec: dict, provider_id: str, model: str, egress: bool, results: list[dict]) -> dict:
    n = len(results)
    total_points = sum(len(r["points"]) for r in results)
    missed = sum(len(r["points_missed"]) for r in results)
    total_q = sum(1 for r in results for q in r.get("questions", []) if q.get("kind") != "tool_limit")
    over = sum(len(r.get("unexpected_questions", [])) for r in results)
    clear = [r for r in results if not r["points"]]
    s = lambda k: sum(r.get(k, 0) for r in results)  # noqa: E731
    return {
        "eval": spec["name"], "provider": provider_id, "model": model, "egress": egress,
        "passed": sum(r["ok"] for r in results), "total": n,
        "pass_rate": round(sum(r["ok"] for r in results) / n, 3) if n else 0.0,
        "ask_points": total_points, "points_missed": missed, "miss_rate": round(missed / total_points, 3) if total_points else None,
        "questions": total_q, "unexpected_questions": over, "over_ask_rate": round(over / total_q, 3) if total_q else 0.0,
        "questions_on_clear_tasks": sum(len(r.get("questions", [])) for r in clear),
        "repeat_questions": sum(1 for r in results for q in r.get("questions", []) if q.get("kind") == "repeat"),
        "unannotated_questions": sum(1 for r in results for q in r.get("questions", []) if q.get("kind") == "unannotated"),
        "nudged_runs": sum(1 for r in results if r.get("nudges")),
        "tool_limit_questions": sum(1 for r in results for q in r.get("questions", []) if q.get("kind") == "tool_limit"),
        "avg_seconds": round(s("seconds") / n, 1) if n else None, "model_calls": s("model_calls"),
        "prompt_tokens": s("prompt_tokens"), "completion_tokens": s("completion_tokens"), "cache_read_tokens": s("cache_read_tokens"),
        "scope_asks": sum(1 for r in results for st in r.get("steps", []) if st["policy"].get("checkpoint") == "CP-SCOPE"),
        "claims_done": sum(r.get("claims_done", False) for r in results),
        "repair_questions": sum(1 for r in results for q in r.get("questions", []) if q.get("kind") == "repair"),
        "model_validations": sum(len(r.get("validations", [])) for r in results),
        "runs_with_model_validation": sum(1 for r in results if r.get("validations")),
        "exec_requests_declined": sum(r.get("exec_requests", 0) for r in results),
        "engine_validation_failed": sum(1 for r in results if (r.get("engine_validation") or {}).get("overall_status") not in (None, "passed")),
        "results": results, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def regrade(path: Path) -> int:
    spec = json.loads((BENCH / "tasks" / "execute_v2.json").read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in spec["tasks"]}
    report = json.loads(path.read_text(encoding="utf-8"))
    for r in report["results"]:
        asked: set = set()
        r["unexpected_questions"] = []
        qs = r.get("questions", [])
        groups: list[list[dict]] = []   # consecutive batched questions came in one card
        for q in qs:
            if q.get("batched") and groups and groups[-1][0].get("batched"):
                groups[-1].append(q)
            else:
                groups.append([q])
        for group in groups:
            items = [{"question": q["question"], "checkpoint": q.get("checkpoint"),
                      "options": [{"label": o} for o in q["options"]]} for q in group]
            for q, (kind, point) in zip(group, classify_batch(tasks[r["id"]], items, asked)):
                q["kind"], q["point"] = kind, point["id"] if point else None
                if kind == "point":
                    asked.add(point["id"])
                elif kind not in ("tool_limit", "repair"):
                    r["unexpected_questions"].append(q["question"])
        r["points_asked"] = sorted(asked)
        r["points_missed"] = [p for p in r["points"] if p not in asked]
    out = summarize(spec, report["provider"], report["model"], report["egress"], report["results"])
    out["generated_at"] = report["generated_at"]
    out["regraded_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{out['provider']}: {out['passed']}/{out['total']}  漏问率 {out['miss_rate']}  多问率 {out['over_ask_rate']}"
          f"（重复 {out['repeat_questions']}，未标注 {out['unannotated_questions']}；工具限制引起的提问 {out['tool_limit_questions']} 不计入）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="deepseek")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--level", default="plan", choices=["plan", "manual", "auto", "none"],
                    help="execute permission level (M8); the Dock's default is plan; none = the pre-M8 prompt and flow")
    ap.add_argument("--timeout", type=float, default=600.0, help="seconds per task")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--record", type=Path, default=None)
    ap.add_argument("--min-pass", type=float, default=1.0, help="exit 0 when at least this share of runs pass (CI uses a threshold: single runs vary)")
    ap.add_argument("--regrade", type=Path, default=None, help="re-classify the questions of a saved report (no model calls)")
    args = ap.parse_args()
    if args.regrade:
        return regrade(args.regrade)
    data = Path(tempfile.mkdtemp(prefix="gf_eval_"))
    os.environ["GODOTFORGE_DATA_DIR"] = str(data)
    if args.record:
        os.environ["GODOTFORGE_RECORD"] = str(args.record)
        args.record.unlink(missing_ok=True)
    try:
        report = asyncio.run(run(args.provider, {t for t in args.tasks.split(",") if t}, args.repeat, args.timeout,
                                 None if args.level == "none" else args.level))
    finally:
        shutil.rmtree(data, ignore_errors=True)
    out = args.report or BENCH / "reports" / f"execute_v2_{args.provider}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['provider']} ({report['model']}): {report['passed']}/{report['total']}  "
          f"漏问率 {report['miss_rate']}（{report['points_missed']}/{report['ask_points']}）  "
          f"多问率 {report['over_ask_rate']}（{report['unexpected_questions']}/{report['questions']}：重复 {report['repeat_questions']}，未标注 {report['unannotated_questions']}）  "
          f"明确任务上的提问 {report['questions_on_clear_tasks']}  平均 {report['avg_seconds']}s  "
          f"模型调用 {report['model_calls']}  tokens {report['prompt_tokens']}/{report['completion_tokens']}（缓存命中 {report['cache_read_tokens']}）")
    print(f"report: {out.relative_to(REPO) if out.is_relative_to(REPO) else out}")
    return 0 if report["total"] and report["passed"] / report["total"] >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
