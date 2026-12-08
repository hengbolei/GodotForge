"""PolicyEngine v1 (ROADMAP A3-2, AGENT.md 4.1): every model tool call is judged here, outside the model.

Pipeline - the first stage that objects decides:
  1 schema       arguments invalid                              -> deny  INVALID_ARGUMENT
  2 mode         tool not offered in this mode                  -> deny  POLICY_DENIED
  3 permission   the mode lacks the tool's permission           -> deny  POLICY_DENIED
  4 path         target outside the project / protected folder  -> deny  PATH_OUTSIDE_PROJECT
  5 plan         execute mode, a change without a confirmed plan-> deny  POLICY_REQUIRES_APPROVAL (CP-PLAN, hard)
                 a change outside the confirmed plan            -> ask   CP-SCOPE (hard)
  6 execution    running project code without authorization     -> ask   CP-EXEC   (no such tool before M5)
  7 autonomy     level of the operation's kind: never           -> deny  POLICY_DENIED
                                                ask             -> ask   (CP-IMPACT for high-impact kinds)
                                                auto            -> allow
  8 budget       session budget used up                         -> deny  BUDGET_EXCEEDED
"ask" means: show it to the developer and wait; only a control-plane message from the UI lets it
proceed. The engine itself never executes anything and has no way to turn an ask into an allow.

Hard rules are code, not configuration: CP-PLAN and CP-SCOPE (stage 5) apply whatever the autonomy
levels say, and suggest mode asks for every change even when its kind is set to auto.

Execute permission levels (M8, task.start level; None = the behaviour before M8):
  manual  no plan needed; every change asks (the developer reviews each change group)
  plan    a confirmed plan first (CP-PLAN), changes outside it ask (CP-SCOPE); changes inside it are applied
  auto    no plan needed, nothing asks
In every level a "never" still refuses, and high-impact kinds (project.godot, autoloads) follow their autonomy
level (ask by default). Running project code and repairs after a failed validation: agent/collab.py.
(CP-EGRESS is checked before the provider is called, in the server - A1-4.)"""

from __future__ import annotations

from dataclasses import dataclass

from ..i18n import tr
from .. import schemas
from . import paths
from .config import DEFAULTS, KEYS, LEVELS

ALLOW, ASK, DENY = "allow", "ask", "deny"

# permission each risk class needs, and the permissions each mode has
PERMISSION = {"read_project": "read", "edit_script": "edit", "create_file": "edit", "scene_edit": "edit",
              "modify_project_godot": "edit", "autoload_change": "edit", "delete": "edit",
              "plan": "collaborate", "ask": "collaborate", "run_game": "execute"}
MODE_PERMISSIONS = {"ask": {"read"}, "suggest": {"read", "edit"}, "execute": {"read", "edit", "collaborate", "execute"}}
CHANGE = {"edit_script", "create_file", "scene_edit", "modify_project_godot", "autoload_change", "delete"}
HIGH_IMPACT = {"modify_project_godot", "autoload_change", "delete"}
PROJECT_GODOT = "res://project.godot"
_PATH_ARGS = ("path", "scene_path", "script_path", "resource_path", "references", "path_prefix", "scene")   # scene: validate.run, game.run


@dataclass(frozen=True)
class Decision:
    outcome: str                      # allow | ask | deny
    code: str | None = None           # error code for deny
    checkpoint: str | None = None     # CP-PLAN / CP-SCOPE / CP-IMPACT
    reason: str = ""
    kind: str | None = None           # the autonomy key that applied
    stage: str = ""

    @property
    def allowed(self) -> bool:
        return self.outcome == ALLOW

    def error(self) -> dict:
        """What the model is told for a deny."""
        out = {"error": self.code or "POLICY_DENIED", "message": self.reason}
        if self.checkpoint:
            out["checkpoint"] = self.checkpoint
        return out


def targets(tool: str, args: dict, active_scene: str | None) -> list[str]:
    """Files a change tool would create or modify (what a plan has to list)."""
    spec = schemas.registry()["tools"].get(tool, {})
    risk = spec.get("risk_class")
    if risk in ("edit_script", "create_file"):
        return [args.get("path", "")]
    if risk == "scene_edit":
        return [args.get("scene_path") or active_scene or ""]
    if risk in ("modify_project_godot", "autoload_change"):
        return [PROJECT_GODOT]
    if risk == "delete":
        return [args.get("path", "")]
    return []


class PolicyEngine:
    def __init__(self, mode: str, levels: dict[str, str] | None = None, *, enforce_plan: bool = True,
                 level: str | None = None):
        self.mode = mode
        assert level in (None, "manual", "plan", "auto")
        self.level = level if mode == "execute" else None   # execute permission level (M8)
        self.levels = {k: (levels or {}).get(k, DEFAULTS[k]) for k in KEYS}
        assert all(v in LEVELS for v in self.levels.values())
        self.enforce_plan = enforce_plan     # False only for the pre-M3 execute path of the M0 evaluation
        self.plan_files: set[str] | None = None   # files of the CONFIRMED plan; None = no confirmed plan
        self.current_script: str | None = None
        self.active_scene: str | None = None
        self.budget_exceeded = False
        self.project_root: str | None = None   # set by the gateway: real-path checks (links) need the folder
        self._tools = schemas.model_tools(mode)

    # ---- session state the loop keeps up to date ----------------------------------------
    def confirm_plan(self, files) -> None:
        self.plan_files = {f for f in files if f}

    def clear_plan(self) -> None:
        self.plan_files = None

    # ---- the pipeline ----------------------------------------------------------------------
    def evaluate(self, tool: str, args) -> Decision:
        registry = schemas.registry()["tools"]
        spec = registry.get(tool)
        # a tool that does not exist, is not for models (debug.*) or is not implemented: the same answer
        if spec is None or not spec.get("model_visible") or not spec.get("available", True):
            return Decision(DENY, "INVALID_ARGUMENT", reason=f"unknown tool {tool}", stage="schema")
        # 2 mode (before the schema, so a tool of another mode is not explained argument by argument)
        if tool not in self._tools:
            return Decision(DENY, "POLICY_DENIED", reason=tr("{0} 在 {1} 模式下不可用", tool, self.mode), stage="mode")
        # 1 schema
        errors = schemas.tool_args_errors(tool, args)
        if errors:
            return Decision(DENY, "INVALID_ARGUMENT", reason=tr("参数不符合 Schema：") + "; ".join(errors[:5]), stage="schema")
        risk = spec["risk_class"]
        # 3 permission
        need = PERMISSION.get(risk)
        if need is None or need not in MODE_PERMISSIONS.get(self.mode, set()):
            return Decision(DENY, "POLICY_DENIED", reason=tr("{0} 模式没有执行 {1} 的权限", self.mode, tool), stage="permission")
        # 4 path (DESIGN 11.2, policy/paths.py): every path argument is read access; the files a change
        # would create or modify (including the active scene when scene_path is left out) need write access
        for key in _PATH_ARGS:
            p = args.get(key)
            if isinstance(p, str) and p:
                why = paths.resolve(self.project_root, p, folder=key == "path_prefix")
                if why:
                    return Decision(DENY, "PATH_OUTSIDE_PROJECT", reason=tr("路径不允许：{0}（{1}）", p, why), stage="path")
        if risk in CHANGE:
            for p in targets(tool, args, self.active_scene):
                why = paths.resolve(self.project_root, p, write=True) if p else None
                if why:
                    return Decision(DENY, "PATH_OUTSIDE_PROJECT", reason=tr("不能修改 {0}：{1}", p, why), stage="path")
        # 6 execution (M5): running project code (validation in a headless Godot) - never: refused; otherwise it
        # asks CP-EXEC. A session-level grant from the developer (exec.grant) is applied by the caller, not here.
        if risk == "run_game":
            if self.levels["run_game"] == "never":
                return Decision(DENY, "POLICY_DENIED", reason=tr("策略禁止运行项目代码（run_game = never）"), kind="run_game", stage="exec")
            return self._budget(Decision(ASK, None, "CP-EXEC", tr("运行项目代码需要开发者授权"), "run_game", "exec"))
        if risk not in CHANGE:
            if need == "read" and self.levels["read_project"] == "never":
                return Decision(DENY, "POLICY_DENIED", reason=tr("策略禁止读取工程内容"), kind="read_project", stage="autonomy")
            return self._budget(Decision(ALLOW, kind="read_project" if need == "read" else None, stage="autonomy"))
        kind = self._kind(risk, args)
        level = self.levels[kind]
        # 7a "never" wins over everything that could only ask
        if level == "never":
            return Decision(DENY, "POLICY_DENIED", reason=tr("策略禁止这类操作（{0} = never）", kind), kind=kind, stage="autonomy")
        # 5 plan (hard rules; in the plan level and before M8)
        if self.mode == "execute" and self.enforce_plan and self.level in (None, "plan"):
            if self.plan_files is None:
                return Decision(DENY, "POLICY_REQUIRES_APPROVAL", "CP-PLAN",
                                tr("执行模式下修改之前必须先用 plan.propose 提出计划，并等开发者确认"), kind, "plan")
            outside = [t for t in targets(tool, args, self.active_scene) if t not in self.plan_files]
            if outside:
                return self._budget(Decision(ASK, None, "CP-SCOPE", tr("{0} 不在已确认的计划内", outside[0]), kind, "plan"))
        # 7b execute levels (M8): high-impact kinds keep their autonomy level; the rest follows the level
        if self.level is not None and risk not in HIGH_IMPACT:
            if self.level == "manual":
                return self._budget(Decision(ASK, None, None, "", kind, "level"))
            return self._budget(Decision(ALLOW, kind=kind, stage="level"))
        # 7b autonomy; suggest mode always asks (hard)
        if level == "ask" or self.mode == "suggest":
            cp = "CP-IMPACT" if risk in HIGH_IMPACT else None
            return self._budget(Decision(ASK, None, cp, tr("高影响操作，需要开发者确认") if cp else "", kind, "autonomy"))
        return self._budget(Decision(ALLOW, kind=kind, stage="autonomy"))

    def repair_level(self) -> str:
        """What happens after a failed validation: the auto level repairs by itself (bounded, agent/collab.py)
        unless repairs are forbidden; otherwise the autonomy setting (ask by default)."""
        configured = self.levels.get("repair_after_failure", "ask")
        if self.level == "auto" and configured != "never":
            return "auto"
        return configured

    def _budget(self, d: Decision) -> Decision:
        if self.budget_exceeded:
            return Decision(DENY, "BUDGET_EXCEEDED", reason=tr("本次任务的预算已用完"), kind=d.kind, stage="budget")
        return d

    def _kind(self, risk: str, args: dict) -> str:
        if risk == "edit_script":
            return "edit_current_script" if args.get("path") and args.get("path") == self.current_script else "edit_other_script"
        return risk

    # ---- a change group (one step) -----------------------------------------------------------
    @staticmethod
    def group(decisions: list[Decision]) -> dict:
        """The policy shown with step.proposed: ask if any item asks; CP-SCOPE outranks CP-IMPACT."""
        asks = [d for d in decisions if d.outcome == ASK]
        if not asks:
            return {"level": "auto"}
        out = {"level": "ask"}
        for cp in ("CP-SCOPE", "CP-IMPACT"):
            hit = next((d for d in asks if d.checkpoint == cp), None)
            if hit is not None:
                out["checkpoint"] = cp
                if hit.reason:
                    out["reason"] = hit.reason[:500]
                break
        return out
