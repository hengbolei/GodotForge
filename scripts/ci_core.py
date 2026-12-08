"""Core integration tests on any platform (M9 exit criterion 3: Linux / macOS; runs on Windows too).
Needs Python 3.12 with runtime/.venv (run this script with that venv's Python), Rust (cargo), and the pinned Godot in
engine/bin (scripts/fetch_godot.py). No model, no network: the Runtime uses the Fake Provider.

Steps:
  1. EditorHost: unit tests; build and install into the dev project (scripts/build_editor_host.py)
  2. Python unit tests (scripts/ci_pytest.py tests/runtime)
  3. GDScript static check of the plugin (godot --check-only)
  4. Real-editor suites, headless, on editor/:
       m0_roundtrip   protocol round trip with a Runtime in demo mode
       m1_lifecycle   the plugin launches the Runtime itself (default data directory), survives it being killed,
                      relaunches it and reconnects; the Runtime exits with the editor
       m1_dock        a task in the Dock against the Fake Provider, cancel, reconnect
       m2_edit        change groups, one Undo, path policy incl. a link out of the project
       m5_validation  execution authorization, validation in a copy of the project (process tree), parse error
       m9_mcp         an external agent over MCP's stdio bridge completes a suggest-mode task
  5. Contract tests on the traffic the suites just recorded

Writes docs/m9/core/<platform>.json (no local paths). Like scripts/ci.ps1, the suites refresh committed test
artifacts (docs reports, tests/contract/recordings): review them before committing.
Usage: <venv python> scripts/ci_core.py [--skip-build] [--suites m0_roundtrip,m2_edit] [--timeout 300]"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "runtime"))
from godotforge_runtime import platforms  # noqa: E402

EDITOR = ROOT / "editor"
WIN = sys.platform == "win32"
PY = sys.executable
SUITES = ["m0_roundtrip", "m1_lifecycle", "m1_dock", "m2_edit", "m5_validation", "m9_mcp"]


# ---- processes ------------------------------------------------------------------------------------------
def start(argv: list[str], env: dict, log: Path, cwd: Path | None = None) -> subprocess.Popen:
    log.parent.mkdir(parents=True, exist_ok=True)
    f = log.open("wb")
    return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                            start_new_session=not WIN)


def kill_tree(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    if WIN:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        p.wait(10)
    except subprocess.TimeoutExpired:
        pass


def wait(p: subprocess.Popen, seconds: float) -> bool:
    try:
        p.wait(seconds)
        return True
    except subprocess.TimeoutExpired:
        kill_tree(p)
        return False


def alive(pid: int) -> bool:
    from godotforge_runtime.procutil import is_process_alive
    return is_process_alive(pid)


def wait_for(cond, seconds: float, step: float = 0.2) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def godot() -> Path:
    """The editor binary: on Windows the main build (its pid is the editor's own), elsewhere the only one."""
    env = os.environ.get("GODOT_BIN")
    if env:
        return Path(env)
    names = platforms.godot_binary_names(platforms.current(), platform.machine())
    for n in ([names[-1]] if WIN else names):
        if (ROOT / "engine" / "bin" / n).is_file():
            return ROOT / "engine" / "bin" / n
    sys.exit("no pinned Godot in engine/bin: run scripts/fetch_godot.py (or set GODOT_BIN)")


def base_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GODOTFORGE_") and k not in ("DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY")}
    env["PYTHONPATH"] = str(ROOT / "runtime")
    env["GODOTFORGE_CREDENTIAL_STORE"] = "memory"    # never the developer's keychain / Secret Service
    env["GODOTFORGE_LANGUAGE"] = "zh"                 # the suites check the Chinese interface (M10)
    env.update(extra)
    return env


def report_checks(path: Path) -> tuple[bool, list[dict], str]:
    if not path.exists():
        return False, [], "no report"
    r = json.loads(path.read_text(encoding="utf-8"))
    checks = r.get("checks") or [{"name": s.get("step"), "ok": s.get("ok")} for s in r.get("steps", [])]
    return bool(r.get("ok")), [{"name": str(c.get("name")), "ok": bool(c.get("ok"))} for c in checks], str(r.get("display", ""))


def clear_layout() -> None:
    (EDITOR / ".godot" / "editor" / "editor_layout.cfg").unlink(missing_ok=True)


class Runtime:
    """A Runtime started by the test (the editor then connects to it as an external instance)."""

    def __init__(self, instance: str, env: dict, log: Path, mode: str = "serve", extra: list[str] | None = None):
        self.disc = Path(env["GODOTFORGE_DATA_DIR"]) / "runtime" / f"{instance}.json"
        self.disc.unlink(missing_ok=True)
        self.p = start([PY, "-m", "godotforge_runtime", "--mode", mode, "--instance", instance] + (extra or []),
                       env, log, cwd=ROOT / "runtime")
        if not wait_for(self.disc.exists, 20):
            kill_tree(self.p)
            raise RuntimeError("the Runtime did not write its discovery file")

    def stop(self) -> None:
        kill_tree(self.p)


def editor(env: dict, log: Path, timeout: float) -> bool:
    p = start([str(godot()), "--headless", "--editor", "--path", str(EDITOR)], env, log)
    return wait(p, timeout)


# ---- suites -------------------------------------------------------------------------------------------------
def suite_m0_roundtrip(work: Path, data: Path, timeout: float) -> dict:
    report = ROOT / "docs/m0/roundtrip_report.json"
    report.unlink(missing_ok=True)
    state = EDITOR / ".godot" / "editor"
    clear_layout()
    if state.is_dir():
        for f in state.glob("*.cfg"):
            if re.match(r"^(T\d_\d|m0_roundtrip)\.tscn-(editstate|folding)-", f.name):
                f.unlink()
    (EDITOR / "scenes" / "m0_roundtrip.tscn").write_bytes(b'[gd_scene format=3]\n\n[node name="Player" type="CharacterBody2D"]\n')
    pg = EDITOR / "project.godot"
    pg_bytes = pg.read_bytes()
    env = base_env(GODOTFORGE_DATA_DIR=str(data), GODOTFORGE_RECORD=str(ROOT / "tests/contract/recordings/m0_roundtrip.jsonl"))
    try:
        rt = Runtime("m0test", env, work / "runtime.log", mode="demo", extra=["--report", str(report)])
        finished = editor({**env, "GODOTFORGE_M0_AUTOQUIT": "1", "GODOTFORGE_TEST_TOOLS": "1", "GODOTFORGE_INSTANCE": "m0test"},
                          work / "editor.log", timeout)
        wait(rt.p, 15)
    finally:
        pg.write_bytes(pg_bytes)
    ok, checks, _ = report_checks(report)
    return {"ok": ok and finished, "checks": checks, "timed_out": not finished}


def suite_m1_lifecycle(work: Path, data: Path, timeout: float) -> dict:
    """The plugin launches the Runtime itself: the default data directory (no GODOTFORGE_DATA_DIR), so the editor's
    and the Runtime's per-platform rule must agree for the editor to find it."""
    ddir = platforms.default_data_dir()
    env = base_env()
    checks: list[dict] = []

    def check(name: str, ok: bool) -> None:
        checks.append({"name": name, "ok": bool(ok)})

    def count(log: Path, text: str) -> int:
        return log.read_text(encoding="utf-8", errors="replace").count(text) if log.exists() else 0

    def runtime_pid(disc: Path, since: float) -> int:
        try:
            if disc.stat().st_mtime < since:
                return -1
            return int(json.loads(disc.read_text(encoding="utf-8"))["pid"])
        except (OSError, ValueError, KeyError):
            return -1

    procs: list[subprocess.Popen] = []
    try:
        # A: connect once, then the editor quits; the Runtime shuts itself down
        since = time.time() - 1
        ed = start([str(godot()), "--headless", "--editor", "--path", str(EDITOR)],
                   {**env, "GODOTFORGE_TEST_QUIT_AFTER_CONNECTS": "1"}, work / "editor_a.log")
        procs.append(ed)
        log = ddir / "logs" / f"runtime-ed-{ed.pid}.log"
        disc = ddir / "runtime" / f"ed-{ed.pid}.json"
        n_conn, n_left = count(log, "editor connected"), count(log, "shutting down") + count(log, "editor disconnected")
        rt_pid = -1

        def got_pid() -> bool:
            nonlocal rt_pid
            rt_pid = runtime_pid(disc, since)
            return rt_pid > 0
        wait_for(got_pid, 90)
        check(f"A1 the plugin launched the Runtime in the default data directory and connected (Runtime pid {rt_pid})",
              wait_for(lambda: count(log, "editor connected") > n_conn, 90))
        check("A2 the editor exited cleanly", wait(ed, 30) and ed.returncode == 0)
        check("A3 the Runtime logged its shutdown",
              wait_for(lambda: count(log, "shutting down") + count(log, "editor disconnected") > n_left, 15))
        check("A4 the Runtime process is gone", rt_pid > 0 and wait_for(lambda: not alive(rt_pid), 15))
        check("A5 the discovery file is removed", wait_for(lambda: not disc.exists(), 15))

        # B: the Runtime is killed; the editor survives, relaunches it, reconnects, quits after the 2nd connection
        since = time.time() - 1
        out = work / "editor_b.log"
        ed = start([str(godot()), "--headless", "--editor", "--path", str(EDITOR)],
                   {**env, "GODOTFORGE_TEST_QUIT_AFTER_CONNECTS": "2"}, out)
        procs.append(ed)
        log = ddir / "logs" / f"runtime-ed-{ed.pid}.log"
        disc = ddir / "runtime" / f"ed-{ed.pid}.json"
        n_conn = count(log, "editor connected")
        wait_for(got_pid, 90)
        first = rt_pid
        check("B1 first connection", wait_for(lambda: count(log, "editor connected") > n_conn, 90))
        if first > 0:
            if WIN:
                subprocess.run(["taskkill", "/F", "/PID", str(first)], capture_output=True)
            else:
                os.kill(first, signal.SIGKILL)
        check(f"B2 the editor is still alive after the Runtime was killed (Runtime pid {first})", first > 0 and ed.poll() is None)
        finished = wait(ed, 60)
        check("B3 the editor reconnected to a relaunched Runtime (quit after the 2nd connection)", finished and ed.returncode == 0)
        check("B4 the Runtime log shows a connection after the relaunch", count(log, "editor connected") - n_conn >= 2)
        check("B5 the relaunched Runtime exited with the editor (discovery file removed)", wait_for(lambda: not disc.exists(), 15))
        text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
        dock = [f"{m[0]}/{m[1]}" for m in re.findall(r"GodotForge test: dock (online|offline) send_enabled=(\w+)", text)]
        check(f"B6 the Dock showed offline with sending disabled, then online again ({' -> '.join(dock)})",
              dock == ["online/true", "offline/false", "online/true"])
    finally:
        for p in procs:
            kill_tree(p)
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "timed_out": False}


def _fake_suite(work: Path, data: Path, timeout: float, *, instance: str, report: str, record: str | None,
                fake: str | None, flag: str, cleanup: list[str], extra_env: dict | None = None) -> dict:
    rep = ROOT / report
    rep.unlink(missing_ok=True)
    clear_layout()
    for c in cleanup:
        shutil.rmtree(EDITOR / c, ignore_errors=True)
    env = base_env(GODOTFORGE_DATA_DIR=str(data), GODOTFORGE_DEFAULT_PROVIDER="fake", **(extra_env or {}))
    if fake:
        env["GODOTFORGE_FAKE_SCRIPT"] = str(ROOT / fake)
    if record:
        env["GODOTFORGE_RECORD"] = str(ROOT / record)
    rt = Runtime(instance, env, work / "runtime.log")
    try:
        finished = editor({**env, "GODOTFORGE_INSTANCE": instance, flag: "1"}, work / "editor.log", timeout)
    finally:
        rt.stop()
        for c in cleanup:
            shutil.rmtree(EDITOR / c, ignore_errors=True)
    ok, checks, _ = report_checks(rep)
    return {"ok": ok and finished, "checks": checks, "timed_out": not finished}


def suite_m1_dock(work, data, timeout):
    return _fake_suite(work, data, timeout, instance="docktest", report="docs/m1/dock_report.json",
                       record="tests/contract/recordings/m1_dock.jsonl", fake="tests/fixtures/m1_dock_fake_script.json",
                       flag="GODOTFORGE_TEST_DOCK", cleanup=[],
                       extra_env={"DEEPSEEK_API_KEY": "sk-dock-test-placeholder-not-a-real-key", "DEEPSEEK_BASE_URL": "http://127.0.0.1:9"})


def suite_m5_validation(work, data, timeout):
    return _fake_suite(work, data, timeout, instance="validationtest", report="docs/m5/validation_report.json",
                       record="tests/contract/recordings/m5_validation.jsonl", fake="tests/fixtures/m5_validation_fake_script.json",
                       flag="GODOTFORGE_TEST_VALIDATION", cleanup=["m5_validation"])


def suite_m2_edit(work: Path, data: Path, timeout: float) -> dict:
    rep = ROOT / "docs/m2/edit_report.json"
    rep.unlink(missing_ok=True)
    clear_layout()
    env = base_env(GODOTFORGE_DATA_DIR=str(data), GODOTFORGE_INSTANCE="edittest", GODOTFORGE_TEST_EDIT="1")
    try:
        finished = editor(env, work / "editor.log", timeout)
    finally:
        for f in ("scenes/m2_undo.tscn", "scripts/m2_undo_probe.gd", "scenes/m4_other.tscn", "scenes/m4_other2.tscn",
                  "scenes/m4_fresh.tscn", "scenes/m4_batch.tscn", "scripts/m4_evil.gd", "scripts/m6_crlf.gd"):
            for p in (EDITOR / f).parent.glob(Path(f).name + "*"):
                p.unlink(missing_ok=True)
        link = EDITOR / "m4_link"                       # the path-policy check's link: removed, never followed
        if os.path.lexists(link):
            if WIN:
                subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
            else:
                os.unlink(link)
    ok, checks, _ = report_checks(rep)
    return {"ok": ok and finished, "checks": checks, "timed_out": not finished}


def suite_m9_mcp(work: Path, data: Path, timeout: float) -> dict:
    rep = ROOT / "docs/m9/mcp_report.json"
    rep.unlink(missing_ok=True)
    clear_layout()
    mwork = EDITOR / ".godot" / "godotforge_test" / "m9mcp"
    mwork.mkdir(parents=True, exist_ok=True)
    for f in mwork.iterdir():
        if f.is_file():
            f.unlink()
    for d in ("m9_mcp_test", "godotforge"):
        shutil.rmtree(EDITOR / d, ignore_errors=True)
    env = base_env(GODOTFORGE_DATA_DIR=str(data), GODOTFORGE_DEFAULT_PROVIDER="fake",
                   GODOTFORGE_FAKE_SCRIPT=str(ROOT / "tests/fixtures/m7_touch_fake_script.json"))
    rt = Runtime("m9mcp", {**env, "GODOTFORGE_RECORD": str(ROOT / "tests/contract/recordings/m9_mcp.jsonl")}, work / "runtime.log")
    client = start([PY, str(ROOT / "scripts/m9_mcp_client.py"), "--work", str(mwork)], env, work / "client.log")
    try:
        finished = editor({**env, "GODOTFORGE_INSTANCE": "m9mcp", "GODOTFORGE_TEST_M9_MCP": "1", "GODOTFORGE_M9_WORK": str(mwork)},
                          work / "editor.log", timeout)
        wait(client, 20)
    finally:
        kill_tree(client)
        rt.stop()
        for d in ("m9_mcp_test", "godotforge"):
            shutil.rmtree(EDITOR / d, ignore_errors=True)
    left = list((data / "mcp").glob("*.json")) if (data / "mcp").is_dir() else []
    ok, checks, _ = report_checks(rep)
    checks.append({"name": "no MCP endpoint file left behind after MCP was switched off", "ok": not left})
    return {"ok": ok and finished and not left, "checks": checks, "timed_out": not finished}


# ---- steps -------------------------------------------------------------------------------------------------
def run_cmd(argv: list[str], log: Path, cwd: Path = ROOT, env: dict | None = None, timeout: float = 1800) -> tuple[bool, str]:
    p = start(argv, env or base_env(), log, cwd=cwd)
    ok = wait(p, timeout) and p.returncode == 0
    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:] if log.exists() else []
    return ok, (tail[0] if tail else "")


def gdscript_check(log: Path) -> tuple[bool, str]:
    files = sorted((EDITOR / "addons" / "godotforge").rglob("*.gd"))
    bad = []
    with log.open("w", encoding="utf-8") as out:
        for f in files:
            res = "res://" + f.relative_to(EDITOR).as_posix()
            r = subprocess.run([str(godot()), "--headless", "--path", str(EDITOR), "--check-only", "--script", res],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, env=base_env())
            if r.returncode != 0:
                bad.append(res)
                out.write(f"FAIL {res}\n{r.stdout[-2000:]}{r.stderr[-2000:]}\n")
    return not bad, f"{len(files)} scripts checked, {len(bad)} with errors"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-build", action="store_true")
    ap.add_argument("--skip-unit", action="store_true", help="skip the Python unit tests and the GDScript check")
    ap.add_argument("--suites", default=",".join(SUITES))
    ap.add_argument("--timeout", type=float, default=300)
    a = ap.parse_args()
    suites = [s for s in a.suites.split(",") if s]
    unknown = set(suites) - set(SUITES)
    if unknown:
        sys.exit(f"unknown suites: {', '.join(sorted(unknown))}")
    logs = ROOT / ".ci" / "core"
    shutil.rmtree(logs, ignore_errors=True)
    logs.mkdir(parents=True)
    t_all = time.monotonic()
    steps: list[dict] = []

    def record(name: str, ok: bool, secs: float, detail: str = "", checks: list | None = None) -> None:
        # the report is committed: no local paths in it
        detail = detail.replace(str(ROOT), "<repo>").replace(ROOT.as_posix(), "<repo>").replace(str(Path.home()), "~")
        steps.append({"step": name, "ok": ok, "seconds": round(secs, 1), "detail": detail, **({"checks": checks} if checks is not None else {})})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} ({secs:.1f}s) {detail}", flush=True)
        for c in checks or []:
            if not c["ok"]:
                print(f"    ! {c['name']}", flush=True)

    if not a.skip_build:
        t = time.monotonic()
        ok, tail = run_cmd(["cargo", "test", "--release", "-q"], logs / "rust_test.log", cwd=ROOT / "editor_host")
        record("rust: EditorHost unit tests", ok, time.monotonic() - t, tail)
        t = time.monotonic()
        ok, tail = run_cmd([PY, str(ROOT / "scripts/build_editor_host.py")], logs / "rust_build.log")
        record("rust: build EditorHost and install into the dev project", ok, time.monotonic() - t, tail)
    if not a.skip_unit:
        t = time.monotonic()
        ok, tail = run_cmd([PY, str(ROOT / "scripts/ci_pytest.py"), str(ROOT / "tests/runtime")], logs / "python.log")
        record("python: unit tests (parallel)", ok, time.monotonic() - t, tail)
        t = time.monotonic()
        ok, tail = gdscript_check(logs / "gdscript.log")
        record("gdscript: static check (godot --check-only)", ok, time.monotonic() - t, tail)

    for s in suites:
        work = logs / s
        work.mkdir()
        data = Path(tempfile.mkdtemp(prefix=f"gf_core_{s}_"))
        t = time.monotonic()
        try:
            r = globals()[f"suite_{s}"](work, data, a.timeout)
        except Exception as e:  # noqa: BLE001 - one suite's setup failure is that suite's failure
            r = {"ok": False, "checks": [{"name": f"suite error: {type(e).__name__}: {e}", "ok": False}], "timed_out": False}
        finally:
            shutil.rmtree(data, ignore_errors=True)
        n = len(r["checks"])
        passed = sum(c["ok"] for c in r["checks"])
        record(f"editor: {s}", r["ok"], time.monotonic() - t, f"{passed}/{n} checks" + (", TIMEOUT" if r["timed_out"] else ""), r["checks"])

    t = time.monotonic()
    ok, tail = run_cmd([PY, "-m", "pytest", str(ROOT / "tests/contract"), "-q", "-p", "no:cacheprovider"], logs / "contract.log")
    record("contract: fresh recordings from both sides", ok, time.monotonic() - t, tail)

    total = time.monotonic() - t_all
    ok_all = all(s["ok"] for s in steps)
    gv = subprocess.run([str(godot()), "--version"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines()
    info = {"system": platform.system(), "release": platform.release(), "machine": platform.machine(),
            "python": platform.python_version(), "godot": gv[-1] if gv else "?"}
    out = ROOT / "docs" / "m9" / "core" / f"{platforms.current()}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"ok": ok_all, "platform": info, "minutes": round(total / 60, 1),
                               "finished": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": steps}, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    print(f"core: {'PASS' if ok_all else 'FAIL'} in {total / 60:.1f} min ({info['system']} {info['machine']}); report {out.relative_to(ROOT).as_posix()}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
