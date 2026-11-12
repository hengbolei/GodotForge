"""Paths and identifiers shared by the Runtime."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def data_dir() -> Path:
    """User-local data directory. GODOTFORGE_DATA_DIR overrides it (tests)."""
    env = os.environ.get("GODOTFORGE_DATA_DIR")
    base = Path(env) if env else Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GodotForge"
    base.mkdir(parents=True, exist_ok=True)
    return base


def runtime_dir() -> Path:
    d = data_dir() / "runtime"
    d.mkdir(parents=True, exist_ok=True)
    return d


def logs_dir() -> Path:
    d = data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_key(root: str) -> str:
    """Stable per-project key from the normalised project root path."""
    norm = os.path.normcase(os.path.normpath(root.rstrip("/\\")))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def project_dir(root: str) -> Path:
    d = data_dir() / "projects" / project_key(root)
    d.mkdir(parents=True, exist_ok=True)
    return d
