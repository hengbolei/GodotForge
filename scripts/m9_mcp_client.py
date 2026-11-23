"""M9 P9-1: a scripted MCP client (no model) for scripts/m9_mcp.ps1.

It waits for the MCP configuration the editor suite copied (m9_mcp_config.json in the work directory), starts the
bridge exactly as that configuration says, and does a suggest-mode task over MCP's stdio: read the editor context,
propose a new script, submit it, wait for the developer (the editor suite presses 应用), read the result back. Then
it checks the audit trail. Its checks go to m9_client_result.json; the editor suite reports them.

Usage: python scripts/m9_mcp_client.py --work <dir>"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime"))

from godotforge_runtime.config import project_dir  # noqa: E402

NAME = "godotforge-test-client"
PATH = "res://m9_mcp_test/speed.gd"
CONTENT = "extends Node\n\n## 由 MCP 客户端提出（M9 测试）\nvar speed := 300\n"


class Mcp:
    def __init__(self, cmd: list[str], stderr):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
        self.n = 0

    def send(self, msg: dict) -> None:
        self.p.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("the bridge closed its stdout")
            msg = json.loads(line.decode("utf-8"))   # every stdout line must be a protocol message
            if msg.get("id") == self.n:
                return msg

    def call(self, name: str, args: dict | None = None) -> dict:
        return self.rpc("tools/call", {"name": name, "arguments": args or {}})["result"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--timeout", type=float, default=150)
    a = ap.parse_args()
    checks: list[dict] = []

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
    with open(a.work / "m9_bridge_stderr.log", "wb") as err:
        mcp = Mcp([server["command"], *server["args"]], err)
        try:
            run(mcp, check)
        except Exception as e:   # a broken step is a failed check, never a hang
            check("the task over MCP ran to the end", False, f"{type(e).__name__}: {e}")
        mcp.p.stdin.close()
        try:
            code = mcp.p.wait(15)
        except subprocess.TimeoutExpired:
            mcp.p.kill()
            code = None
        check("the bridge exits when the client closes stdin", code == 0, code)

    audit = [json.loads(l) for f in sorted((project_dir(project) / "audit").glob("*.jsonl"))
             for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    mine = [e for e in audit if e.get("source") == f"mcp:{NAME}"]
    check("the audit trail has the client's calls with their source",
          {"editor.context", "script.create", "changes.submit"} <= {e.get("tool") for e in mine}, sorted({e.get("tool") for e in mine}))
    decided = [e for e in audit if e.get("kind") == "decision" and e.get("method") == "step.apply"]
    check("the developer's 应用 is audited as a decision", bool(decided))
    return finish(a.work, checks)


def run(mcp: Mcp, check) -> None:
    init = mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": NAME, "version": "1"}})
    check("initialize", init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"])
    mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    names = {t["name"] for t in mcp.rpc("tools/list")["result"]["tools"]}
    check("tools/list: read, edit and changes_* tools; no execute-only or control-plane ones",
          {"editor_context", "script_read", "script_create", "changes_submit", "changes_status"} <= names
          and not {"plan_propose", "ask_developer", "validate_run", "game_run", "step_apply", "policy_update"} & names, sorted(names))
    ctx = mcp.call("editor_context")
    check("editor_context returns the real editor's state", not ctx["isError"] and "structuredContent" in ctx)
    check("initialize lists the project's Skills (A9-3)", "- m9-test-skill：M9 测试用的 Skill" in init["result"].get("instructions", ""))
    sk = mcp.call("skill_load", {"name": "m9-test-skill"})
    check("skill_load returns the Skill's text", not sk["isError"] and "res://m9_mcp_test/" in sk["content"][0]["text"],
          sk["content"][0]["text"][:200])
    out = mcp.call("script_read", {"path": "C:/Windows/win.ini"})
    check("a path outside the project is refused by the policy", out["isError"], out["content"][0]["text"][:200])
    out = mcp.call("script_create", {"path": PATH, "content": CONTENT})
    check("script_create becomes a proposal", not out["isError"] and out["structuredContent"].get("proposed") is True,
          out["content"][0]["text"][:200])
    prev = mcp.call("changes_preview")["structuredContent"]
    check("changes_preview shows the pending group", len(prev["items"]) == 1 and "speed := 300" in prev["items"][0]["diff"])
    sem = prev.get("semantic") or {}
    check("changes_preview has the semantic diff (A9-2): the new script's declarations",
          [s["symbols"] for s in sem.get("scripts", [])] == [[{"kind": "extends", "name": "Node", "change": "added"},
                                                               {"kind": "var", "name": "speed", "change": "added"}]], sem)
    refs = mcp.call("project_refs", {"path": "res://addons/godotforge/ipc_client.gd"})
    found = [] if refs["isError"] else refs["structuredContent"]["refs"]
    check("project_refs over the real index: plugin.gd uses ipc_client.gd (a script reference)",
          {"path": "res://addons/godotforge/plugin.gd", "kind": "script", "depth": 1} in found, found[:5])
    sub = mcp.call("changes_submit", {"title": "新建 speed.gd", "summary": "M9 测试：MCP 客户端提出的一个新脚本。"})
    step_id = sub["structuredContent"]["step_id"]
    check("changes_submit hands the group to the developer", sub["structuredContent"]["state"] == "proposed", step_id)
    state, t0 = "proposed", time.monotonic()
    while state == "proposed" and time.monotonic() - t0 < 120:
        st = mcp.call("changes_status", {"step_id": step_id, "wait_seconds": 20})["structuredContent"]
        state = st["state"]
    check("changes_status reports the developer's decision: applied", state == "applied", state)
    back = mcp.call("script_read", {"path": PATH})
    check("the applied script reads back", not back["isError"] and "speed := 300" in back["content"][0]["text"])


def finish(work: Path, checks: list[dict]) -> int:
    ok = bool(checks) and all(c["ok"] for c in checks)
    (work / "m9_client_result.json").write_text(json.dumps({"ok": ok, "checks": checks}, ensure_ascii=False, indent=2),
                                                encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
