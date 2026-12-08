@tool
extends RefCounted
## README screenshots (scripts/readme_shots.ps1): one real task in Plan mode on a real model, in the sample project,
## in a 1600x900 editor window. At every card that waits for the developer the whole window is saved, then the
## card's primary option is pressed (the recommended answer, Confirm the plan, Apply, Allow for this session). At the
## end the changed script is shown with the AI's lines marked. The pictures go to GODOTFORGE_SHOTS_DIR; which ones
## the README uses is picked by hand.
##
## Not a test: nothing is asserted about the model's work. The report lists what happened, for the person choosing.

const UI := preload("res://addons/godotforge/ui.gd")
const SIZE := Vector2i(1600, 900)
const TASKS := {
	"en": "Add a double jump to the player: one more jump in the air, reset on landing",
	"zh": "给玩家加一个二段跳：在空中可以再跳一次，落地后恢复",
}
const MAX_SHOTS := 14

var plugin
var _states := {}
var _shots: Array = []
var _log: Array = []


func _init(p) -> void:
	plugin = p


func _note(text: String) -> void:
	_log.append(text)
	print("GodotForge README shots: " + text)


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _wait(cond: Callable, seconds := 30.0) -> bool:
	var until := Time.get_ticks_msec() + int(seconds * 1000)
	while Time.get_ticks_msec() < until:
		if cond.call():
			return true
		await plugin.get_tree().process_frame
	return cond.call()


func _pause(seconds: float) -> void:
	await plugin.get_tree().create_timer(seconds).timeout


func _shot(name: String) -> void:
	await _pause(0.8)   # layout, fonts and the scroll position settle
	var img: Image = EditorInterface.get_base_control().get_viewport().get_texture().get_image()
	var dir := OS.get_environment("GODOTFORGE_SHOTS_DIR")
	DirAccess.make_dir_recursive_absolute(dir)
	var file := "%02d_%s.png" % [_shots.size() + 1, name]
	img.save_png(dir.path_join(file))
	_shots.append(file)
	_note("saved " + file)


func _kind(dock, c: Control) -> String:
	if c == dock.question_card:
		return "question"
	if c == dock.plan_card:
		return "plan"
	if c == dock.exec_card:
		return "exec"
	if c == dock.txn_card:
		return "txn"
	if c == dock.card:
		return "step"
	return "other"


# The Dock shares its slot with the Inspector: bring its tab to the front.
func _show_dock(dock: Control) -> void:
	dock.custom_minimum_size.x = 420   # wide enough to read the cards in a README picture
	var child: Node = dock
	var p: Node = dock.get_parent()
	while p != null:
		if p is TabContainer:
			(p as TabContainer).current_tab = child.get_index()
			return
		child = p
		p = p.get_parent()


func run() -> Dictionary:
	var lang := OS.get_environment("GODOTFORGE_README_SHOTS")
	var dock = plugin.dock
	plugin.ipc.notification_received.connect(_on_note)
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_WINDOWED)
	DisplayServer.window_set_size(SIZE)
	DisplayServer.window_set_position((DisplayServer.screen_get_size() - SIZE) / 2)
	var efs := EditorInterface.get_resource_filesystem()
	await _wait(func(): return not efs.is_scanning(), 120.0)
	var main := str(ProjectSettings.get_setting("application/run/main_scene", ""))
	if main != "":
		EditorInterface.open_scene_from_path(main)
	EditorInterface.set_main_screen_editor("2D")
	_show_dock(dock)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 90.0)
	if not ok:
		_note("the Runtime did not connect")
		return {"ok": false, "log": _log}
	dock.select_provider("deepseek")
	await _wait(func(): return dock.selected_provider() == "deepseek" and not dock.is_running(), 15.0)
	dock.set_level("plan")
	await _frames(10)
	if OS.get_environment("GODOTFORGE_README_DRY") != "":
		# free layout check: no task is sent
		await _shot("setup")
		return {"ok": true, "language": lang, "state": "dry", "shots": _shots, "log": _log}
	var task: String = TASKS.get(lang, TASKS["en"])
	dock.type_input(task)
	dock._on_submit(task)
	var t0 := Time.get_ticks_msec()
	var sid := ""
	while Time.get_ticks_msec() - t0 < 15 * 60 * 1000:
		await _pause(0.5)
		if sid == "" and not plugin.session_id.is_empty():
			sid = plugin.session_id
		var c: Control = dock.pending_card()
		if c != null and c == dock._egress_box:
			_note("egress: allowed for DeepSeek")
			dock.press_egress(true)
			continue
		if c != null:
			var kind := _kind(dock, c)
			if _shots.size() < MAX_SHOTS:
				await _shot(kind)
			var b: Button = UI.button_for_key(c, 0)
			if b == null:
				_note("%s: no primary button" % kind)
				break
			_note("%s: pressed %s" % [kind, b.text])
			b.pressed.emit()
			await _pause(1.0)
			continue
		if sid != "" and _states.get(sid, "") in ["completed", "failed", "cancelled"] and not dock.is_running():
			break
	var state: String = _states.get(sid, "")
	_note("session %s ended: %s after %ds" % [sid, state, (Time.get_ticks_msec() - t0) / 1000])
	await _pause(1.5)
	await _shot("done")

	# the changed script, with the lines the AI wrote marked
	var script_path := "res://scripts/player.gd"
	if ResourceLoader.exists(script_path):
		EditorInterface.edit_script(load(script_path))
		EditorInterface.set_main_screen_editor("Script")
		await _frames(10)
		var se = EditorInterface.get_script_editor().get_current_editor()
		var ce: CodeEdit = se.get_base_editor() if se != null else null
		if ce != null:
			var marked: Array = plugin.touch.marked_lines(ce)
			if not marked.is_empty():
				ce.set_line_as_center_visible(int(marked[0]))
			_note("marked lines in player.gd: %s" % str(marked))
		await _shot("code")
	return {"ok": state == "completed", "language": lang, "state": state, "shots": _shots, "log": _log,
		"conversation": dock.log_text().right(8000), "generated_at": Time.get_datetime_string_from_system(true)}
