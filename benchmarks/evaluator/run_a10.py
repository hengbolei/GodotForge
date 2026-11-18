"""M4 acceptance, live (scripts/m4_a10.ps1): plays the editor against a real Runtime process that uses the real
DeepSeek adapter, in three phases whose times go into the report so the network monitors can be split:

  deny     egress "deny", DeepSeek selected: confirming it, and tasks in every mode, are refused   (A-10)
  control  egress allowed, DeepSeek confirmed: one short question - the monitors must see the API here,
           which shows they would have seen it in the deny phase
  budget   a daily limit below what the control phase spent: the next task stops before calling the
           model, and says so                                                                       (budget stop)

Usage: python run_a10.py --instance <id> --data <runtime data dir> --project <project root> --out <phases.json>"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "runtime"))

from support.mock_editor import MockEditor  # noqa: E402

UI = {"kind": "ui", "widget": "dock", "action": "a10"}


async def main(a) -> dict:
    ed = MockEditor(Path(a.data), a.instance, project_root=a.project)
    ed.scripts["res://player.gd"] = "extends CharacterBody2D\n\nvar speed := 200\n"
    out: dict = {"phases": {}, "checks": []}

    def check(name, ok, detail=None):
        out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail is not None and not ok else ""))

    async def done(sid, timeout=90.0):
        e = await ed.wait_event(lambda e: e["session_id"] == sid and e["type"] == "session_state"
                                and e.get("message") in ("completed", "failed", "cancelled"), timeout)
        return e["message"]

    await ed.connect()
    try:
        # ---- deny ------------------------------------------------------------------------------------
        t0 = time.time()
        r = await ed.request("policy.update", {"origin": UI, "egress": {"mode": "deny"}})
        check("deny: project set to deny", r.get("result", {}).get("egress", {}).get("mode") == "deny", r)
        r = await ed.request("egress.grant", {"provider_id": "deepseek", "origin": UI})
        check("deny: confirming DeepSeek is refused", r.get("error", {}).get("data", {}).get("gf_code") == "EGRESS_DENIED", r)
        await ed.request("provider.select", {"provider_id": "deepseek", "origin": UI})
        for mode in ("ask", "suggest", "execute"):
            r = await ed.start_task("用一句话介绍这个项目", mode=mode)
            check(f"deny: a {mode} task is refused", r.get("error", {}).get("data", {}).get("gf_code") == "EGRESS_DENIED", r)
        listing = (await ed.request("provider.list", {}))["result"]
        ds = next(p for p in listing["providers"] if p["id"] == "deepseek")
        check("deny: DeepSeek is shown as unavailable", not ds["available"], ds)
        await asyncio.sleep(2.0)
        out["phases"]["deny"] = [t0, time.time()]

        # ---- control ---------------------------------------------------------------------------------
        t1 = time.time()
        await ed.request("policy.update", {"origin": UI, "egress": {"mode": "confirm"}})
        await ed.request("egress.grant", {"provider_id": "deepseek", "origin": UI})
        # a sentence, not "OK": a one-token answer can open and close its connection between two samples of
        # the operating-system monitor (100 ms apart, each sample itself slow) - seen once in the M6 models CI
        sid = (await ed.start_task("用三句话介绍 Godot 引擎，不要调用任何工具。", mode="ask"))["result"]["session_id"]
        state = await done(sid)
        check("control: one question answered by DeepSeek", state == "completed", state)
        cost = [e for e in ed.events if e["session_id"] == sid and e["type"] == "budget"]
        spent = cost[-1].get("cost", {}).get("today", {}) if cost else {}
        check("control: the call was priced", bool(spent.get("amount")), cost[-1] if cost else None)
        await asyncio.sleep(1.0)
        out["phases"]["control"] = [t1, time.time()]

        # ---- budget ----------------------------------------------------------------------------------
        t2 = time.time()
        limit = max(float(spent.get("amount") or 0) / 2, 1e-9)
        r = await ed.request("policy.update", {"origin": UI, "budget": {"day": {"amount": limit, "currency": "USD"}}})
        check("budget: a daily limit below today's spending", "result" in r, r)
        ed.events.clear()
        sid = (await ed.start_task("再说一次 OK", mode="ask"))["result"]["session_id"]
        state = await done(sid)
        errors = [e.get("message", "") for e in ed.events if e["session_id"] == sid and e["type"] == "error"]
        check("budget: the task stops before calling the model and says why",
              state == "failed" and any("费用已达到上限" in m for m in errors), {"state": state, "errors": errors})
        await asyncio.sleep(1.0)
        out["phases"]["budget"] = [t2, time.time()]
        await ed.request("policy.update", {"origin": UI, "budget": {"day": None}})
    finally:
        await ed.disconnect()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    result = asyncio.run(main(a))
    Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    sys.exit(0 if all(c["ok"] for c in result["checks"]) else 1)
