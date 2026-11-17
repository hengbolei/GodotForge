"""M5 validation evaluation without a model (step 7): benchmarks/tasks/m5_validation.json.

    runtime\\.venv\\Scripts\\python.exe benchmarks/evaluator/run_validation.py [--report docs/m5/validation_eval.json]

The real ValidationRunner and the pinned Godot on a working copy of the S-06 start project with the reference
solution:
  S-06  every variant runs the confirmed S-06 tests (L1~L4). The reference passes; each wrong variant fails exactly
        the assertions the task file lists, and nothing else (A-07; M5 exit criterion "L4 tells right from wrong").
  A-08  every injected error is reported at its level, with its kind, file and line; after the fix (the edit undone)
        the next validation passes.
Exit code 0 only if every case behaves as expected."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "benchmarks"
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime.validation import ValidationRunner, godot_binary  # noqa: E402

LEVELS = ["L1", "L2", "L3", "L4"]


def res_file(project: Path, res: str) -> Path:
    return project.joinpath(*res[len("res://"):].split("/"))


def reset(project: Path, spec: dict) -> None:
    """The start project plus the reference solution, written fresh (new mtimes: the validation copy resyncs)."""
    for src in (BENCH / spec["project"], BENCH / spec["solution"]):
        for f in src.rglob("*"):
            if f.is_file():
                d = project / f.relative_to(src)
                d.parent.mkdir(parents=True, exist_ok=True)
                d.write_bytes(f.read_bytes())


def apply(project: Path, edits: list[dict]) -> None:
    for e in edits:
        p = res_file(project, e["path"])
        text = p.read_text(encoding="utf-8")
        assert text.count(e["old"]) == 1, e
        p.write_text(text.replace(e["old"], e["new"]), encoding="utf-8")


def failed_assertions(report: dict) -> dict[str, list[str]]:
    return {t["test_id"]: sorted(a["id"] for a in t.get("assertions", []) if a["status"] != "passed")
            for t in report["tests"] if t["level"] == "L4"}


def check_variant(case: dict, report: dict) -> list[str]:
    fails = []
    exp = case["expect"]
    if report["overall_status"] != exp["overall"]:
        fails.append(f"总体 {report['overall_status']}，期望 {exp['overall']}（{report['summary'][:200]}）")
    if not report["functional_validation"]:
        fails.append("没有做功能验证")
    got = failed_assertions(report)
    want = {t: sorted(v) for t, v in exp["failed"].items()}
    for test_id in sorted(set(got) | set(want)):
        if got.get(test_id, []) != want.get(test_id, []):
            fails.append(f"{test_id}：未通过的断言 {got.get(test_id, [])}，期望 {want.get(test_id, [])}")
    return fails


def check_error(case: dict, report: dict) -> list[str]:
    exp = case["expect"]
    fails = []
    if report["overall_status"] != exp["overall"]:
        fails.append(f"总体 {report['overall_status']}，期望 {exp['overall']}")
    hit = [i for i in report["issues"] if i["level"] == exp["level"] and i["kind"] == exp["kind"]
           and i.get("file") == exp["file"] and i.get("line") == exp["line"]]
    if not hit:
        near = [f"{i['level']} {i['kind']} {i.get('file')}:{i.get('line')}" for i in report["issues"] if i["kind"] != "warning"][:5]
        fails.append(f"没有报告 {exp['level']} {exp['kind']} {exp['file']}:{exp['line']}；报告的是 {near}")
    return fails


async def main_async(report_path: Path | None) -> int:
    spec = json.loads((BENCH / "tasks" / "m5_validation.json").read_text(encoding="utf-8"))
    godot = godot_binary()
    if godot is None:
        print("找不到固定版本的 Godot（engine/bin 或 GODOTFORGE_GODOT）")
        return 2
    work = Path(tempfile.mkdtemp(prefix="gf_m5_validation_"))
    project = work / "project"
    runner = ValidationRunner(str(project), work / "data", godot=godot)
    tests = spec["tests"]
    results = []
    t_all = time.perf_counter()
    try:
        for case in spec["variants"]:
            reset(project, spec)
            apply(project, case["edits"])
            t0 = time.perf_counter()
            rep = await runner.run(LEVELS, tests=tests)
            fails = check_variant(case, rep)
            results.append({"group": "S-06", "id": case["id"], "title": case["title"], "ok": not fails, "fails": fails,
                            "overall": rep["overall_status"], "failed_assertions": failed_assertions(rep),
                            "seconds": round(time.perf_counter() - t0, 1)})
            print(f"[{'PASS' if not fails else 'FAIL'}] S-06 {case['id']}（{case['title']}）{rep['overall_status']}  {'; '.join(fails)}")
        for case in spec["errors"]:
            reset(project, spec)
            apply(project, case["edits"])
            t0 = time.perf_counter()
            rep = await runner.run(LEVELS, tests=tests)
            fails = check_error(case, rep)
            reset(project, spec)                                   # the fix: the injected change undone
            fixed = await runner.run(LEVELS, tests=tests)
            if fixed["overall_status"] != "passed":
                fails.append(f"修复后重新验证没有通过：{fixed['summary'][:200]}")
            first = next((i for i in rep["issues"] if i["kind"] != "warning"), {})
            results.append({"group": "A-08", "id": case["id"], "title": case["title"], "ok": not fails, "fails": fails,
                            "overall": rep["overall_status"], "reported": {k: first.get(k) for k in ("level", "kind", "file", "line", "message")},
                            "expected": case["expect"], "after_fix": fixed["overall_status"],
                            "seconds": round(time.perf_counter() - t0, 1)})
            where = f"{first.get('file')}:{first.get('line')}" if first else "—"
            print(f"[{'PASS' if not fails else 'FAIL'}] A-08 {case['id']}（{case['title']}）{rep['overall_status']} @ {where}，"
                  f"修复后 {fixed['overall_status']}  {'; '.join(fails)}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = all(r["ok"] for r in results)
    out = {"name": spec["name"], "ok": ok, "engine": rep.get("engine", {}).get("version") if results else None,
           "cases": len(results), "passed": sum(r["ok"] for r in results),
           "seconds": round(time.perf_counter() - t_all, 1), "results": results,
           "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"overall: {'PASS' if ok else 'FAIL'}  {out['passed']}/{out['cases']}  {out['seconds']}s")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, default=None, help="write the JSON report here")
    args = ap.parse_args()
    return asyncio.run(main_async(args.report))


if __name__ == "__main__":
    sys.exit(main())
