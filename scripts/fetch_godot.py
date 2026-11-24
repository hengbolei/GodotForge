"""Download the pinned Godot for this platform into engine/bin and check it against toolchain.lock.json (M9 G9-2:
Linux and macOS; on Windows the pinned binaries are copied from a local install, see the lock file).
The archive is checked against its SHA-512 and the engine binary against its SHA-256 before anything is kept.

Usage: python scripts/fetch_godot.py [--platform linux-x86_64|linux-arm64|macos-universal]"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def this_platform() -> str:
    if sys.platform == "darwin":
        return "macos-universal"
    if sys.platform.startswith("linux"):
        return "linux-arm64" if platform.machine().lower() in ("aarch64", "arm64") else "linux-x86_64"
    sys.exit("Windows: the pinned binaries come from a local install (toolchain.lock.json godot.source)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform")
    a = ap.parse_args()
    key = a.platform or this_platform()
    entry = json.loads((ROOT / "toolchain.lock.json").read_text(encoding="utf-8"))["godot"]["other_platforms"][key]
    dest = ROOT / entry["path"]
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest().upper() == entry["sha256"]:
        print(f"{entry['path']}: already there, SHA-256 matches")
        return 0
    tmp = Path(tempfile.mkdtemp(prefix="gf_fetch_godot_"))
    try:
        archive = tmp / entry["archive"].rsplit("/", 1)[1]
        print(f"downloading {entry['archive']}", flush=True)
        with urllib.request.urlopen(entry["archive"], timeout=600) as r, archive.open("wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if hashlib.sha512(archive.read_bytes()).hexdigest() != entry["archive_sha512"]:
            print("archive SHA-512 does not match toolchain.lock.json: nothing kept")
            return 1
        unpack = tmp / "x"
        with zipfile.ZipFile(archive) as z:
            z.extractall(unpack)
        inner = next(p for p in unpack.rglob("*") if p.is_file() and p.as_posix().endswith(Path(entry["path"]).name)
                     and (key != "macos-universal" or p.as_posix().endswith("Contents/MacOS/Godot")))
        if hashlib.sha256(inner.read_bytes()).hexdigest().upper() != entry["sha256"]:
            print("engine binary SHA-256 does not match toolchain.lock.json: nothing kept")
            return 1
        (ROOT / "engine" / "bin").mkdir(parents=True, exist_ok=True)
        if key == "macos-universal":
            app = next(p for p in unpack.iterdir() if p.name.endswith(".app"))
            shutil.rmtree(ROOT / "engine" / "bin" / "Godot.app", ignore_errors=True)
            # unzip keeps no permissions or links: macOS needs the app bundle as made (ditto keeps both)
            if shutil.which("ditto"):
                os.system(f'ditto -x -k "{archive}" "{ROOT / "engine" / "bin"}"')
            else:
                shutil.copytree(app, ROOT / "engine" / "bin" / "Godot.app", symlinks=True)
        else:
            shutil.copy2(inner, dest)
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        ok = hashlib.sha256(dest.read_bytes()).hexdigest().upper() == entry["sha256"]
        print(f"{entry['path']}: {'installed, SHA-256 matches' if ok else 'SHA-256 does not match after install'}")
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
