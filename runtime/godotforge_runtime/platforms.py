"""What differs between Windows, Linux and macOS (M9 G9-2): where user data lives, the pinned Godot binary's file
name, and where a virtual environment keeps its Python. The editor side mirrors data_dir_for() in ipc_client.gd
(the two must agree: the Runtime's discovery file is found through it).

Each function takes the platform (and the environment) as arguments, so all three platforms are tested on any one."""

from __future__ import annotations

import os
import platform as _platform
import sys
from pathlib import Path

WINDOWS, LINUX, MACOS = "windows", "linux", "macos"
GODOT_VERSION = "4.7.2-stable"


def current() -> str:
    if sys.platform == "win32":
        return WINDOWS
    if sys.platform == "darwin":
        return MACOS
    return LINUX


def data_dir_for(system: str, env: dict[str, str], home: Path) -> Path:
    """The per-user data directory (logs, discovery files, the project store), before GODOTFORGE_DATA_DIR:
    Windows %LOCALAPPDATA%\\GodotForge; macOS ~/Library/Application Support/GodotForge;
    Linux $XDG_DATA_HOME/GodotForge, else ~/.local/share/GodotForge (XDG base directories)."""
    if system == WINDOWS:
        return Path(env.get("LOCALAPPDATA") or home) / "GodotForge"
    if system == MACOS:
        return home / "Library" / "Application Support" / "GodotForge"
    xdg = env.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else home / ".local" / "share"   # a relative XDG path is ignored
    return base / "GodotForge"


def default_data_dir() -> Path:
    return data_dir_for(current(), dict(os.environ), Path.home())


def godot_binary_names(system: str, machine: str = "") -> list[str]:
    """The pinned engine in engine/bin (toolchain.lock.json), as the official release unpacks it. On Windows the
    console build comes first (output on the console, same engine)."""
    v = GODOT_VERSION
    if system == WINDOWS:
        return [f"Godot_v{v}_win64_console.exe", f"Godot_v{v}_win64.exe"]
    if system == MACOS:
        return ["Godot.app/Contents/MacOS/Godot"]
    arm = machine.lower() in ("aarch64", "arm64")
    return [f"Godot_v{v}_linux.arm64" if arm else f"Godot_v{v}_linux.x86_64"]


def pinned_godot(engine_bin: Path) -> Path | None:
    for name in godot_binary_names(current(), _platform.machine()):
        p = engine_bin / name
        if p.is_file():
            return p
    return None


def venv_python(venv: Path, system: str) -> Path:
    return venv / "Scripts" / "python.exe" if system == WINDOWS else venv / "bin" / "python"
