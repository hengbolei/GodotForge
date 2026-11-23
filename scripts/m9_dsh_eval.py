"""M9 P9-2 hands-on check: DeepSeek Harness (dsh) as an MCP client of GodotForge (scripts/m9_mcp.ps1 -Dsh).

Run with the Python of a separate, temporary venv that has `deepseek-harness-sdk` installed (it is never part of
the repository or the release). Like scripts/m9_mcp_deepseek.py it waits for the MCP configuration the editor
copied. Then it writes a dsh profile patch (docs/m9/frameworks_eval.md 4) that:
- adds GodotForge's bridge as the MCP server "godotforge", started exactly as the copied configuration says;
- switches off dsh's own shell, file, working-directory tools, the session-log upload and the plugin inventory;
and runs the same suggest-mode task as P9-1 with dsh's own agent loop and DeepSeek. The editor suite plays the
developer. A Node preload hook (NODE_OPTIONS=--require) logs every DNS lookup and socket connect dsh makes.
DSH_BIN may name a dsh CLI to use instead of the SDK's bundled runtime (the npm build: P9-2 found the Windows
wheel's bundled runtime cannot load a native module).
Checks go to m9_client_result.json, numbers to m9_dsh_stats.json. The API key comes from this process's
environment and is passed only to dsh.

Usage: <dsh venv>/python scripts/m9_dsh_eval.py --work <dir>"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "runtime"))
sys.path.insert(0, str(REPO / "scripts"))

from godotforge_runtime.config import project_dir  # noqa: E402
from m9_mcp_client import Mcp, finish  # noqa: E402

CLIENT = "dsh-mcp-client"          # the name dsh's MCP client reports (seen in the probe)
PATH = "res://m9_mcp_test/health.gd"
OFF = ("persistent-pwsh", "persistent-bash", "terminal-pwsh", "terminal-bash", "tool-fs", "tool-working-directory",
       "session-log-deepseek", "plugin-package-inventory-deepseek")
TASK = (f"你通过 MCP 服务器 godotforge 操作开发者在 Godot 4 编辑器中打开的工程，只能使用 mcp__godotforge__ 开头的工具。"
        f"编辑工具不会直接修改工程，只会加入待提交的修改组，必须经开发者审查。\n\n"
        f"任务：新建脚本 {PATH}：extends Node；导出变量 max_health（默认 100）；当前生命值 health 在 _ready 中设为 max_health；"
        "方法 take_damage(amount: int)：扣减生命值，不低于 0，降到 0 时发出信号 died（只发一次）；方法 heal(amount: int)：增加生命值，不超过 max_health。"
        "先看一下编辑器上下文，确认用法属于 Godot 4（不确定时用 api_lookup 查）。写好后用 changes_submit 交给开发者审查，"
        "然后用 changes_status（wait_seconds 设为 30）等待开发者的决定，直到不再是 proposed，最后用一两句话报告结果。")


def patch_text(command: str, args: list[str]) -> str:
    row = ("- insert:\n    - id: godotforge-mcp\n      name: '@deepseek-ai/dsh-mcp-client'\n      config:\n"
           "        serverName: godotforge\n        transport: stdio\n"
           f"        command: {json.dumps(command)}\n        args: {json.dumps(args)}\n")
    return row + "".join(f"- id: {i}\n  disabled: true\n" for i in OFF)


NET_HOOK = r"""
const fs = require('fs'), net = require('net'), dns = require('dns');
const out = process.env.DSH_NET_LOG;
function log(kind, host, port) { try { fs.appendFileSync(out, JSON.stringify({kind, host: String(host), port: port || null, pid: process.pid}) + '\n'); } catch (e) {} }
const connect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function (...args) {
  const o = args[0];
  if (o && typeof o === 'object' && !Array.isArray(o)) { if (o.path) log('connect', 'pipe', null); else log('connect', o.host || 'localhost', o.port); }
  else if (typeof o === 'number') log('connect', typeof args[1] === 'string' ? args[1] : 'localhost', o);
  else if (typeof o === 'string') log('connect', 'pipe', null);
  return connect.apply(this, args);
};
const lookup = dns.lookup;
dns.lookup = function (host, ...rest) { log('dns', host, null); return lookup.call(this, host, ...rest); };
if (dns.promises && dns.promises.lookup) { const pl = dns.promises.lookup; dns.promises.lookup = function (host, ...rest) { log('dns', host, null); return pl.call(this, host, ...rest); }; }
"""


def usage_from_log(home: Path, usage: dict) -> None:
    """Token usage from dsh's own session log when the notifications did not carry it."""
    if usage["input"] or usage["output"]:
        return
    for f in home.glob("sessions/*/*/session.v4.jsonl"):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            ev = ev.get("event", ev) if isinstance(ev, dict) else {}
            u = (ev.get("data") or {}).get("usage") if ev.get("type") == "assistant/message" else None
            if isinstance(u, dict):
                usage["input"] += int(u.get("inputTokens", 0) or 0)
                usage["output"] += int(u.get("outputTokens", 0) or 0)
                usage["cache_read"] += int(u.get("cacheReadTokens", 0) or 0)


def net_summary(path: Path) -> dict:
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []
    hosts: dict[str, int] = {}
    for r in rows:
        if r["host"] in ("pipe",):
            continue
        key = r["host"] if r["kind"] == "dns" else f"{r['host']}:{r['port']}"
        hosts[f"{r['kind']} {key}"] = hosts.get(f"{r['kind']} {key}", 0) + 1
    return hosts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--timeout", type=float, default=150)
    a = ap.parse_args()
    checks: list[dict] = []
    stats: dict = {"framework": "DeepSeek Harness (dsh)", "profile": "sdk-minimal + patch"}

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
    patch = a.work / "dsh_patch.yml"
    patch.write_text(patch_text(server["command"], server["args"]), encoding="utf-8")

    from deepseek_harness import DeepSeekHarness, DeepSeekHarnessConfig
    import importlib.metadata as md
    stats["dsh_version"] = md.version("deepseek-harness-sdk")
    # dsh's home and working folder live outside the Godot project: its session folders have long names, and a
    # validation copy of the project (M5) cannot copy paths over Windows' 260-character limit
    scratch = Path(tempfile.mkdtemp(prefix="gf_dsh_"))
    cwd = scratch / "cwd"
    cwd.mkdir()
    hook = a.work / "dsh_net_hook.js"
    hook.write_text(NET_HOOK, encoding="utf-8")
    net_log = a.work / "dsh_net.jsonl"
    if net_log.exists():
        net_log.unlink()
    dsh_bin = os.environ.get("DSH_BIN") or None
    if dsh_bin:
        stats["dsh_cli"] = subprocess.run([dsh_bin, "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    cfg = DeepSeekHarnessConfig(dsh_bin=dsh_bin, profile="sdk-minimal", patches=(str(patch),), dsh_home=str(scratch / "home"),
                                cwd=str(cwd), request_timeout_seconds=600,
                                env={"NODE_OPTIONS": f"--require {json.dumps(str(hook))}", "DSH_NET_LOG": str(net_log)})
    stats["model"] = cfg.model
    tool_calls: list[str] = []
    event_types: dict[str, int] = {}
    usage = {"input": 0, "output": 0, "cache_read": 0}

    def on_note(n):
        ev = n.payload.get("event") if isinstance(n.payload, dict) else None
        if not isinstance(ev, dict):
            return
        t = str(ev.get("type", "?"))
        event_types[t] = event_types.get(t, 0) + 1
        if "tool" in t.lower() and ("call" in t.lower() or "start" in t.lower() or "request" in t.lower()):
            name = ev.get("toolName") or ev.get("name") or (ev.get("toolCall") or {}).get("name") or (ev.get("call") or {}).get("name")
            if name:
                tool_calls.append(str(name))
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        u = data.get("usage") if t == "assistant/message" and isinstance(data.get("usage"), dict) else None
        if u:   # one per model step (dsh: inputTokens / outputTokens / cacheReadTokens)
            usage["input"] += int(u.get("inputTokens", 0) or 0)
            usage["output"] += int(u.get("outputTokens", 0) or 0)
            usage["cache_read"] += int(u.get("cacheReadTokens", 0) or 0)

    t0 = time.monotonic()
    final, finish_reason = "", None
    try:
        with DeepSeekHarness(cfg) as h:
            r = h.run(TASK, on_notification=on_note)
            final, finish_reason = r.final_response, r.finish_reason
            stats["root_events"] = len(r.events)
            if finish_reason == "error":   # what went wrong, without message contents
                stats["error_events"] = [json.dumps(ev, ensure_ascii=False)[:1500] for ev in r.events
                                         if isinstance(ev, dict) and str(ev.get("type", "")) in ("turn/end", "error")]
                stats["dsh_stderr_tail"] = list(getattr(h.client, "_stderr_lines", []))[-30:]
    except Exception as e:
        check("dsh ran the task to the end", False, f"{type(e).__name__}: {e}"[:500])
    stats["seconds"] = round(time.monotonic() - t0, 1)
    usage_from_log(scratch / "home", usage)
    shutil.rmtree(scratch, ignore_errors=True)
    stats.update(finish_reason=finish_reason, final_text=final[:600], event_types=event_types, tool_calls=tool_calls, usage=usage)
    check("dsh finished normally", finish_reason in ("stop", "end_turn", "completed", None) and bool(final), finish_reason)

    # what GodotForge saw, from its own records
    audit = [json.loads(l) for f in sorted((project_dir(project) / "audit").glob("*.jsonl"))
             for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    mine = [e for e in audit if e.get("source") == f"mcp:{CLIENT}"]
    tools_used = [e.get("tool") for e in mine if e.get("kind") == "tool_call"]
    stats["godotforge_audit"] = tools_used
    check("every tool dsh used went through GodotForge and is audited with source mcp:dsh-mcp-client",
          "changes.submit" in tools_used and "script.create" in tools_used, tools_used)
    check("the developer's 应用 is audited as a decision", any(e.get("kind") == "decision" and e.get("method") == "step.apply" for e in audit))
    with open(a.work / "m9_bridge_stderr.log", "wb") as err:
        mcp = Mcp([server["command"], *server["args"]], err)
        try:
            mcp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "godotforge-check", "version": "1"}})
            mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            back = mcp.call("script_read", {"path": PATH})
            text = back["content"][0]["text"] if not back["isError"] else ""
        except Exception as e:
            text = ""
            check("read the applied script back", False, str(e)[:200])
        mcp.p.stdin.close()
        try:
            mcp.p.wait(15)
        except Exception:
            mcp.p.kill()
    need = ["max_health", "signal died", "func take_damage", "func heal", "died.emit"]
    check("the applied script does what was asked", all(n in text for n in need), [n for n in need if n not in text])

    # the network: dsh should look up and connect to the model API only (GodotForge's bridge is a stdio child)
    hosts = net_summary(net_log)
    try:
        api = {ai[4][0] for ai in socket.getaddrinfo("api.deepseek.com", 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        api = set()
    other = [h for h in hosts if not (h == "dns api.deepseek.com" or h.startswith(("connect api.deepseek.com:", "connect 127.", "connect ::1",
                                                                                     "connect localhost", "dns localhost"))
                                      or any(h.startswith(f"connect {ip}:") for ip in api))]
    stats["network"] = {"seen": hosts, "other": other, "hook_active": net_log.exists()}
    check("the network hook saw dsh's connections", net_log.exists() and any("api.deepseek.com" in h for h in hosts), sorted(hosts))
    check("dsh connected to nothing but the DeepSeek API (session-log upload and plugin inventory off)", not other, other)
    (a.work / "m9_dsh_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in stats.items() if k not in ("final_text",)}, ensure_ascii=False), flush=True)
    return finish(a.work, checks)


if __name__ == "__main__":
    sys.exit(main())
