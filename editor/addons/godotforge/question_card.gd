@tool
extends PanelContainer
## Question card in the Dock (M3, ROADMAP G3-1): ask_developer -> ask.question.
## Shows the question, 2-4 options with pros / cons (the recommended one marked), and a free-text
## answer when allowed. The developer's choice goes out as ask.answer (control plane) - the model
## never answers itself. The card only renders and emits answered(); plugin.gd sends the request.

signal answered(question_id: String, option_id, text: String)

const CHECKPOINT_TEXT := {"CP-DECISION": "需要你做一个决定", "CP-CLARIFY": "需要你澄清需求",
	"CP-REPAIR": "验证没有通过：请选择修复方向"}

var question: Dictionary = {}     # ask.question params
var _state := ""                  # WAITING | SENDING | ANSWERED | CANCELLED
var _choice = null                # option id picked
var _answer_text := ""            # what was sent, for the collapsed card
var _text: LineEdit
var _buttons: Dictionary = {}     # option id -> Button
var _send: Button


func _init() -> void:
	visible = false


## Idempotent: the Runtime re-sends the same question after a reconnect.
func show_question(params: Dictionary) -> void:
	if str(params.get("question_id", "")) == str(question.get("question_id", "")) and _state in ["WAITING", "SENDING"]:
		return
	question = params.duplicate(true)
	_state = "WAITING"
	_answer_text = ""
	_choice = params.get("recommended")
	visible = true
	_render()


func set_state(state: String) -> void:
	_state = state
	_render()


func state() -> String:
	return _state


func question_id() -> String:
	return str(question.get("question_id", ""))


# ---- test helpers (the same paths a click takes) --------------------------------------------
func choose(option_id: String) -> bool:
	if not _buttons.has(option_id) or _buttons[option_id].disabled:
		return false
	_buttons[option_id].pressed.emit()
	return true


func type_text(text: String) -> void:
	if _text != null:
		_text.text = text


func press_send() -> bool:
	if _send == null or _send.disabled:
		return false
	_send.pressed.emit()
	return true


func text() -> String:
	var parts: PackedStringArray = []
	for n in find_children("*", "Label", true, false):
		parts.append((n as Label).text)
	for n in find_children("*", "Button", true, false):
		parts.append((n as Button).text)
	return "\n".join(parts)


# ---- rendering -----------------------------------------------------------------------------
func _render() -> void:
	for c in get_children():
		remove_child(c)
		c.queue_free()
	_buttons.clear()
	_text = null
	_send = null
	if question.is_empty():
		return
	var open := _state == "WAITING"
	var box := VBoxContainer.new()
	add_child(box)
	if _state in ["ANSWERED", "CANCELLED"]:
		# collapsed to one line, so the conversation keeps its room
		var done := Label.new()
		done.text = ("✔ %s → %s" % [str(question.get("question", "")), _answer_text if _answer_text != "" else "已回答"]) \
			if _state == "ANSWERED" else "✖ %s（已取消）" % str(question.get("question", ""))
		done.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		done.add_theme_color_override("font_color", Color(0.6, 0.85, 0.6) if _state == "ANSWERED" else Color(0.7, 0.7, 0.7))
		box.add_child(done)
		return

	var head := Label.new()
	head.text = "❓ %s" % CHECKPOINT_TEXT.get(str(question.get("checkpoint", "")), "问题")
	head.add_theme_color_override("font_color", Color(1.0, 0.8, 0.4))
	box.add_child(head)
	var q := Label.new()
	q.text = str(question.get("question", ""))
	q.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	box.add_child(q)

	var recommended := str(question.get("recommended", ""))
	for o in question.get("options", []):
		var id := str(o.get("id", ""))
		var b := Button.new()
		b.text = ("● " if _choice != null and str(_choice) == id else "○ ") + str(o.get("label", id)) \
			+ ("（推荐）" if id == recommended else "")
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		b.clip_text = true
		b.disabled = not open
		var tip := PackedStringArray()
		if str(o.get("pros", "")) != "":
			tip.append("优点：" + str(o["pros"]))
		if str(o.get("cons", "")) != "":
			tip.append("缺点：" + str(o["cons"]))
		b.tooltip_text = "\n".join(tip)
		b.pressed.connect(func():
			_choice = id
			_render())
		_buttons[id] = b
		box.add_child(b)
		if not tip.is_empty():
			var pc := Label.new()
			pc.text = "    " + "；".join(tip)
			pc.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
			pc.add_theme_color_override("font_color", Color(0.65, 0.65, 0.65))
			box.add_child(pc)

	var refs: Array = question.get("context_refs", [])
	if not refs.is_empty():
		var r := Label.new()
		r.text = "相关：" + "、".join(refs)
		r.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		r.add_theme_color_override("font_color", Color(0.65, 0.65, 0.65))
		box.add_child(r)

	if open:
		var row := HBoxContainer.new()
		if question.get("allow_free_text", true):
			_text = LineEdit.new()
			_text.placeholder_text = "补充说明或另一个答案（可选）"
			_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			row.add_child(_text)
		_send = Button.new()
		_send.text = "回答"
		_send.pressed.connect(_on_send)
		row.add_child(_send)
		box.add_child(row)
	else:
		var s := Label.new()
		s.text = {"SENDING": "正在发送…", "ANSWERED": "已回答", "CANCELLED": "已取消（任务结束）"}.get(_state, _state)
		s.add_theme_color_override("font_color", Color(0.6, 0.85, 0.6) if _state == "ANSWERED" else Color(0.7, 0.7, 0.7))
		box.add_child(s)


func _on_send() -> void:
	var t := _text.text.strip_edges() if _text != null else ""
	if _choice == null and t.is_empty():
		return   # nothing chosen yet
	_state = "SENDING"
	var option = _choice
	var label := ""
	for o in question.get("options", []):
		if option != null and str(o.get("id", "")) == str(option):
			label = str(o.get("label", ""))
	_answer_text = label + ("；" if label != "" and t != "" else "") + t
	_render()
	answered.emit(question_id(), option, t)
