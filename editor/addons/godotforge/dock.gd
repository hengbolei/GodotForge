@tool
extends VBoxContainer
## M0 AgentDock: connection status, event log, and a text box to start a task.

signal send_requested(text: String)

var _status: Label
var _log: RichTextLabel
var _input: LineEdit


func _init() -> void:
	name = "GodotForge"
	custom_minimum_size = Vector2(220, 200)
	_status = Label.new()
	_status.text = "Runtime: 未连接"
	add_child(_status)
	_log = RichTextLabel.new()
	_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_log.scroll_following = true
	_log.selection_enabled = true
	add_child(_log)
	var row := HBoxContainer.new()
	_input = LineEdit.new()
	_input.placeholder_text = "描述你要做的事…"
	_input.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_input.text_submitted.connect(_on_submit)
	row.add_child(_input)
	var btn := Button.new()
	btn.text = "发送"
	btn.pressed.connect(func(): _on_submit(_input.text))
	row.add_child(btn)
	add_child(row)


func set_status(text: String) -> void:
	_status.text = text


func append(text: String) -> void:
	_log.append_text(text + "\n")


func append_delta(text: String) -> void:
	_log.append_text(text)


func _on_submit(text: String) -> void:
	text = text.strip_edges()
	if text.is_empty():
		return
	_input.clear()
	append("[b]你：[/b]" + text)
	send_requested.emit(text)
