"""M9 G9-2 / A9-2: combine the editor and Runtime measurements of scripts/m9_index.ps1 into docs/m9/index_report.json
and check them against the targets (docs/m9/README.md 5.5). No local paths go into the report."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Targets for a project with about 1400 files (scale 1). The full-scan target is M1's; the others are set in M9.
TARGETS = {
    "full_first_connect_to_sent_ms": 30_000,    # first full scan, connect -> last batch at the Runtime
    "incremental_notice_to_sent_ms": 1_500,     # Godot reports a change -> its batch sent (includes the 1 s debounce)
    "incremental_write_to_sent_ms": 5_000,      # one file is written -> its batch sent (includes Godot noticing it)
    "full_cached_start_to_sent_ms": 5_000,      # full scan with the hash cache (every reconnect)
    "runtime_full_apply_ms": 3_000,             # the Runtime stores the first full scan
    "runtime_incremental_apply_ms": 100,        # the Runtime stores one incremental scan
    "refs_depth1_ms": 50,                       # project.refs, direct references
    "refs_depth5_ms": 500,                      # project.refs, transitive
    "impact_ms": 500,                           # the impact part of a change group's semantic diff
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--editor-seconds", type=float, default=0)
    a = ap.parse_args()
    ed = json.loads((a.work / "index_editor.json").read_text(encoding="utf-8"))
    rt = json.loads((a.work / "index_runtime.json").read_text(encoding="utf-8"))
    m = ed.get("measures", {})
    full_rt = (rt["scans"]["full"] or [{}])[0]
    values = {
        "full_first_connect_to_sent_ms": m.get("full_first", {}).get("connect_to_sent_ms"),
        "incremental_notice_to_sent_ms": m.get("incremental", {}).get("notice_to_sent_ms_max"),
        "incremental_write_to_sent_ms": m.get("incremental", {}).get("write_to_sent_ms_max"),
        "full_cached_start_to_sent_ms": m.get("full_cached", {}).get("start_to_sent_ms"),
        "runtime_full_apply_ms": full_rt.get("apply_ms"),
        "runtime_incremental_apply_ms": rt["scans"].get("incremental_apply_ms_max"),
        "refs_depth1_ms": rt["queries"]["used_by_depth1"]["max_ms"],
        "refs_depth5_ms": max(rt["queries"]["used_by_depth5"]["max_ms"], rt["queries"]["uses_depth5"]["max_ms"]),
        "impact_ms": rt["impact"]["median_ms"],
    }
    checks = list(ed.get("checks", []))
    checks.append({"name": "the Runtime's index matched the editor's revision after every scan", "ok": rt["consistent"], "detail": None})
    for k, limit in TARGETS.items():
        v = values[k]
        ok = v is not None and v >= 0 and (a.scale != 1 or v <= limit)   # targets apply to scale 1
        checks.append({"name": f"{k} <= {limit}" if a.scale == 1 else f"{k} measured", "ok": ok, "detail": v})
    ok = all(c["ok"] for c in checks)
    report = {"ok": ok, "display": ed.get("display"), "godot": ed.get("godot"), "scale": a.scale,
              "editor_run_seconds": a.editor_seconds, "targets": TARGETS if a.scale == 1 else None, "values": values,
              "editor": m, "runtime": {k: v for k, v in rt.items() if k != "most_referenced"},
              "most_referenced": rt.get("most_referenced"), "checks": checks}
    a.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for c in checks:
        print(f"[{'PASS' if c['ok'] else 'FAIL'}] {c['name']}" + ("" if c["detail"] is None or c["ok"] else f"  {c['detail']}"))
    print(f"overall: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
