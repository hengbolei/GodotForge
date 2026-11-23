"""Run pytest files in parallel for ci.ps1: one pytest process per test file, a pool of workers, each process with
its own --basetemp (pytest's numbered temp folders are not safe across processes). The slowest files start first:
their times from the previous run are kept in .ci/pytest_times.json (git-ignored); unknown files count as slow.

Usage: python scripts/ci_pytest.py [--workers N] PATH [PATH ...]   (folders or test files)
Exit code 0 only if every file passed. Prints one line per file, then the totals (as pytest's own last line)."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMES = ROOT / ".ci" / "pytest_times.json"
SUMMARY = re.compile(r"\d+ (passed|failed|skipped|errors?|deselected)\b.* in [\d.]+s")
COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)")


def files_under(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out += sorted(p.rglob("test_*.py")) if p.is_dir() else [p]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=max(2, min(8, (os.cpu_count() or 4) // 2)))
    ap.add_argument("paths", nargs="+")
    a = ap.parse_args()
    files = files_under(a.paths)
    try:
        known = json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    key = lambda f: f.resolve().relative_to(ROOT).as_posix()  # noqa: E731
    files.sort(key=lambda f: -known.get(key(f), 1e9))
    base = Path(tempfile.mkdtemp(prefix="gf_ci_pytest_"))
    t0 = time.monotonic()
    # one file alone does not get the import path an earlier file set up in a whole run
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "runtime"), os.environ.get("PYTHONPATH")]))}

    def run(i: int, f: Path) -> tuple[Path, int, float, str]:
        s = time.monotonic()
        r = subprocess.run([sys.executable, "-m", "pytest", str(f), "-q", "-p", "no:cacheprovider",
                            "--basetemp", str(base / f"w{i}")], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        return f, r.returncode, time.monotonic() - s, r.stdout

    totals: dict[str, int] = {}
    failed: list[tuple[Path, str]] = []
    times: dict[str, float] = {}
    with ThreadPoolExecutor(a.workers) as pool:
        for fut in as_completed([pool.submit(run, i, f) for i, f in enumerate(files)]):
            f, code, secs, out = fut.result()
            times[key(f)] = round(secs, 1)
            # pytest's summary line (not simply the last line: something may print after it at exit)
            last = next((l for l in reversed(out.splitlines()) if SUMMARY.search(l)), "(no pytest summary)")
            for n, what in COUNT.findall(last):
                what = "errors" if what.startswith("error") else what
                totals[what] = totals.get(what, 0) + int(n)
            ok = code == 0
            if not ok:
                failed.append((f, out))
            print(f"{'ok  ' if ok else 'FAIL'} {secs:6.1f}s  {key(f)}  ({last.strip('= ')})", flush=True)
    shutil.rmtree(base, ignore_errors=True)
    try:
        TIMES.parent.mkdir(exist_ok=True)
        TIMES.write_text(json.dumps({**known, **times}, indent=1, sort_keys=True), encoding="utf-8")
    except OSError:
        pass
    for f, out in failed:
        print(f"\n---- {key(f)} ----")
        print("\n".join(out.splitlines()[-60:]))
    summary = ", ".join(f"{totals[k]} {k}" for k in ("passed", "failed", "errors", "skipped") if totals.get(k))
    print(f"{summary} in {time.monotonic() - t0:.1f}s ({len(files)} files, {a.workers} workers)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
