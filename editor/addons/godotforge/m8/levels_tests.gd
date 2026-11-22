@tool
extends RefCounted
## M8 execute permission levels in the real editor (scripts/m8_levels.ps1): the same kind of task in each level -
## manual, plan, auto - through the Dock, the real Runtime and the Fake model (tests/fixtures/m8_levels_fake_script.json).
## A scripted developer does only what the Dock asks of them, and every decision is counted:
##   manual  every change group is reviewed                             -> 1 decision for 1 change
##   plan    the questions together, then the plan; the change applies -> 2 decisions
##   auto    the plan confirms itself, the change applies; only the project.godot change asks -> 1 decision
## Also: Shift+Tab cycles the levels and the choice is kept in the editor settings.

const DIR := "res://m8_levels"
const SCRIPT := "res://m8_levels/mover.gd"
const TEXT := "extends Node2D\n\nvar speed := 200.0\n\n\nfunc _process(delta: float) -> void:\n\tposition.x += speed * delta\n"

var plugin
var checks: Array = []
var decisions: Array = []


func _init(p) -> void:
	plugin = p


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M8 levels: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _wait(cond: Callable, timeout := 15.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


## The script as the editor holds it (changes stay in the editor buffer, unsaved).
func _buffer() -> String:
	var scripts: Array = EditorInterface.get_script_editor().get_open_scripts()
	var editors: Array = EditorInterface.get_script_editor().get_open_script_editors()
	for i in scripts.size():
		if scripts[i].resource_path == SCRIPT and i < editors.size():
			return (editors[i].get_base_editor() as CodeEdit).text
	return FileAccess.get_file_as_string(SCRIPT)


## The scripted developer: does what the Dock waits for, counting each decision. Returns when the task has ended.
func _developer(choose_reject_for_impact := false) -> bool:
	var dock = plugin.dock
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 40000:
		await plugin.get_tree().create_timer(0.3).timeout
		if not dock.is_running() and not dock.is_waiting():
			return true
		var pending = dock.pending_card()
		if pending == null:
			continue
		if pending == dock.question_card:
			decisions.append("question:" + ("batch" if dock.question_card.is_batch() else "single"))
			dock.question_card.press_send()   # every question with its recommended option
		elif pending == dock.plan_card:
			decisions.append("plan")
			dock.plan_card.press("confirm")
		elif pending == dock.card:
			var cp := str(dock.card.step.get("policy", {}).get("checkpoint", ""))
			decisions.append("step" + (":" + cp if cp != "" else ""))
			dock.card.press("reject" if choose_reject_for_impact and cp == "CP-IMPACT" else "apply")
		elif pending == dock.exec_card:
			decisions.append("exec")
			dock.exec_card.press_allow()
		await plugin.get_tree().create_timer(0.4).timeout
	return false


func _enter() -> InputEventKey:
	var e := InputEventKey.new()
	e.keycode = KEY_ENTER
	e.pressed = true
	return e


func _shift_tab() -> InputEventKey:
	var e := InputEventKey.new()
	e.keycode = KEY_TAB
	e.shift_pressed = true
	e.pressed = true
	return e


func _task(level: String, text: String, reject_impact := false) -> Array:
	var dock = plugin.dock
	decisions = []
	dock.set_level(level)
	plugin.session_id = ""   # each level in its own conversation
	dock.submit(text)
	await _wait(func(): return dock.is_running() or dock.is_waiting(), 10.0)
	var ok: bool = await _developer(reject_impact)
	_check("%s: the task ended" % level, ok, dock.log_text().right(300))
	return decisions


func run() -> Dictionary:
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var saved_level = es.get_setting(plugin.LEVEL_SETTING) if es.has_setting(plugin.LEVEL_SETTING) else null
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(DIR))
	var f := FileAccess.open(SCRIPT, FileAccess.WRITE)
	f.store_string(TEXT)
	f.close()
	var efs := EditorInterface.get_resource_filesystem()
	await _wait(func(): return not efs.is_scanning(), 30.0)
	efs.scan()
	await _wait(func(): return efs.get_file_type(SCRIPT) != "", 20.0)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 30.0)
	_check("setup: connected; the Runtime has levels and batched questions", ok and plugin.ipc.has_feature("levels")
		and plugin.ipc.has_feature("ask_batch"))
	_check("the Dock runs execute mode; the header picker is the level", dock.mode() == "execute"
		and dock._mode.get_item_text(0) == "手动" and dock._mode.get_item_text(2) == "自动")
	var saved_provider = es.get_setting(plugin.PROVIDER_SETTING) if es.has_setting(plugin.PROVIDER_SETTING) else null
	dock.select_provider("fake")   # the scripted model, whatever the editor settings remember
	await _wait(func(): return dock.selected_provider() == "fake" and not dock.is_running(), 10.0)
	EditorInterface.edit_script(load(SCRIPT))
	await plugin.get_tree().create_timer(0.5).timeout

	# ---- manual -------------------------------------------------------------------------------------
	var d := await _task("manual", "把速度改成 300")
	_check("manual: one change -> one review, no plan", d == ["step"], d)
	_check("manual: the change is in the editor", _buffer().contains("var speed := 300.0"), _buffer().left(80))

	# ---- plan ---------------------------------------------------------------------------------------
	d = await _task("plan", "把速度调快一些")
	_check("plan: the questions in one card, then the plan; the change applied by itself", d == ["question:batch", "plan"], d)
	_check("plan: the recommended answers went to the model and the change is in", _buffer().contains("var speed := 400.0"))
	_check("plan: the step card did not wait (applied as planned)", dock.card.state() == "APPLIED")

	# ---- auto ---------------------------------------------------------------------------------------
	d = await _task("auto", "速度改 500，再加一个冲刺键", true)
	_check("auto: only the project.godot change asked; the plan confirmed itself", d == ["step:CP-IMPACT"], d)
	_check("auto: the script change applied without asking", _buffer().contains("var speed := 500.0"))
	_check("auto: the rejected project.godot change was not made", not InputMap.has_action("m8_levels_dash")
		and not ProjectSettings.has_setting("input/m8_levels_dash"))
	_check("auto: the plan is shown as progress, never as a decision", dock.plan_card.state() in ["CONFIRMED", "COMPLETED"])

	# ---- Shift+Tab and the setting --------------------------------------------------------------------
	dock.set_level("manual")
	dock._input.gui_input.emit(_shift_tab())
	_check("Shift+Tab: manual -> plan, kept in the editor settings", dock.level() == "plan"
		and str(es.get_setting(plugin.LEVEL_SETTING)) == "plan")
	dock._input.gui_input.emit(_shift_tab())
	_check("Shift+Tab: plan -> auto; the hint warns", dock.level() == "auto" and dock._hint.text.contains("自动："), dock._hint.text)
	dock._input.gui_input.emit(_shift_tab())
	_check("Shift+Tab: auto -> manual", dock.level() == "manual")

	# ---- put things back ------------------------------------------------------------------------------
	if saved_provider == null:
		es.erase(plugin.PROVIDER_SETTING)
	else:
		es.set_setting(plugin.PROVIDER_SETTING, saved_provider)
	if saved_level == null:
		es.erase(plugin.LEVEL_SETTING)
	else:
		es.set_setting(plugin.LEVEL_SETTING, saved_level)
	# ---- past conversations through the real Runtime (2.13, FRONTEND.md 4.2) ----------------------------
	var current_before: String = plugin.session_id
	dock._history_btn.button_pressed = true
	var listed: bool = await _wait(func(): return dock.history_rows().size() >= 3, 10.0)
	var rows: Array = dock.history_rows()
	_check("🕘: the three conversations of this run are listed, newest first; the current one is marked",
		listed and dock.history_visible() and rows[0]["session_id"] == current_before and rows[0]["disabled"]
		and rows[0]["text"] == "速度改 500，再加一个冲刺键" and rows.back()["text"] == "把速度改成 300", rows)
	var oldest: Dictionary = rows.back()
	dock.press_history_row(rows.size() - 1)
	var opened: bool = await _wait(func(): return plugin.session_id == oldest["session_id"] and dock.conversation_title() == oldest["text"], 10.0)
	_check("opening the oldest: the chat is rebuilt from it (its words, the answer, the card outcome) and continues it",
		opened and not dock.history_visible() and dock.log_text().contains("❯ " + str(oldest["text"]))
		and dock.log_text().contains("●") and dock.log_text().contains("修改组"), dock.log_text().left(300))
	dock._on_new_conversation()
	_check("＋ afterwards: an empty chat, no conversation selected", plugin.session_id == ""
		and dock.log_text().strip_edges() == "" and dock.conversation_title() == "新对话")

	# ---- classdb.describe (2.14, AGENT.md 7.1): classes the engine reference does not know --------------
	var CD = load("res://addons/godotforge/classdb_describe.gd")
	if ClassDB.class_exists("GfIndexScanner"):
		var gf: Dictionary = CD.describe({"name": "GfIndexScanner"})["result"]
		_check("classdb.describe: the EditorHost GDExtension class, with its methods", gf["kind"] == "engine_class"
			and gf.get("api_type") in ["extension", "editor_extension"] and not gf.get("methods", []).is_empty(), gf)
	var tm: Dictionary = CD.describe({"name": "Timer"})["result"]
	_check("classdb.describe: an engine class (core), its own members only", tm["kind"] == "engine_class"
		and tm.get("api_type") == "core" and tm["inherits"] == "Node" and "start(time_sec: float) -> void" in tm["methods"]
		and "signal timeout()" in tm["signals"] and not ("add_child" in str(tm["methods"])), tm)
	var none: Dictionary = CD.describe({"name": "NoSuchClassAnywhere"})["result"]
	_check("classdb.describe: an unknown name is kind none", none["kind"] == "none", none)

	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
