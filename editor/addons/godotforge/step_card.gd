@tool
extends PanelContainer
## Change-group card in the Dock (M2, ROADMAP G2-4).
## Shows what the AI proposes, item by item. While proposed: untick items, then 应用 / 拒绝 / 我自己改.
## Once applied: 撤销这组修改 (scene and script parts together; the Runtime skips anything changed since).
## "查看" opens an item's diff in the bottom panel. The card only renders and emits signals.

const UI := preload("res://addons/godotforge/ui.gd")

signal apply_requested(step_id: String, exclude: Array)
signal reject_requested(step_id: String)
signal takeover_requested(step_id: String)
signal undo_requested(step_id: String)
signal skip_requested(step_id: String)
signal diff_requested(item: Dictionary)
signal open_requested(path: String)   # M9 G9-1: a file the group reaches (impact), or one it changes

const STATE_TEXT := {"PROPOSED": "待审查", "APPLIED": "已应用", "REJECTED": "已拒绝", "TAKEN_OVER": "你自己修改",
	"UNDONE": "已撤销", "PARTIALLY_UNDONE": "部分撤销", "FAILED": "应用失败，项目没有变化",
	"CONFLICTED": "内容已变化，未应用", "SKIPPED": "已跳过"}
const STATE_KIND := {"PROPOSED": "wait", "APPLIED": "ok", "REJECTED": "off", "TAKEN_OVER": "off", "UNDONE": "off",
	"PARTIALLY_UNDONE": "warn", "FAILED": "fail", "CONFLICTED": "fail", "SKIPPED": "off"}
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
				var warned = step["items"][i].get("api_warnings")   # only step.proposed carries them
				step["items"][i] = updated
				if warned != null and not updated.has("api_warnings"):
					step["items"][i]["api_warnings"] = warned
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
## M9: who proposed the group when it was an MCP client ("" for the built-in agent).
func source_text() -> String:
	var source := str(step.get("source", ""))
	return UI.t("来自 %s（MCP 客户端）") % source.trim_prefix("mcp:") if source.begins_with("mcp:") else ""


func policy_text() -> String:
	var p: Dictionary = step.get("policy", {})
	if p.is_empty():
		return ""
	match str(p.get("checkpoint", "")):
		"CP-SCOPE":
			return UI.t("⚠ 超出已确认的计划：%s") % str(p.get("reason", ""))
		"CP-IMPACT":
			return UI.t("⚠ 高影响操作（修改 project.godot 等），需要你确认")
	if str(p.get("level", "")) == "auto":
		return UI.t("按你的自主度设置自动应用（在计划内）；可以撤销")
	return ""


## A2-3: what the GDScript language server said about the scripts after applying ("" if not checked).
func verification_text() -> String:
	var v = step.get("verification")
	if not (v is Dictionary):
		return ""
	if not v.get("available", false):
		return UI.t("未能验证脚本：%s") % str(v.get("message", UI.t("语言服务不可用")))
	var lines: PackedStringArray = []
	for s in v.get("scripts", []):
		var before := UI.t("新文件") if s.get("errors_before") == null else UI.t("应用前 %d 个错误") % int(s["errors_before"])
		var line := UI.t("%s：%s，应用后 %d 个错误") % [str(s["path"]), before, int(s["errors_after"])]
		var diags: Array = s.get("diagnostics", [])
		if not diags.is_empty():
			line += UI.t("（第 %d 行：%s）") % [int(diags[0]["line"]), str(diags[0]["message"])]
		lines.append(line)
	return (UI.t("验证：") + "\n".join(lines)) if not lines.is_empty() else ""


func verification_ok() -> bool:
	var v = step.get("verification")
	if not (v is Dictionary) or not v.get("available", false):
		return false
	for s in v.get("scripts", []):
		if int(s["errors_after"]) > 0:
			return false
	return true


## M8 (2.14, AGENT.md 7.1.4): lines the group writes that are Godot 3 habits or call members the class does not
## have. Information for the review, never a block. One line each: "res://player.gd 第 5 行：...".
func api_warning_lines() -> PackedStringArray:
	var out: PackedStringArray = []
	for it in step.get("items", []):
		var path := str(it.get("proposed", {}).get("path", ""))
		for w in it.get("api_warnings", []):
			var where := (UI.t("第 %d 行") % int(w.get("line", 0))) if int(w.get("line", 0)) > 0 else UI.t("某行")
			out.append(UI.t("%s %s：%s") % [path, where, str(w.get("suggestion", w.get("found", "")))])
	return out


## M9 G9-1 (2.16, AGENT.md 7.2.3): the group's semantic diff in one line, e.g.
## "2 个场景 · 3 个节点 · 脚本：+2 函数、1 处信号 · 影响 4 个文件"; "" without one.
const SYMBOL_TEXT := {"func": "函数", "signal": "信号", "export": "导出变量", "var": "变量", "const": "常量",
	"enum": "枚举", "class": "内部类", "extends": "父类", "class_name": "类名"}
const CHANGE_MARK := {"added": "+", "removed": "−", "changed": "~"}


func semantic_summary() -> String:
	var sem = step.get("semantic")
	if not (sem is Dictionary):
		return ""
	var parts: PackedStringArray = []
	var scenes: Array = sem.get("scenes", [])
	if not scenes.is_empty():
		var nodes := 0
		for s in scenes:
			nodes += s.get("nodes", []).size()
		parts.append(UI.t("%d 个场景 · %d 个节点") % [scenes.size(), nodes])
	var counts := {}
	var order: Array = []
	var unparsed := false
	for sc in sem.get("scripts", []):
		unparsed = unparsed or sc.get("unparsed", false)
		for sym in sc.get("symbols", []):
			var key := "%s%s" % [CHANGE_MARK.get(sym["change"], ""), UI.t(str(SYMBOL_TEXT.get(sym["kind"], sym["kind"])))]
			if not counts.has(key):
				order.append(key)
				counts[key] = 0
			counts[key] += 1
	if not order.is_empty():
		var bits: PackedStringArray = []
		for k in order:
			bits.append("%s %d" % [k, counts[k]])
		parts.append(UI.t("脚本：") + UI.t("、").join(bits))
	elif unparsed or not sem.get("scripts", []).is_empty():
		parts.append(UI.t("脚本：%d 个（见 diff）") % sem.get("scripts", []).size())
	var total := int(sem.get("impact_total", 0))
	if total > 0:
		parts.append(UI.t("影响 %d 个文件") % total)
	return " · ".join(parts)


## The details, one line each: per scene and node, per script and declaration.
func semantic_lines() -> PackedStringArray:
	var out: PackedStringArray = []
	var sem = step.get("semantic")
	if not (sem is Dictionary):
		return out
	for s in sem.get("scenes", []):
		out.append("%s%s" % [str(s["path"]), UI.t("（新建）") if s.get("new", false) else ""])
		for n in s.get("nodes", []):
			var bits: PackedStringArray = []
			for c in n.get("changes", []):
				bits.append(_change_text(c))
			out.append(UI.t("    %s：%s") % [str(n["node_path"]), UI.t("；").join(bits)])
	for sc in sem.get("scripts", []):
		out.append("%s%s" % [str(sc["path"]), UI.t("（新建）") if sc.get("new", false) else ""])
		if sc.get("unparsed", false):
			out.append(UI.t("    有无法解析的顶层代码，见 diff"))
		for sym in sc.get("symbols", []):
			out.append("    %s %s %s" % [CHANGE_MARK.get(sym["change"], "?"), UI.t(str(SYMBOL_TEXT.get(sym["kind"], sym["kind"]))), str(sym["name"])])
	return out


func impact() -> Array:
	var sem = step.get("semantic")
	return sem.get("impact", []) if sem is Dictionary else []


static func _change_text(c: Dictionary) -> String:
	match str(c.get("what", "")):
		"added":
			return UI.t("新增（%s）") % str(c.get("type", ""))
		"moved":
			return UI.t("移到 %s") % str(c.get("to", ""))
		"property":
			return "%s = %s" % [str(c.get("property", "")), str(c.get("value", ""))]
		"signal":
			return UI.t("连接 %s → %s.%s()") % [str(c.get("signal", "")), str(c.get("target", "")), str(c.get("method", ""))]
		"script":
			return UI.t("挂载 %s") % str(c.get("script", ""))
	return str(c)


const KIND_TEXT := {"instance": "实例化", "script": "挂载 / 引用脚本", "scene": "加载场景", "resource": "引用资源"}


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


func open_impact(index: int) -> bool:
	var found := impact()
	if index < 0 or index >= found.size():
		return false
	open_requested.emit(str(found[index]["path"]))
	return true


# ---- rendering -------------------------------------------------------------------------------
## One line for the chat history once the card has moved on.
func summary() -> String:
	if step.is_empty():
		return ""
	var mark := {"APPLIED": "✓", "REJECTED": "✗", "UNDONE": "↶", "SKIPPED": "↷", "TAKEN_OVER": "✎", "FAILED": "✗"}.get(state(), "·")
	return UI.t("%s 修改组：%s（%s）") % [mark, str(step.get("title", "")), UI.t(str(STATE_TEXT.get(state(), state())))]


func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_checks.clear()
	_buttons.clear()
	if step.is_empty():
		return
	var proposed := state() == "PROPOSED"
	# applied by the Runtime on its own (the plan / auto level, or autonomy auto): shown, never waiting for anyone
	var auto_applying := proposed and str(step.get("policy", {}).get("level", "")) == "auto"
	var reviewing := proposed and not auto_applying
	UI.card_style(self, reviewing and not _busy)
	var box := VBoxContainer.new()
	add_child(box)
	var where := (UI.t("计划第 %d 步：") % int(step["plan_step"])) if step.has("plan_step") else ""
	if reviewing:
		box.add_child(UI.needs_you(UI.t("审查修改 · ") + where + str(step.get("title", ""))))
	else:
		box.add_child(UI.status_head(UI.t("按当前档位自动应用中…") if auto_applying else UI.t(str(STATE_TEXT.get(state(), state()))),
			"run" if auto_applying else STATE_KIND.get(state(), "off"), where + str(step.get("title", ""))))

	if not source_text().is_empty():   # M9: proposed by an external agent over MCP
		box.add_child(UI.label(source_text(), UI.DIM))
	var why := policy_text()
	if reviewing and not why.is_empty():
		var cp := str(step.get("policy", {}).get("checkpoint", ""))
		box.add_child(UI.label(why, UI.WARN if cp != "" else UI.DIM))

	var sem_line := semantic_summary()
	if not sem_line.is_empty():   # M9 G9-1: what the group does, by scene / node and script declaration
		var head_sem := UI.label(UI.t("改动概要：") + sem_line, UI.DIM)
		head_sem.name = "SemanticSummary"
		box.add_child(head_sem)
		var detail := VBoxContainer.new()
		detail.name = "SemanticDetail"
		var lines := semantic_lines()
		if not lines.is_empty():
			detail.add_child(UI.label("\n".join(lines), UI.DIM))
		var found := impact()
		if not found.is_empty():
			detail.add_child(UI.label(UI.t("引用了这些改动的文件（可能受影响）："), UI.DIM))
			for i in found.size():
				var r: Dictionary = found[i]
				var link := LinkButton.new()
				link.text = str(r["path"])
				link.tooltip_text = UI.t("%s，经由 %s；点击打开") % [UI.t(str(KIND_TEXT.get(r.get("kind", ""), str(r.get("kind", ""))))), str(r.get("via", ""))]
				link.underline = LinkButton.UNDERLINE_MODE_ON_HOVER
				var p := str(r["path"])
				link.pressed.connect(func(): open_requested.emit(p))
				detail.add_child(link)
			var more := int(step["semantic"].get("impact_total", 0)) - found.size()
			if more > 0:
				detail.add_child(UI.label(UI.t("另有 %d 个未列出") % more, UI.DIM))
		box.add_child(UI.details(detail, UI.t("改动与影响")))

	var warned := api_warning_lines()
	if not warned.is_empty():
		var first := UI.label(UI.t("⚠ 可能不是 Godot 4 的写法（%d 处）：%s") % [warned.size(), warned[0]], UI.WARN)
		first.tooltip_text = "\n".join(warned)
		box.add_child(first)
		if warned.size() > 1:
			box.add_child(UI.details(UI.label("\n".join(warned.slice(1)), UI.WARN), UI.t("其余 %d 处") % (warned.size() - 1)))

	# the items: always while it waits or something went wrong; otherwise folded away
	var items := VBoxContainer.new()
	var mismatched: Array = []
	var any_bad := false
	for it in step.get("items", []):
		any_bad = any_bad or it.get("mismatch", false) or it.get("status", "") in ["failed", "skipped"]
		var row := HBoxContainer.new()
		var cb := CheckBox.new()
		cb.text = str(it.get("summary", it.get("tool", "")))
		cb.tooltip_text = cb.text
		cb.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		cb.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		cb.clip_text = true
		cb.custom_minimum_size = Vector2(60, 0)
		cb.button_pressed = it.get("status", "proposed") != "excluded"
		cb.disabled = not reviewing or _busy
		_checks[it["item_id"]] = cb
		row.add_child(cb)
		var status := str(UI.t(str(STATUS_TEXT.get(it.get("status", ""), it.get("status", "")))))
		if it.get("mismatch", false):
			status += UI.t("（与提案不一致）")
			mismatched.append(it["item_id"])
		if not status.is_empty() and not reviewing:
			var s := Label.new()
			s.text = status
			s.tooltip_text = str(it.get("message", ""))
			var bad: bool = it.get("status", "") in ["failed", "skipped"] or it.get("mismatch", false)
			s.add_theme_color_override("font_color", UI.WARN if bad else UI.OK)
			row.add_child(s)
		var view := Button.new()
		view.text = "diff"
		view.flat = true
		view.tooltip_text = UI.t("在底部面板查看完整的修改")
		var captured: Dictionary = it
		view.pressed.connect(func(): diff_requested.emit(captured))
		row.add_child(view)
		items.add_child(row)
	var check := verification_text()
	if not check.is_empty():
		items.add_child(UI.label(check, UI.OK if verification_ok() else UI.WARN))
	if not mismatched.is_empty():
		items.add_child(UI.label(UI.t("注意：%s 的实际修改与提案不一致，请查看。") % ", ".join(mismatched), UI.WARN))
	if not str(step.get("message", "")).is_empty():
		items.add_child(UI.label(str(step["message"]), UI.DIM))
	if reviewing or any_bad or state() == "FAILED":
		box.add_child(items)
	else:
		box.add_child(UI.details(items, UI.t("%d 处修改") % step.get("items", []).size()))

	if reviewing:
		_add_button(null, "apply", UI.t("应用"), func():
			var exclude: Array = []
			for id in _checks:
				if not _checks[id].button_pressed:
					exclude.append(id)
			set_busy(true)
			apply_requested.emit(step["step_id"], exclude))
		_add_button(null, "reject", UI.t("拒绝"), func():
			set_busy(true)
			reject_requested.emit(step["step_id"]))
		if step.has("plan_id"):   # execute mode: go on with the next step without this one
			_add_button(null, "skip", UI.t("跳过"), func():
				set_busy(true)
				skip_requested.emit(step["step_id"]))
		_add_button(null, "takeover", UI.t("我自己改"), func():
			set_busy(true)
			takeover_requested.emit(step["step_id"]))
		box.add_child(UI.options([_buttons.get("apply"), _buttons.get("reject"), _buttons.get("skip"), _buttons.get("takeover")]))
	elif state() == "APPLIED":
		var row := HBoxContainer.new()
		_add_button(row, "undo", UI.t("撤销这组修改"), func():
			set_busy(true)
			undo_requested.emit(step["step_id"]))
		_buttons["undo"].flat = true
		_buttons["undo"].tooltip_text = UI.t("场景与脚本的修改一起撤销；之后被改过的部分会跳过")
		box.add_child(row)


func _add_button(row, action: String, text: String, on_press: Callable) -> void:
	var b := Button.new()
	b.text = text
	b.disabled = _busy
	b.pressed.connect(on_press)
	if row != null:
		row.add_child(b)
	_buttons[action] = b
