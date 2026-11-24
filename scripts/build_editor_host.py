"""Build the GDExtension EditorHost and copy it into the dev project, on any platform (M9 G9-2; on Windows
scripts/build_editor_host.ps1 does the same). The library goes where editor/addons/godotforge/editor_host.gdextension
expects it for this platform:
    Windows editor_host.dll · Linux libeditor_host.<x86_64|arm64>.so · macOS libeditor_host.dylib

Usage: python scripts/build_editor_host.py [--debug] [--target <rust target triple>] [--check]
  --check: type-check only (cargo check), no library; with --target, works without that platform's linker."""
from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "editor" / "addons" / "godotforge" / "bin"


def library(target: str) -> tuple[str, str]:
    """(file cargo writes, file name the .gdextension names) for a target triple."""
    if "windows" in target:
        return "editor_host.dll", "editor_host.dll"
    if "apple" in target:
        return "libeditor_host.dylib", "libeditor_host.dylib"
    arch = "arm64" if target.startswith("aarch64") else "x86_64"
    return "libeditor_host.so", f"libeditor_host.{arch}.so"


def host_target() -> str:
    out = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    return next(l.split(": ", 1)[1] for l in out.splitlines() if l.startswith("host: "))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--target")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    target = a.target or host_target()
    cmd = ["cargo", "check" if a.check else "build"] + ([] if a.debug else ["--release"]) + (["--target", target] if a.target else [])
    print("$", " ".join(cmd), flush=True)
    if subprocess.run(cmd, cwd=ROOT / "editor_host").returncode != 0:
        print("cargo failed")
        return 1
    if a.check:
        print(f"type check passed for {target}")
        return 0
    built, name = library(target)
    profile = "debug" if a.debug else "release"
    src = ROOT / "editor_host" / "target" / (f"{target}/{profile}" if a.target else profile) / built
    BIN.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, BIN / name)
    print(f"copied {name} ({profile}, {target}, {platform.system()}) -> {BIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
