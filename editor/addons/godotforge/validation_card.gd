@tool
extends PanelContainer
## Validation card in the Dock (M5, G5-1): run or cancel a validation (validation.run / validation.cancel,
## control plane) and show its progress and report (validation.state).
## The report is shown as the Runtime wrote it: overall status, each level, failed assertions, and the
## engine's problems with their real files and lines - a click opens the file there. A report without L4
## assertions always says "未做功能验证"; nothing here ever turns it into "verified".
## The card only renders and emits signals; plugin.gd sends the requests and opens files.

const UI := preload("res://addons/godotforge/ui.gd")

signal run_requested()
signal cancel_requested(report_id: String)
signal issue_requested(file: String, line: int)

const STATUS_TEXT := {"passed": "验证通过", "failed": "验证失败", "error": "验证出错", "incomplete": "验证不完整",
	"timed_out": "验证超时（进程树已终止）", "cancelled": "验证已取消（进程树已终止）"}
const STATUS_KIND := {"passed": "ok", "failed": "fail", "error": "fail", "incomplete": "warn", "timed_out": "warn",
	"cancelled": "off"}
const LEVEL_STATUS := {"passed": "✔", "failed": "✖", "error": "⚠", "skipped": "－", "not_run": "·"}
const LEVEL_NAME := {"L1": "结构", "L2": "引擎", "L3": "运行", "L4": "功能"}
const MAX_ISSUES := 8

var report_id := ""
var report: Dictionary = {}
var _state := "idle"              # idle | starting | running | done
var _progress := ""
var _run_btn: Button
var _cancel_btn: Button
var _issue_buttons: Array = []


func _init() -> void:
	_render()


func state() -> String:
	return _state


## A new conversation (FRONTEND.md 4): forget the last report and hide; a run in progress is never reset.
func reset() -> void:
	if _state in ["starting", "running"]:
		return
	report_id = ""
	report = {}
	_state = "idle"
	_progress = ""
	visible = false
	_render()


## The developer pressed "验证" and the request is on its way.
func set_starting() -> void:
	_state = "starting"
	_progress = UI.t("正在开始验证…")
	_render()


## validation.run answered: the report id to follow.
func started(id: String) -> void:
	report_id = id
	if _state == "starting":
		_state = "running"
	_render()


func failed_to_start(message: String) -> void:
	_state = "done" if not report.is_empty() else "idle"
	_progress = message
	_render()


## validation.state (also for validations the model started).
func update(params: Dictionary) -> void:
	var id := str(params.get("report_id", ""))
	if str(params.get("state", "")) == "running":
		if _state != "running" or id != report_id:
			report = {}
		report_id = id
		_state = "running"
		_progress = UI.t("%s：%s") % [str(params.get("level", "")), str(params.get("message", ""))]
	elif str(params.get("state", "")) == "done":
		report_id = id
		report = params.get("report", {}).duplicate(true)
		_state = "done"
		_progress = ""
	_render()


# ---- test helpers (the same paths a click takes) --------------------------------------------
func press_run() -> bool:
	if _run_btn == null or _run_btn.disabled:
		return false
	_run_btn.pressed.emit()
	return true


func press_cancel() -> bool:
	if _cancel_btn == null or _cancel_btn.disabled or not _cancel_btn.visible:
		return false
	_cancel_btn.pressed.emit()
	return true


func press_issue(index: int) -> bool:
	if index < 0 or index >= _issue_buttons.size():
		return false
	_issue_buttons[index].pressed.emit()
	return true


func text() -> String:
	var parts: PackedStringArray = []
	for n in find_children("*", "Label", true, false):
		parts.append((n as Label).text)
	for n in find_children("*", "Button", true, false):
		parts.append((n as Button).text)
	return "\n".join(parts)


# ---- rendering -----------------------------------------------------------------------------
## One line for the chat history once the card has moved on.
func summary() -> String:
	if _state != "done":
		return ""
	var status := str(report.get("overall_status", ""))
	return ("✓ " if status == "passed" else "✗ ") + UI.t(str(STATUS_TEXT.get(status, status))) + UI.t("：") + str(report.get("summary", "")).left(80)


func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_issue_buttons.clear()
	UI.card_style(self, false)
	var box := VBoxContainer.new()
	add_child(box)
	var row := HBoxContainer.new()
	var head := UI.tag(UI.t("验证"), "off")   # M10 phase three: the card's status as a tag, like every other card
	head.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.clip_text = true
	row.add_child(head)
	_run_btn = Button.new()
	_run_btn.text = UI.t("验证")
	_run_btn.tooltip_text = UI.t("在工程的副本中用无头 Godot 检查（L1 结构、L2 解析与加载、L3 启动主场景；本会话有已确认的测试时还有 L4）。会运行工程代码，你的工程不受影响")
	_run_btn.disabled = _state in ["starting", "running"]
	_run_btn.pressed.connect(func():
		set_starting()
		run_requested.emit())
	row.add_child(_run_btn)
	_cancel_btn = Button.new()
	_cancel_btn.text = UI.t("取消验证")
	_cancel_btn.visible = _state == "running"
	_cancel_btn.disabled = report_id.is_empty()
	_cancel_btn.pressed.connect(func():
		_cancel_btn.disabled = true
		cancel_requested.emit(report_id))
	row.add_child(_cancel_btn)
	box.add_child(row)

	match _state:
		"idle":
			head.text = UI.t("验证") if _progress.is_empty() else UI.t("验证：") + _progress
			return
		"starting", "running":
			_set_tag(head, UI.t("验证中 · ") + _progress, "run")
			return
	var status := str(report.get("overall_status", ""))
	_set_tag(head, UI.t(str(STATUS_TEXT.get(status, status))), STATUS_KIND.get(status, "fail"))
	var levels := UI.label("")   # wraps: the English level names are longer than the Dock is wide
	var parts: PackedStringArray = []
	for lv in ["L1", "L2", "L3", "L4"]:
		if report.get("levels", {}).has(lv):
			var st := str(report["levels"][lv].get("status", ""))
			parts.append("%s %s %s" % [LEVEL_STATUS.get(st, "?"), lv, UI.t(str(LEVEL_NAME[lv]))])
	levels.text = "   ".join(parts)
	box.add_child(levels)
	if not report.get("functional_validation", false):
		var nf := UI.label(UI.t("未做功能验证：没有运行 L4 断言"), UI.WARN)
		box.add_child(nf)
	for t in report.get("tests", []):
		for a in t.get("assertions", []):
			if str(a.get("status", "")) != "passed":
				var al := Label.new()
				al.text = UI.t("✖ %s：%s") % [str(a.get("label", a.get("id", ""))), str(a.get("message", a.get("status", "")))]
				al.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
				box.add_child(al)
	var shown := 0
	for i in report.get("issues", []):
		if str(i.get("kind", "")) == "warning" or shown >= MAX_ISSUES:
			continue
		shown += 1
		var where := ""
		if i.has("file"):
			where = str(i["file"]) + (":%d" % int(i["line"]) if i.has("line") else "")
		var b := Button.new()
		b.flat = true
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		b.clip_text = true
		b.text = "%s %s %s" % [str(i.get("level", "")), where, str(i.get("message", ""))]
		b.tooltip_text = str(i.get("message", ""))
		if i.has("file"):
			var f := str(i["file"])
			var ln := int(i.get("line", 0))
			b.pressed.connect(func(): issue_requested.emit(f, ln))
		else:
			b.disabled = true
		box.add_child(b)
		_issue_buttons.append(b)
	var summary := Label.new()
	summary.text = str(report.get("summary", ""))
	summary.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	summary.add_theme_color_override("font_color", UI.DIM)
	box.add_child(summary)


func _set_tag(head: Label, text: String, kind: String) -> void:
	head.text = text
	head.set_meta("gf_tag", kind)
	head.add_theme_color_override("font_color", UI.tag_color(kind))
