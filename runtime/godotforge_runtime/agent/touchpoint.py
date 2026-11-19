"""Tasks started from touchpoints outside the Dock (M7, A7-1; PROTOCOL 5.9).

A touchpoint task is an ordinary task: the same policy, autonomy, grants, egress, budget, review and Undo. Two
things are added here:
- the mode must fit the action - explain is read-only (ask); fix and change propose changes (suggest, or
  execute when the developer's Dock is already in execute mode). The editor picks the mode; the Runtime checks
  it, so a touchpoint can never start an explanation that edits, or an edit without review;
- the target (nodes, files, the selected code, a property, an error) is written into the question, ahead of the
  editor context, so the model does not have to guess what the developer pointed at. It is never cut to fit the
  context budget: the schema bounds it (20 paths, 4000 characters of code, 2000 of note)."""

from __future__ import annotations

ACTION_MODES = {"explain": ("ask",), "fix": ("suggest", "execute"), "change": ("suggest", "execute")}
WHERE = {"scene_tree": "场景树", "filesystem": "文件系统面板", "script_code": "代码编辑器",
         "inspector_property": "Inspector", "error": "报错", "shortcut": "快捷键"}
WORD = {"explain": "解释", "fix": "修复", "change": "改这个"}
ASK = {
    "explain": "请解释这个目标：它是什么、做什么、为什么这样写或这样设置，以及需要注意的地方。只读，不提出修改。",
    "fix": "请找出这个目标的问题并提出修复：先读取需要的内容，再提出修改（开发者审查后才应用）。没有发现问题时如实说明，不要为了修改而修改。",
    "change": "请按开发者的要求修改这个目标（开发者审查后才应用）。",
}


def mode_error(touchpoint: dict | None, mode: str) -> str | None:
    """Why this mode does not fit the touchpoint's action, or None."""
    if not touchpoint:
        return None
    allowed = ACTION_MODES.get(str(touchpoint.get("action")), ())
    if mode in allowed:
        return None
    return f"触点动作 {touchpoint.get('action')} 只能用 {' / '.join(allowed)} 模式，收到的是 {mode}"


def _code(text: str, first: int) -> str:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    return "\n".join(f"{first + i}\t{line}" for i, line in enumerate(lines))


def target_lines(tp: dict) -> list[str]:
    kind = tp.get("kind")
    if kind == "scene_tree":
        return [f"- 场景 {tp['scene']} 中的节点：{'、'.join(tp['nodes'])}"]
    if kind == "filesystem":
        return [f"- 文件：{'、'.join(tp['paths'])}"]
    if kind == "script_code":
        span = f"第 {tp['from_line']} 行" if tp["from_line"] == tp["to_line"] else f"第 {tp['from_line']}–{tp['to_line']} 行"
        return [f"- 脚本 {tp['path']} {span}（按编辑器中的样子，可能尚未保存；行号与 script.read 一致）：",
                "```gdscript", _code(tp["text"], int(tp["from_line"])), "```"]
    if kind == "inspector_property":
        owner = f"资源 {tp['resource']}" if tp.get("resource") else f"场景 {tp.get('scene')} 中的节点 {tp.get('node')}"
        return [f"- {owner} 的属性 {tp['property']}，当前值 {tp['value']}"]
    if kind == "error":
        e = tp["error"]
        out = [f"- 报错（{e['kind']}）：{e['message']}", f"  位置：{e['file']}:{e['line']}（{e['function']}）"]
        for f in (e.get("script_backtrace") or [])[:8]:
            out.append(f"  调用栈：{f['file']}:{f['line']}（{f['function']}）")
        return out
    return ["- 没有单独的目标：以编辑器上下文中的当前脚本与选区、选中的节点为准"]


def describe(tp: dict | None) -> str:
    """The touchpoint as the first part of the question, or "" when the task did not come from one."""
    if not tp:
        return ""
    action = str(tp.get("action"))
    how = "用快捷键" if tp.get("kind") == "shortcut" else f"在{WHERE.get(tp.get('kind'), '编辑器')}中右键"
    lines = [f"[触点] 开发者{how}选择了“{WORD.get(action, action)}”，目标：", *target_lines(tp), ASK.get(action, "")]
    if tp.get("note"):
        lines.append(f"开发者的话：{tp['note']}")
    return "\n".join(l for l in lines if l)
