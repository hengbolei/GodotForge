"""Collaboration in execute mode (ROADMAP A3-1): the points where a session stops and waits for the developer.

Four things can be waited for, one at a time per session:
  plan      - plan.propose  -> plan.proposed  -> plan.confirm / plan.revise / plan.reject      (CP-PLAN)
  question  - ask_developer -> ask.question   -> ask.answer                                   (CP-DECISION / CP-CLARIFY / CP-REPAIR)
  step      - a change group -> step.proposed -> step.apply / reject / skip / takeover
  exec      - validate.run (first time in a session) -> exec.request -> exec.grant          (CP-EXEC, M5)
Waiting has no timeout. What is waited for is registered on the editor link (link.waits), so the
server can hand the developer's decision to the session and re-send the notification when the editor
reconnects; it is also persisted (Store records / steps) for recovery after a restart (A3-3).

Nothing here can answer for the developer: a wait ends only when the server resolves it from a
control-plane request, or when the session is cancelled.

Execute permission levels (M8, policy.level; None = before M8): the auto level confirms a plan itself (shown as
progress), runs project code without asking and repairs failed validations by itself (bounded); the plan level asks
its design questions once, together, before the plan; a project-wide permission to run project code (allow_project)
spares every later session the question."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from ..i18n import tr
from ..ipc.connection import ToolError
from ..policy import PolicyEngine
from . import verify
from .suggest import ChangeGroupBuilder, StepService

HIGH_LEVEL_HINT = "只能修改计划中列出的文件；每一步的修改会交给开发者审查。"
MAX_AUTO_REPAIR_ROUNDS = 3   # DESIGN 10.5: repair_after_failure = auto repairs at most this many times, then stops


def _step_title(step: dict, index: int) -> str:
    """A plan step's title. Small models leave it out (Qwen3.5-4B repeated the same call six times after the
    schema error); the step's files are what matter, so the title falls back to its detail."""
    title = str(step.get("title") or "").strip()
    if title:
        return title[:200]
    detail = str(step.get("detail") or "").strip().splitlines()[0] if step.get("detail") else ""
    return (detail[:40] + ("…" if len(detail) > 40 else "")) if detail else tr("第 {0} 步", index)


@dataclass
class Pending:
    kind: str                 # plan | question | step | exec
    id: str
    session_id: str
    method: str               # the notification that asks: plan.proposed / ask.question / step.proposed
    params: dict
    future: asyncio.Future = field(repr=False, default=None)


class Collaboration:
    def __init__(self, conn, session_id: str, policy: PolicyEngine):
        self.conn = conn
        self.session_id = session_id
        self.policy = policy
        self.plan: dict | None = None          # the latest plan (any state)
        self.seen: dict[str, str] = {}          # path -> sha256 of the text the model last read (or that we wrote)
        self.stats = {"plans": 0, "plan_revisions": 0, "questions": 0, "steps": 0, "steps_auto": 0,
                      "scope_asks": 0, "waits": 0, "developer_changes": 0, "design_asks": 0, "asks_refused": 0}
        self.checkpoint = None   # set by the loop: called before every wait, saves the run so a restarted Runtime can resume (A3-3)
        self.current_call: str | None = None   # the model's tool call being handled (plan.propose / ask_developer wait inside it)
        self.in_step: list = []                # (message index, item id, record) of the reply under review
        # after a failed validation (M5, DESIGN 10.5): "needed" until the developer has chosen a repair direction
        # (CP-REPAIR); "failures" counts failed validations since the last pass (auto repair budget)
        self.repair = {"needed": False, "failures": 0}
        # applied changes, and how many there were at the last validation: a plan with tests whose work changed
        # since then gets one reminder to validate before the run ends (M5 step 8, live S-06)
        self.checks = {"changes": 0, "validated_at": 0, "declined": False}

    # ---- recovery (A3-3) ------------------------------------------------------------------------
    def snapshot(self) -> dict:
        return {"plan": self.plan, "seen": self.seen, "stats": self.stats, "repair": self.repair, "checks": self.checks,
                "plan_files": sorted(self.policy.plan_files) if self.policy.plan_files is not None else None}

    def restore(self, data: dict) -> None:
        self.plan = data.get("plan")
        self.seen = dict(data.get("seen") or {})
        self.stats.update(data.get("stats") or {})
        self.repair.update(data.get("repair") or {})
        self.checks.update(data.get("checks") or {})
        if data.get("plan_files") is not None:
            self.policy.confirm_plan(data["plan_files"])

    async def resume(self, pending: Pending):
        """A restarted Runtime: wait for what the session was waiting for (the server has re-registered it and
        re-sent the card), then do what the original call would have done with the developer's decision.
        Returns the tool result (plan / question) or item_id -> outcome (step)."""
        decision = await self._wait(pending.kind, pending.id, pending.method, pending.params, pending=pending)
        if pending.kind == "plan":
            return await self._plan_decided(decision)
        if pending.kind == "question":
            return await self._answered(pending.id, pending.params, decision)
        if pending.kind == "exec":
            if not await self._exec_decided(pending.id, decision):
                return self.exec_declined()
            if (self.conn.store.record("exec", pending.id) or {}).get("tool", "validate.run") != "validate.run":
                # the game the call wanted to act on may be gone with the old Runtime: say so, do not guess
                return {"error": "ENGINE_ERROR", "message": tr("已获得授权，但 GodotForge 在等待时重启了，这个调用没有执行；需要的话重新调用")}
            from types import SimpleNamespace
            from .runtime_tools import validate_run
            rec = self.conn.store.record("exec", pending.id) or {}
            try:
                return await validate_run(self.conn, rec.get("args", {}), SimpleNamespace(collab=self, session_id=self.session_id))
            except ToolError as e:
                return {"error": e.gf_code, "message": e.message}
        step = self.conn.store.step(pending.id)
        plan_step = next((s for s in (self.plan or {}).get("steps", []) if s["index"] == step.get("plan_step")), None)
        return await self._reviewed(step["items"], plan_step, decision)

    # ---- waiting -----------------------------------------------------------------------------
    async def _wait(self, kind: str, id_: str, method: str, params: dict, pending: Pending | None = None):
        waits = self.conn.waits
        if pending is None:
            pending = Pending(kind, id_, self.session_id, method, params, asyncio.get_running_loop().create_future())
            waits[self.session_id] = pending
            self.stats["waits"] += 1
            self.conn.store.set_state(self.session_id, "WAITING_FOR_DEVELOPER")
            if self.checkpoint is not None:
                self.checkpoint(kind, id_)
            await self.conn.notify(method, params)
            await self.conn.event(self.session_id, "session_state", message="waiting")
        else:
            waits[self.session_id] = pending   # resumed: registered and re-sent by the server already
        try:
            return await pending.future
        finally:
            if waits.get(self.session_id) is pending:
                del waits[self.session_id]
            if pending.future.done() and not pending.future.cancelled():
                self.conn.store.set_state(self.session_id, "ACTIVE")
                await self.conn.event(self.session_id, "session_state", message="running")

    def _epoch(self) -> dict:
        return {"new_epoch": int(getattr(self.conn, "epoch", 0) or 0)}

    # ---- CP-PLAN -------------------------------------------------------------------------------
    def _plan_public(self) -> dict:
        p = self.plan
        return {"session_id": self.session_id, "plan_id": p["plan_id"], "summary": p["summary"], "steps": p["steps"],
                "acceptance": p["acceptance"], **({"tests": p["tests"]} if p.get("tests") else {}),
                **({"revision_of": p["revision_of"]} if p.get("revision_of") else {})}

    async def _plan_state(self, state: str, message: str = "") -> None:
        self.plan["state"] = state
        self.conn.store.save_record("plan", self.plan["plan_id"], self.session_id, state, self.plan)
        await self.conn.notify("plan.state", {"session_id": self.session_id, "plan_id": self.plan["plan_id"], "state": state,
                                              "steps": self.plan["steps"], **({"message": message} if message else {})})

    async def propose_plan(self, args: dict) -> dict:
        """The plan.propose tool. A new plan replaces the previous one and needs its own confirmation. Its tests
        (declarative L4 test plans, M5) are shown with it and locked once confirmed: the model has no tool that
        changes them, and changing them means proposing a new plan the developer confirms again."""
        tests = list(args.get("tests") or [])
        ids = [t["test_id"] for t in tests]
        if len(set(ids)) != len(ids):
            return {"error": "INVALID_ARGUMENT", "message": tr("测试的 test_id 不能重复")}
        from ..policy import paths as path_policy
        for t in tests:
            why = path_policy.check(t["scene"])
            if why:
                return {"error": "INVALID_ARGUMENT", "message": tr("测试 {0} 的场景不可用：{1}", t['test_id'], why)}
        previous = self.plan
        self.policy.clear_plan()
        if previous is not None and previous["state"] == "CONFIRMED":
            await self._plan_state("ABANDONED", tr("被新的计划取代"))
        self.plan = {"plan_id": f"plan-{uuid.uuid4().hex[:10]}", "state": "PROPOSED", "summary": args["summary"],
                     "acceptance": list(args["acceptance"]),
                     "steps": [{"index": i, "title": _step_title(s, i), "files": list(s.get("files", [])), "status": "pending",
                                **({"detail": s["detail"]} if s.get("detail") else {})}
                               for i, s in enumerate(args["steps"], 1)]}
        if tests:
            self.plan["tests"] = tests
        if previous is not None:
            self.plan["revision_of"] = previous["plan_id"]
            self.stats["plan_revisions"] += 1
        self.stats["plans"] += 1
        self.conn.store.save_record("plan", self.plan["plan_id"], self.session_id, "PROPOSED", self.plan)
        if self.policy.level == "auto":
            # nobody is asked: the plan is shown as progress and confirmed at once
            await self.conn.notify("plan.proposed", {**self._plan_public(), "auto_confirmed": True})
            return await self._plan_decided({"decision": "confirmed"})
        decision = await self._wait("plan", self.plan["plan_id"], "plan.proposed", self._plan_public())
        return await self._plan_decided(decision)

    async def _plan_decided(self, decision: dict) -> dict:
        out = {**self._epoch(), "plan_id": self.plan["plan_id"], "decision": decision["decision"]}
        if decision["decision"] == "confirmed":
            self.policy.confirm_plan({f for s in self.plan["steps"] for f in s["files"]})
            await self._plan_state("CONFIRMED")
            out["message"] = tr("计划已确认，按步骤执行。") + tr(HIGH_LEVEL_HINT)
            if self.plan.get("tests"):
                out["tests"] = [t["test_id"] for t in self.plan["tests"]]
                out["message"] += (tr("计划中的测试已确认并锁定，不能修改；全部步骤完成后用 validate.run 运行它们（L1~L4）。"))
        elif decision["decision"] == "revision_requested":
            await self._plan_state("REVISION_REQUESTED")
            out["feedback"] = decision.get("feedback", "")
            out["message"] = tr("开发者要求调整计划：按反馈修改后重新调用 plan.propose。确认之前不能做任何修改。")
        else:
            await self._plan_state("REJECTED")
            if decision.get("feedback"):
                out["feedback"] = decision["feedback"]
            out["message"] = tr("开发者拒绝了这个计划。不要做任何修改；简短说明后结束，或按开发者的意见重新提出计划。")
        return out

    def unfinished_steps(self) -> list[int]:
        """Steps of the confirmed plan that no change group has finished yet. A step that lists no files (a check, a
        test, "already done") has nothing to apply: it is never reminded about (found in the M6 live run)."""
        if self.plan is None or self.plan["state"] != "CONFIRMED":
            return []
        return [s["index"] for s in self.plan["steps"] if s["status"] in ("pending", "running") and s.get("files")]

    async def finish(self) -> None:
        """The run ended normally: close the plan."""
        if self.plan is not None and self.plan["state"] == "CONFIRMED":
            left = [s["index"] for s in self.plan["steps"] if s["status"] in ("pending", "running")]
            for s in self.plan["steps"]:
                if s["status"] == "running":
                    s["status"] = "pending"
            await self._plan_state("COMPLETED", tr("第 {0} 步没有执行", tr('、').join(map(str, left))) if left else "")
            self.policy.clear_plan()

    # ---- CP-DECISION / CP-CLARIFY ----------------------------------------------------------------
    def _ask_gate(self, checkpoint: str) -> dict | None:
        """The plan and auto levels (M8): design questions once, together, before the plan; after a confirmed plan
        only CP-REPAIR. A refusal tells the model what to do instead."""
        if self.policy.level not in ("plan", "auto") or checkpoint == "CP-REPAIR":
            return None
        if self.policy.plan_files is not None:
            self.stats["asks_refused"] += 1
            return {"error": "POLICY_DENIED", "message": tr("计划已经确认：不再提设计问题。按计划与推荐做出合理的选择继续，"
                                                         "在总结里说明你做了哪些选择。")}
        if self.stats["design_asks"] >= 1:
            self.stats["asks_refused"] += 1
            return {"error": "POLICY_DENIED", "message": tr("这个任务的设计问题已经集中问过一次了，不再单独提问。"
                                                         "还没定的细节按推荐处理，写进计划（plan.propose）的说明里，开发者确认计划时会看到。")}
        return None

    @staticmethod
    def _options_error(options: list, recommended) -> str | None:
        ids = [o["id"] for o in options]
        if len(set(ids)) != len(ids):
            return tr("选项 id 不能重复")
        if recommended and recommended not in ids:
            return tr("recommended 必须是某个选项的 id")
        return None

    async def ask(self, args: dict) -> dict:
        """The ask_developer tool: one question, or several answered together (M8, feature ask_batch)."""
        batch = args.get("questions")
        if batch and (args.get("question") or args.get("options")):
            return {"error": "INVALID_ARGUMENT", "message": tr("question/options 与 questions 只能用一种")}
        if not batch and not (args.get("question") and args.get("options")):
            return {"error": "INVALID_ARGUMENT", "message": tr("需要 question 与 options（一个问题），或 questions（多个问题一起问）")}
        checkpoint = args.get("checkpoint", "CP-DECISION")
        gate = self._ask_gate(checkpoint)
        if gate is not None:
            return gate
        qid = f"q-{uuid.uuid4().hex[:10]}"
        if batch:
            from .loop import editor_features
            feats = editor_features(self.conn)
            if feats is not None and "ask_batch" not in feats:
                return {"error": "UNSUPPORTED_OPERATION", "message": tr("连接的编辑器不支持一次问多个问题：一次只问一个（question + options）")}
            ids = [q["id"] for q in batch]
            if len(set(ids)) != len(ids):
                return {"error": "INVALID_ARGUMENT", "message": tr("questions 的 id 不能重复")}
            for q in batch:
                why = self._options_error(q["options"], q.get("recommended"))
                if why:
                    return {"error": "INVALID_ARGUMENT", "message": tr("问题 {0}：{1}", q['id'], why)}
            params = {"session_id": self.session_id, "question_id": qid, "checkpoint": checkpoint,
                      "question": tr("{0} 个问题需要你决定", len(batch)), "options": [], "allow_free_text": True,
                      "questions": [{**q, "allow_free_text": bool(q.get("allow_free_text", True))} for q in batch],
                      **({"context_refs": args["context_refs"]} if args.get("context_refs") else {})}
        else:
            why = self._options_error(args["options"], args.get("recommended"))
            if why:
                return {"error": "INVALID_ARGUMENT", "message": why}
            params = {"session_id": self.session_id, "question_id": qid, "checkpoint": checkpoint,
                      "question": args["question"], "options": args["options"], "allow_free_text": bool(args.get("allow_free_text", True)),
                      **({"recommended": args["recommended"]} if args.get("recommended") else {}),
                      **({"context_refs": args["context_refs"]} if args.get("context_refs") else {})}
        if checkpoint != "CP-REPAIR":
            self.stats["design_asks"] += 1
        self.stats["questions"] += 1
        self.conn.store.save_record("question", qid, self.session_id, "ASKED", params)
        answer = await self._wait("question", qid, "ask.question", params)
        return await self._answered(qid, params, answer)

    async def _answered(self, qid: str, params: dict, answer: dict) -> dict:
        self.conn.store.save_record("question", qid, self.session_id, "ANSWERED", {**params, "answer": answer})
        if params.get("checkpoint") == "CP-REPAIR":
            self.repair["needed"] = False      # the developer chose the direction; the repair may go ahead
        await self.conn.notify("ask.state", {"session_id": self.session_id, "question_id": qid, "state": "ANSWERED"})
        out = {**self._epoch(), "question_id": qid, "option_id": answer.get("option_id"), "text": answer.get("text", "")}
        if answer.get("answers") is not None:
            out["answers"] = answer["answers"]
        return out

    # ---- CP-EXEC (M5): running project code needs the developer's authorization, once per session ----
    EXEC_DECLINED = {"error": "DEVELOPER_DECLINED",
                     "message": "开发者没有授权运行项目代码，没有运行验证。不要再次调用 validate.run，除非开发者要求；"
                                "在总结中说明没有做引擎验证。"}

    def exec_declined(self) -> dict:
        return {**self.EXEC_DECLINED, "message": tr(self.EXEC_DECLINED["message"])}

    def exec_precheck(self, args: dict) -> dict | None:
        from ..validation import resolve_tests
        _, unknown = resolve_tests(self.plan, args.get("tests"))
        if unknown:
            return {"error": "INVALID_ARGUMENT",
                    "message": tr("没有已确认的测试：{0}。只能运行开发者确认过的计划中的测试；测试不能临时编写", tr('、').join(unknown))}
        if self.repair["failures"] > 0 and self.checks["changes"] == self.checks["validated_at"]:
            # M10 (live S-03): after a failed validation the model re-ran the same validation three times with nothing
            # changed in between, until the turn limit. Nothing changed means the same result: say so instead.
            return {"error": "INVALID_ARGUMENT",
                    "message": tr("上次验证没有通过，之后没有应用任何修改：再运行一次只会得到同样的结果，没有运行。"
                               "先修改实现再验证；如果你认为是已确认的测试本身写得不对（测试不能修改），"
                               "就停下来向开发者说明是哪条断言、为什么，然后结束。")}
        return None

    PROJECT_GRANT = "project"   # exec_grant record id of the project-wide permission (M8)

    def exec_granted(self) -> bool:
        """This session may run project code: the auto level, the developer's permission for this project, or for
        this session."""
        if self.policy.level == "auto":
            return True
        for key in (self.PROJECT_GRANT, self.session_id):
            g = self.conn.store.record("exec_grant", key)
            if g is not None and g["state"] == "GRANTED":
                return True
        return False

    async def authorize_exec(self, args: dict, tool: str = "validate.run") -> bool:
        """True once the developer has allowed this session (or, M8, this project) to run project code - asked the first
        time only; the auto level does not ask. The grant covers validation and the running game (M6) alike."""
        if self.exec_granted():
            return True
        if tool != "validate.run":
            from .game import exec_summary
            rid = f"exec-{uuid.uuid4().hex[:10]}"
            params = {"session_id": self.session_id, "request_id": rid, "summary": exec_summary(tool, args)[:1000], "tool": tool,
                      **({"project_option": True} if self.policy.level == "plan" else {})}
            self.conn.store.save_record("exec", rid, self.session_id, "ASKED", {**params, "args": args})
            decision = await self._wait("exec", rid, "exec.request", params)
            return await self._exec_decided(rid, decision)
        from ..validation import resolve_tests
        tests, _ = resolve_tests(self.plan, args.get("tests"))
        levels = args.get("levels") or (["L1", "L2", "L3", "L4"] if tests else ["L1", "L2", "L3"])
        rid = f"exec-{uuid.uuid4().hex[:10]}"
        summary = (tr("运行验证 ") + tr("、").join(levels) + tr("：在工程的副本中用无头 Godot 运行项目代码（导入、加载脚本与场景、启动场景")
                   + (tr("、运行已确认的测试") if tests and "L4" in levels else "") + tr("），你的工程不受影响。"))
        if args.get("reason"):
            summary += tr("原因：{0}", str(args['reason'])[:300])
        params = {"session_id": self.session_id, "request_id": rid, "summary": summary[:1000], "levels": levels,
                  **({"project_option": True} if self.policy.level == "plan" else {}),
                  **({"scene": args["scene"]} if args.get("scene") else {}),
                  **({"tests": [t["test_id"] for t in tests][:20]} if tests and "L4" in levels else {})}
        self.conn.store.save_record("exec", rid, self.session_id, "ASKED", {**params, "args": args})
        decision = await self._wait("exec", rid, "exec.request", params)
        return await self._exec_decided(rid, decision)

    def _exec_state(self, rid: str, state: str) -> None:
        rec = self.conn.store.record("exec", rid) or {}
        rec.pop("state", None)
        rec.pop("session_id", None)
        self.conn.store.save_record("exec", rid, self.session_id, state, rec)

    async def _exec_decided(self, rid: str, decision: dict) -> bool:
        allowed = decision.get("decision") in ("allow_session", "allow_project")
        self.checks["declined"] = not allowed
        self._exec_state(rid, "GRANTED" if allowed else "DENIED")
        if allowed:
            self.conn.store.save_record("exec_grant", self.session_id, self.session_id, "GRANTED", {"request_id": rid})
        if decision.get("decision") == "allow_project":
            self.conn.store.save_record("exec_grant", self.PROJECT_GRANT, self.session_id, "GRANTED", {"request_id": rid})
        return allowed

    # ---- after a failed validation (M5, DESIGN 10.5) --------------------------------------------------
    def needs_validation(self) -> bool:
        """The confirmed plan has tests, its work changed since the last validation, and nobody said no to running it."""
        return bool(self.plan and self.plan.get("state") == "CONFIRMED" and self.plan.get("tests")
                    and self.checks["changes"] > self.checks["validated_at"] and not self.checks["declined"])

    def validated(self, report: dict) -> str:
        """Record a validation's outcome; returns what the model is told to do next."""
        self.checks["validated_at"] = self.checks["changes"]
        if report["overall_status"] == "passed":
            self.repair = {"needed": False, "failures": 0}
            if not report["functional_validation"]:
                return tr("L1~L3 通过，但没有运行 L4 断言：总结时必须说明“未做功能验证”，不能说“已验证”。")
            return tr("验证通过。对照验收条件总结。")
        if report["overall_status"] in ("cancelled",):
            return tr("验证被取消了。不要自行重试；说明情况，等开发者的指示。")
        self.repair["failures"] += 1
        level = self.policy.repair_level()
        if level == "never":
            self.repair["needed"] = True
            return tr("验证没有通过。自主度设置为不修复（repair_after_failure = never）：不要修改任何文件，向开发者报告失败的原因后结束。")
        if level == "auto":
            if self.repair["failures"] > MAX_AUTO_REPAIR_ROUNDS:
                return (tr("验证没有通过，自动修复已用完 {0} 轮：停止修改，向开发者报告失败的断言、原因与建议的修复方向，然后结束。", MAX_AUTO_REPAIR_ROUNDS))
            return (tr("验证没有通过。自主度允许自动修复（第 {0} / {1} 轮）：只修改实现，不能修改已确认的测试与验收条件；修复后重新 validate.run。", self.repair['failures'], MAX_AUTO_REPAIR_ROUNDS))
        self.repair["needed"] = True
        return (tr("验证没有通过。先用 ask_developer（checkpoint 为 CP-REPAIR）向开发者说明失败的原因（引用报告中的文件与行号、"
                "未通过的断言）并给出 2–4 个修复方向，等开发者选择后再修改；不能修改已确认的测试与验收条件。修复后重新 validate.run。"))

    def repair_gate(self) -> dict | None:
        """Edits after a failed validation: allowed only once the developer has chosen a direction (ask), within
        the auto-repair budget (auto), never with repair_after_failure = never."""
        if self.repair["failures"] == 0:
            return None
        level = self.policy.repair_level()
        if level == "never":
            return {"error": "POLICY_DENIED", "message": tr("验证失败后不修复（repair_after_failure = never）：不要修改文件，向开发者报告后结束。")}
        if level == "auto":
            if self.repair["failures"] > MAX_AUTO_REPAIR_ROUNDS:
                return {"error": "BUDGET_EXCEEDED", "message": tr("自动修复已达 {0} 轮上限：停止修改，向开发者报告后结束。", MAX_AUTO_REPAIR_ROUNDS)}
            return None
        if self.repair["needed"]:
            return {"error": "POLICY_REQUIRES_APPROVAL", "checkpoint": "CP-REPAIR",
                    "message": tr("验证失败后，修改之前必须先用 ask_developer（checkpoint 为 CP-REPAIR）说明原因与修复方向，由开发者选择。")}
        return None

    # ---- steps -------------------------------------------------------------------------------------
    def _plan_step(self, builder: ChangeGroupBuilder) -> dict | None:
        """The plan step a change group belongs to: the first unfinished step that lists one of its files."""
        if self.plan is None or self.plan["state"] != "CONFIRMED":
            return None
        touched = {t for item in builder.items for t in item.get("targets", [])}
        open_ = [s for s in self.plan["steps"] if s["status"] in ("pending", "running")]
        # 1. an unfinished step that lists these files
        hit = next((s for s in open_ if touched & set(s["files"])), None)
        # 2. a step already done that lists them: the model goes on with it (a step done in two replies). Never
        #    credit the next unfinished step with work on another step's files - that marked a plan complete
        #    while its last step (player.gd) had never been touched (M3 S-03 live run)
        if hit is None:
            hit = next((s for s in reversed(self.plan["steps"]) if touched & set(s["files"])), None)
        # 3. files of no step (asked as CP-SCOPE): the next unfinished step
        return hit if hit is not None else (open_[0] if open_ else None)

    async def review(self, builder: ChangeGroupBuilder) -> dict[str, dict]:
        """One step: the change group goes to the developer (or is applied at once if every item is
        'auto'). Returns item_id -> the tool result the model gets for that call."""
        policy = PolicyEngine.group(builder.decisions)
        plan_step = self._plan_step(builder)
        extra = {"policy": policy}
        if plan_step is not None:
            extra.update(plan_id=self.plan["plan_id"], plan_step=plan_step["index"])
            plan_step["status"] = "running"
            await self._plan_state("CONFIRMED")
        title = plan_step["title"] if plan_step is not None else builder.items[0]["summary"]
        self.stats["steps"] += 1
        self.stats["scope_asks"] += policy.get("checkpoint") == "CP-SCOPE"
        service = StepService(self.conn)
        step, params = await builder.finalize(title, extra, in_run=True, notify=False)
        if policy["level"] == "auto" and step.get("track") != "batch":
            # a batch transaction always waits for the developer's approval, whatever the autonomy level (M4)
            self.stats["steps_auto"] += 1
            await self.conn.notify(step["ask_method"], params)
            result = await service.apply(self.session_id, step["step_id"], [])
        else:
            self.stats["batch_steps"] = self.stats.get("batch_steps", 0) + (step.get("track") == "batch")
            result = await self._wait("step", step["step_id"], step["ask_method"], params)
        return await self._reviewed(builder.items, plan_step, result)

    async def _reviewed(self, items: list[dict], plan_step: dict | None, result: dict) -> dict[str, dict]:
        state = result["state"]
        if state == "APPLIED":
            self.checks["changes"] += 1
            # only files this step actually changed: refreshing others could hide the developer's edits
            applied = {i["item_id"] for i in result.get("items", []) if i.get("status") == "applied"}
            await self.refresh({t for i in items if i["item_id"] in applied for t in i.get("targets", [])})
        if plan_step is not None:
            plan_step["status"] = {"APPLIED": "done", "SKIPPED": "skipped", "TAKEN_OVER": "skipped"}.get(state, "pending")
            await self._plan_state("CONFIRMED")
        return {i["item_id"]: self._outcome(i, result) for i in result.get("items", [])}

    @staticmethod
    def _outcome(item: dict, result: dict) -> dict:
        state, status = result["state"], item.get("status")
        base = {"item_id": item["item_id"], "summary": item.get("summary", "")}
        if state == "APPLIED":
            if status == "applied":
                out = {**base, "applied": True}
                if item.get("mismatch"):
                    out["message"] = tr("已应用，但实际修改与提案不一致，请重新读取确认")
                check = verify.describe(result.get("verification"))
                if check:
                    out["verification"] = check
                return out
            return {**base, "error": "DEVELOPER_DECLINED", "message": tr("开发者应用了这一步，但去掉了这一项。不要重复提出，除非开发者要求。")}
        if state == "REJECTED":
            return {**base, "error": "DEVELOPER_DECLINED",
                    "message": tr("开发者拒绝了这一步的修改，没有应用。") + (tr("原因：{0}", result['reason']) if result.get("reason") else
                                                                 tr("不要原样重试；需要时用 ask_developer 问清楚。"))}
        if state == "SKIPPED":
            return {**base, "skipped": True, "message": tr("开发者跳过了这一步，没有应用。继续下一步，不要重试这一步。")}
        if state == "TAKEN_OVER":
            return {**base, "taken_over": True, "message": tr("开发者要自己完成这一步，没有应用。不要再修改这些文件；继续之前重新读取相关文件。")}
        code = "EDITOR_STATE_CHANGED" if state == "CONFLICTED" else "ENGINE_ERROR"
        return {**base, "error": code, "message": (result.get("message") or item.get("message") or tr("修改没有应用")) +
                tr("。项目没有变化；重新读取后再提出。")}

    # ---- the developer's own changes between steps (S-04, DESIGN 4.5) -----------------------------
    MAX_TRACKED = 30

    def saw(self, path: str, sha256: str) -> None:
        """The model read this text (script.read)."""
        if path in self.seen or len(self.seen) < self.MAX_TRACKED:
            self.seen[path] = sha256

    async def _sha(self, path: str) -> str | None:
        try:
            r = await self.conn.invoke("script.read", {"path": path, "from_line": 1, "to_line": 1}, base_epoch=None)
            return r["sha256"]
        except ToolError as e:
            if e.gf_code == "INVALID_ARGUMENT" and "not found" in e.message:
                return None
            raise

    async def refresh(self, paths) -> None:
        """After a step was applied: our own change is not the developer's."""
        for p in paths:
            if p in self.seen:
                self.seen[p] = await self._sha(p) or ""

    async def changed_by_developer(self) -> list[str]:
        """Files read in this run that changed since: compared before every model call. The model is told
        to re-read them (and re-plan if needed); proposals are always built from the current text and
        script edits carry the hash they were based on, so nothing the developer wrote is overwritten."""
        changed = []
        for path, known in list(self.seen.items()):
            now = await self._sha(path)
            if now != known:
                changed.append(path if now is not None else tr("{0}（已删除）", path))
                if now is None:
                    del self.seen[path]
                else:
                    self.seen[path] = now
        if changed:
            self.stats["developer_changes"] += 1
            await self.conn.event(self.session_id, "step_state",
                                  message=tr("检测到你修改了 ") + tr("、").join(changed) + tr("，已告诉 AI 重新读取，必要时重新规划"))
        return changed

    # ---- cancellation ------------------------------------------------------------------------------
    async def cancel(self) -> None:
        """The session was cancelled: close whatever card is open."""
        pending = self.conn.waits.pop(self.session_id, None)
        if pending is not None:
            if pending.kind == "question":
                await self.conn.notify("ask.state", {"session_id": self.session_id, "question_id": pending.id, "state": "CANCELLED"})
            elif pending.kind == "exec":
                rec = self.conn.store.record("exec", pending.id)
                if rec is not None and rec["state"] == "ASKED":
                    self._exec_state(pending.id, "CANCELLED")
            elif pending.kind == "step":
                step = self.conn.store.step(pending.id)
                if step is not None and step["state"] == "PROPOSED":
                    step["state"] = "REJECTED"
                    self.conn.store.save_step(step)
                    await self.conn.notify("step.state", {"session_id": self.session_id, "step_id": pending.id, "state": "REJECTED",
                                                          "message": tr("任务已取消")})
        if self.plan is not None and self.plan["state"] in ("PROPOSED", "CONFIRMED"):
            await self._plan_state("ABANDONED", tr("任务已取消"))
        self.policy.clear_plan()
