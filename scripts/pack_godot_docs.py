"""Pack Godot's official class reference into dist/cache/godot-docs-<tag>.zip (AGENT.md 7.1.7).

Input: a sparse checkout of github.com/godotengine/godot at the tag of the pinned engine, holding only
doc/classes/*.xml, modules/*/doc_classes/*.xml, LICENSE.txt and COPYRIGHT.txt (MIT; the notice travels with
the files). The checkout is made once, with the developer's consent (it is a download), and kept in dist/cache
(not committed):

    git clone --filter=blob:none --no-checkout --depth 1 --branch 4.7.2-stable \\
        https://github.com/godotengine/godot.git dist/cache/godot-docs-src-4.7.2-stable
    cd dist/cache/godot-docs-src-4.7.2-stable
    git sparse-checkout set --no-cone "/doc/classes/*.xml" "/modules/*/doc_classes/*.xml" /LICENSE.txt /COPYRIGHT.txt
    git checkout 4.7.2-stable

Usage: python scripts/pack_godot_docs.py <checkout> <tag>   - prints the zip's path, files and SHA-256.
The zip is deterministic (sorted entries, fixed timestamps): the same checkout gives the same bytes.
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def wanted(rel: str) -> bool:
    parts = rel.split("/")
    return (rel in ("LICENSE.txt", "COPYRIGHT.txt")
            or (len(parts) == 3 and parts[:2] == ["doc", "classes"] and rel.endswith(".xml"))
            or (len(parts) == 4 and parts[0] == "modules" and parts[2] == "doc_classes" and rel.endswith(".xml")))


def main(src: Path, tag: str) -> dict:
    files = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file() and ".git" not in p.parts)
    files = [f for f in files if wanted(f)]
    if not any(f.startswith("doc/classes/") for f in files) or "LICENSE.txt" not in files:
        raise SystemExit(f"{src} does not look like the sparse checkout (doc/classes, LICENSE.txt)")
    out = REPO / "dist" / "cache" / f"godot-docs-{tag}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            info = zipfile.ZipInfo(f, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, (src / f).read_bytes())
    data = out.read_bytes()
    return {"file": out.name, "files": len(files), "xml": sum(f.endswith(".xml") for f in files),
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest().upper()}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    print(json.dumps(main(Path(sys.argv[1]), sys.argv[2]), indent=1))
