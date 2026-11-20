@tool
extends VBoxContainer
## AgentDock (M1 G1-4, M2 G2-4, M3 G3-1 / G3-3): connection status, mode and model pickers, streamed
## answers, cancel, the question / plan / change-group / execution / validation cards, and the autonomy settings.
## The dock only renders and emits signals; plugin.gd talks to the Runtime.

const StepCard := preload("res://addons/godotforge/step_card.gd")
const QuestionCard := preload("res://addons/godotforge/question_card.gd")
const PlanCard := preload("res://addons/godotforge/plan_card.gd")
const AutonomyPanel := preload("res://addons/godotforge/autonomy_panel.gd")
const TxnCard := preload("res://addons/godotforge/txn_card.gd")
const ExecCard := preload("res://addons/godotforge/exec_card.gd")
const ValidationCard := preload("res://addons/godotforge/validation_card.gd")
const SetupCard := preload("res://addons/godotforge/setup_card.gd")
const MODES := ["ask", "suggest", "execute"]

signal send_requested(text: String)
signal cancel_requested()
signal provider_selected(provider_id: String)
signal new_conversation_requested()
signal audit_requested()                       # the current session's audit report (M5, A-11)
signal probe_install_requested()               # M6: after the developer confirmed (CP-IMPACT)
signal probe_remove_requested()
signal egress_allowed()
signal egress_declined()
signal egress_mode_changed(mode: String)     # confirm / redact / deny (M4)
signal egress_last_requested()
signal explain_error_requested(index: int)

var _status: Label
var _providers: OptionButton
var _new_btn: Button
var _log: RichTextLabel
var _input: LineEdit
var _send_btn: Button
var _cancel_btn: Button
var _deny_check: CheckBox
var _redact_check: CheckBox
var _last_btn: Button
var _egress_box: PanelContainer
var _egress_label: Label
var _setting_policy := false
var _errors_row: HBoxContainer
var _errors: OptionButton
var _explain_btn: Button
var _mode: OptionButton
var card   # step_card.gd: the latest change group
var txn_card   # txn_card.gd: the latest batch transaction (M4)
var _audit_btn: Button
var _probe_label: Label
var _probe_btn: Button
var _probe_installed := false
var probe_confirm: ConfirmationDialog   # CP-IMPACT: installing the probe writes project.godot
var question_card   # question_card.gd (M3)
var exec_card       # exec_card.gd: running project code needs the developer's authorization (M5)
var validation_card # validation_card.gd: run / cancel a validation, its report (M5)
var plan_card       # plan_card.gd (M3)
var autonomy        # autonomy_panel.gd (M3)
var _autonomy_btn: Button
var setup_card      # setup_card.gd: the first-run wizard (M8)
var _setup_btn: Button
var _waiting := false   # execute mode: the running session waits for the developer (a card above)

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
	_mode = OptionButton.new()
	_mode.add_item("问答")
	_mode.set_item_tooltip(0, "只读：解释、定位问题，不修改任何东西")
	_mode.add_item("建议")
	_mode.set_item_tooltip(1, "提出修改：先给你看 diff，由你决定是否应用")
	_mode.add_item("执行")
	_mode.set_item_tooltip(2, "实现一个功能：先问清楚、提出计划由你确认，再一步一步修改，每一步都先给你看")
	_mode.tooltip_text = "模式"
	_mode.item_selected.connect(func(_i): _update_explain_label())
	top.add_child(_mode)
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
	_audit_btn = Button.new()
	_audit_btn.text = "📄"
	_audit_btn.tooltip_text = "本会话的审计报告：需求、计划、问答、修改、验证、模型与费用"
	_audit_btn.pressed.connect(func(): audit_requested.emit())
	top.add_child(_audit_btn)
	_autonomy_btn = Button.new()
	_autonomy_btn.text = "⚙"
	_autonomy_btn.toggle_mode = true
	_autonomy_btn.tooltip_text = "自主度设置：每类操作自动 / 询问 / 禁止"
	_autonomy_btn.toggled.connect(func(on: bool): autonomy.visible = on)
	top.add_child(_autonomy_btn)
	_setup_btn = Button.new()
	_setup_btn.text = "🔑"
	_setup_btn.tooltip_text = "设置：模型服务与 API Key、本地模型地址、外发方式"
	_setup_btn.pressed.connect(func(): show_setup(not setup_card.visible))
	top.add_child(_setup_btn)
	add_child(top)

	setup_card = SetupCard.new()
	setup_card.visible = false
	setup_card.autonomy_requested.connect(func(): toggle_autonomy(true))
	add_child(setup_card)

	autonomy = AutonomyPanel.new()
	autonomy.visible = false
	add_child(autonomy)

	_deny_check = CheckBox.new()
	_deny_check.text = "禁止向云端模型发送本项目内容"
	_deny_check.tooltip_text = "开启后只能使用本地模型；对本项目生效"
	_deny_check.toggled.connect(func(on: bool):
		_redact_check.disabled = on or not _connected or _running
		if not _setting_policy:
			egress_mode_changed.emit(_egress_mode()))
	add_child(_deny_check)
	var erow2 := HBoxContainer.new()
	_redact_check = CheckBox.new()
	_redact_check.text = "发送前脱敏"
	_redact_check.tooltip_text = "发往云端模型之前替换密钥形样的字符串、邮箱、本机路径与 godotforge.toml 中自定义的规则（只影响发送的内容，不影响工程）"
	_redact_check.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_redact_check.toggled.connect(func(_on: bool):
		if not _setting_policy:
			egress_mode_changed.emit(_egress_mode()))
	erow2.add_child(_redact_check)
	_last_btn = Button.new()
	_last_btn.text = "最近发送的内容"
	_last_btn.tooltip_text = "在底部面板查看最近一次实际发往云端模型的内容（脱敏之后）"
	_last_btn.pressed.connect(func(): egress_last_requested.emit())
	erow2.add_child(_last_btn)
	add_child(erow2)

	_egress_box = PanelContainer.new()
	var ebox := VBoxContainer.new()
	_egress_label = Label.new()
	_egress_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_egress_label.custom_minimum_size = Vector2(200, 0)
	ebox.add_child(_egress_label)
	var erow := HBoxContainer.new()
	var allow := Button.new()
	allow.text = "允许并发送"
	allow.pressed.connect(func():
		_egress_box.visible = false
		_refresh_controls()
		egress_allowed.emit())
	erow.add_child(allow)
	var decline := Button.new()
	decline.text = "不发送"
	decline.pressed.connect(func():
		_egress_box.visible = false
		_refresh_controls()
		egress_declined.emit())
	erow.add_child(decline)
	ebox.add_child(erow)
	_egress_box.add_child(ebox)
	_egress_box.visible = false
	add_child(_egress_box)

	# S-01: pick a captured error and ask why
	_errors_row = HBoxContainer.new()
	_errors = OptionButton.new()
	_errors.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_errors.clip_text = true
	_errors.tooltip_text = "最近捕获的报错与警告"
	_errors_row.add_child(_errors)
	_explain_btn = Button.new()
	_explain_btn.text = "问为什么"
	_explain_btn.tooltip_text = "解释选中的这条报错"
	_explain_btn.pressed.connect(func():
		if _errors.selected >= 0:
			explain_error_requested.emit(_errors.selected))
	_errors_row.add_child(_explain_btn)
	_errors_row.visible = false
	add_child(_errors_row)

	question_card = QuestionCard.new()
	add_child(question_card)
	plan_card = PlanCard.new()
	add_child(plan_card)
	card = StepCard.new()
	add_child(card)
	txn_card = TxnCard.new()
	add_child(txn_card)
	exec_card = ExecCard.new()
	add_child(exec_card)
	validation_card = ValidationCard.new()
	add_child(validation_card)
	var prow := HBoxContainer.new()
	_probe_label = Label.new()
	_probe_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_probe_label.clip_text = true
	_probe_label.add_theme_color_override("font_color", Color(0.7, 0.7, 0.7))
	prow.add_child(_probe_label)
	_probe_btn = Button.new()
	_probe_btn.pressed.connect(func():
		if _probe_installed:
			probe_remove_requested.emit()
		else:
			probe_confirm.popup_centered())
	prow.add_child(_probe_btn)
	add_child(prow)
	probe_confirm = ConfirmationDialog.new()
	probe_confirm.title = "安装运行时探针"
	probe_confirm.dialog_text = ("在 project.godot 中注册一个自动加载项 GodotForgeProbe，让 AI 能观察从编辑器运行的游戏"
		+ "（读取属性、采样、按你的授权注入输入与临时调参）。\n\n· 只在从编辑器调试运行时工作，其他情况下不做任何事；\n"
		+ "· 从不写磁盘，临时调参只在这次运行中有效；\n· 导出的游戏中不包含它；\n· 禁用 GodotForge 插件时自动移除。")
	probe_confirm.dialog_autowrap = true
	probe_confirm.min_size = Vector2i(460, 0)
	probe_confirm.ok_button_text = "安装"
	probe_confirm.confirmed.connect(func(): probe_install_requested.emit())
	add_child(probe_confirm)
	set_probe_installed(false)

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


## Execute mode: the session is still running but waits for the developer (question, plan or step card).
## Cancel stays available; a new question cannot be sent until the task ends.
func set_waiting(waiting: bool) -> void:
	_waiting = waiting
	_refresh_controls()


func is_waiting() -> bool:
	return _waiting


func show_setup(on: bool) -> void:
	setup_card.visible = on and _setup_available


var _setup_available := false


## The wizard needs a Runtime that has it (feature "setup"); older ones are set up by environment variables.
func set_setup_available(on: bool) -> void:
	_setup_available = on
	if not on:
		setup_card.visible = false
	_refresh_controls()


func toggle_autonomy(on: bool) -> void:
	_autonomy_btn.button_pressed = on


## "ask", "suggest" or "execute".
func mode() -> String:
	return MODES[clampi(_mode.selected, 0, MODES.size() - 1)]


func set_mode(m: String) -> void:
	var i := MODES.find(m)
	if i >= 0:
		_mode.select(i)
		_update_explain_label()


## The error button follows the mode: ask -> "问为什么", suggest / execute -> "修复这条报错".
func _update_explain_label() -> void:
	if _explain_btn == null:
		return
	var fix := mode() != "ask"
	_explain_btn.text = "修复这条报错" if fix else "问为什么"
	_explain_btn.tooltip_text = "让 AI 提出修复（先给你看 diff，由你决定是否应用）" if fix else "解释选中的这条报错"


func explain_label() -> String:
	return _explain_btn.text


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
	setup_card.set_providers(providers, selected)
	_refresh_controls()


func selected_provider() -> String:
	var i := _providers.selected
	return _provider_ids[i] if i >= 0 and i < _provider_ids.size() else ""


func provider_enabled(provider_id: String) -> bool:
	var i := _provider_ids.find(provider_id)
	return i >= 0 and not _providers.is_item_disabled(i)


func provider_count() -> int:
	return _provider_ids.size()


## CP-EGRESS: first time this project's content would go to a cloud provider.
func show_egress_confirm(provider_label: String) -> void:
	_egress_label.text = ("首次向 %s 发送本项目内容，请确认。\n" % provider_label) \
		+ "会发送：你的问题；编辑器上下文（当前场景、选中节点、当前脚本路径与光标、最近报错）；" \
		+ "回答过程中模型读取的脚本、场景结构和工程文件列表。\n" \
		+ "不会发送：API Key；.env、私钥、证书等文件不会被索引或读取。\n" \
		+ "确认后，本项目使用该模型时不再询问；可随时勾选上方“禁止…”关闭外发。"
	_egress_box.visible = true
	_refresh_controls()


func is_egress_confirm_visible() -> bool:
	return _egress_box.visible


func press_egress(allow: bool) -> void:
	for b in _egress_box.get_child(0).get_child(1).get_children():
		if (b as Button).text == ("允许并发送" if allow else "不发送"):
			(b as Button).pressed.emit()


func set_egress_policy(mode: String) -> void:
	setup_card.set_egress(mode)
	_setting_policy = true
	_deny_check.button_pressed = mode == "deny"
	if mode != "deny":       # deny keeps the redact choice for when the project allows egress again
		_redact_check.button_pressed = mode == "redact"
	_setting_policy = false
	_refresh_controls()


func _egress_mode() -> String:
	if _deny_check.button_pressed:
		return "deny"
	return "redact" if _redact_check.button_pressed else "confirm"


func egress_mode() -> String:
	return _egress_mode()


## test helper: the same path as ticking the box
func set_redact(on: bool) -> void:
	_redact_check.button_pressed = on


func egress_denied() -> bool:
	return _deny_check.button_pressed


## Recent errors (newest first) for the S-01 picker.
func set_errors(errors: Array) -> void:
	var keep := _errors.selected
	_errors.clear()
	for e in errors:
		var file := str(e.get("file", ""))
		var where := "%s:%d" % [file.get_file(), int(e.get("line", 0))] if not file.is_empty() else ""
		var kind := "警告" if str(e.get("kind", "")) == "warning" else "报错"
		var label := "%s %s %s" % [kind, where, str(e.get("message", ""))]
		_errors.add_item(label.left(120))
		_errors.set_item_tooltip(_errors.item_count - 1, str(e.get("message", "")))
	if keep >= 0 and keep < _errors.item_count:
		_errors.select(keep)
	_errors_row.visible = not errors.is_empty()
	_refresh_controls()


func error_count() -> int:
	return _errors.item_count


func select_error(index: int) -> void:
	_errors.select(index)


func press_explain() -> void:
	if not _explain_btn.disabled:
		_explain_btn.pressed.emit()


func is_send_enabled() -> bool:
	return not _send_btn.disabled


func status_text() -> String:
	return _status.text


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
func set_probe_installed(on: bool) -> void:
	_probe_installed = on
	_probe_label.text = "运行时探针：" + ("已安装" if on else "未安装（AI 看不到运行中的游戏）")
	_probe_btn.text = "移除探针" if on else "安装探针…"
	_probe_btn.tooltip_text = "从 project.godot 移除 GodotForgeProbe" if on else "让 AI 能观察从编辑器运行的游戏（会先说明并请你确认）"


func probe_installed() -> bool:
	return _probe_installed


## Test helper: the same path as a click on 安装探针… / 移除探针.
func press_probe() -> void:
	_probe_btn.pressed.emit()


## Test helper: the same path as a click on 📄.
func press_audit() -> void:
	_audit_btn.pressed.emit()


func submit(text: String) -> void:
	_on_submit(text)


func _on_submit(text: String) -> void:
	text = text.strip_edges()
	if text.is_empty() or not _connected or _running or _egress_box.visible:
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
	var waiting := _egress_box.visible
	_send_btn.disabled = not _connected or _running or _waiting or waiting
	_deny_check.disabled = not _connected or _running
	_redact_check.disabled = not _connected or _running or _deny_check.button_pressed
	_last_btn.disabled = not _connected
	_input.editable = _connected
	_cancel_btn.disabled = not (_connected and (_running or _waiting))
	# the confirmation card is about the selected provider: no switching while it is shown
	_providers.disabled = not _connected or _running or waiting or _provider_ids.is_empty()
	_new_btn.disabled = _running or _waiting
	_mode.disabled = _running or _waiting
	_explain_btn.disabled = not _connected or _running or waiting or _errors.item_count == 0
	_setup_btn.disabled = not _connected or not _setup_available or _running or _waiting
