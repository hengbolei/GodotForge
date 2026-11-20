"""Copy the Runtime's dependencies into a release bundle (M8, scripts/build_release.ps1).

Run with the Runtime's own interpreter (runtime/.venv): the distributions named in runtime/requirements.txt and
everything they require (markers evaluated for this interpreter) are copied file by file, as their RECORD lists
them, into <dest> - the same CPython 3.12 / win_amd64 build the embeddable Python in the bundle runs. Nothing is
downloaded. Prints a JSON list of {name, version} for the release manifest."""

from __future__ import annotations

import json
import re
import shutil
import sys
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement


def closure(requirements: Path) -> dict[str, metadata.Distribution]:
    roots = [l.strip() for l in requirements.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    seen: dict[str, metadata.Distribution] = {}
    todo = [Requirement(r) for r in roots]
    while todo:
        req = todo.pop()
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        name = re.sub(r"[-_.]+", "-", req.name).lower()
        if name in seen:
            continue
        dist = metadata.distribution(req.name)
        seen[name] = dist
        todo.extend(Requirement(r) for r in dist.requires or [])
    return seen


def main() -> int:
    requirements, dest = Path(sys.argv[1]), Path(sys.argv[2])
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    for name, dist in sorted(closure(requirements).items()):
        for f in dist.files or []:
            rel = str(f).replace("\\", "/")
            if rel.startswith("..") or "__pycache__" in rel or rel.endswith(".pyc"):
                continue   # scripts outside site-packages; byte code is rebuilt on first use
            src = Path(dist.locate_file(f))
            if not src.is_file():
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        out.append({"name": name, "version": dist.version})
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
