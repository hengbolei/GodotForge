@tool
extends PanelContainer
## Question card in the chat (M3, ROADMAP G3-1; one question at a time since M8): ask_developer -> ask.question.
## A small card: the question, its 2-4 options one under the other (the recommended one marked ❯ - Enter picks it,
## the number keys pick the others), and "其他…" for an answer of your own. Picking an option answers it; in a batch
## of questions (M8, ask_batch) it moves on to the next one ("问题 2/4", "‹ 上一题" goes back) and the last pick sends
## all the answers. Pros and cons are in each option's tooltip and behind "利弊". Once answered the card shrinks to
## one line. The developer's choice goes out as ask.answer (control plane) - the model never answers itself; the
## card only renders and emits answered() / answered_batch(), plugin.gd sends the request.

const UI := preload("res://addons/godotforge/ui.gd")

signal answered(question_id: String, option_id, text: String)
signal answered_batch(question_id: String, answers: Array)   # M8: several questions, one answer each

const CHECKPOINT_TEXT := {"CP-DECISION": "做一个决定", "CP-CLARIFY": "澄清需求",
	"CP-REPAIR": "验证没有通过，选择修复方向"}

var question: Dictionary = {}     # ask.question params
var _state := ""                  # WAITING | SENDING | ANSWERED | CANCELLED
var _choice = null                # single question: the option picked
var _free_text := ""              # single question: the developer's own words
var _answer_text := ""            # what was sent, for the one-line card
var _text: LineEdit               # the "其他…" field while it is open
var _other := false               # "其他…" is open for the current question
var _buttons: Dictionary = {}     # option id (single) or "item/option" (batch) -> Button
var _send: Button                 # kept for older code paths; the option buttons send now
var _choices: Dictionary = {}     # batch (M8): question id -> option id
var _item_texts: Dictionary = {}  # batch: question id -> the developer's own words
var _current := 0                 # batch: the question on show


func _init() -> void:
	visible = false


## Idempotent: the Runtime re-sends the same question after a reconnect.
func show_question(params: Dictionary) -> void:
	if str(params.get("question_id", "")) == str(question.get("question_id", "")) and _state in ["WAITING", "SENDING"]:
		return
	question = params.duplicate(true)
	_state = "WAITING"
	_answer_text = ""
	_free_text = ""
	_other = false
	_choice = params.get("recommended")
	_choices.clear()
	_item_texts.clear()
	_current = 0
	for q in params.get("questions", []):
		if q.get("recommended"):
			_choices[str(q["id"])] = str(q["recommended"])
	visible = true
	_render()


func set_state(state: String) -> void:
	_state = state
	_render()


func state() -> String:
	return _state


func question_id() -> String:
	return str(question.get("question_id", ""))


func is_batch() -> bool:
	return not question.get("questions", []).is_empty()


## One line for the chat history once the card has moved on.
func summary() -> String:
	if question.is_empty():
		return ""
	if _state == "ANSWERED":
		return "✓ %s → %s" % [_title(), _answer_text if _answer_text != "" else UI.t("已回答")]
	if _state == "CANCELLED":
		return UI.t("✗ %s（已取消）") % _title()
	return UI.t("？") + _title()


func _title() -> String:
	return (UI.t("%d 个问题") % question["questions"].size()) if is_batch() else str(question.get("question", ""))


# ---- test helpers: choose without answering yet, then press_send() ------------------------------------
## Batch: pick an option of one question.
func choose_for(item_id: String, option_id: String) -> bool:
	for q in question.get("questions", []):
		if str(q.get("id", "")) == item_id and q.get("options", []).any(func(o): return str(o.get("id", "")) == option_id):
			_choices[item_id] = option_id
			return _state == "WAITING"
	return false


func choice_of(item_id: String):
	return _choices.get(item_id)


func choose(option_id: String) -> bool:
	if _state != "WAITING" or not question.get("options", []).any(func(o): return str(o.get("id", "")) == option_id):
		return false
	_choice = option_id
	return true


func type_text(text: String) -> void:
	_free_text = text
	if _text != null:
		_text.text = text


## Send what is chosen (a batch: every question, recommended where nothing else was picked).
func press_send() -> bool:
	if _state != "WAITING":
		return false
	if is_batch():
		_on_send_batch()
	else:
		_on_send()
	return _state == "SENDING"


func text() -> String:
	var parts: PackedStringArray = [str(question.get("question", ""))]
	for q in question.get("questions", []):
		parts.append(str(q.get("question", "")))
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
	UI.card_style(self, open)
	var box := VBoxContainer.new()
	add_child(box)
	if not open:
		var line := UI.label(summary() if _state != "SENDING" else UI.t("… 正在发送你的回答"), UI.OK if _state == "ANSWERED" else UI.DIM)
		box.add_child(line)
		return
	var items: Array = question.get("questions", [])
	var batch := not items.is_empty()
	var q: Dictionary = items[_current] if batch else question
	var head := UI.t(str(CHECKPOINT_TEXT.get(str(question.get("checkpoint", "")), UI.t("回答一个问题"))))
	if batch:
		head += UI.t(" · 问题 %d/%d") % [_current + 1, items.size()]
	box.add_child(UI.needs_you(head))
	box.add_child(UI.label(str(q.get("question", ""))))

	var qid := str(q.get("id", ""))
	var recommended := str(q.get("recommended", ""))
	var picked = _choices.get(qid) if batch else _choice
	var buttons: Array = []
	var primary := 0
	var pros := VBoxContainer.new()
	for o in q.get("options", []):
		var oid := str(o.get("id", ""))
		var b := Button.new()
		var lab := str(o.get("label", oid))
		var says := lab.contains("推荐") or lab.to_lower().contains("recommended")   # the model wrote it already  # i18n: keep
		b.text = lab + (UI.t("（推荐）") if oid == recommended and not says else "")
		var tip := PackedStringArray()
		if str(o.get("pros", "")) != "":
			tip.append(UI.t("优点：") + str(o["pros"]))
		if str(o.get("cons", "")) != "":
			tip.append(UI.t("缺点：") + str(o["cons"]))
		b.tooltip_text = "\n".join(tip)
		if not tip.is_empty():
			pros.add_child(UI.label(UI.t("%s：%s") % [str(o.get("label", oid)), UI.t("；").join(tip)], UI.DIM))
		if (picked != null and str(picked) == oid) or (picked == null and oid == recommended):
			primary = buttons.size()
		b.pressed.connect(func(): _picked(qid, oid))
		_buttons[(qid + "/" + oid) if batch else oid] = b
		buttons.append(b)
	var other: Button = null
	if q.get("allow_free_text", question.get("allow_free_text", true)) and not _other:
		other = Button.new()
		other.text = UI.t("其他（自己写）…")
		other.pressed.connect(func():
			_other = true
			_render())
		buttons.append(other)
	box.add_child(UI.options(buttons, primary))
	if pros.get_child_count() > 0:
		box.add_child(UI.details(pros, UI.t("利弊")))
	if _other:
		var row := HBoxContainer.new()
		_text = LineEdit.new()
		_text.placeholder_text = UI.t("你的回答（Enter 确定）")
		_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		_text.custom_minimum_size = Vector2(60, 0)
		_text.text = str(_item_texts.get(qid, "")) if batch else _free_text
		_text.text_submitted.connect(func(t: String): _own_words(qid, t))
		row.add_child(_text)
		var ok := UI.primary(Button.new())
		ok.text = UI.t("确定")
		ok.pressed.connect(func(): _own_words(qid, _text.text))
		row.add_child(ok)
		box.add_child(row)
		_text.grab_focus.call_deferred()
	if batch and _current > 0:
		var back := Button.new()
		back.flat = true
		back.alignment = HORIZONTAL_ALIGNMENT_LEFT
		back.text = UI.t("‹ 上一题")
		back.add_theme_color_override("font_color", UI.DIM)
		back.pressed.connect(func():
			_current -= 1
			_other = false
			_render())
		box.add_child(back)


## An option was clicked (or its number key pressed): answer it, or - in a batch - go on to the next question.
func _picked(qid: String, oid: String) -> void:
	_other = false
	if not is_batch():
		_choice = oid
		_on_send()
		return
	_choices[qid] = oid
	_item_texts.erase(qid)
	_next()


func _own_words(qid: String, words: String) -> void:
	words = words.strip_edges()
	if words.is_empty():
		return
	_other = false
	if not is_batch():
		_choice = null
		_free_text = words
		_on_send()
		return
	_choices.erase(qid)
	_item_texts[qid] = words
	_next()


func _next() -> void:
	if _current + 1 >= question["questions"].size():
		_on_send_batch()
	else:
		_current += 1
		_render()


func _on_send_batch() -> void:
	var answers: Array = []
	var parts: PackedStringArray = []
	for q in question.get("questions", []):
		var qid := str(q.get("id", ""))
		var t: String = str(_item_texts.get(qid, "")).strip_edges()
		var opt = _choices.get(qid)
		if opt == null and t.is_empty():
			_current = question["questions"].find(q)
			_render()
			return   # every question needs an answer
		var a := {"id": qid, "option_id": opt}
		if not t.is_empty():
			a["text"] = t
		answers.append(a)
		var label := ""
		for o in q.get("options", []):
			if opt != null and str(o.get("id", "")) == str(opt):
				label = str(o.get("label", ""))
		parts.append(label if label != "" else t)
	_state = "SENDING"
	_answer_text = UI.t("；").join(parts)
	_render()
	answered_batch.emit(question_id(), answers)


func _on_send() -> void:
	var t := _free_text.strip_edges()
	if _choice == null and t.is_empty():
		return   # nothing chosen yet
	_state = "SENDING"
	var option = _choice
	var label := ""
	for o in question.get("options", []):
		if option != null and str(o.get("id", "")) == str(option):
			label = str(o.get("label", ""))
	_answer_text = label + (UI.t("；") if label != "" and t != "" else "") + t
	_render()
	answered.emit(question_id(), option, t)
