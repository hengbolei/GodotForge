@tool
extends RefCounted
## M1 Dock test (scripts/m1_dock.ps1): drives the real Dock against a Runtime that uses the
## Fake Provider script written by the test script. Checks streaming, BBCode safety, follow-up,
## cancel, provider switch (and that the saved choice is restored), new conversation.

const ANSWER1 := "res://player.gd:6 每帧把 velocity 设为 ZERO。注意 [b]这不是粗体[/b]。"
const ANSWER2_HEAD := "下面详细解释"
const S01 := preload("res://addons/godotforge/m1/s01.gd")

var plugin
var checks: Array = []
var _deltas := 0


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
	print("GodotForge dock test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _set_policy(egress: Dictionary) -> void:
	var done := [false]
	var settable := {}
	for k in ["mode", "granted"]:   # policy.get also reports read-only fields (redact_rules, M4)
		if egress.has(k):
			settable[k] = egress[k]
	plugin.ipc.request("policy.update", {"egress": settable, "origin": {"kind": "ui", "widget": "dock_test", "action": "reset"}},
		func(_m): done[0] = true)
	await _wait(func(): return done[0], 5.0)
	plugin.refresh_providers()


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "text_delta":
		_deltas += 1


func run() -> Dictionary:
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)

	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("connected and provider list shown", ok, dock.provider_count())
	# start from a clean egress policy for this project; the original is restored at the end
	var policy := [null]
	plugin.ipc.request("policy.get", {}, func(m): policy[0] = m.get("result", {}).get("egress"))
	await _wait(func(): return policy[0] != null, 5.0)
	var original_policy = policy[0]
	await _set_policy({"mode": "confirm", "granted": []})
	_check("default provider selected in picker", dock.selected_provider() == "fake", dock.selected_provider())
	var gated: Dictionary = await plugin.executor.invoke({"tool": "debug.undo", "arguments": {}})
	_check("debug.* tools refused outside test runs (G2-1)", not gated.get("ok", true) and gated.get("gf_code") == "UNSUPPORTED_OPERATION", gated.get("message"))
	if OS.get_environment("GODOTFORGE_TEST_NO_EXTENSION") == "1":
		# G1-1: without the EditorHost extension only the project index is lost
		ok = await _wait(func(): return dock.status_text().contains("工程索引不可用"), 5.0)
		_check("without EditorHost: Dock says the project index is unavailable", ok and plugin.scanner == null, dock.status_text())

	# 1. streamed answer, rendered as plain text (model output is not BBCode)
	dock.submit("为什么角色不动？")
	_check("running state shown while answering", await _wait(func(): return dock.is_running(), 5.0))
	ok = await _wait(func(): return not dock.is_running(), 20.0)
	var text: String = dock.log_text()
	_check("streamed answer completed", ok and text.contains(ANSWER1), _deltas)
	_check("answer arrived in several deltas", _deltas > 1, _deltas)
	_check("tool use is shown, under the answer (⎿ … ✓)", text.contains("⎿ 查看 script.read ✓"), text.right(300))
	_check("model text is not interpreted as BBCode", text.contains("[b]这不是粗体[/b]"))
	var sid: String = plugin.session_id
	_check("conversation id kept for follow-ups", not sid.is_empty(), sid)

	# 2. follow-up in the same conversation, cancelled mid-stream
	var before := _deltas
	dock.submit("再详细解释一下")
	ok = await _wait(func(): return _deltas >= before + 2, 10.0)
	dock.press_cancel()
	ok = ok and await _wait(func(): return not dock.is_running(), 10.0)
	text = dock.log_text()
	_check("cancel stops the answer", ok and text.contains("已取消"))
	_check("partial answer stays visible", text.contains(ANSWER2_HEAD), text.right(160))
	_check("follow-up used the same conversation", plugin.session_id == sid, plugin.session_id)
	var after_cancel := _deltas
	await plugin.get_tree().create_timer(0.5).timeout
	_check("no text after cancel", _deltas == after_cancel, _deltas - after_cancel)

	# 3b. S-01 UI: a genuine script error appears in the picker; "问为什么" asks about exactly that error
	S01.trigger_error()
	ok = await _wait(func(): return S01.find_error(plugin) >= 0, 5.0)
	_check("captured script error listed in the Dock picker", ok, dock.error_count())
	dock._on_new_conversation()
	before = _deltas
	dock.set_mode("ask")   # S-01 is a read-only question; the Dock itself runs execute mode since M8
	dock.select_error(S01.find_error(plugin))
	dock.press_explain()
	ok = await _wait(func(): return dock.log_text().contains("为什么会出现这条报错？"), 5.0)
	ok = ok and await _wait(func(): return not dock.is_running() and _deltas > before, 15.0)
	var asked: String = dock.log_text()
	_check("asking about the picked error sends its message and location",
		ok and asked.contains("take_damage") and asked.contains("%s:%d" % [S01.PROBE_PATH, S01.ERROR_LINE]), asked.right(160))
	S01.remove_probe()
	dock.set_mode("execute")

	# 3. switch provider from the picker; the choice is saved in editor settings
	ok = dock.select_provider("deepseek")
	ok = ok and await _wait(func(): return dock.log_text().contains("已切换到 DeepSeek"), 5.0)
	_check("provider switched from the picker", ok)
	_check("choice saved in editor settings", str(es.get_setting(plugin.PROVIDER_SETTING)) == "deepseek")
	ok = await _wait(func(): return dock.selected_provider() == "deepseek", 5.0)
	_check("picker reflects the Runtime's selection", ok, dock.selected_provider())

	# 4. egress: first-time confirmation for a cloud provider (DeepSeek points at a dead local port in this test)
	before = _deltas
	dock.submit("这个工程有哪些场景？")
	ok = await _wait(func(): return dock.is_egress_confirm_visible(), 5.0)
	_check("cloud provider asks for confirmation before sending", ok and not dock.is_running())
	dock.press_egress(false)
	ok = await _wait(func(): return dock.log_text().contains("未发送"), 5.0)
	_check("declining sends nothing", ok and not dock.is_egress_confirm_visible() and _deltas == before)
	dock.submit("这个工程有哪些场景？")
	await _wait(func(): return dock.is_egress_confirm_visible(), 5.0)
	dock.press_egress(true)
	ok = await _wait(func(): return dock.log_text().contains("已允许本项目向 DeepSeek"), 5.0)
	ok = ok and await _wait(func(): return dock.log_text().contains("未完成"), 20.0)
	_check("allowing remembers the grant and sends the held question", ok, dock.log_text().right(120))
	# project switch
	dock._deny_check.button_pressed = true
	ok = await _wait(func(): return not dock.provider_enabled("deepseek") and dock.log_text().contains("已禁止外发"), 5.0)
	_check("project switch disables cloud providers", ok and dock.provider_enabled("fake"))
	dock._deny_check.button_pressed = false
	ok = await _wait(func(): return dock.provider_enabled("deepseek"), 5.0)
	_check("switch off re-enables them", ok)
	await _set_policy(original_policy if original_policy != null else {"mode": "confirm", "granted": []})

	# 5. new conversation
	dock._on_new_conversation()
	_check("new conversation clears the conversation id", plugin.session_id.is_empty())

	if not DisplayServer.get_name() == "headless":
		# The dock shares a tab container with the Inspector; bring it to the front for the picture.
		var parent: Node = dock.get_parent()
		while parent != null and not (parent is TabContainer):
			parent = parent.get_parent()
		if parent is TabContainer:
			var node: Node = dock
			while node.get_parent() != parent:
				node = node.get_parent()
			parent.current_tab = node.get_index()
		await plugin.get_tree().create_timer(0.5).timeout
		var img: Image = EditorInterface.get_base_control().get_viewport().get_texture().get_image()
		if parent is TabContainer:   # keep only the dock panel
			var r := Rect2i((parent as Control).get_global_rect())
			img = img.get_region(r.intersection(Rect2i(Vector2i.ZERO, img.get_size())))
		var shot := ProjectSettings.globalize_path("res://").path_join("../docs/m1/dock_screenshot.png").simplify_path()
		img.save_png(shot)

	# restore the developer's own setting
	if had_saved:
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	plugin.ipc.notification_received.disconnect(_on_note)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
