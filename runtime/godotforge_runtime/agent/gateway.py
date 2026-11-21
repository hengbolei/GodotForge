"""ToolGateway (AGENT.md 5, ROADMAP A2-1): the only way a session's tool calls reach an executor.

For every model tool call:
1. check   - known tool, available, allowed in this mode, arguments valid against the Schema;
             anything else is answered to the model without touching an executor;
2. route   - registry "executor": "runtime" tools run in this process, "editor" tools go over
             tool.invoke;
   (the call key is "position in the history:provider call id": unique within a session even when a
   provider reuses simple ids such as "call_0" from one turn to the next)
3. record  - request_id -> (argument hash, state, outcome) in the project's SQLite. The request_id is
             derived from the session and the model's call id, so the same call always has the same
             id: a call already done is answered from the record instead of being executed again;
4. retry   - if the editor disconnects mid-call, wait for it to reconnect and resend with the SAME
             request_id. The editor remembers recent request ids and returns the earlier outcome
             instead of executing twice, so this is safe even when the first attempt did run and
             only its response was lost. If the editor does not come back, the outcome is recorded
             as "unknown" and the model is told to re-read before relying on it.
Results are checked against the tool's result Schema (violations are recorded, not fatal)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field

from .. import schemas, logs
from ..ipc.connection import ToolError
from ..policy import PolicyEngine
from ..policy import config as policy_config
from . import game, runtime_tools
from .suggest import is_edit_tool

RECONNECT_WAIT = 30.0
MAX_ATTEMPTS = 3


WRITE_CHECKED = ("script.edit", "script.create")   # M8: the write check (AGENT.md 7.1)


@dataclass
class GatewayStats:
    mode_rejections: int = 0
    schema_rejections: int = 0
    retries: int = 0
    replayed: int = 0
    result_schema_violations: list = field(default_factory=list)
    decisions: dict = field(default_factory=dict)        # PolicyEngine outcomes: allow / ask / deny -> count
    policy_denials: list = field(default_factory=list)   # denials by path / permission / autonomy / plan
    api_warnings: int = 0                                # M8: write-check warnings handed to the model


def args_sha256(args) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def request_id_for(session_id: str, call_id: str) -> str:
    return "req-" + hashlib.sha256(f"{session_id}\0{call_id}".encode("utf-8")).hexdigest()[:20]


class ToolGateway:
    def __init__(self, conn, session_id: str, mode: str, *, reconnect_wait: float | None = None,
                 policy: PolicyEngine | None = None, level: str | None = None):
        self.conn = conn                # EditorLink (sessions) or EditorConnection (tests)
        self.session_id = session_id
        self.mode = mode
        self.reconnect_wait = RECONNECT_WAIT if reconnect_wait is None else reconnect_wait
        self.stats = GatewayStats()
        self.visible = schemas.model_tools(mode)
        self.proposals = None   # suggest mode: a ChangeGroupBuilder; edit tools become proposals, never executions
        root = ((getattr(conn, "hello", None) or {}).get("project") or {}).get("root")
        # enforce_plan is switched on by the execute-mode loop (agent/loop.py), which can ask for a plan;
        # it stays off only for the M0 evaluation's legacy execute path (run_task(legacy_execute=True))
        self.policy = policy or PolicyEngine(mode, policy_config.effective_levels(root), enforce_plan=False, level=level)
        if self.policy.project_root is None:
            self.policy.project_root = root
        self.last_decision = None
        # True only for the M0 evaluation's legacy execute path (run_task(legacy_execute=True)): its tools run
        # directly. Everywhere else an "ask" goes to the developer or is refused.
        self.ask_runs_directly = False
        self.collab = None      # execute mode: agent.collab.Collaboration (plan.propose / ask_developer wait there)
        self.image_policy = None   # M6: () -> (send screenshots to the model?, why not); set by the loop
        self.pending_image = None  # M6: a screenshot the loop attaches after the tool result

    # ---- 1. check ---------------------------------------------------------------------
    def feature_check(self, name: str) -> dict | None:
        """M8 (PROTOCOL 9): a tool of a protocol feature the connected editor does not support is refused (the
        model is not offered it; this covers a call made anyway). None if it may proceed."""
        spec = schemas.registry()["tools"].get(name, {})
        feature = spec.get("feature")
        try:
            feats = getattr(self.conn, "features", None)
        except ToolError:
            feats = None
        if feature is None or feats is None or feature in feats:
            return None
        return {"error": "UNSUPPORTED_OPERATION",
                "message": f"{name} 需要协议功能 {feature}（协议 {schemas.features().get(feature, {}).get('since', '?')} 起），"
                           "连接的编辑器插件版本较旧，不支持；请换一种做法，或请开发者更新插件"}

    def check(self, name: str, args) -> dict | None:
        """None if the call may proceed (allowed, or to be shown to the developer), else the error
        content for the model. The decision is the PolicyEngine's (AGENT.md 4.1); it is kept in
        self.last_decision for the caller that has to ask."""
        ctx = getattr(self.conn, "context", None) or {}
        self.policy.active_scene = ctx.get("active_scene") or None
        self.policy.current_script = (ctx.get("current_script") or {}).get("path")
        d = self.last_decision = self.policy.evaluate(name, args)
        self.stats.decisions[d.outcome] = self.stats.decisions.get(d.outcome, 0) + 1
        if d.outcome != "deny":
            return None
        if d.stage == "mode":
            self.stats.mode_rejections += 1
        elif d.stage == "schema" and name in self.visible:
            self.stats.schema_rejections += 1
            details = schemas.tool_args_errors(name, args)
            # why, in the log: the model only sees it in its tool result (M8: Qwen3.5-4B's plan.propose kept failing)
            logs.get().warning("%s arguments rejected: %s", name, "; ".join(details)[:400])
            return {"error": "INVALID_ARGUMENT", "message": "参数不符合 Schema", "details": details}
        else:
            self.stats.policy_denials.append({"tool": name, "code": d.code, "stage": d.stage, "checkpoint": d.checkpoint})
        return d.error()

    # ---- 2-4. route, record, retry ------------------------------------------------------
    async def call(self, call_id: str, name: str, args: dict, *, undo_label: str | None = None, on_start=None) -> dict:
        """Result content for the model. on_start() is awaited once the call has passed the checks.
        New GDScript (script.edit / script.create that went through) is checked against the engine (AGENT.md 7.1):
        Godot 3 habits and calls of members a class does not have come back as api_warnings - never a refusal."""
        out = await self._call(call_id, name, args, undo_label=undo_label, on_start=on_start)
        if name in WRITE_CHECKED and isinstance(out, dict) and "error" not in out:
            text = str(args.get("new_text" if name == "script.edit" else "content", ""))
            from .. import api_reference
            warnings = await asyncio.to_thread(api_reference.check_code, text)
            if warnings:
                self.stats.api_warnings += len(warnings)
                out = {**out, "api_warnings": warnings[:20],
                       "api_note": "这些写法在当前 Godot 版本中不存在或属于 Godot 3；请修正（不确定时用 api.lookup 查）"}
        return out

    async def _call(self, call_id: str, name: str, args: dict, *, undo_label: str | None = None, on_start=None) -> dict:
        refused = self.check(name, args)
        if refused is not None:
            return refused
        refused = self.feature_check(name)
        if refused is not None:
            return refused
        if on_start is not None:
            await on_start()
        if self.proposals is not None and is_edit_tool(name):
            if self.collab is not None:
                blocked = self.collab.repair_gate()     # after a failed validation (M5): CP-REPAIR first
                if blocked is not None:
                    self.stats.policy_denials.append({"tool": name, "code": blocked["error"], "stage": "repair",
                                                      "checkpoint": "CP-REPAIR"})
                    return blocked
            out = await self.proposals.propose(name, args)
            if "error" not in out:
                self.proposals.decisions.append(self.last_decision)   # what the group's review is based on
            return out
        if self.last_decision.outcome == "ask" and self.last_decision.checkpoint == "CP-EXEC" and self.collab is not None:
            # running project code (M5): the developer authorizes it for the session (asked the first time only).
            # A call that cannot run anyway (tests that were never confirmed) is refused before anyone is asked.
            refusal = self.collab.exec_precheck(args) if name == "validate.run" else None
            if refusal is not None:
                return refusal
            if not await self.collab.authorize_exec(args, tool=name):
                self.stats.policy_denials.append({"tool": name, "code": "DEVELOPER_DECLINED", "stage": "exec", "checkpoint": "CP-EXEC"})
                return dict(self.collab.EXEC_DECLINED)
        elif self.last_decision.outcome == "ask" and not self.ask_runs_directly:
            # An "ask" may only proceed through a review the developer answers (a change group). With no
            # such path for this call, it is refused - never executed on the model's say-so.
            self.stats.policy_denials.append({"tool": name, "code": "POLICY_REQUIRES_APPROVAL", "stage": "ask",
                                              "checkpoint": self.last_decision.checkpoint})
            return {"error": "POLICY_REQUIRES_APPROVAL", "message": f"{name} 需要开发者确认，当前没有可用的确认途径"}
        store = getattr(self.conn, "store", None)
        rid = request_id_for(self.session_id, call_id)
        digest = args_sha256(args)
        if store is not None:
            prior = store.tool_request(rid)
            if prior is not None and prior["args_sha256"] != digest:
                return {"error": "INVALID_ARGUMENT", "message": "同一请求 ID 的参数不同"}
            if prior is not None and prior["state"] in ("done", "failed"):
                self.stats.replayed += 1
                return prior["outcome"]
        spec = schemas.registry()["tools"][name]
        if spec.get("executor") == "runtime":
            if store is not None:
                store.begin_tool_request(rid, self.session_id, name, digest)
            try:
                outcome = await runtime_tools.run(name, self.conn, args, self)
            except ToolError as e:
                outcome = {"error": e.gf_code, "message": e.message}
                if store is not None:
                    store.finish_tool_request(rid, "failed", outcome)
                return outcome
            self._check_result(name, outcome)
            if store is not None:
                store.finish_tool_request(rid, "done", outcome)
            return outcome
        return await self._editor_call(rid, name, args, digest, undo_label, store)

    async def _editor_call(self, rid, name, args, digest, undo_label, store) -> dict:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if store is not None:
                store.begin_tool_request(rid, self.session_id, name, digest)
            try:
                result = await self.conn.invoke(name, args, undo_label=undo_label or f"AI: {name}", request_id=rid,
                                                **game.invoke_kwargs(name, self.session_id))
            except ToolError as e:
                if e.gf_code == "EDITOR_DISCONNECTED" and attempt < MAX_ATTEMPTS and hasattr(self.conn, "wait_connected"):
                    if await self.conn.wait_connected(self.reconnect_wait):
                        self.stats.retries += 1
                        continue   # same request_id: the editor de-duplicates
                if e.gf_code in ("EDITOR_DISCONNECTED", "TIMEOUT"):
                    outcome = {"error": e.gf_code, "message": f"{e.message}；该操作是否已在编辑器中执行未知，请重新读取后再继续"}
                    if store is not None:
                        store.finish_tool_request(rid, "unknown", outcome)
                    return outcome
                outcome = {"error": e.gf_code, "message": e.message}
                if e.gf_code == "EDITOR_STATE_CHANGED":
                    try:
                        self.conn.context = await self.conn.invoke("editor.context", {}, base_epoch=None)
                    except ToolError:
                        pass
                    outcome["hint"] = "编辑器状态已变化，请重新读取后再修改"
                if store is not None:
                    store.finish_tool_request(rid, "failed", outcome)
                return outcome
            if name == "runtime.capture":
                # M6: the PNG stays here (blob for the developer's panel); the model gets it only as the policy allows
                result, self.pending_image = game.capture_result(self.conn, result, self.image_policy)
            self._check_result(name, result)
            if store is not None:
                store.finish_tool_request(rid, "done", result)
            return result
        raise AssertionError("unreachable")

    def _check_result(self, name: str, result: dict) -> None:
        violations = schemas.tool_result_errors(name, result)
        if violations:
            self.stats.result_schema_violations.append({"tool": name, "errors": violations})
