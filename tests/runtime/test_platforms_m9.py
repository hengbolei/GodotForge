"""M9 G9-2: what differs between Windows, Linux and macOS - tested for all three on any one machine.
platforms.py (data directory, pinned Godot, venv Python), the editor's copy of the data-directory rule, and the
macOS keychain / Linux Secret Service credential stores (against fake `security` / `secret-tool`)."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from godotforge_runtime import config, credentials, platforms

ROOT = Path(__file__).resolve().parents[2]
HOME = Path("/home/dev")


@pytest.mark.parametrize("system,env,expected", [
    ("windows", {"LOCALAPPDATA": "C:/Users/dev/AppData/Local"}, "C:/Users/dev/AppData/Local/GodotForge"),
    ("windows", {}, "/home/dev/GodotForge"),
    ("macos", {"XDG_DATA_HOME": "/elsewhere"}, "/home/dev/Library/Application Support/GodotForge"),
    ("linux", {}, "/home/dev/.local/share/GodotForge"),
    ("linux", {"XDG_DATA_HOME": "/data/xdg"}, "/data/xdg/GodotForge"),
    ("linux", {"XDG_DATA_HOME": "relative/xdg"}, "/home/dev/.local/share/GodotForge"),
])
def test_data_directory_per_platform(system, env, expected):
    got = platforms.data_dir_for(system, env, HOME)
    assert got.as_posix().replace("\\", "/").endswith(expected.split(":", 1)[-1])


def test_data_dir_override_still_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_DATA_DIR", str(tmp_path / "d"))
    assert config.data_dir() == tmp_path / "d"


def test_the_editor_uses_the_same_data_directory_rule():
    """ipc_client.gd must find the Runtime's discovery file where the Runtime writes it (same folders per platform)."""
    gd = (ROOT / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")
    body = gd[gd.index("static func data_dir()"):]
    body = body[: body.index("\nfunc ")]
    for needle in ('"LOCALAPPDATA"', '"Library/Application Support"', '"XDG_DATA_HOME"', '".local/share"',
                   '"GodotForge"', '"macOS"', '"Windows"', "is_absolute_path()"):
        assert needle in body, needle


@pytest.mark.parametrize("system,machine,name", [
    ("windows", "AMD64", "Godot_v4.7.2-stable_win64_console.exe"),
    ("linux", "x86_64", "Godot_v4.7.2-stable_linux.x86_64"),
    ("linux", "aarch64", "Godot_v4.7.2-stable_linux.arm64"),
    ("macos", "arm64", "Godot.app/Contents/MacOS/Godot"),
])
def test_pinned_godot_names_per_platform(system, machine, name):
    assert platforms.godot_binary_names(system, machine)[0] == name


def test_pinned_names_are_the_ones_in_the_lock_file():
    import json
    lock = json.loads((ROOT / "toolchain.lock.json").read_text(encoding="utf-8"))["godot"]
    pinned = set(lock["binaries"]) | {e["path"] for e in lock.get("other_platforms", {}).values()}
    for system, machine in (("windows", ""), ("linux", "x86_64"), ("linux", "arm64"), ("macos", "")):
        assert "engine/bin/" + platforms.godot_binary_names(system, machine)[0] in pinned, (system, machine)


def test_pinned_godot_is_found_in_engine_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(platforms, "current", lambda: "linux")
    monkeypatch.setattr(platforms._platform, "machine", lambda: "x86_64")
    assert platforms.pinned_godot(tmp_path) is None
    (tmp_path / "Godot_v4.7.2-stable_linux.x86_64").write_bytes(b"")
    assert platforms.pinned_godot(tmp_path).name == "Godot_v4.7.2-stable_linux.x86_64"


def test_venv_python_per_platform():
    assert PureWindowsPath(platforms.venv_python(Path("v"), "windows")).as_posix().endswith("v/Scripts/python.exe")
    assert PurePosixPath(platforms.venv_python(Path("v"), "linux").as_posix()) == PurePosixPath("v/bin/python")


# ---- credential stores on macOS and Linux (fake tools) ----------------------------------------------------
class FakeTool:
    """A stand-in for /usr/bin/security and secret-tool: an in-memory store, every argv recorded."""

    def __init__(self):
        self.items: dict[str, str] = {}
        self.calls: list[tuple[list[str], str | None]] = []
        self.ignore_writes = False

    def __call__(self, argv, stdin=None):
        self.calls.append((list(argv), stdin))
        tool = Path(argv[0]).name
        if tool == "security":
            if argv[1] == "-i":
                m = re.fullmatch(r'add-generic-password -U -s GodotForge -a (\w+) -l "GodotForge:\w+" -w "([^"]*)"\n', stdin)
                assert m, stdin
                if not self.ignore_writes:
                    self.items[m.group(1)] = m.group(2)
                return 0, ""                      # security -i exits 0 even when a command fails
            acct = argv[argv.index("-a") + 1]
            if argv[1] == "find-generic-password":
                return (0, self.items[acct] + "\n") if acct in self.items else (44, "")
            if argv[1] == "delete-generic-password":
                return (0, "") if self.items.pop(acct, None) is not None else (44, "")
        if tool == "secret-tool":
            acct = argv[argv.index("account") + 1]
            if argv[1] == "lookup":
                return (0, self.items[acct]) if acct in self.items else (1, "")
            if argv[1] == "store":
                self.items[acct] = stdin
                return 0, ""
            if argv[1] == "clear":
                self.items.pop(acct, None)
                return 0, ""
        raise AssertionError(argv)


@pytest.fixture(params=["keychain", "secret_service"])
def store(request, monkeypatch):
    tool = FakeTool()
    monkeypatch.delenv("GODOTFORGE_CREDENTIAL_STORE", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(credentials, "_backend", lambda: request.param)
    monkeypatch.setattr(credentials, "_run", tool)
    return tool


def test_keys_round_trip_and_never_appear_in_an_argument_list(store):
    key = "sk-test-0123456789abcdef"
    assert credentials.source("DEEPSEEK_API_KEY") is None and credentials.store_available()
    credentials.store_write("DEEPSEEK_API_KEY", key)
    assert credentials.source("DEEPSEEK_API_KEY") == "credential_store"
    assert credentials.get("DEEPSEEK_API_KEY") == key
    assert credentials.store_delete("DEEPSEEK_API_KEY") is True
    assert credentials.store_delete("DEEPSEEK_API_KEY") is False
    assert credentials.get("DEEPSEEK_API_KEY") is None
    assert store.calls and all(key not in " ".join(argv) for argv, _ in store.calls), "the value only on stdin"
    assert any(stdin and key in stdin for _, stdin in store.calls)


def test_values_the_tools_cannot_take_safely_are_refused(store):
    for bad in ('a"b', "a\\b", "a\nb"):
        with pytest.raises(ValueError):
            credentials.store_write("DEEPSEEK_API_KEY", bad)
    with pytest.raises(ValueError):
        credentials.store_write("BAD NAME", "x")
    assert store.calls == []


def test_a_keychain_write_that_did_not_happen_is_an_error(monkeypatch):
    tool = FakeTool()
    tool.ignore_writes = True
    monkeypatch.delenv("GODOTFORGE_CREDENTIAL_STORE", raising=False)
    monkeypatch.setattr(credentials, "_backend", lambda: "keychain")
    monkeypatch.setattr(credentials, "_run", tool)
    with pytest.raises(credentials.CredentialStoreError):
        credentials.store_write("DEEPSEEK_API_KEY", "sk-test-1")


def test_no_store_on_linux_without_secret_tool_or_session_bus(monkeypatch):
    monkeypatch.delenv("GODOTFORGE_CREDENTIAL_STORE", raising=False)
    monkeypatch.setattr(credentials.sys, "platform", "linux")
    monkeypatch.setattr(credentials.shutil, "which", lambda n: None)
    assert credentials._backend() is None and not credentials.store_available()
    monkeypatch.setattr(credentials.shutil, "which", lambda n: "/usr/bin/secret-tool")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    assert credentials._backend() is None
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    assert credentials._backend() == "secret_service"
    with pytest.raises(credentials.CredentialStoreError):
        monkeypatch.setattr(credentials.shutil, "which", lambda n: None)
        credentials.store_write("DEEPSEEK_API_KEY", "sk-test-1")


def test_the_core_driver_has_every_suite_and_keeps_paths_out_of_its_report():
    """scripts/ci_core.py is the entry point on Linux / macOS: it must at least load everywhere."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ci_core", ROOT / "scripts" / "ci_core.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.SUITES and all(callable(getattr(mod, f"suite_{s}", None)) for s in mod.SUITES)
    src = (ROOT / "scripts" / "ci_core.py").read_text(encoding="utf-8")
    assert '"<repo>"' in src and "GODOTFORGE_CREDENTIAL_STORE" in src
