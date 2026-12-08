@tool
extends PanelContainer
## Plan card in the Dock (M3, ROADMAP G3-1): plan.propose -> plan.proposed (CP-PLAN).
## Shows the summary, the steps with the files each one may change, and the acceptance criteria.
## While proposed: 确认 / 要求调整 (with what to change) / 拒绝. Once confirmed it stays as the progress
## view (plan.state: each step pending / running / done / skipped). Only renders and emits signals.

const UI := preload("res://addons/godotforge/ui.gd")

signal confirm_requested(plan_id: String)
signal revise_requested(plan_id: String, feedback: String)
signal reject_requested(plan_id: String)

const STATE_TEXT := {"PROPOSED": "待确认", "CONFIRMED": "执行中", "REVISION_REQUESTED": "已要求调整", "REJECTED": "已拒绝",
	"COMPLETED": "已完成", "ABANDONED": "已放弃"}
const STATE_KIND := {"PROPOSED": "wait", "CONFIRMED": "run", "REVISION_REQUESTED": "run", "REJECTED": "off",
	"COMPLETED": "ok", "ABANDONED": "off"}
const STEP_MARK := {"pending": "○", "running": "▶", "done": "✔", "skipped": "↷", "failed": "✖"}

var plan: Dictionary = {}       # plan.proposed params + "state"
var _busy := false
var _revising := false
var _feedback: TextEdit
var _buttons: Dictionary = {}


func _init() -> void:
	visible = false


## Idempotent: the Runtime re-sends the plan that is still waiting after a reconnect.
func show_plan(params: Dictionary) -> void:
	if str(params.get("plan_id", "")) == plan_id() and state() == "PROPOSED":
		return
	plan = params.duplicate(true)
	plan["state"] = "PROPOSED"
	_busy = false
	_revising = false
	visible = true
	_render()


func update_plan(params: Dictionary) -> void:
	if str(params.get("plan_id", "")) != plan_id():
		return
	plan["state"] = str(params.get("state", state()))
	if params.has("steps"):
		plan["steps"] = params["steps"]
	if params.has("message"):
		plan["message"] = str(params["message"])
	_busy = false
	_render()


func set_busy(busy: bool) -> void:
	_busy = busy
	_render()


func state() -> String:
	return str(plan.get("state", ""))


func plan_id() -> String:
	return str(plan.get("plan_id", ""))


func step_statuses() -> Array:
	return plan.get("steps", []).map(func(s): return str(s.get("status", "")))


# ---- test helpers -------------------------------------------------------------------------
func press(action: String) -> bool:
	var b: Button = _buttons.get(action)
	if b == null or b.disabled:
		return false
	b.pressed.emit()
	return true


func type_feedback(text: String) -> void:
	if _feedback != null:
		_feedback.text = text


func text() -> String:
	var parts: PackedStringArray = []
	for n in find_children("*", "Label", true, false):
		parts.append((n as Label).text)
	return "\n".join(parts)


# ---- rendering ----------------------------------------------------------------------------
func _label(t: String, color = null) -> Label:
	var l := Label.new()
	l.text = t
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size = Vector2(80, 0)
	if color != null:
		l.add_theme_color_override("font_color", color)
	return l


## One line for the chat history once the card has moved on.
func summary() -> String:
	if plan.is_empty():
		return ""
	return UI.t("📋 计划（%s）：%s") % [UI.t(str(STATE_TEXT.get(state(), state()))), str(plan.get("summary", ""))]


func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_buttons.clear()
	_feedback = null
	if plan.is_empty():
		return
	var proposed := state() == "PROPOSED"
	UI.card_style(self, proposed and not _busy)
	var box := VBoxContainer.new()
	add_child(box)
	if proposed:
		box.add_child(UI.needs_you(UI.t("确认计划") + (UI.t("（调整后的版本）") if plan.has("revision_of") else "")))
	else:
		box.add_child(UI.status_head(UI.t("计划 · ") + UI.t(str(STATE_TEXT.get(state(), state()))), STATE_KIND.get(state(), "off"),
			str(plan.get("summary", ""))))
	if proposed:
		box.add_child(_label(str(plan.get("summary", ""))))
	# the steps: titles only; files, acceptance and tests folded away
	for s in plan.get("steps", []):
		var status := str(s.get("status", "pending"))
		var line := "%s %d. %s" % [STEP_MARK.get(status, "○"), int(s.get("index", 0)), str(s.get("title", ""))]
		box.add_child(_label(line, UI.OK if status == "done" else (UI.WARN if status == "running" else null)))
	if not proposed:   # once decided, the card is a compact progress view: no files, the tests as a count
		var locked: int = plan.get("tests", []).size()
		if locked > 0:
			box.add_child(_label(UI.t("🔒 %d 个功能测试已锁定") % locked, UI.DIM))
		if str(plan.get("message", "")) != "":
			box.add_child(_label(str(plan["message"]), UI.DIM))
		return
	var more := VBoxContainer.new()
	for s in plan.get("steps", []):
		var files: Array = s.get("files", [])
		var detail := str(s.get("detail", ""))
		more.add_child(_label("%d. %s%s" % [int(s.get("index", 0)), (detail + "\n   ") if detail != "" else "",
			UI.t("文件：") + (UI.t("、").join(files) if not files.is_empty() else UI.t("（不修改文件）"))], UI.DIM))
	var acc: Array = plan.get("acceptance", [])
	if not acc.is_empty():
		more.add_child(_label(UI.t("验收：") + "\n" + "\n".join(acc.map(func(a): return "  · " + str(a))), UI.DIM))
	var tests: Array = plan.get("tests", [])
	if not tests.is_empty():
		more.add_child(_label((UI.t("功能测试（确认计划后锁定，AI 不能修改；验证时在工程副本中运行）：") if proposed else UI.t("🔒 已锁定的功能测试：")),
			UI.DIM))
		for te in tests:
			more.add_child(_label(describe_test(te), UI.DIM))
	if proposed:
		more.add_child(_label(UI.t("确认后只会修改上面列出的文件；计划外的文件与 project.godot 仍会先问你。"), UI.DIM))
	box.add_child(UI.details(more, UI.t("文件、验收与测试")))
	if str(plan.get("message", "")) != "":
		box.add_child(_label(str(plan["message"]), UI.DIM))

	if not proposed:
		return
	if _revising:
		_feedback = TextEdit.new()
		_feedback.placeholder_text = UI.t("要怎么调整？例如：先不要改 HUD；冲刺要有冷却")
		_feedback.custom_minimum_size = Vector2(0, 60)
		_feedback.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
		box.add_child(_feedback)
		_button(null, "send_revision", UI.t("发送调整意见"), func():
			var t := _feedback.text.strip_edges()
			if t.is_empty():
				return
			_busy = true
			_render()
			revise_requested.emit(plan_id(), t))
		_button(null, "cancel_revision", UI.t("返回"), func():
			_revising = false
			_render())
		box.add_child(UI.options([_buttons["send_revision"], _buttons["cancel_revision"]]))
	else:
		_button(null, "confirm", UI.t("确认计划"), func():
			_busy = true
			_render()
			confirm_requested.emit(plan_id()))
		_button(null, "revise", UI.t("要求调整"), func():
			_revising = true
			_render())
		_button(null, "reject", UI.t("拒绝"), func():
			_busy = true
			_render()
			reject_requested.emit(plan_id()))
		box.add_child(UI.options([_buttons["confirm"], _buttons["revise"], _buttons["reject"]]))


## A declarative test in the developer's words: what is pressed, for how long, and what must hold.
static func describe_test(t: Dictionary) -> String:
	var fps := int(t.get("physics_fps", 60))
	var lines: PackedStringArray = [UI.t("  ▸ %s（%s）") % [str(t.get("title", "")), str(t.get("scene", ""))]]
	for s in t.get("steps", []):
		match str(s.get("do", "")):
			"wait":
				lines.append(UI.t("      等 %d 帧") % int(s.get("frames", 0)))
			"press":
				lines.append(UI.t("      按住 %s %d 帧（%.2f 秒）") % ["+".join(PackedStringArray(s.get("keys", []))), int(s.get("frames", 0)),
					float(s.get("frames", 0)) / fps])
			"record":
				lines.append(UI.t("      记下 %s") % _ref(s))
			"assert":
				var e = s.get("expect")
				var expect := ""
				if e is Dictionary:
					expect = "%s × %s" % [_ref(e.get("from", {})), str(e.get("times", 1))]
				elif str(s.get("op", "")) != "exists":
					expect = str(e)
				var op := {"eq": "=", "ne": "≠", "lt": "<", "le": "≤", "gt": ">", "ge": "≥", "approx": "≈", "exists": UI.t("存在")}.get(str(s.get("op", "")), "?")
				var tol := ""
				if str(s.get("op", "")) == "approx" and s.has("tolerance"):
					tol = UI.t("（误差 %s%s）") % [str(float(s["tolerance"]) * 100.0) + "%" if s.get("relative", false) else str(s["tolerance"]), ""]
				var what := _ref(s) + (UI.t("的变化（相对 %s）") % str(s["minus"]) if s.has("minus") else "")
				lines.append(UI.t("      检查「%s」：%s %s %s%s") % [str(s.get("label", "")), what, op, expect, tol])
	return "\n".join(lines)


static func _ref(r: Dictionary) -> String:
	var node := str(r.get("node", "."))
	return ("" if node in ["", "."] else node + ".") + str(r.get("property", "")) + ("." + str(r["component"]) if r.has("component") else "")


func _button(row, action: String, text: String, on_press: Callable) -> void:
	var b := Button.new()
	b.text = text
	b.disabled = _busy
	b.pressed.connect(on_press)
	_buttons[action] = b
	if row != null:
		row.add_child(b)
