"""Paths and identifiers shared by the Runtime."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def resource_path(*parts: str) -> Path:
    """A file the Runtime ships with (schemas, the test driver, model manifests). In a release (M8) they sit
    next to the package (addons/godotforge/runtime/<parts>); in the repository, at the top level
    (<repo>/<parts>). The release layout wins when it exists."""
    here = Path(__file__).resolve()
    bundled = here.parents[1].joinpath(*parts)
    return bundled if bundled.exists() else here.parents[2].joinpath(*parts)


def data_dir() -> Path:
    """User-local data directory (per platform: platforms.data_dir_for). GODOTFORGE_DATA_DIR overrides it (tests)."""
    from .platforms import default_data_dir
    env = os.environ.get("GODOTFORGE_DATA_DIR")
    base = Path(env) if env else default_data_dir()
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
