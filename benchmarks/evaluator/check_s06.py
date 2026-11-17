r"""The canonical S-06 tests (benchmarks/tasks/m5_validation.json) on a project a model built (M5 step 8, live S-06):
an independent judge that does not rely on the tests the model proposed itself.

    runtime\.venv\Scripts\python.exe benchmarks/evaluator/check_s06.py --project <dir> --scene res://m5_s06/player.tscn
Prints the report summary as JSON; exit code 0 only if L1~L4 passed with functional validation."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime.validation import ValidationRunner  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=Path, required=True)
    ap.add_argument("--scene", required=True, help="the player scene the model made (res://...)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    spec = json.loads((REPO / "benchmarks/tasks/m5_validation.json").read_text(encoding="utf-8"))
    tests = [{**t, "scene": args.scene} for t in spec["tests"]]
    with tempfile.TemporaryDirectory(prefix="gf_s06_check_") as d:
        rep = asyncio.run(ValidationRunner(str(args.project), Path(d)).run(["L1", "L2", "L3", "L4"], scene=args.scene, tests=tests))
    out = {"overall_status": rep["overall_status"], "functional_validation": rep["functional_validation"],
           "levels": {k: v["status"] for k, v in rep["levels"].items()},
           "failed_assertions": [f"{t['test_id']}: {a['label']} - {a.get('message', '')}" for t in rep["tests"]
                                 for a in t.get("assertions", []) if a["status"] != "passed"],
           "issues": [f"{i['level']} {i['kind']} {i.get('file', '')}:{i.get('line', '')} {i['message'][:200]}"
                      for i in rep["issues"] if i["kind"] != "warning"][:10],
           "summary": rep["summary"]}
    text = json.dumps(out, ensure_ascii=False, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if out["overall_status"] == "passed" and out["functional_validation"] else 1


if __name__ == "__main__":
    sys.exit(main())
