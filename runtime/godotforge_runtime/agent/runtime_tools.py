"""Tools executed inside the Runtime (registry "executor": "runtime"), never sent to the editor."""

from __future__ import annotations


def project_index(conn, args: dict) -> dict:
    index = conn.store.index
    revision = index.stored_revision()
    base = {"new_epoch": int(getattr(conn, "epoch", 0) or 0)}
    if revision is None:
        return {**base, "indexed": False, "revision": None, "total": 0, "truncated": False, "files": []}
    found = index.query(path_prefix=args.get("path_prefix"), extension=args.get("extension"),
                        references=args.get("references"), limit=int(args.get("limit", 50)))
    return {**base, "indexed": True, "revision": revision, **found}


HANDLERS = {"project.index": project_index}


def run(name: str, conn, args: dict) -> dict:
    return HANDLERS[name](conn, args)