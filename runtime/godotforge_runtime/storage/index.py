"""Project file index (Agent side of G1-5): what IndexScanner reported, kept in the project's SQLite.

Rows are replaced batch by batch:
- full scan: every batch upserts its files tagged with a generation id; the final batch deletes rows of
  older generations (files that no longer exist, or leftovers of an interrupted scan);
- incremental scan: upserts changed files and deletes the removed ones.
The revision is recomputed here from the stored rows, with the same formula as the scanner
(scan.rs `revision`), and compared with the editor's value: a mismatch means the two sides
disagree, and the next connection's full scan will repair it."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid

from ..policy import paths

_DDL = """
CREATE TABLE IF NOT EXISTS index_files (
    path TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    mtime_ms INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    uid TEXT,
    deps TEXT NOT NULL,
    generation TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS index_files_uid ON index_files(uid);
CREATE TABLE IF NOT EXISTS index_deps (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    PRIMARY KEY (src, dst)
);
CREATE INDEX IF NOT EXISTS index_deps_dst ON index_deps(dst);
"""


def revision_of(pairs: list[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for path, sha in sorted(pairs):
        h.update(path.encode("utf-8") + b"\0" + sha.encode("ascii") + b"\n")
    return "rev-" + h.hexdigest()[:16]


class ProjectIndex:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript(_DDL)
        conn.commit()
        self._generations: dict[str, str] = {}   # scan_id -> generation, for full scans in progress
        self.last_stats: dict | None = None        # scanner stats of the last completed scan
        self.scans_completed: dict[str, int] = {"full": 0, "incremental": 0}

    # ---- updates from the editor ------------------------------------------------------
    def apply(self, update: dict) -> dict | None:
        """Apply one index.update batch. Returns a summary on the final batch, else None."""
        full = update["kind"] == "full"
        scan_id = update["scan_id"]
        if full:
            gen = self._generations.setdefault(scan_id, uuid.uuid4().hex)
        else:
            gen = "incremental"
        with self.conn:
            for f in update.get("files", []):
                self.conn.execute(
                    "INSERT INTO index_files(path, size, mtime_ms, sha256, uid, deps, generation) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime_ms=excluded.mtime_ms, sha256=excluded.sha256, "
                    "uid=excluded.uid, deps=excluded.deps, generation=excluded.generation",
                    (f["path"], f["size"], f["mtime_ms"], f["sha256"], f.get("uid"), json.dumps(f["deps"]), gen))
                self.conn.execute("DELETE FROM index_deps WHERE src=?", (f["path"],))
                self.conn.executemany("INSERT OR IGNORE INTO index_deps(src, dst) VALUES (?,?)",
                                      [(f["path"], d) for d in f["deps"]])
            if not update.get("final"):
                return None
            removed = list(update.get("removed", []))
            if full:
                stale = [r[0] for r in self.conn.execute("SELECT path FROM index_files WHERE generation != ?", (gen,))]
                removed += stale
                self._generations.pop(scan_id, None)
            for path in removed:
                self.conn.execute("DELETE FROM index_files WHERE path=?", (path,))
                self.conn.execute("DELETE FROM index_deps WHERE src=?", (path,))
            rev = self.revision()
            self.last_stats = update.get("stats")
            self.scans_completed[update["kind"]] += 1
            self._set_meta("index_revision", rev)
            self._set_meta("index_consistent", "1" if rev == update.get("revision") else "0")
        return {"revision": rev, "editor_revision": update.get("revision"), "consistent": rev == update.get("revision"),
                "files": self.count(), "removed": len(removed)}

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, value))

    # ---- queries ----------------------------------------------------------------------
    def revision(self) -> str:
        return revision_of([(p, s) for p, s in self.conn.execute("SELECT path, sha256 FROM index_files")])

    def stored_revision(self) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key='index_revision'").fetchone()
        return row[0] if row else None

    def entry(self, path: str) -> dict | None:
        row = self.conn.execute("SELECT path, size, sha256, uid, deps, generation FROM index_files WHERE path=?", (path,)).fetchone()
        if row is None:
            return None
        return {"path": row[0], "size": row[1], "sha256": row[2], "uid": row[3], "deps": json.loads(row[4]), "generation": row[5]}

    def consistent(self) -> bool:
        """True if the last completed scan's revision matched the editor's."""
        row = self.conn.execute("SELECT value FROM meta WHERE key='index_consistent'").fetchone()
        return bool(row) and row[0] == "1"

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM index_files").fetchone()[0]

    def _uid_to_path(self) -> dict[str, str]:
        return {u: p for u, p in self.conn.execute("SELECT uid, path FROM index_files WHERE uid IS NOT NULL")}

    def query(self, *, path_prefix: str | None = None, extension: str | None = None,
              references: str | None = None, limit: int = 50) -> dict:
        sql, params = "SELECT path, size, deps FROM index_files WHERE 1=1", []
        if path_prefix:
            sql += " AND substr(path, 1, ?) = ?"
            params += [len(path_prefix), path_prefix]
        if extension:
            sql += " AND lower(path) LIKE ? ESCAPE '\\'"
            params.append("%." + extension.lower().replace("_", "\\_"))
        if references:
            uid = self.conn.execute("SELECT uid FROM index_files WHERE path=?", (references,)).fetchone()
            targets = [references] + ([uid[0]] if uid and uid[0] else [])
            sql += f" AND path IN (SELECT src FROM index_deps WHERE dst IN ({','.join('?' * len(targets))}))"
            params += targets
        sql += " ORDER BY path"
        # credentials, private keys and protected folders are never listed to a model (DESIGN 11.2)
        rows = [r for r in self.conn.execute(sql, params).fetchall() if not paths.sensitive(r[0])]
        uids = self._uid_to_path()
        files = [{"path": p, "size": s, "deps": [uids.get(d, d) for d in json.loads(deps)]} for p, s, deps in rows[:limit]]
        return {"total": len(rows), "truncated": len(rows) > limit, "files": files}
