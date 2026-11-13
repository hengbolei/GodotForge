@tool
extends PanelContainer
## Change-group card in the Dock (M2, ROADMAP G2-4).
## Shows what the AI proposes, item by item. While proposed: untick items, then 应用 / 拒绝 / 我自己改.
## Once applied: 撤销这组修改 (scene and script parts together; the Runtime skips anything changed since).
## "查看" opens an item's diff in the bottom panel. The card only renders and emits signals.

signal apply_requested(step_id: String, exclude: Array)
signal reject_requested(step_id: String)
signal takeover_requested(step_id: String)
signal undo_requested(step_id: String)
signal skip_requested(step_id: String)
signal diff_requested(item: Dictionary)

const STATE_TEXT := {"PROPOSED": "待审查", "APPLIED": "已应用", "REJECTED": "已拒绝", "TAKEN_OVER": "你自己修改",
	"UNDONE": "已撤销", "PARTIALLY_UNDONE": "部分撤销", "FAILED": "应用失败，项目没有变化",
	"CONFLICTED": "内容已变化，未应用", "SKIPPED": "已跳过"}
const STATUS_TEXT := {"proposed": "", "applied": "已应用", "excluded": "已去掉", "failed": "失败",
	"undone": "已撤销", "skipped": "未撤销"}

var step: Dictionary = {}        # step.proposed params, then updated from step.state / step.* results
var _checks: Dictionary = {}     # item_id -> CheckBox
var _buttons: Dictionary = {}    # action -> Button
var _busy := false


func _init() -> void:
	visible = false


## Returns false when this is the same group re-sent after a reconnect (nothing changes then).
func show_step(params: Dictionary) -> bool:
	if str(params.get("step_id", "")) == str(step.get("step_id", "")) and state() == "PROPOSED":
		return false
	step = params.duplicate(true)
	step["state"] = "PROPOSED"
	_busy = false
	visible = true
	_render()
	return true


func update_step(result: Dictionary) -> void:
	if result.get("step_id", "") != step.get("step_id", ""):
		return
	step["state"] = str(result.get("state", step.get("state", "")))
	step["message"] = str(result.get("message", ""))
	if result.has("verification"):
		step["verification"] = result["verification"]
	elif step["state"] != "APPLIED":
		step.erase("verification")
	for updated in result.get("items", []):
		for i in step["items"].size():
			if step["items"][i]["item_id"] == updated["item_id"]:
				step["items"][i] = updated
	_busy = false
	_render()


func set_busy(busy: bool) -> void:
	_busy = busy
	_render()


func state() -> String:
	return str(step.get("state", ""))


func item(item_id: String) -> Dictionary:
	for it in step.get("items", []):
		if it["item_id"] == item_id:
			return it
	return {}


## Execute mode: why the developer is asked beyond the usual review, or that it was applied automatically.
func policy_text() -> String:
	var p: Dictionary = step.get("policy", {})
	if p.is_empty():
		return ""
	match str(p.get("checkpoint", "")):
		"CP-SCOPE":
			return "⚠ 超出已确认的计划：%s" % str(p.get("reason", ""))
		"CP-IMPACT":
			return "⚠ 高影响操作（修改 project.godot 等），需要你确认"
	if str(p.get("level", "")) == "auto":
		return "按你的自主度设置自动应用（在计划内）；可以撤销"
	return ""


## A2-3: what the GDScript language server said about the scripts after applying ("" if not checked).
func verification_text() -> String:
	var v = step.get("verification")
	if not (v is Dictionary):
		return ""
	if not v.get("available", false):
		return "未能验证脚本：%s" % str(v.get("message", "语言服务不可用"))
	var lines: PackedStringArray = []
	for s in v.get("scripts", []):
		var before := "新文件" if s.get("errors_before") == null else "应用前 %d 个错误" % int(s["errors_before"])
		var line := "%s：%s，应用后 %d 个错误" % [str(s["path"]), before, int(s["errors_after"])]
		var diags: Array = s.get("diagnostics", [])
		if not diags.is_empty():
			line += "（第 %d 行：%s）" % [int(diags[0]["line"]), str(diags[0]["message"])]
		lines.append(line)
	return ("验证：" + "\n".join(lines)) if not lines.is_empty() else ""


func verification_ok() -> bool:
	var v = step.get("verification")
	if not (v is Dictionary) or not v.get("available", false):
		return false
	for s in v.get("scripts", []):
		if int(s["errors_after"]) > 0:
			return false
	return true


# ---- test helpers (the same paths a click takes) ------------------------------------------
func set_included(item_id: String, on: bool) -> void:
	if _checks.has(item_id):
		_checks[item_id].button_pressed = on


func press(action: String) -> bool:
	var b: Button = _buttons.get(action)
	if b == null or b.disabled:
		return false
	b.pressed.emit()
	return true


func open_diff(item_id: String) -> void:
	diff_requested.emit(item(item_id))


# ---- rendering -------------------------------------------------------------------------------
func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_checks.clear()
	_buttons.clear()
	if step.is_empty():
		return
	var proposed := state() == "PROPOSED"
	var box := VBoxContainer.new()
	add_child(box)

	var title := Label.new()
	var where := (" · 计划第 %d 步" % int(step["plan_step"])) if step.has("plan_step") else ""
	title.text = "AI 修改组%s：%s（%s）" % [where, str(step.get("title", "")), STATE_TEXT.get(state(), state())]
	title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	title.add_theme_color_override("font_color", Color(0.55, 0.8, 1.0))
	box.add_child(title)

	var why := policy_text()
	if not why.is_empty():
		var w := Label.new()
		w.text = why
		w.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		var cp := str(step.get("policy", {}).get("checkpoint", ""))
		w.add_theme_color_override("font_color", Color(1.0, 0.65, 0.3) if cp != "" else Color(0.7, 0.7, 0.7))
		box.add_child(w)

	var mismatched: Array = []
	for it in step.get("items", []):
		var row := HBoxContainer.new()
		var cb := CheckBox.new()
		cb.text = str(it.get("summary", it.get("tool", "")))
		cb.tooltip_text = cb.text
		cb.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		cb.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		cb.clip_text = true
		cb.button_pressed = it.get("status", "proposed") != "excluded"
		cb.disabled = not proposed or _busy
		_checks[it["item_id"]] = cb
		row.add_child(cb)
		var status := str(STATUS_TEXT.get(it.get("status", ""), it.get("status", "")))
		if it.get("mismatch", false):
			status += "（与提案不一致）"
			mismatched.append(it["item_id"])
		if not status.is_empty():
			var s := Label.new()
			s.text = status
			s.tooltip_text = str(it.get("message", ""))
			var bad: bool = it.get("status", "") in ["failed", "skipped"] or it.get("mismatch", false)
			s.add_theme_color_override("font_color", Color(1.0, 0.65, 0.3) if bad else Color(0.6, 0.85, 0.6))
			row.add_child(s)
		var view := Button.new()
		view.text = "查看"
		view.tooltip_text = "在底部面板查看完整的修改"
		var captured: Dictionary = it
		view.pressed.connect(func(): diff_requested.emit(captured))
		row.add_child(view)
		box.add_child(row)

	var check := verification_text()
	if not check.is_empty():
		var v := Label.new()
		v.text = check
		v.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		v.add_theme_color_override("font_color", Color(0.6, 0.85, 0.6) if verification_ok() else Color(1.0, 0.65, 0.3))
		box.add_child(v)

	var lines: PackedStringArray = []
	if not mismatched.is_empty():
		lines.append("注意：%s 的实际修改与提案不一致，请查看。" % ", ".join(mismatched))
	if not str(step.get("message", "")).is_empty():
		lines.append(str(step["message"]))
	if state() in ["PROPOSED", "APPLIED"]:
		var scope: Dictionary = step.get("undo_scope", {})
		var how: PackedStringArray = []
		if scope.get("scene", false):
			how.append("场景修改可在场景编辑器中按 Ctrl+Z 撤销")
		if scope.get("script", false):
			how.append("脚本修改可在脚本编辑器中按 Ctrl+Z 撤销（修改留在编辑器里，未保存）")
		if scope.get("files", false):
			how.append("新建的文件与 project.godot 的修改只能用“撤销这组修改”恢复")
		if not how.is_empty():
			lines.append(("应用后：" if state() == "PROPOSED" else "") + "；".join(how) + "。")
	if not lines.is_empty():
		var info := Label.new()
		info.text = "\n".join(lines)
		info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		info.add_theme_color_override("font_color", Color(0.7, 0.7, 0.7))
		box.add_child(info)

	var buttons := HBoxContainer.new()
	if proposed:
		_add_button(buttons, "apply", "应用", func():
			var exclude: Array = []
			for id in _checks:
				if not _checks[id].button_pressed:
					exclude.append(id)
			set_busy(true)
			apply_requested.emit(step["step_id"], exclude))
		_add_button(buttons, "reject", "拒绝", func():
			set_busy(true)
			reject_requested.emit(step["step_id"]))
		if step.has("plan_id"):   # execute mode: go on with the next step without this one
			_add_button(buttons, "skip", "跳过", func():
				set_busy(true)
				skip_requested.emit(step["step_id"]))
		_add_button(buttons, "takeover", "我自己改", func():
			set_busy(true)
			takeover_requested.emit(step["step_id"]))
	elif state() == "APPLIED":
		_add_button(buttons, "undo", "撤销这组修改", func():
			set_busy(true)
			undo_requested.emit(step["step_id"]))
	if buttons.get_child_count() > 0:
		box.add_child(buttons)


func _add_button(row: HBoxContainer, action: String, text: String, on_press: Callable) -> void:
	var b := Button.new()
	b.text = text
	b.disabled = _busy
	b.pressed.connect(on_press)
	row.add_child(b)
	_buttons[action] = b
