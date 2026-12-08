"""TransactionService (ROADMAP A4-1, DESIGN 9.3): batch changes (track B) that can always be recovered.

A transaction stages its files in a candidate workspace, is previewed and approved by the developer,
and is then committed to the project - or not at all:

  prepare   PREPARED -> STAGED -> PREVIEWED   copy only the files involved into the candidate area, write
                                             the new versions there; record each file's before / after hash
  approve   APPROVED                         bound to the candidate hash the developer saw
  commit    (commit lock; refused while any transaction of the project still needs recovery)
            re-check: candidate unchanged, every file still as it was when prepared (else CONFLICTED),
            the editor has no unsaved change in an affected file (else blocked, back to PREVIEWED)
            SNAPSHOTTED  old bytes saved and synced; the journal records the intent
            APPLYING     file by file: check the path and its hash again, write a temporary file in the
                         same folder, sync, atomic replace, record the file in the journal
            VERIFYING    every file has its new hash
            COMMITTED    the journal is removed; the editor reimports the files / reloads clean scenes
  failure while applying (an I/O error, a conflict, a failed check): ROLLING_BACK -> ROLLED_BACK.

Rollback and recovery only ever put a file back when its current content is exactly what this
transaction wrote: a file someone changed afterwards is never overwritten - it goes to
RECOVERY_REQUIRED with the transaction's version kept beside it, and the developer decides
(txn.restore: restore / keep_current). The journal of an interrupted commit survives a crash of the
Runtime or the editor: recover() runs at start-up and finishes the rollback; while a transaction of the
project still needs recovery, no new transaction can be committed.

Layout, per project data directory:  txn/<txn_id>/txn.json      state and files
                                                   candidate/   the staged versions
                                                   snapshot/    bytes before the commit
                                                   journal.json present from SNAPSHOTTED until the end
                                                   kept/        versions that could not be placed

Fault injection (tests): `fault(point, path)` is called at "snapshot", "journal", "before_replace",
"after_replace", "verify" and "rollback"; it may raise OSError (handled like a real I/O error) or
SimulatedCrash (a BaseException: the process "dies" there, nothing is cleaned up)."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

from .i18n import tr
from .agent.suggest import _unified
from .blobs import BlobStore, inline_or_ref
from .policy import paths

MAX_FILES = 200
SCENES = (".tscn", ".scn")


class TxnError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class SimulatedCrash(BaseException):
    """Tests only: the process stops here (not an Exception, so nothing catches it)."""


def sha_bytes(b: bytes | None) -> str | None:
    return None if b is None else hashlib.sha256(b).hexdigest()


def _sync_write(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _atomic_write(path: Path, data: bytes) -> None:
    """Temporary file in the same folder (same volume), synced, then renamed over the target."""
    tmp = path.with_name(f"{path.name}.gf_txn.tmp")
    try:
        _sync_write(tmp, data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _io_reason(e: OSError) -> str:
    if e.errno == errno.ENOSPC:
        return tr("磁盘空间不足")
    if isinstance(e, PermissionError) or e.errno in (errno.EACCES, errno.EPERM):
        return tr("文件被占用或没有权限")
    return tr("文件系统错误：{0}", e.strerror or e)


MAX_SCENE_TEXT = 2_000_000          # candidate.scene content limit (the editor's WebSocket buffer is 4 MB)


def _answer(msg: dict, method: str) -> dict:
    if "error" in msg:
        err = msg["error"]
        data = err.get("data", {})
        e = TxnError(data.get("gf_code", "ENGINE_ERROR"), tr("{0}：{1}", method, err.get('message', '')))
        e.details = data.get("details")
        raise e
    return msg["result"]


class EditorFs:
    """The editor side of a commit, over the session's editor connection (fs.status / fs.refresh)."""

    def __init__(self, conn, timeout: float = 15.0):
        self.conn, self.timeout = conn, timeout

    async def status(self, res_paths: list[str]) -> dict:
        return _answer(await self.conn.request("fs.status", {"paths": list(res_paths)}, timeout=self.timeout), "fs.status")

    async def unsaved(self) -> dict:
        """M5 validation: the text of unsaved scripts and scenes (fs.unsaved)."""
        return _answer(await self.conn.request("fs.unsaved", {}, timeout=self.timeout), "fs.unsaved")

    async def refresh(self, res_paths: list[str]) -> dict:
        return _answer(await self.conn.request("fs.refresh", {"paths": list(res_paths), "reload_scenes": True},
                                               timeout=self.timeout), "fs.refresh")


async def candidate_scene(conn, scene_path: str, content: bytes | None, operations: list[dict],
                          timeout: float = 30.0) -> tuple[bytes, list[dict]]:
    """Scene operations on a candidate scene, done by the editor without opening the scene or running
    project code (candidate.scene). Returns the new text and each operation's result."""
    if not scene_path.endswith(".tscn"):
        raise TxnError("UNSUPPORTED_OPERATION", tr("批量事务只能修改文本格式的场景（.tscn）：{0}", scene_path))
    text = None
    if content is not None:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            raise TxnError("INVALID_ARGUMENT", tr("{0} 不是 UTF-8 文本", scene_path))
        if len(text) > MAX_SCENE_TEXT:
            raise TxnError("UNSUPPORTED_OPERATION", tr("{0} 太大（超过 {1} 个字符），不能在批量事务中修改", scene_path, MAX_SCENE_TEXT))
    msg = await conn.request("candidate.scene", {"scene_path": scene_path, "content": text,
                                                 "operations": [{"tool": o["tool"], "arguments": o["arguments"]} for o in operations]},
                             timeout=timeout)
    r = _answer(msg, "candidate.scene")
    data = r["content"].encode("utf-8")
    if sha_bytes(data) != r["sha256"]:
        raise TxnError("ENGINE_ERROR", tr("{0}：编辑器返回的内容与 Hash 不一致", scene_path))
    return data, r["results"]


def service_for(link) -> "TransactionService":
    """The project's TransactionService, one per editor link (one Runtime serves a project). It reaches the
    editor through the link, so it keeps working across reconnects."""
    svc = getattr(link, "txn", None)
    if svc is None:
        from .config import project_dir
        root = ((link.hello or {}).get("project") or {}).get("root")
        if not root or not os.path.isdir(root):
            raise TxnError("UNSUPPORTED_OPERATION", tr("工程目录不可用，不能使用批量事务"))

        async def notify(method, params):
            await link.notify(method, params)

        svc = TransactionService(root, project_dir(root), editor=EditorFs(link), notify=notify,
                                 blobs=getattr(link, "blobs", None))
        link.txn = svc
    return svc


class TransactionService:
    def __init__(self, project_root: str, data_dir: Path, *, editor=None, notify=None, blobs: BlobStore | None = None,
                 fault=None):
        self.root = Path(os.path.realpath(project_root))
        self.base = Path(data_dir) / "txn"
        self.base.mkdir(parents=True, exist_ok=True)
        self.editor = editor            # .status(paths) / .refresh(paths): fs.status / fs.refresh (None: no editor)
        self.notify = notify            # async (method, params): txn.proposed / txn.state
        self.blobs = blobs or BlobStore()
        self.fault = fault or (lambda point, path=None: None)
        self.lock = asyncio.Lock()      # the commit lock (one Runtime per project)

    # ---- storage --------------------------------------------------------------------------------------
    def _dir(self, txn_id: str) -> Path:
        if not txn_id.startswith("txn-") or "/" in txn_id or "\\" in txn_id or ".." in txn_id:
            raise TxnError("INVALID_ARGUMENT", tr("无效的事务 ID：{0}", txn_id))
        return self.base / txn_id

    def load(self, txn_id: str) -> dict:
        f = self._dir(txn_id) / "txn.json"
        if not f.exists():
            raise TxnError("INVALID_ARGUMENT", tr("没有这个事务：{0}", txn_id))
        return json.loads(f.read_text(encoding="utf-8"))

    def _save(self, txn: dict) -> None:
        _atomic_write(self._dir(txn["txn_id"]) / "txn.json", json.dumps(txn, ensure_ascii=False, indent=1).encode("utf-8"))

    def _journal(self, txn_id: str) -> Path:
        return self._dir(txn_id) / "journal.json"

    def _write_journal(self, txn_id: str, journal: dict) -> None:
        self.fault("journal", None)
        _atomic_write(self._journal(txn_id), json.dumps(journal, ensure_ascii=False).encode("utf-8"))

    def _disk(self, res: str) -> Path:
        return self.root.joinpath(*res[len("res://"):].split("/"))

    def _read(self, res: str) -> bytes | None:
        p = self._disk(res)
        return p.read_bytes() if p.is_file() else None

    def blocking(self) -> list[str]:
        """Transactions whose commit did not finish: until they are recovered the project takes no new commit."""
        return sorted(d.name for d in self.base.iterdir() if (d / "journal.json").exists()) if self.base.exists() else []

    async def _state(self, txn: dict, state: str, message: str = "") -> None:
        txn["state"] = state
        if message:
            txn["message"] = message[:2000]
        self._save(txn)
        if self.notify is not None:
            try:
                await self.notify("txn.state", self.state_params(txn))
            except Exception:
                pass    # the record on disk is what counts; it is re-sent when the editor reconnects

    def state_params(self, txn: dict) -> dict:
        params = {"session_id": txn["session_id"], "txn_id": txn["txn_id"], "state": txn["state"],
                  "files": [self._public(f) for f in txn["files"]]}
        if txn.get("message"):
            params["message"] = txn["message"]
        if txn["state"] == "RECOVERY_REQUIRED" and txn.get("recovery"):
            params["recovery"] = txn["recovery"]
        return params

    def needing_recovery(self) -> list[dict]:
        """Transactions waiting for the developer's txn.restore (shown again whenever the editor connects)."""
        return [t for t in (self.load(i) for i in self.blocking()) if t["state"] == "RECOVERY_REQUIRED"]

    @staticmethod
    def _public(f: dict) -> dict:
        return {k: f[k] for k in ("path", "op", "before_sha256", "after_sha256", "size", "diff", "status", "message") if k in f}

    @staticmethod
    def candidate_sha(files: list[dict]) -> str:
        canon = [[f["path"], f["op"], f["before_sha256"], f["after_sha256"]] for f in sorted(files, key=lambda f: f["path"])]
        return hashlib.sha256(json.dumps(canon).encode("utf-8")).hexdigest()

    # ---- prepare -------------------------------------------------------------------------------------
    async def prepare(self, session_id: str, title: str, files: dict[str, bytes], *, plan_id=None, plan_step=None,
                      step_id: str | None = None, announce: bool = True) -> dict:
        """files: res:// path -> the new content. Returns the txn.proposed params (state PREVIEWED).
        step_id: the change group this transaction carries out. announce=False: the caller sends txn.proposed."""
        if not files or len(files) > MAX_FILES:
            raise TxnError("INVALID_ARGUMENT", tr("一个事务包含 1 到 {0} 个文件", MAX_FILES))
        for p in files:
            why = paths.resolve(str(self.root), p, write=True)
            if why:
                raise TxnError("PATH_OUTSIDE_PROJECT", tr("不能修改 {0}：{1}", p, why))
        if len({p.casefold() for p in files}) != len(files):
            raise TxnError("INVALID_ARGUMENT", tr("同一个文件出现了两次（路径只有大小写不同）"))
        txn_id = "txn-" + uuid.uuid4().hex[:16]
        d = self._dir(txn_id)
        (d / "candidate").mkdir(parents=True)
        txn = {"txn_id": txn_id, "session_id": session_id, "title": title[:200], "state": "PREPARED", "files": []}
        if plan_id:
            txn.update(plan_id=plan_id, plan_step=plan_step)
        if step_id:
            txn["step_id"] = step_id
        self._save(txn)
        for p, data in sorted(files.items()):
            before = self._read(p)
            cand = d / "candidate" / p[len("res://"):]
            cand.parent.mkdir(parents=True, exist_ok=True)
            if before is not None:
                _sync_write(cand, before)         # copy the involved file first ...
            _sync_write(cand, data)               # ... then the new version over it (the candidate workspace)
            f = {"path": p, "op": "modify" if before is not None else "create",
                 "before_sha256": sha_bytes(before), "after_sha256": sha_bytes(data), "size": len(data), "status": "staged"}
            diff = self._diff(p, before, data)
            if diff:
                f["diff"] = diff
            txn["files"].append(f)
        txn["state"] = "STAGED"
        txn["candidate_sha256"] = self.candidate_sha(txn["files"])
        await self._state(txn, "PREVIEWED")
        out = self.proposed(txn)
        if self.notify is not None and announce:
            await self.notify("txn.proposed", out)
        return out

    def proposed(self, txn: dict) -> dict:
        """The txn.proposed params of a transaction (also re-sent when the editor reconnects)."""
        out = {"session_id": txn["session_id"], "txn_id": txn["txn_id"], "title": txn["title"],
               "candidate_sha256": txn["candidate_sha256"], "files": [self._public(f) for f in txn["files"]]}
        if txn.get("plan_id"):
            out.update(plan_id=txn["plan_id"], plan_step=txn["plan_step"])
        return out

    def _diff(self, path: str, before: bytes | None, after: bytes) -> dict | None:
        try:
            b, a = (before or b"").decode("utf-8"), after.decode("utf-8")
        except UnicodeDecodeError:
            return None
        unified, added, removed = _unified(path, b, a)
        return {"kind": "text", "path": path, "before_sha256": sha_bytes(before), "after_sha256": sha_bytes(after),
                "added": added, "removed": removed, "new_file": before is None, **inline_or_ref(self.blobs, unified)}

    # ---- decisions -----------------------------------------------------------------------------------
    async def discard(self, txn_id: str) -> dict:
        async with self.lock:
            txn = self.load(txn_id)
            if txn["state"] == "DISCARDED":
                return self._result(txn)                     # the same decision again: nothing more to do
            if txn["state"] not in ("PREVIEWED", "APPROVED", "CONFLICTED"):
                raise TxnError("INVALID_ARGUMENT", tr("事务处于 {0}，不能丢弃", txn['state']))
            shutil.rmtree(self._dir(txn_id) / "candidate", ignore_errors=True)
            await self._state(txn, "DISCARDED", tr("已丢弃，工程没有变化"))
            return self._result(txn)

    async def approve(self, txn_id: str, candidate_sha256: str) -> dict:
        """The developer's approval of exactly the version shown; the commit follows at once."""
        async with self.lock:
            txn = self.load(txn_id)
            if candidate_sha256 != txn.get("candidate_sha256"):
                raise TxnError("INVALID_ARGUMENT", tr("批准的内容与当前的候选版本不一致，请重新预览"))
            if txn["state"] in ("COMMITTED", "ROLLED_BACK", "RECOVERY_REQUIRED", "CONFLICTED"):
                if txn.get("approved_sha256") == candidate_sha256:
                    return self._result(txn)                 # repeated approval: the earlier outcome (R-03)
            if txn["state"] != "PREVIEWED":
                raise TxnError("INVALID_ARGUMENT", tr("事务处于 {0}，不能批准", txn['state']))
            blocked = [t for t in self.blocking() if t != txn_id]
            if blocked:
                raise TxnError("RECOVERY_REQUIRED", tr("工程中还有未恢复的事务（{0}），恢复之前不能提交新的修改", ', '.join(blocked)))
            txn["approved_sha256"] = candidate_sha256
            await self._state(txn, "APPROVED")
            return await self._commit(txn)

    def _result(self, txn: dict) -> dict:
        out = {"txn_id": txn["txn_id"], "state": txn["state"]}
        if txn.get("message"):
            out["message"] = txn["message"]
        return out

    # ---- commit --------------------------------------------------------------------------------------
    async def _commit(self, txn: dict) -> dict:
        d = self._dir(txn["txn_id"])
        files = txn["files"]
        # the candidate is still what was approved
        for f in files:
            cand = d / "candidate" / f["path"][len("res://"):]
            if not cand.is_file() or sha_bytes(cand.read_bytes()) != f["after_sha256"]:
                await self._state(txn, "CONFLICTED", tr("候选区中的 {0} 在批准之后变化了，没有提交", f['path']))
                return self._result(txn)
        if self.candidate_sha(files) != txn["approved_sha256"]:
            await self._state(txn, "CONFLICTED", tr("候选版本与批准的版本不一致，没有提交"))
            return self._result(txn)
        # every file is still as it was when prepared (R-01): the developer's later edits always win
        changed = [f["path"] for f in files if sha_bytes(self._read(f["path"])) != f["before_sha256"]]
        if changed:
            await self._state(txn, "CONFLICTED", tr("{0} 在准备之后被修改过，没有提交（开发者的修改已保留）", tr('、').join(changed)))
            return self._result(txn)
        # nothing unsaved in the editor (R-02)
        if self.editor is not None:
            try:
                status = await self.editor.status([f["path"] for f in files])
            except Exception as e:
                await self._state(txn, "PREVIEWED", tr("无法确认编辑器中的文件状态（{0}），没有提交；可以稍后再批准", e))
                raise TxnError("EDITOR_DISCONNECTED", txn["message"])
            unsaved = [s["path"] for s in status.get("files", []) if s.get("unsaved")]
            if unsaved:
                await self._state(txn, "PREVIEWED", tr("{0} 在编辑器中有未保存的修改：请先保存或放弃这些修改，再批准", tr('、').join(unsaved)))
                raise TxnError("EDITOR_STATE_CHANGED", txn["message"])
        # snapshot + journal
        journal = {"txn_id": txn["txn_id"], "intent": [{k: f[k] for k in ("path", "op", "before_sha256", "after_sha256")} for f in files],
                   "applied": [], "dirs": []}
        try:
            for f in files:
                if f["before_sha256"] is not None:
                    self.fault("snapshot", f["path"])
                    snap = d / "snapshot" / f["path"][len("res://"):]
                    snap.parent.mkdir(parents=True, exist_ok=True)
                    data = self._read(f["path"])
                    if sha_bytes(data) != f["before_sha256"]:
                        raise TxnError("CONFLICT", f["path"])
                    _sync_write(snap, data)
            self._write_journal(txn["txn_id"], journal)
        except TxnError as e:
            shutil.rmtree(d / "snapshot", ignore_errors=True)
            await self._state(txn, "CONFLICTED", tr("{0} 在提交前被修改过，没有提交", e.message))
            return self._result(txn)
        except OSError as e:     # nothing has been replaced yet: the project is untouched
            shutil.rmtree(d / "snapshot", ignore_errors=True)
            self._journal(txn["txn_id"]).unlink(missing_ok=True)
            await self._state(txn, "ROLLED_BACK", tr("保存快照时出错（{0}），没有修改任何文件", _io_reason(e)))
            txn["error"] = "IO_ERROR"
            self._save(txn)
            return {**self._result(txn), "error": "IO_ERROR"}
        await self._state(txn, "SNAPSHOTTED")
        await self._state(txn, "APPLYING")
        error = None
        try:
            for f in files:
                why = paths.resolve(str(self.root), f["path"], write=True)      # checked again right before the write
                if why:
                    raise TxnError("PATH_OUTSIDE_PROJECT", tr("{0}：{1}", f['path'], why))
                if sha_bytes(self._read(f["path"])) != f["before_sha256"]:
                    raise TxnError("CONFLICT", tr("{0} 在提交过程中被修改，已停止", f['path']))
                target = self._disk(f["path"])
                if not target.parent.exists():
                    missing = [p for p in [target.parent, *target.parent.parents] if not p.exists() and self.root in p.parents]
                    journal["dirs"] += [str(p.relative_to(self.root)).replace(os.sep, "/") for p in reversed(missing)]
                    self._write_journal(txn["txn_id"], journal)
                    target.parent.mkdir(parents=True, exist_ok=True)
                journal["current"] = f["path"]             # being replaced: written or not, rollback looks at it
                self._write_journal(txn["txn_id"], journal)
                self.fault("before_replace", f["path"])
                _atomic_write(target, (d / "candidate" / f["path"][len("res://"):]).read_bytes())
                self.fault("after_replace", f["path"])
                journal["applied"].append(f["path"])
                journal["current"] = None
                self._write_journal(txn["txn_id"], journal)
                f["status"] = "applied"
            await self._state(txn, "VERIFYING")
            self.fault("verify", None)
            wrong = [f["path"] for f in files if sha_bytes(self._read(f["path"])) != f["after_sha256"]]
            if wrong:
                raise TxnError("CONFLICT", tr("提交后 {0} 的内容与预期不一致", tr('、').join(wrong)))
        except TxnError as e:
            error = ("CONFLICTED" if e.code == "CONFLICT" else "ROLLED_BACK", e.message, e.code)
        except OSError as e:
            error = ("ROLLED_BACK", tr("写入时出错（{0}）", _io_reason(e)), "IO_ERROR")
        if error is not None:
            await self._state(txn, "ROLLING_BACK", error[1])
            ok = await self._rollback(txn, journal)
            if ok:
                final = "CONFLICTED" if error[0] == "CONFLICTED" else "ROLLED_BACK"
                await self._state(txn, final, error[1] + tr("；已恢复到提交之前，开发者的修改没有被覆盖"))
            out = self._result(txn)
            if error[2] == "IO_ERROR":
                txn["error"] = out["error"] = "IO_ERROR"
                self._save(txn)
            return out
        self._journal(txn["txn_id"]).unlink(missing_ok=True)
        await self._state(txn, "COMMITTED", tr("已提交 {0} 个文件", len(files)))
        await self._refresh(txn, [f["path"] for f in files])
        return self._result(txn)

    async def _refresh(self, txn: dict, changed: list[str]) -> None:
        if self.editor is None or not changed:
            return
        try:
            r = await self.editor.refresh(changed)
            txn["refresh"] = r
        except Exception as e:     # the files are committed either way; the editor picks them up on focus
            txn["refresh"] = {"error": str(e)[:500]}
        self._save(txn)

    # ---- rollback and recovery -----------------------------------------------------------------------
    async def _rollback(self, txn: dict, journal: dict) -> bool:
        """Put back every file this transaction wrote and nobody changed since. True if nothing is left
        for the developer; otherwise the transaction is RECOVERY_REQUIRED and its journal stays."""
        d = self._dir(txn["txn_id"])
        by_path = {f["path"]: f for f in txn["files"]}
        recovery = []
        for item in reversed(journal["intent"]):
            p, f = item["path"], by_path[item["path"]]
            try:
                self.fault("rollback", p)
                cur = sha_bytes(self._read(p))
                if cur == item["before_sha256"]:
                    if f.get("status") == "applied":
                        f["status"] = "restored"
                    continue                                       # untouched (or already put back)
                if cur == item["after_sha256"]:                     # exactly what this transaction wrote
                    target = self._disk(p)
                    if item["before_sha256"] is None:
                        target.unlink()
                    else:
                        _atomic_write(target, (d / "snapshot" / p[len("res://"):]).read_bytes())
                    f["status"] = "restored"
                    continue
                if p not in journal["applied"] and p != journal.get("current"):
                    continue                                       # never written by this transaction: not ours to undo
                reason = tr("提交之后又被修改过，未自动恢复（双方内容都已保留）")
            except OSError as e:
                reason = tr("无法恢复：{0}", _io_reason(e))
            kept = d / "kept" / p[len("res://"):]
            try:
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(d / "candidate" / p[len("res://"):], kept)
            except OSError:
                pass
            f["status"], f["message"] = "failed", reason
            recovery.append({"path": p, "reason": reason, "kept_copy": f"txn/{txn['txn_id']}/kept/{p[len('res://'):]}"})
        for rel in reversed(journal.get("dirs", [])):              # folders the commit created, if empty again
            try:
                (self.root / rel).rmdir()
            except OSError:
                pass
        if recovery:
            txn["recovery"] = recovery
            await self._state(txn, "RECOVERY_REQUIRED", tr("{0} 个文件需要开发者决定如何恢复；在此之前不能提交新的修改", len(recovery)))
            return False
        self._journal(txn["txn_id"]).unlink(missing_ok=True)
        return True

    async def recover(self) -> list[dict]:
        """At start-up: every commit interrupted by a crash is rolled back (or marked RECOVERY_REQUIRED)."""
        out = []
        async with self.lock:
            for txn_id in self.blocking():
                txn = self.load(txn_id)
                if txn["state"] == "RECOVERY_REQUIRED":
                    out.append(self._result(txn))
                    continue
                journal = json.loads(self._journal(txn_id).read_text(encoding="utf-8"))
                await self._state(txn, "ROLLING_BACK", tr("上次提交被中断（Runtime 或编辑器退出），正在恢复"))
                if await self._rollback(txn, journal):
                    await self._state(txn, "ROLLED_BACK", tr("上次提交被中断，已恢复到提交之前"))
                await self._refresh(txn, [f["path"] for f in txn["files"] if f.get("status") == "restored"])
                out.append(self._result(txn))
        return out

    async def restore(self, txn_id: str, action: str) -> dict:
        """The developer's decision for RECOVERY_REQUIRED files (txn.restore)."""
        if action not in ("restore", "keep_current"):
            raise TxnError("INVALID_ARGUMENT", tr("未知的恢复方式：{0}", action))
        async with self.lock:
            txn = self.load(txn_id)
            if txn["state"] != "RECOVERY_REQUIRED":
                if txn.get("restore_action") == action:
                    return self._result(txn)                         # the same decision again
                raise TxnError("INVALID_ARGUMENT", tr("事务处于 {0}，不需要恢复", txn['state']))
            d = self._dir(txn_id)
            journal = json.loads(self._journal(txn_id).read_text(encoding="utf-8"))
            intent = {i["path"]: i for i in journal["intent"]}
            restored = []
            for f in txn["files"]:
                if f.get("status") != "failed":
                    continue
                if action == "keep_current":
                    f["status"], f["message"] = "kept", tr("保留了现在的内容")
                    continue
                p, rel = f["path"], f["path"][len("res://"):]
                cur = self._read(p)
                try:
                    if cur is not None:                              # the current content is kept as a copy
                        keep = d / "kept" / (rel + ".current")
                        keep.parent.mkdir(parents=True, exist_ok=True)
                        _sync_write(keep, cur)
                    if intent[p]["before_sha256"] is None:
                        self._disk(p).unlink(missing_ok=True)
                    else:
                        self._disk(p).parent.mkdir(parents=True, exist_ok=True)
                        _atomic_write(self._disk(p), (d / "snapshot" / rel).read_bytes())
                    f["status"], f["message"] = "restored", tr("已还原；还原前的内容保存在 txn/{0}/kept/{1}.current", txn_id, rel)
                    restored.append(p)
                except OSError as e:
                    raise TxnError("IO_ERROR", tr("还原 {0} 时出错：{1}", p, _io_reason(e)))
            txn["restore_action"] = action
            txn.pop("recovery", None)
            self._journal(txn_id).unlink(missing_ok=True)
            await self._state(txn, "ROLLED_BACK", tr("已按开发者的决定处理：") + (tr("还原到事务之前") if action == "restore" else tr("保留现状")))
            await self._refresh(txn, restored)
            return self._result(txn)
