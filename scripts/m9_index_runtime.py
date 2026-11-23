"""M9 G9-2 / A9-2, Runtime side of the index measurement (scripts/m9_index.ps1).

Replays the index.update batches the real editor sent (the recorded traffic) into a fresh on-disk project index,
then times the reference graph on it:
- applying the first full scan, and each incremental scan;
- project.refs (used_by / uses, depth 1 and 5) on the most referenced files;
- the impact part of a change group's semantic diff for a heavily used scene and script.
Writes <work>/index_runtime.json.

Usage: python scripts/m9_index_runtime.py --recording <jsonl> --work <dir>"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime import semantic  # noqa: E402
from godotforge_runtime.storage.index import ProjectIndex  # noqa: E402


def batches(recording: Path) -> list[dict]:
    out = []
    for line in recording.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        msg = rec.get("msg", rec)
        if isinstance(msg, dict) and msg.get("method") == "index.update":
            out.append(msg["params"])
    return out


def timed(fn, n: int = 5) -> tuple[float, object]:
    times, result = [], None
    for _ in range(n):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(times), 2), result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--recording", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    a = ap.parse_args()
    found = batches(a.recording)
    db = a.work / "index_replay.sqlite3"
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    idx = ProjectIndex(conn)
    scans: list[dict] = []
    cur = None
    for b in found:
        if cur is None:
            cur = {"kind": b["kind"], "batches": 0, "files": 0, "apply_ms": 0.0}
        t0 = time.perf_counter()
        summary = idx.apply(b)
        cur["apply_ms"] += (time.perf_counter() - t0) * 1000
        cur["batches"] += 1
        cur["files"] += len(b.get("files", []))
        if b.get("final"):
            cur.update(apply_ms=round(cur["apply_ms"], 1), consistent=bool(summary and summary["consistent"]),
                       indexed=summary["files"] if summary else None)
            scans.append(cur)
            cur = None
    full = [s for s in scans if s["kind"] == "full"]
    inc = [s for s in scans if s["kind"] == "incremental"]
    # the most referenced files
    top = [r[0] for r in conn.execute("SELECT f.path FROM index_files f JOIN index_deps d ON d.dst = f.path OR d.dst = f.uid "
                                      "GROUP BY f.path ORDER BY COUNT(*) DESC LIMIT 5")]
    queries = {}
    for name, fn in {
        "used_by_depth1": lambda p: semantic.refs(idx, p),
        "used_by_depth5": lambda p: semantic.refs(idx, p, depth=5, limit=200),
        "uses_depth5": lambda p: semantic.refs(idx, p, direction="uses", depth=5, limit=200),
    }.items():
        ms = []
        totals = []
        for p in top:
            t, r = timed(lambda: fn(p))
            ms.append(t)
            totals.append(r["total"])
        queries[name] = {"median_ms": round(statistics.median(ms), 2), "max_ms": round(max(ms), 2), "refs_total_max": max(totals)}
    scene = next((p for p in top if p.endswith(".tscn")), top[0])
    script = next((r[0] for r in conn.execute("SELECT dst FROM index_deps WHERE dst LIKE 'res://scripts/%.gd' "
                                               "GROUP BY dst ORDER BY COUNT(*) DESC, dst LIMIT 1")), None)
    changed = {scene} | ({script} if script else set())
    t_imp, (imp, total) = timed(lambda: semantic.impact(idx, changed))
    out = {
        "files": idx.count(),
        "edges": conn.execute("SELECT COUNT(*) FROM index_deps").fetchone()[0],
        "scans": {"full": full, "incremental_count": len(inc),
                  "incremental_apply_ms_median": round(statistics.median([s["apply_ms"] for s in inc]), 2) if inc else None,
                  "incremental_apply_ms_max": round(max(s["apply_ms"] for s in inc), 2) if inc else None},
        "consistent": all(s["consistent"] for s in scans),
        "most_referenced": top,
        "queries": queries,
        "impact": {"changed": sorted(changed), "median_ms": t_imp, "total": total, "listed": len(imp)},
    }
    (a.work / "index_runtime.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
