@tool
extends VBoxContainer
## AgentDock (M1, ROADMAP G1-4): connection status, model picker, streamed answers, cancel.
## The dock only renders and emits signals; plugin.gd talks to the Runtime.

signal send_requested(text: String)
signal cancel_requested()
signal provider_selected(provider_id: String)
signal new_conversation_requested()

var _status: Label
var _providers: OptionButton
var _new_btn: Button
var _log: RichTextLabel
var _input: LineEdit
var _send_btn: Button
var _cancel_btn: Button

var _provider_ids: Array[String] = []
var _connected := false
var _running := false
var _answer_open := false
var _updating_providers := false


func _init() -> void:
	name = "GodotForge"
	custom_minimum_size = Vector2(240, 220)

	_status = Label.new()
	_status.text = "Runtime: 未连接"
	_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	add_child(_status)

	var top := HBoxContainer.new()
	_providers = OptionButton.new()
	_providers.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_providers.clip_text = true
	_providers.tooltip_text = "选择模型"
	_providers.item_selected.connect(_on_provider_item_selected)
	top.add_child(_providers)
	_new_btn = Button.new()
	_new_btn.text = "新对话"
	_new_btn.tooltip_text = "开始新的对话（之前的对话不再作为上下文）"
	_new_btn.pressed.connect(_on_new_conversation)
	top.add_child(_new_btn)
	add_child(top)

	_log = RichTextLabel.new()
	_log.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_log.scroll_following = true
	_log.selection_enabled = true
	_log.bbcode_enabled = true
	add_child(_log)

	var row := HBoxContainer.new()
	_input = LineEdit.new()
	_input.placeholder_text = "问点什么，例如：为什么角色不动？"
	_input.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_input.text_submitted.connect(_on_submit)
	row.add_child(_input)
	_send_btn = Button.new()
	_send_btn.text = "发送"
	_send_btn.pressed.connect(func(): _on_submit(_input.text))
	row.add_child(_send_btn)
	_cancel_btn = Button.new()
	_cancel_btn.text = "取消"
	_cancel_btn.tooltip_text = "停止当前回答（已显示的内容保留）"
	_cancel_btn.pressed.connect(func(): cancel_requested.emit())
	row.add_child(_cancel_btn)
	add_child(row)
	_refresh_controls()


# ---- state from the plugin ----------------------------------------------------------
func set_status(text: String) -> void:
	_status.text = text


func set_connected(connected: bool) -> void:
	_connected = connected
	_refresh_controls()


func set_running(running: bool) -> void:
	_running = running
	if not running:
		end_answer()
	_refresh_controls()


func is_running() -> bool:
	return _running


## providers: provider.list entries; selected: id or null.
func set_providers(providers: Array, selected) -> void:
	_updating_providers = true
	_providers.clear()
	_provider_ids.clear()
	for p in providers:
		var where := "本地" if p.get("kind", "") == "local" else ("测试" if p.get("kind", "") == "test" else "云端")
		var label := "%s · %s（%s）" % [str(p.get("label", p.get("id", ""))), str(p.get("model", "")), where]
		var idx := _providers.item_count
		_providers.add_item(label)
		_provider_ids.append(str(p.get("id", "")))
		var tip := ""
		if not p.get("available", false):
			_providers.set_item_disabled(idx, true)
			tip = "不可用：%s" % str(p.get("unavailable_reason", ""))
		elif p.get("egress", false):
			tip = "使用时，问题与相关的工程内容会发送到该服务"
		else:
			tip = "在本机运行，内容不离开这台电脑"
		_providers.set_item_tooltip(idx, tip)
		if selected != null and str(selected) == _provider_ids[idx]:
			_providers.select(idx)
	_updating_providers = false
	_refresh_controls()


func selected_provider() -> String:
	var i := _providers.selected
	return _provider_ids[i] if i >= 0 and i < _provider_ids.size() else ""


func provider_count() -> int:
	return _provider_ids.size()


# ---- log --------------------------------------------------------------------------
func append(bbcode: String) -> void:
	end_answer()
	_log.append_text(bbcode + "\n")


func note(text: String, color := "gray") -> void:
	append("[color=%s]%s[/color]" % [color, escape(text)])


## Streamed model text: plain text, never interpreted as BBCode.
func append_delta(text: String) -> void:
	if not _answer_open:
		_answer_open = true
		_log.append_text("[b]GodotForge：[/b]")
	_log.append_text(escape(text))


func end_answer() -> void:
	if _answer_open:
		_answer_open = false
		_log.append_text("\n")


func log_text() -> String:
	return _log.get_parsed_text()


static func escape(text: String) -> String:
	return text.replace("[", "[lb]")


# ---- input ------------------------------------------------------------------------
func submit(text: String) -> void:
	_on_submit(text)


func _on_submit(text: String) -> void:
	text = text.strip_edges()
	if text.is_empty() or not _connected or _running:
		return
	_input.clear()
	append("[b]你：[/b]" + escape(text))
	send_requested.emit(text)


func press_cancel() -> void:
	if not _cancel_btn.disabled:
		_cancel_btn.pressed.emit()


func select_provider(provider_id: String) -> bool:
	var i := _provider_ids.find(provider_id)
	if i < 0 or _providers.is_item_disabled(i):
		return false
	_providers.select(i)
	_on_provider_item_selected(i)
	return true


func _on_provider_item_selected(index: int) -> void:
	if _updating_providers or index < 0 or index >= _provider_ids.size():
		return
	provider_selected.emit(_provider_ids[index])


func _on_new_conversation() -> void:
	append("[color=gray]—— 新对话 ——[/color]")
	new_conversation_requested.emit()


func _refresh_controls() -> void:
	_send_btn.disabled = not _connected or _running
	_input.editable = _connected
	_cancel_btn.disabled = not (_connected and _running)
	_providers.disabled = not _connected or _running or _provider_ids.is_empty()
	_new_btn.disabled = _running
