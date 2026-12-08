"""Validation (M5, DESIGN 10): runs the project's code in a validation copy and reports what the engine saw.

The developer's project is never touched. The Runtime syncs the project into a validation copy under its data
directory, overlays what is unsaved in the editor (fs.unsaved), removes GodotForge's own plugin, installs the
protected test driver (tools/test_runner/runner.gd) into res://godotforge_tests/ and then runs, in order:

  L1 structure  Python, no engine: references between files, autoloads, main scene, input actions the scripts
                ask for, the scenes the run needs
  L2 engine     headless import, then the driver's check mode loads every script, scene and resource and
                records the parse and load errors with their files and lines
  L3 run        the driver starts the scene and lets it run (lifecycle, runtime errors)
  L4 function   the driver runs the confirmed test plans (real key events, assertions)

L3 and L4 share one driver process. Every Godot process is started from a fixed binary with an argument list
(no shell), inside a Windows Job Object: a wall-clock budget for the whole validation (default 120 s), a cap on
output and memory, and on timeout, cancel or exit the whole process tree is terminated (R-09). The report never
calls something passed on an exit code: a level passes only if it ran, the driver's report is complete and its
completion marker carries the plan's hash, and nothing was skipped, blocked or timed out (R-10).

Running a validation runs project code (import runs @tool scripts and plugins; loading a scene runs its
scripts), so callers must hold the session's execution authorization (CP-EXEC, step 4)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .i18n import tr
from . import config

LEVELS = ("L1", "L2", "L3", "L4")
DEFAULT_TIMEOUT_S = 120
MAX_OUTPUT = 10 * 1024 * 1024        # per process (DESIGN 10.5: 10 MB of log per process)
MAX_JOB_MEMORY = 4 * 1024 ** 3
MAX_CHECK_FILES = 3000
MAX_COPY_BYTES = 4 * 1024 ** 3
BOOT_FRAMES = 60
RUNNER_SOURCE = config.resource_path("tools", "test_runner", "runner.gd")   # the release ships it next to the package (M8)
RUNNER_RES = "res://godotforge_tests/runner.gd"
DONE_MARKER = "GODOTFORGE_RUNNER_DONE"
OWN_ADDON = "addons/godotforge"
# Never copied: version control, editor state, caches the import rebuilds, GodotForge itself
SKIP_TOP = {".git", ".hg", ".svn", "godotforge_tests"}
SKIP_GODOT = {"editor", "shader_cache", "godotforge", "godotforge_test"}   # godotforge_test: our own suites' data
SKIP_NAMES = {"Thumbs.db", ".DS_Store"}
CHECK_EXT = {".gd", ".tscn", ".tres", ".gdshader"}


class ValidationBusy(Exception):
    pass


# ---- processes in a job object ----------------------------------------------------------------------
@dataclass
class ProcResult:
    exit_code: int | None
    output: str
    timed_out: bool = False
    cancelled: bool = False
    output_limited: bool = False
    duration_ms: int = 0
    pid: int = 0


class _Job:
    """A Windows Job Object that kills every process in it when closed or terminated."""

    def __init__(self, memory_limit: int = MAX_JOB_MEMORY):
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("R", "W", "O", "RB", "WB", "OB")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        class ACCOUNTING(ctypes.Structure):
            _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                        ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                        ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                        ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

        self._ct, self._ACCOUNTING = ctypes, ACCOUNTING
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.CreateJobObjectW.restype = wintypes.HANDLE
        self.k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        for fn in ("SetInformationJobObject", "QueryInformationJobObject"):
            getattr(self.k32, fn).restype = wintypes.BOOL
        self.k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.k32.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
        info = EXTENDED()
        info.Basic.LimitFlags = 0x2000 | 0x200          # KILL_ON_JOB_CLOSE | JOB_MEMORY
        info.JobMemoryLimit = memory_limit
        if not self.k32.SetInformationJobObject(wintypes.HANDLE(self.handle), 9, ctypes.byref(info), ctypes.sizeof(info)):
            err = ctypes.get_last_error()
            self.close()
            raise OSError(err, "SetInformationJobObject failed")

    def assign(self, process_handle: int) -> None:
        if not self.k32.AssignProcessToJobObject(self.handle, process_handle):
            raise OSError(self._ct.get_last_error(), "AssignProcessToJobObject failed")

    def active(self) -> int:
        acc = self._ACCOUNTING()
        if not self.k32.QueryInformationJobObject(self.handle, 1, self._ct.byref(acc), self._ct.sizeof(acc), None):
            return -1
        return int(acc.ActiveProcesses)

    def terminate(self) -> None:
        if self.handle:
            self.k32.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        if self.handle:
            self.k32.CloseHandle(self.handle)
            self.handle = None


def _resume(process_handle: int) -> None:
    import ctypes
    from ctypes import wintypes
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess(process_handle)


def run_process(args: list[str], cwd: str | None, timeout_s: float, cancel: threading.Event | None = None,
                max_output: int = MAX_OUTPUT, on_job=None) -> ProcResult:
    """Run a fixed executable with an argument list (no shell). On Windows the process starts suspended, joins a
    Job Object and only then runs, so neither it nor anything it starts can escape: on timeout, cancel, too much
    output or normal exit, every process left in the job is terminated."""
    t0 = time.monotonic()
    win = sys.platform == "win32"
    job = _Job() if win else None
    flags = (0x00000004 | 0x08000000) if win else 0          # CREATE_SUSPENDED | CREATE_NO_WINDOW
    try:
        p = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=flags, start_new_session=not win)
    except BaseException:
        if job:
            job.close()
        raise
    if job:
        try:
            job.assign(int(p._handle))       # noqa: SLF001 - the process handle Popen holds
        except OSError:
            p.kill()
            job.close()
            raise
        _resume(int(p._handle))              # noqa: SLF001
        if on_job:
            on_job(job)
    chunks: list[bytes] = []
    size = [0]
    limited = threading.Event()

    def reader() -> None:
        while True:
            b = p.stdout.read1(65536) if hasattr(p.stdout, "read1") else p.stdout.read(65536)
            if not b:
                return
            if size[0] < max_output:
                chunks.append(b[: max_output - size[0]])
            size[0] += len(b)
            if size[0] > max_output:
                limited.set()

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    def kill_tree() -> None:
        if job:
            job.terminate()
        else:
            try:
                os.killpg(p.pid, 9)
            except (ProcessLookupError, PermissionError):
                pass

    timed_out = cancelled = False
    deadline = t0 + max(0.0, timeout_s)
    while p.poll() is None:
        if cancel is not None and cancel.is_set():
            cancelled = True
        elif time.monotonic() > deadline:
            timed_out = True
        if cancelled or timed_out or limited.is_set():
            kill_tree()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            break
        time.sleep(0.02)
    kill_tree()                               # anything the process started and left behind
    th.join(timeout=5)
    if job:
        job.close()
    try:
        p.stdout.close()
    except OSError:
        pass
    out = b"".join(chunks).decode("utf-8", errors="replace")
    return ProcResult(None if (timed_out or cancelled or limited.is_set()) else p.returncode, out, timed_out, cancelled,
                      limited.is_set(), int((time.monotonic() - t0) * 1000), p.pid)


# ---- the Godot binary ---------------------------------------------------------------------------------
_bin_hash: dict[tuple, str] = {}


def godot_binary() -> Path | None:
    """The fixed Godot executable: the one the editor runs (passed by the launcher as GODOTFORGE_GODOT), its
    console build when it sits next to it (same engine, output on the console), else the pinned development
    binary in engine/bin (its file name per platform: platforms.godot_binary_names)."""
    from .platforms import pinned_godot
    env = os.environ.get("GODOTFORGE_GODOT")
    if env:
        p = Path(env)
        console = p.with_name(p.stem + "_console" + p.suffix)   # Windows only: other builds have no console twin
        if not p.stem.endswith("_console") and console.is_file():
            return console
        return p if p.is_file() else None
    return pinned_godot(Path(__file__).resolve().parents[2] / "engine" / "bin")


def binary_sha256(p: Path) -> str:
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime_ns)
    if key not in _bin_hash:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        _bin_hash[key] = h.hexdigest()
    return _bin_hash[key]


# ---- the validation copy -------------------------------------------------------------------------------
def _skip(rel: tuple[str, ...]) -> bool:
    if not rel:
        return False
    if rel[0] in SKIP_TOP or rel[-1] in SKIP_NAMES:
        return True
    if rel[0] == ".godot" and len(rel) > 1 and rel[1] in SKIP_GODOT:
        return True
    if len(rel) >= 2 and rel[0] == "addons" and rel[1] == "godotforge":
        return True
    return False


def long_path(p: Path) -> Path:
    """On Windows, the extended-length form of an absolute path (prefixed with //?/ or //?/UNC/ in Windows'
    backslash form): paths over 260 characters work without the system-wide long-path setting. Elsewhere, the
    path as it is."""
    if os.name != "nt":
        return p
    s = str(Path(os.path.abspath(p)))
    if s.startswith("\\\\?\\"):
        return Path(s)
    if s.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + s[2:])
    return Path("\\\\?\\" + s)


def sync_copy(src: Path, dst: Path) -> dict:
    """Make dst mirror src (minus the skipped parts), copying only what changed (size or mtime). Files that are
    gone from the project are removed, except the import products under .godot/ that the import keeps.
    Works on extended-length paths, so a deep path in the project (a tool's cache under .godot/, say) does not
    stop the copy at Windows' 260-character limit."""
    src, dst = long_path(src), long_path(dst)
    seen: set[str] = set()
    copied = total = 0
    for dirpath, dirnames, filenames in os.walk(src):
        rel_dir = Path(dirpath).relative_to(src).parts
        dirnames[:] = [d for d in dirnames if not _skip(rel_dir + (d,)) and not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            rel = rel_dir + (name,)
            if _skip(rel):
                continue
            s = Path(dirpath, name)
            if s.is_symlink():
                continue
            key = "/".join(rel)
            seen.add(key)
            st = s.stat()
            total += st.st_size
            if total > MAX_COPY_BYTES:
                raise OSError(tr("工程太大（超过 4 GB），无法建立验证副本"))
            d = dst.joinpath(*rel)
            try:
                dt = d.stat()
                if dt.st_size == st.st_size and dt.st_mtime_ns == st.st_mtime_ns:
                    continue
            except FileNotFoundError:
                pass
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            copied += 1
    removed = 0
    if dst.exists():
        for dirpath, dirnames, filenames in os.walk(dst):
            rel_dir = Path(dirpath).relative_to(dst).parts
            if rel_dir[:1] in ((".godot",), ("godotforge_tests",)):
                continue
            for name in filenames:
                key = "/".join(rel_dir + (name,))
                if key not in seen and not (rel_dir == () and name in ("project.godot",)):
                    Path(dirpath, name).unlink()
                    removed += 1
    return {"files": len(seen), "copied": copied, "removed": removed, "bytes": total}


def _strip_own_plugin(proj: Path) -> None:
    """GodotForge must not run inside its own validation copy: drop it from the enabled plugins and from the
    extension list (the EditorHost GDExtension lives in the addon)."""
    pg = proj / "project.godot"
    text = pg.read_text(encoding="utf-8")
    new = re.sub(r'"res://addons/godotforge/plugin\.cfg"\s*,?\s*', "", text)
    new = new.replace(", )", ")").replace(",)", ")")
    if new != text:
        pg.write_text(new, encoding="utf-8")
    ext = proj / ".godot" / "extension_list.cfg"
    if ext.exists():
        lines = [ln for ln in ext.read_text(encoding="utf-8").splitlines() if "addons/godotforge/" not in ln]
        ext.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _res_to_path(proj: Path, res: str) -> Path:
    return proj.joinpath(*res[len("res://"):].split("/"))


# ---- L1: structure ---------------------------------------------------------------------------------------
_EXT_RES = re.compile(r'\[ext_resource\b[^\]]*?\bpath="(res://[^"]+)"')
_ACTION_CALL = re.compile(r'\b(?:is_action(?:_pressed|_just_pressed|_just_released|_released)?|get_action_(?:raw_)?strength'
                          r'|action_press|action_release|get_axis|get_vector)\s*\(([^()]*)\)')
_STRING = re.compile(r'"([^"\\\n]*)"|\'([^\'\\\n]*)\'')


def parse_project_godot(text: str) -> dict:
    out: dict = {"main_scene": None, "autoloads": {}, "actions": set()}
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]
            continue
        if "=" not in s or s.startswith(";"):
            continue
        key, _, value = s.partition("=")
        if section == "application" and key == "run/main_scene":
            out["main_scene"] = value.strip().strip('"') or None
        elif section == "autoload":
            out["autoloads"][key.strip()] = value.strip().strip('"').lstrip("*")
        elif section == "input":
            out["actions"].add(key.strip())
    return out


def structure_check(proj: Path, needed_scenes: list[str]) -> tuple[int, list[dict]]:
    """L1. Returns (number of checks, issues). Only definite problems are errors."""
    issues: list[dict] = []
    checked = 0
    pg = proj / "project.godot"
    if not pg.exists():
        return 1, [{"level": "L1", "kind": "structure", "message": tr("验证副本中没有 project.godot")}]
    info = parse_project_godot(pg.read_text(encoding="utf-8", errors="replace"))

    def exists(res: str) -> bool:
        if res.startswith("uid://"):
            return True                                   # resolved by the engine (L2)
        return res.startswith("res://") and _res_to_path(proj, res).exists()

    if info["main_scene"]:
        checked += 1
        if not exists(info["main_scene"]):
            issues.append({"level": "L1", "kind": "structure", "message": tr("主场景不存在：{0}", info['main_scene']), "file": "res://project.godot"})
    for name, path in info["autoloads"].items():
        checked += 1
        if not exists(path):
            issues.append({"level": "L1", "kind": "structure", "message": tr("自动加载 {0} 指向的文件不存在：{1}", name, path), "file": "res://project.godot"})
    for scene in needed_scenes:
        checked += 1
        if not exists(scene):
            issues.append({"level": "L1", "kind": "structure", "message": tr("要运行的场景不存在：{0}", scene)})
    actions = info["actions"]
    for f in _project_files(proj, {".tscn", ".tres", ".gd"}):
        res = "res://" + f.relative_to(proj).as_posix()
        text = f.read_text(encoding="utf-8", errors="replace")
        if f.suffix in (".tscn", ".tres"):
            for m in _EXT_RES.finditer(text):
                checked += 1
                if not exists(m.group(1)):
                    issues.append({"level": "L1", "kind": "structure", "message": tr("引用的文件不存在：{0}", m.group(1)),
                                   "file": res, "line": text.count("\n", 0, m.start()) + 1})
        else:
            for m in _ACTION_CALL.finditer(text):
                for sm in _STRING.finditer(m.group(1)):
                    name = sm.group(1) if sm.group(1) is not None else sm.group(2)
                    checked += 1
                    if name and not name.startswith("ui_") and name not in actions:
                        issues.append({"level": "L1", "kind": "structure", "message": tr("InputMap 中没有动作 {0}", name),
                                       "file": res, "line": text.count("\n", 0, m.start()) + 1})
    return checked, issues


def _project_files(proj: Path, exts: set[str]) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(proj):
        rel = Path(dirpath).relative_to(proj).parts
        dirnames[:] = [d for d in dirnames if not (rel == () and d in (".godot", "godotforge_tests")) and not _skip(rel + (d,))]
        if (Path(dirpath) / ".gdignore").exists():
            dirnames[:] = []
            continue
        for n in filenames:
            if Path(n).suffix.lower() in exts:
                out.append(Path(dirpath, n))
    return sorted(out)


def project_sha256(proj: Path) -> str:
    """Hash of the validation copy's project files (paths and contents), not the import cache or the driver."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(proj):
        rel = Path(dirpath).relative_to(proj).parts
        dirnames[:] = sorted(d for d in dirnames if not (rel == () and d in (".godot", "godotforge_tests")))
        for n in sorted(filenames):
            p = Path(dirpath, n)
            h.update(("/".join(rel + (n,))).encode("utf-8") + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


# ---- report helpers ---------------------------------------------------------------------------------------
def _issue_from_error(level: str, e: dict, fallback_file: str | None = None) -> dict:
    msg = str(e.get("message", ""))[:2000] or tr("引擎错误")
    kind = {"script_error": "script_error", "engine_error": "engine_error", "warning": "warning",
            "shader_error": "engine_error"}.get(e.get("kind"), "engine_error")
    if level == "L2" and kind == "script_error" and "Parse Error" in msg:
        kind = "parse_error"
    elif level == "L2" and kind == "engine_error":
        kind = "load_error"
    elif level in ("L3", "L4") and kind == "script_error":
        kind = "runtime_error"
    out = {"level": level, "kind": kind, "message": msg}
    f = str(e.get("file", ""))
    if f.startswith("res://"):
        out["file"] = f[:512]
        if isinstance(e.get("line"), int) and e["line"] > 0:
            out["line"] = e["line"]
    else:
        m = re.search(r'"(res://[^"]+)"', msg)
        if m:
            out["file"] = m.group(1)[:512]
        elif fallback_file:
            out["file"] = fallback_file[:512]
    return out


def _dedupe(issues: list[dict]) -> list[dict]:
    seen, out = set(), []
    for i in issues:
        k = (i.get("level"), i.get("kind"), i.get("file"), i.get("line"), i.get("message"))
        if k not in seen:
            seen.add(k)
            out.append(i)
    # errors first, so the 200 kept are the ones that matter
    out.sort(key=lambda i: i["kind"] == "warning")
    return out[:200]


def _test_result(t: dict, level: str) -> dict:
    r = {"test_id": str(t.get("test_id", ""))[:64] or "unknown", "level": level,
         "status": t.get("status") if t.get("status") in ("passed", "failed", "skipped", "blocked", "error") else "error"}
    if t.get("title"):
        r["title"] = str(t["title"])[:200]
    if isinstance(t.get("duration_ms"), int):
        r["duration_ms"] = max(0, t["duration_ms"])
    if t.get("message"):
        r["message"] = str(t["message"])[:2000]
    r["assertions"] = [{k: v for k, v in a.items() if k in ("id", "label", "status", "actual", "expected", "message")}
                       for a in t.get("assertions", [])[:200]]
    for a in r["assertions"]:
        a["id"], a["label"] = str(a.get("id", ""))[:32], str(a.get("label", ""))[:200]
        if "message" in a:
            a["message"] = str(a["message"])[:1000]
    return r


def overall(levels: list[str], status: dict, *, timed_out: bool, cancelled: bool) -> str:
    """R-10: only every requested level run and passed is a pass."""
    if cancelled:
        return "cancelled"
    if timed_out:
        return "timed_out"
    got = [status.get(lv, {}).get("status", "not_run") for lv in levels]
    if "failed" in got:
        return "failed"
    if "error" in got:
        return "error"
    if any(s != "passed" for s in got):
        return "incomplete"
    return "passed"


def summarize(report: dict) -> str:
    st = report["overall_status"]
    head = {"passed": tr("验证通过"), "failed": tr("验证失败"), "error": tr("验证出错"), "incomplete": tr("验证不完整"),
            "timed_out": tr("验证超时，进程树已终止"), "cancelled": tr("验证已取消，进程树已终止")}[st]
    parts = [f"{lv} {v['status']}" for lv, v in report["levels"].items()]
    errs = [i for i in report["issues"] if i["kind"] != "warning"]
    first = ""
    if errs:
        i = errs[0]
        where = f"{i['file']}" + (tr(" 第 {0} 行", i['line']) if i.get("line") else "") if i.get("file") else ""
        first = tr("；首个问题：{0}{1}", where + tr('：') if where else '', i['message'][:300])
    failed = [a for t in report["tests"] for a in t.get("assertions", []) if a["status"] != "passed"]
    if failed:
        first += tr("；未通过的断言：{0}", tr('、').join(a['label'] for a in failed[:5]))
    fv = "" if report["functional_validation"] else tr("；未做功能验证（没有运行 L4 断言）")
    return tr("{0}（{1}）{2}{3}", head, tr('，').join(parts), first, fv)[:2000]


# ---- the runner -------------------------------------------------------------------------------------------
@dataclass
class _Run:
    report_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    jobs: list = field(default_factory=list)


class ValidationRunner:
    """One per project. run() is serialised: a second validation while one runs raises ValidationBusy."""

    def __init__(self, project_root: str, data_dir: Path, *, editor=None, notify=None, godot: Path | None = None,
                 timeout_s: float = DEFAULT_TIMEOUT_S, max_output: int = MAX_OUTPUT):
        self.root = Path(project_root)
        self.dir = Path(data_dir) / "validation"
        self.proj = self.dir / "proj"
        self.editor = editor            # .unsaved() -> fs.unsaved result (None: no editor, disk only)
        self.notify = notify            # async (method, params)
        self.godot = godot
        self.timeout_s = timeout_s
        self.max_output = max_output
        self.current: _Run | None = None
        self._lock = asyncio.Lock()

    def cancel(self, report_id: str | None = None) -> bool:
        cur = self.current
        if cur is None or (report_id and report_id != cur.report_id):
            return False
        cur.cancel.set()
        return True

    async def _progress(self, session_id, report_id, level, message):
        if self.notify:
            p = {"report_id": report_id, "state": "running", "level": level, "message": message[:1000]}
            if session_id:
                p["session_id"] = session_id
            await self.notify("validation.state", p)

    async def run(self, levels: list[str], *, scene: str | None = None, tests: list[dict] | None = None,
                  session_id: str | None = None, report_id: str | None = None) -> dict:
        if self._lock.locked():
            raise ValidationBusy(tr("已有一个验证在运行"))
        async with self._lock:
            rid = report_id or f"val-{uuid.uuid4().hex[:12]}"
            run = self.current = _Run(rid)
            inner = asyncio.ensure_future(self._run(rid, [lv for lv in LEVELS if lv in levels], scene, list(tests or []), session_id))
            try:
                report = await asyncio.shield(inner)
            except asyncio.CancelledError:
                # the caller went away (the session was cancelled): stop the engine and wait until the process
                # tree is gone, so the copy is never used by two runs at once
                run.cancel.set()
                try:
                    await inner
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                self.current = None
            if self.notify:
                p = {"report_id": rid, "state": "done", "report": report}
                if session_id:
                    p["session_id"] = session_id
                await self.notify("validation.state", p)
            return report

    async def _run(self, rid: str, levels: list[str], scene: str | None, tests: list[dict], session_id) -> dict:
        t0 = time.monotonic()
        run = self.current
        status: dict[str, dict] = {lv: {"status": "not_run"} for lv in levels}
        issues: list[dict] = []
        results: list[dict] = []
        state = {"timed_out": False, "cancelled": False, "exit_code": None}
        report = {"report_id": rid, "target": {}, "engine": {}, "test_plan_sha256": None, "levels": status,
                  "tests": results, "issues": issues, "exit_code": None, "timed_out": False, "cancelled": False,
                  "seed": tests[0].get("seed", 0) if tests and "L4" in levels else None, "functional_validation": False}

        def finish() -> dict:
            report["timed_out"], report["cancelled"], report["exit_code"] = state["timed_out"], state["cancelled"], state["exit_code"]
            report["issues"] = _dedupe(issues)
            report["overall_status"] = overall(levels, status, timed_out=state["timed_out"], cancelled=state["cancelled"])
            report["functional_validation"] = "L4" in levels and any(
                a["status"] in ("passed", "failed") for t in results if t["level"] == "L4" for a in t.get("assertions", []))
            report["duration_ms"] = int((time.monotonic() - t0) * 1000)
            report["summary"] = summarize(report)
            return report

        def left() -> float:
            return self.timeout_s - (time.monotonic() - t0)

        # ---- prepare the copy ----
        godot = self.godot or godot_binary()
        engine_needed = any(lv in levels for lv in ("L2", "L3", "L4"))
        if engine_needed and (godot is None or not Path(godot).is_file()):
            for lv in levels:
                if lv != "L1":
                    status[lv] = {"status": "error"}
            issues.append({"level": "L2", "kind": "engine_error", "message": tr("找不到用于验证的 Godot 可执行文件")})
            godot = None
        await self._progress(session_id, rid, levels[0], tr("准备验证副本"))
        try:
            sync = await asyncio.to_thread(sync_copy, self.root, self.proj)
        except OSError as e:
            for lv in levels:
                status[lv] = {"status": "error"}
            issues.append({"level": levels[0], "kind": "structure", "message": tr("无法建立验证副本：{0}", e)[:2000]})
            return finish()
        if self.editor is not None:
            try:
                uns = await self.editor.unsaved()
                for f in uns.get("files", []):
                    if f["path"].startswith("res://") and not _skip(tuple(f["path"][6:].split("/"))):
                        d = _res_to_path(self.proj, f["path"])
                        d.parent.mkdir(parents=True, exist_ok=True)
                        d.write_text(f["content"], encoding="utf-8", newline="")
                for s in uns.get("skipped", []):
                    issues.append({"level": "L1", "kind": "warning", "message": tr("{0} 的未保存修改没有进入验证副本：{1}", s['path'], s['reason'])[:2000]})
                if isinstance(uns.get("new_epoch"), int):
                    report["target"]["editor_epoch"] = uns["new_epoch"]
            except Exception as e:  # noqa: BLE001 - the editor may be gone; validate what is on disk and say so
                issues.append({"level": "L1", "kind": "warning", "message": tr("无法读取编辑器中未保存的修改，验证的是磁盘上的内容：{0}", e)[:2000]})
        _strip_own_plugin(self.proj)
        tdir = self.proj / "godotforge_tests"
        tdir.mkdir(exist_ok=True)
        shutil.copyfile(RUNNER_SOURCE, tdir / "runner.gd")
        report["target"]["project_sha256"] = await asyncio.to_thread(project_sha256, self.proj)
        if godot is not None:
            report["engine"]["binary_sha256"] = await asyncio.to_thread(binary_sha256, Path(godot))

        info = parse_project_godot((self.proj / "project.godot").read_text(encoding="utf-8", errors="replace")) \
            if (self.proj / "project.godot").exists() else {"main_scene": None}
        # L3 starts the scene asked for, else the main scene, else (a project without one) the first test's scene
        boot_scene = scene or info.get("main_scene") or (tests[0]["scene"] if tests and "L4" in levels else None)
        needed = ([boot_scene] if "L3" in levels and boot_scene else []) + ([t["scene"] for t in tests] if "L4" in levels else [])

        # ---- L1 ----
        if "L1" in levels:
            await self._progress(session_id, rid, "L1", tr("检查文件引用、自动加载与输入动作"))
            checked, l1 = await asyncio.to_thread(structure_check, self.proj, needed)
            issues.extend(l1)
            status["L1"] = {"status": "failed" if any(i["kind"] == "structure" for i in l1) else "passed", "checked": checked}
        if godot is None or not engine_needed:
            return finish()

        def proc(args: list[str]) -> ProcResult:
            return run_process([str(godot), *args], str(self.proj), left(), run.cancel, self.max_output,
                               on_job=run.jobs.append)

        def stopped(r: ProcResult, level: str) -> bool:
            if r.timed_out:
                state["timed_out"] = True
                issues.append({"level": level, "kind": "timeout", "message": tr("超过 {0} 秒，进程树已终止", int(self.timeout_s))})
            elif r.cancelled:
                state["cancelled"] = True
                issues.append({"level": level, "kind": "cancelled", "message": tr("验证已取消，进程树已终止")})
            elif r.output_limited:
                issues.append({"level": level, "kind": "engine_error", "message": tr("输出超过 {0} MB 上限，进程树已终止", self.max_output // (1024 * 1024))})
            else:
                return False
            return True

        # ---- import (part of L2: the engine sees the project) ----
        engine_levels = [lv for lv in ("L2", "L3", "L4") if lv in levels]
        await self._progress(session_id, rid, engine_levels[0], tr("导入资源（无头 Godot）"))
        r = await asyncio.to_thread(proc, ["--headless", "--path", str(self.proj), "--import"])
        if stopped(r, engine_levels[0]):
            status[engine_levels[0]] = {"status": "error"}
            return finish()
        m = re.search(r"Godot Engine v(\S+)", r.output)
        if m:
            report["engine"]["version"] = m.group(1)[:100]

        # ---- L2 ----
        if "L2" in levels:
            await self._progress(session_id, rid, "L2", tr("解析脚本，加载场景与资源"))
            files = _project_files(self.proj, CHECK_EXT)[:MAX_CHECK_FILES]
            paths = ["res://" + f.relative_to(self.proj).as_posix() for f in files]
            lst, rep = self.dir / "check.json", self.dir / "check_report.json"
            lst.write_text(json.dumps({"paths": paths}), encoding="utf-8")
            rep.unlink(missing_ok=True)
            r = await asyncio.to_thread(proc, ["--headless", "--path", str(self.proj), "--script", RUNNER_RES, "--",
                                               f"--check={lst}", f"--report={rep}"])
            if stopped(r, "L2"):
                status["L2"] = {"status": "error"}
                return finish()
            data = self._driver_report(rep, r, hashlib.sha256(lst.read_bytes()).hexdigest(), "L2", issues)
            if data is None or "checked" not in data:
                status["L2"] = {"status": "error", "checked": 0}
            else:
                for c in data["checked"]:
                    for e in c.get("errors", []):
                        issues.append(_issue_from_error("L2", e, c.get("path")))
                bad = [c for c in data["checked"] if not c.get("ok")]
                status["L2"] = {"status": "failed" if bad else "passed", "checked": len(data["checked"])}
            if status["L2"]["status"] != "passed":
                return finish()          # L3 / L4 on code that does not load would only repeat the same errors

        # ---- L3 / L4: one driver process ----
        plan_tests: list[dict] = []
        if "L3" in levels:
            if boot_scene:
                plan_tests.append({"test_id": "test-l3-boot", "title": tr("启动 {0}", boot_scene), "scene": boot_scene,
                                   "physics_fps": 60, "seed": 0, "timeout_s": 30, "steps": [{"do": "wait", "frames": BOOT_FRAMES}]})
            else:
                status["L3"] = {"status": "error", "checked": 0}
                issues.append({"level": "L3", "kind": "structure", "message": tr("没有指定场景，工程也没有主场景")})
        if "L4" in levels:
            if tests:
                plan_tests.extend(tests)
            else:
                status["L4"] = {"status": "skipped", "checked": 0}
        if not plan_tests:
            return finish()
        await self._progress(session_id, rid, "L4" if tests and "L4" in levels else "L3",
                             tr("运行场景") + (tr("与功能测试") if tests and "L4" in levels else ""))
        plan, rep = self.dir / "plan.json", self.dir / "run_report.json"
        plan.write_text(json.dumps({"tests": plan_tests}, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        plan_sha = hashlib.sha256(plan.read_bytes()).hexdigest()
        if "L4" in levels and tests:
            report["test_plan_sha256"] = hashlib.sha256(json.dumps(tests, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        rep.unlink(missing_ok=True)
        fps = max(int(t.get("physics_fps", 60)) for t in plan_tests)
        r = await asyncio.to_thread(proc, ["--headless", "--fixed-fps", str(fps), "--path", str(self.proj), "--script", RUNNER_RES,
                                           "--", f"--plan={plan}", f"--report={rep}"])
        state["exit_code"] = r.exit_code
        run_levels = [lv for lv in ("L3", "L4") if lv in levels and status[lv]["status"] == "not_run"]
        if stopped(r, run_levels[-1] if run_levels else "L3"):
            for lv in run_levels:
                status[lv] = {"status": "error"}
            data = self._read_report(rep)          # whatever finished before the stop is still reported
            for t in (data or {}).get("tests", []):
                results.append(_test_result(t, "L3" if t.get("test_id") == "test-l3-boot" else "L4"))
            return finish()
        data = self._driver_report(rep, r, plan_sha, run_levels[-1] if run_levels else "L3", issues)
        if data is None:
            for lv in run_levels:
                status[lv] = {"status": "error"}
            return finish()
        by_level: dict[str, list[dict]] = {"L3": [], "L4": []}
        for t in data.get("tests", []):
            lv = "L3" if t.get("test_id") == "test-l3-boot" else "L4"
            res = _test_result(t, lv)
            results.append(res)
            by_level[lv].append(res)
            for e in t.get("errors", []):
                issues.append(_issue_from_error(lv, e))
        # errors outside any test (an autoload failing at start-up, say) are reported too
        in_tests = {(e.get("file"), e.get("line"), e.get("message")) for t in data.get("tests", []) for e in t.get("errors", [])}
        for e in data.get("errors", []):
            if e.get("kind") != "runner_error" and (e.get("file"), e.get("line"), e.get("message")) not in in_tests:
                issues.append(_issue_from_error(run_levels[0] if run_levels else "L3", e))
        for lv in run_levels:
            want = 1 if lv == "L3" else len(tests)
            got = by_level[lv]
            if len(got) < want:
                status[lv] = {"status": "error", "checked": len(got)}
                issues.append({"level": lv, "kind": "missing_marker", "message": tr("测试驱动器只报告了 {0} / {1} 个测试", len(got), want)})
            else:
                status[lv] = {"status": "passed" if all(t["status"] == "passed" for t in got) else "failed", "checked": len(got)}
        return finish()

    @staticmethod
    def _read_report(path: Path) -> dict | None:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _driver_report(self, path: Path, r: ProcResult, plan_sha: str, level: str, issues: list[dict]) -> dict | None:
        """The driver's report counts only when it is complete, its plan hash is the one we wrote and the
        completion marker with that hash is in the output. The exit code is never enough (R-10)."""
        data = self._read_report(path)
        problem = None
        if data is None:
            problem = tr("测试驱动器没有写出报告")
        elif data.get("complete") is not True:
            problem = tr("测试驱动器的报告不完整")
        elif data.get("plan_sha256") != plan_sha:
            problem = tr("测试驱动器报告的测试计划 Hash 与提交的不一致")
        elif f"{DONE_MARKER} {plan_sha}" not in r.output:
            problem = tr("没有收到测试驱动器的完成标记")
        if problem:
            tail = r.output.strip().splitlines()[-3:]
            issues.append({"level": level, "kind": "missing_marker",
                           "message": (problem + (tr("（退出码 {0}）", r.exit_code) if r.exit_code is not None else "")
                                       + (tr("：") + " | ".join(tail) if tail else ""))[:2000]})
            return None
        for e in data.get("errors", []):
            if e.get("kind") == "runner_error":
                issues.append({"level": level, "kind": "engine_error", "message": str(e.get("message", ""))[:2000]})
        return data


# ---- per project, on the editor link ----------------------------------------------------------------------
def validation_for(link) -> ValidationRunner:
    """The project's ValidationRunner, one per editor link (like txn.service_for): it reads unsaved changes and
    sends progress through the link, so it keeps working across reconnects."""
    runner = getattr(link, "validation", None)
    if runner is None:
        from .txn import EditorFs
        root = ((link.hello or {}).get("project") or {}).get("root")
        if not root or not os.path.isdir(root):
            raise ValueError(tr("工程目录不可用，不能运行验证"))

        async def notify(method, params):
            await link.notify(method, params)

        runner = ValidationRunner(root, config.project_dir(root), editor=EditorFs(link, timeout=30.0), notify=notify)
        link.validation = runner
    return runner


def resolve_tests(plan: dict | None, ids: list[str] | None) -> tuple[list[dict], list[str]]:
    """Confirmed test plans by id (default: all of them). Only a CONFIRMED plan's tests count: the model can
    neither run a test it wrote after the confirmation nor pass one inline. Returns (tests, unknown ids)."""
    confirmed = list((plan or {}).get("tests") or []) if (plan or {}).get("state") in ("CONFIRMED", "COMPLETED") else []
    if ids is None:
        return confirmed, []
    by_id = {t["test_id"]: t for t in confirmed}
    return [by_id[i] for i in ids if i in by_id], [i for i in ids if i not in by_id]
