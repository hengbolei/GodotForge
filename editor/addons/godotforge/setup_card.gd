@tool
extends PanelContainer
## First-run wizard (M8, P8-2): pick a model service, give it a key (saved by the Runtime in the OS credential
## store - this card never keeps it: the field is cleared as soon as it is sent) or the local endpoint, choose
## how project content may leave this machine, then finish. Shown on the first connection; ⚙ → 模型服务与 API Key reopens it.

const UI := preload("res://addons/godotforge/ui.gd")

signal key_submitted(provider_id: String, api_key: String)
signal key_delete_requested(provider_id: String)
signal local_submitted(base_url: String, model: String)
signal egress_chosen(mode: String)
signal autonomy_requested()
signal finished(provider_id: String)
signal closed()

const EGRESS := ["confirm", "redact", "deny"]

var _service: OptionButton
var _ids: Array[String] = []
var _kinds: Dictionary = {}       # id -> "cloud" / "local"
var _entries: Dictionary = {}     # id -> provider.list entry
var _cloud_box: VBoxContainer
var _key: LineEdit
var _key_state: Label
var _save_key: Button
var _delete_key: Button
var _local_box: VBoxContainer
var _url: LineEdit
var _model: LineEdit
var _egress: OptionButton
var _result: Label
var _finish: Button
var _busy := false


func _init() -> void:
	name = "SetupCard"
	UI.card_style(self, true)
	var box := VBoxContainer.new()
	add_child(box)
	var head := Label.new()
	head.text = UI.t("开始使用 GodotForge")
	head.add_theme_color_override("font_color", UI.INK)
	box.add_child(head)

	var s1 := HBoxContainer.new()
	var l1 := Label.new()
	l1.text = UI.t("1. 模型服务")
	s1.add_child(l1)
	_service = OptionButton.new()
	_service.fit_to_longest_item = false   # its longest item must not widen the Dock
	_service.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_service.clip_text = true
	_service.item_selected.connect(func(_i): _show_service())
	s1.add_child(_service)
	box.add_child(s1)

	_cloud_box = VBoxContainer.new()
	_key_state = Label.new()
	_key_state.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_key_state.add_theme_color_override("font_color", UI.DIM)
	_cloud_box.add_child(_key_state)
	var krow := HBoxContainer.new()
	_key = LineEdit.new()
	_key.secret = true
	_key.placeholder_text = UI.t("粘贴 API Key")
	_key.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_key.text_submitted.connect(func(_t): _submit_key())
	_key.text_changed.connect(func(_t): _refresh())
	krow.add_child(_key)
	_save_key = Button.new()
	_save_key.text = UI.t("保存")
	_save_key.tooltip_text = UI.t("保存到 Windows 凭据管理器（GodotForge:<变量名>），不写入任何文件")
	_save_key.pressed.connect(_submit_key)
	krow.add_child(_save_key)
	_delete_key = Button.new()
	_delete_key.text = UI.t("删除")
	_delete_key.tooltip_text = UI.t("从 Windows 凭据管理器删除已保存的密钥")
	_delete_key.pressed.connect(func():
		var pid := selected_service()
		if not pid.is_empty():
			_set_busy(true)
			key_delete_requested.emit(pid))
	krow.add_child(_delete_key)
	_cloud_box.add_child(krow)
	box.add_child(_cloud_box)

	_local_box = VBoxContainer.new()
	var lnote := Label.new()
	lnote.text = UI.t("本机运行的 OpenAI 兼容服务（如 llama-server），内容不离开这台电脑；只接受 127.0.0.1 / localhost。")
	lnote.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	lnote.add_theme_color_override("font_color", UI.DIM)
	_local_box.add_child(lnote)
	var lrow := HBoxContainer.new()
	_url = LineEdit.new()
	_url.placeholder_text = "http://127.0.0.1:8080/v1"
	_url.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_url.size_flags_stretch_ratio = 2.0
	lrow.add_child(_url)
	_model = LineEdit.new()
	_model.placeholder_text = UI.t("模型名")
	_model.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	lrow.add_child(_model)
	var save_local := Button.new()
	save_local.text = UI.t("保存并检测")
	save_local.pressed.connect(_submit_local)
	lrow.add_child(save_local)
	_local_box.add_child(lrow)
	box.add_child(_local_box)

	var s2 := HBoxContainer.new()
	var l2 := Label.new()
	l2.text = UI.t("2. 本项目内容外发")
	s2.add_child(l2)
	_egress = OptionButton.new()
	_egress.fit_to_longest_item = false   # its longest item must not widen the Dock
	_egress.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_egress.clip_text = true
	_egress.add_item(UI.t("允许，每个云端模型首次使用时确认"))
	_egress.add_item(UI.t("允许，发送前脱敏"))
	_egress.add_item(UI.t("禁止，只用本地模型"))
	_egress.item_selected.connect(func(i: int):
		if not _busy:
			egress_chosen.emit(EGRESS[i]))
	s2.add_child(_egress)
	box.add_child(s2)

	var s3 := HBoxContainer.new()
	var l3 := Label.new()
	l3.text = UI.t("3. 自主度：默认每次修改都先问你")
	l3.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	l3.clip_text = true
	s3.add_child(l3)
	var auto_btn := Button.new()
	auto_btn.text = UI.t("调整…")
	auto_btn.tooltip_text = UI.t("打开自主度设置：每类操作自动 / 询问 / 禁止")
	auto_btn.pressed.connect(func(): autonomy_requested.emit())
	s3.add_child(auto_btn)
	box.add_child(s3)

	_result = Label.new()
	_result.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	box.add_child(_result)

	var end := HBoxContainer.new()
	end.alignment = BoxContainer.ALIGNMENT_END
	var later := Button.new()
	later.text = UI.t("稍后")
	later.tooltip_text = UI.t("关闭；之后可以在 ⚙ → 模型服务与 API Key 中重新打开")
	later.pressed.connect(func():
		visible = false
		closed.emit())
	end.add_child(later)
	_finish = UI.primary(Button.new())
	_finish.text = UI.t("完成")
	_finish.pressed.connect(func():
		var pid := selected_service()
		if not pid.is_empty():
			finished.emit(pid))
	end.add_child(_finish)
	box.add_child(end)
	_show_service()


## providers: provider.list entries (the test provider is left out); selected: the id in use, or null.
func set_providers(providers: Array, selected) -> void:
	var keep := selected_service()
	if keep.is_empty() and selected != null:
		keep = str(selected)
	_service.clear()
	_ids.clear()
	_kinds.clear()
	_entries.clear()
	for p in providers:
		var kind := str(p.get("kind", ""))
		if kind != "cloud" and kind != "local":
			continue
		var pid := str(p.get("id", ""))
		var ok: bool = p.get("available", false)
		_service.add_item(UI.t("%s%s · %s（%s）") % ["✓ " if ok else "", str(p.get("label", pid)), str(p.get("model", "")),
			UI.t("本地") if kind == "local" else UI.t("云端")])
		_ids.append(pid)
		_kinds[pid] = kind
		_entries[pid] = p
		if pid == keep:
			_service.select(_ids.size() - 1)
	if _service.selected < 0 and not _ids.is_empty():
		_service.select(0)
	_show_service()


func set_egress(mode: String) -> void:
	_busy = true
	_egress.select(maxi(EGRESS.find(mode), 0))
	_busy = false


func selected_service() -> String:
	var i := _service.selected
	return _ids[i] if i >= 0 and i < _ids.size() else ""


## The Runtime's answer to set_key / delete_key / configure_local: ok, and a line for the developer.
func show_result(ok: bool, text: String) -> void:
	_set_busy(false)
	_result.text = text
	_result.add_theme_color_override("font_color", UI.OK if ok else UI.ERROR)


func result_text() -> String:
	return _result.text


func _submit_key() -> void:
	var pid := selected_service()
	var key := _key.text.strip_edges()
	_key.text = ""          # the card never keeps the key, whatever the outcome
	if pid.is_empty() or key.is_empty():
		return
	_set_busy(true)
	key_submitted.emit(pid, key)


func _submit_local() -> void:
	var url := _url.text.strip_edges()
	var model := _model.text.strip_edges()
	_set_busy(true)
	local_submitted.emit(url if not url.is_empty() else _url.placeholder_text, model if not model.is_empty() else "local")


func _set_busy(on: bool) -> void:
	_busy = on
	_refresh()


func _show_service() -> void:
	var pid := selected_service()
	var kind := str(_kinds.get(pid, ""))
	_cloud_box.visible = kind == "cloud"
	_local_box.visible = kind == "local"
	var p: Dictionary = _entries.get(pid, {})
	if kind == "cloud":
		var src = p.get("credential_source")
		_key_state.text = {"env": UI.t("已从环境变量读取密钥（优先于这里保存的）。"), "credential_store": UI.t("已保存密钥（Windows 凭据管理器）。")}.get(
			str(src) if src != null else "", UI.t("需要 API Key：在服务商的控制台创建，粘贴到这里。")) \
			+ UI.t(" 使用时，问题与相关的工程内容会发送到该服务。")
	elif kind == "local":
		if _model.text.is_empty() and p.has("model"):
			_model.text = str(p["model"])
	_refresh()


func _refresh() -> void:
	var pid := selected_service()
	var p: Dictionary = _entries.get(pid, {})
	_save_key.disabled = _busy or _key.text.strip_edges().length() < 8
	_delete_key.disabled = _busy or str(p.get("credential_source", "")) != "credential_store"
	_finish.disabled = _busy or not p.get("available", false)
	_finish.tooltip_text = "" if p.get("available", false) else UI.t("这个服务还不可用：%s") % str(p.get("unavailable_reason", ""))


# ---- test helpers: the same paths as typing and clicking ----------------------------------------
func pick_service(provider_id: String) -> bool:
	var i := _ids.find(provider_id)
	if i < 0:
		return false
	_service.select(i)
	_show_service()
	return true


func type_key(text: String) -> void:
	_key.text = text
	_refresh()


func key_field_text() -> String:
	return _key.text


func press_save_key() -> void:
	_save_key.pressed.emit()


func press_delete_key() -> void:
	_delete_key.pressed.emit()


func type_local(url: String, model: String) -> void:
	_url.text = url
	_model.text = model
	_submit_local()


func can_finish() -> bool:
	return not _finish.disabled


func press_finish() -> void:
	_finish.pressed.emit()


func pick_egress(mode: String) -> void:
	_egress.select(EGRESS.find(mode))
	_egress.item_selected.emit(EGRESS.find(mode))
