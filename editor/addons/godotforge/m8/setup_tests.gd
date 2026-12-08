@tool
extends RefCounted
## M8 first-run wizard in the real editor (scripts/m8_setup.ps1), with the real Runtime. The Runtime keeps keys in
## its in-process test store (GODOTFORGE_CREDENTIAL_STORE=memory), never in this machine's Credential Manager, and
## the key is a made-up value. Every step goes through the card's own controls. The developer's editor settings
## (setup done, selected provider) and this project's egress mode are put back at the end.

const SettingsEditor := preload("res://addons/godotforge/settings_editor.gd")
const KEY := "fake-wizard-key-0123456789abcdef"

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _wait(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M8 setup: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _entry(id: String) -> Dictionary:
	for p in plugin.providers:
		if str(p.get("id", "")) == id:
			return p
	return {}


## Wait for the card's next answer from the Runtime (the result line changes) and for provider.list after it.
func _answered(before: String) -> bool:
	var card = plugin.dock.setup_card
	var ok: bool = await _wait(func(): return card.result_text() != before, 10.0)
	await plugin.get_tree().create_timer(0.5).timeout
	return ok


func run() -> Dictionary:
	var dock = plugin.dock
	var card = dock.setup_card
	var es := EditorInterface.get_editor_settings()
	var saved_done = es.get_setting(plugin.SETUP_DONE_SETTING) if es.has_setting(plugin.SETUP_DONE_SETTING) else null
	var saved_provider = es.get_setting(plugin.PROVIDER_SETTING) if es.has_setting(plugin.PROVIDER_SETTING) else null

	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected to the Runtime", ok)
	await _wait(func(): return card.selected_service() != "", 5.0)
	_check("the Runtime offers the wizard (feature setup)", plugin.ipc.has_feature("setup"))
	_check("first run (FRONTEND.md 3.2): no settings open by themselves", not card.visible and not dock._settings.visible,
		{"card": card.visible, "page": dock._settings.visible})
	# the empty chat offers 打开设置 exactly when no model service works (here the test model does, so: off)
	dock.clear_conversation()
	dock.set_providers([{"id": "deepseek", "label": "DeepSeek", "model": "deepseek-chat", "kind": "cloud", "available": false,
		"egress": true, "unavailable_reason": "没有 API Key"}], "deepseek")
	await _wait(func(): return dock.start_hint_visible(), 3.0)
	_check("no usable model service and an empty chat: a line offers 打开设置", dock.start_hint_visible())
	dock.user_line("你好")
	await plugin.get_tree().process_frame
	dock._refresh_controls()
	_check("the line goes once the chat has something in it", not dock.start_hint_visible())
	dock.clear_conversation()
	plugin.refresh_providers()
	await _wait(func(): return dock.provider_count() > 1, 5.0)

	# ---- ⚙: Godot's Editor Settings, section Godotforge > 设置 (FRONTEND.md 3.2, 6) -----------------------
	var es0 := EditorInterface.get_editor_settings()
	_check("the section's placeholder setting is registered", es0.has_setting(SettingsEditor.setting()))
	var adv_before: bool = bool(es0.get_setting("_editor_settings_advanced_mode")) if es0.has_setting("_editor_settings_advanced_mode") else false
	await plugin.open_settings()
	var dlg: Window = SettingsEditor._dialog(plugin.get_tree().root)
	await _wait(func(): return dock.settings_lent(), 5.0)
	var holder: Node = dock.settings_page().get_parent()
	_check("⚙ opens Editor Settings at Godotforge > 设置 with GodotForge's settings page in it",
		plugin.last_settings_route == "editor" and dlg != null and dlg.visible and dock.settings_lent()
		and holder != null and holder.name == "GodotForgeSettings" and dlg.is_ancestor_of(holder)
		and dock.settings_page().is_visible_in_tree() and not dock._settings.visible,
		{"route": plugin.last_settings_route, "lent": dock.settings_lent(), "holder": str(holder.name) if holder else ""})
	var adv: CheckButton = SettingsEditor._advanced(dlg) if dlg != null else null
	_check("Advanced Settings is on while it shows (plugin settings only show there)", adv != null and adv.button_pressed)
	dock._setup_btn.pressed.emit()
	await plugin.get_tree().process_frame
	_check("the page works where it is: 🔑 opens the wizard inside Editor Settings, the Dock page stays closed",
		card.visible and card.is_visible_in_tree() and dlg.is_ancestor_of(card) and not dock._settings.visible)
	dock.show_setup(false)
	if dlg != null:
		dlg.hide()
	await _wait(func(): return not dock.settings_lent(), 5.0)
	_check("closing it gives the page back to the Dock and puts Advanced Settings back as it was",
		not dock.settings_lent() and dock.settings_page().get_parent() == dock._settings
		and (adv == null or adv.button_pressed == adv_before), {"lent": dock.settings_lent(), "advanced": adv.button_pressed if adv else null})
	dock.show_setup(true)
	_check("the Dock's own page still opens (the fallback and the wizard)", dock._settings.visible and card.visible)
	dock.show_setup(false)
	var egress_before: String = dock.egress_mode()

	# ---- a cloud service: no key yet -------------------------------------------------------------
	dock.show_setup(true)
	_check("the card lists the cloud services and the local model, not the test model",
		card.pick_service("deepseek") and card.pick_service("local") and not card.pick_service("fake"))
	card.pick_service("deepseek")
	_check("DeepSeek starts without a key: not available, 完成 disabled",
		not _entry("deepseek").get("available", true) and not card.can_finish(), _entry("deepseek"))

	card.type_key(KEY)
	var before: String = card.result_text()
	card.press_save_key()
	_check("the key field is emptied as soon as the key is sent", card.key_field_text() == "")
	ok = await _answered(before)
	var d := _entry("deepseek")
	_check("saved: the Runtime keeps it in the credential store and DeepSeek becomes available",
		ok and d.get("available", false) and str(d.get("credential_source", "")) == "credential_store", [card.result_text(), d])
	_check("the reply says where the key is, not what it is", not card.result_text().contains(KEY) and not str(d).contains(KEY))
	_check("完成 is enabled now", card.can_finish())

	card.type_key("short")
	_check("a key shorter than 8 characters cannot be saved", card._save_key.disabled)
	card.type_key("")

	# ---- egress choice from the card is the project's egress mode ----------------------------------
	card.pick_egress("redact")
	ok = await _wait(func(): return dock.egress_mode() == "redact", 10.0)
	_check("choosing 发送前脱敏 in the card sets this project's egress mode", ok, dock.egress_mode())

	# ---- the local model --------------------------------------------------------------------------
	card.pick_service("local")
	before = card.result_text()
	card.type_local("http://192.168.1.20:8080/v1", "m")
	ok = await _answered(before)
	_check("a local endpoint on another machine is refused", ok and card.result_text().contains("没有保存") and card.result_text().contains("本机"),
		card.result_text())
	before = card.result_text()
	card.type_local("http://127.0.0.1:18099/v1", "wizard-model")
	ok = await _answered(before)
	var l := _entry("local")
	_check("a loopback endpoint is saved; nothing listens there, so it is reported unavailable and 完成 stays disabled",
		ok and str(l.get("model", "")) == "wizard-model" and not l.get("available", true) and not card.can_finish(), [card.result_text(), l])

	# ---- finish with DeepSeek ----------------------------------------------------------------------
	card.pick_service("deepseek")
	card.press_finish()
	ok = await _wait(func(): return dock.selected_provider() == "deepseek" and es.has_setting(plugin.PROVIDER_SETTING) and str(es.get_setting(plugin.PROVIDER_SETTING)) == "deepseek", 10.0)
	_check("完成 selects the service, marks the wizard done and closes the card",
		ok and plugin.setup_done() and not card.visible, {"dock": dock.selected_provider(), "done": plugin.setup_done(), "visible": card.visible})
	dock._setup_btn.pressed.emit()
	_check("🔑 reopens it", card.visible)

	# ---- delete the key ----------------------------------------------------------------------------
	before = card.result_text()
	card.press_delete_key()
	ok = await _answered(before)
	d = _entry("deepseek")
	_check("删除 removes the saved key: DeepSeek is unavailable again",
		ok and not d.get("available", true) and d.get("credential_source") == null, [card.result_text(), d])

	# ---- an older Runtime: no wizard ---------------------------------------------------------------
	var feats: PackedStringArray = plugin.ipc.runtime_features
	plugin.ipc.runtime_features = PackedStringArray(["suggest", "execute", "touchpoints"])
	dock.set_setup_available(plugin.ipc.has_feature("setup"))
	dock.show_setup(true)
	_check("with a Runtime older than 2.12 the card and 🔑 are not offered", not card.visible and dock._setup_btn.disabled)
	plugin.ipc.runtime_features = feats
	dock.set_setup_available(true)
	dock.show_setup(false)

	# ---- the fallback: Editor Settings cannot be opened at the section ------------------------------------
	var prev_in_editor: bool = dock.settings_in_editor
	dock.settings_in_editor = false
	dock.open_settings()
	_check("without the Editor Settings route ⚙ opens the Dock's own page", dock._settings.visible)
	dock._settings_btn.button_pressed = false
	dock.settings_in_editor = prev_in_editor

	# ---- put the developer's settings back ---------------------------------------------------------
	plugin._on_egress_mode(egress_before)
	await _wait(func(): return dock.egress_mode() == egress_before, 10.0)
	if saved_done == null:
		es.erase(plugin.SETUP_DONE_SETTING)
	else:
		es.set_setting(plugin.SETUP_DONE_SETTING, saved_done)
	if saved_provider == null:
		es.erase(plugin.PROVIDER_SETTING)
	else:
		es.set_setting(plugin.PROVIDER_SETTING, saved_provider)
	_check("the project's egress mode is back to what it was", dock.egress_mode() == egress_before, egress_before)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
