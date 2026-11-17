@tool
extends RefCounted
## M6 exit criteria in the real editor (scripts/m6_feel.ps1): a feel problem explained from the running game's curves,
## and a runtime tuning written back only through the developer's review.
## The project has res://m6_feel/ (benchmarks/fixtures/m6_feel: a jump with launch speed -320 against gravity 2600 -
## a peak of about 20 pixels, on the ground again after a quarter of a second). The model (the Fake Provider's script,
## or a real one) works in execute mode; the scripted developer allows running project code for the session, answers
## with the recommended option, confirms the plan and applies every step. An independent judge measures the jump
## itself before and after (the developer runs the game, presses Space, samples the height).

const DIR := "res://m6_feel"
const MAIN := "res://m6_feel/main.tscn"
const PLAYER_SCENE := "res://m6_feel/player.tscn"
const ProbeControl := preload("res://addons/godotforge/probe_control.gd")
const TASK := "res://m6_feel/main.tscn 里玩家的跳跃感觉太沉了：跳不高，落得也快。先运行游戏，看看跳跃过程中的数值，" \
	+ "用数据解释为什么沉；再把它调得轻快一些（跳起高度至少 60 像素）。调参写回之前先给我看。"

var plugin
var checks: Array = []
var _log: Array = []
var _states := {}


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
	print("GodotForge M6 feel: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))
	if method == "task.event" and params.get("type", "") == "tool_finished":
		_log.append("TOOL " + str(params.get("message", "")))
	if method in ["ask.question", "plan.proposed", "step.proposed", "exec.request"]:
		_log.append("%s %s" % [method, JSON.stringify(params).left(400)])


func _needs_developer(sid: String) -> bool:
	var dock = plugin.dock
	if _states.get(sid, "") in ["completed", "failed", "cancelled"]:
		return true
	if dock.exec_card.visible and dock.exec_card.state() == "WAITING":
		return true
	if dock.question_card.visible and dock.question_card.state() == "WAITING":
		return true
	if dock.plan_card.visible and dock.plan_card.state() == "PROPOSED":
		return true
	return dock.card.visible and dock.card.state() == "PROPOSED"


## The judge: the developer runs main.tscn, presses Space once, and the probe samples the player's height.
## Returns the peak height in pixels (how far above the starting point the player got), or -1.
func _measure_jump() -> float:
	var bridge = plugin.bridge
	if bridge.running():
		EditorInterface.stop_playing_scene()
		await _wait(func(): return not bridge.running(), 10.0)
	EditorInterface.save_all_scenes()
	EditorInterface.play_custom_scene(MAIN)
	if not await _wait(func(): return bridge.probe_connected(), 30.0):
		return -1.0
	var r: Dictionary = await bridge.request("inject_input", {"steps": [{"do": "wait", "frames": 20}, {"do": "press", "keys": ["Space"], "frames": 2},
		{"do": "wait", "frames": 90}], "sample": {"targets": [{"node_path": "Player", "property": "position", "component": "y"}],
		"hz": 60, "seconds": 1.8}}, 20.0)
	EditorInterface.stop_playing_scene()
	await _wait(func(): return not bridge.running(), 10.0)
	if not r.get("ok", false):
		return -1.0
	var s: Dictionary = r["result"]["series"][0]
	return float(s["first"]) - float(s["min"])


## player.gd as the developer sees it (the open buffer, else the file).
func _script_text() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(DIR + "/player.gd")
	return ce.text if ce != null else FileAccess.get_file_as_string(DIR + "/player.gd")


func _saved_value(prop: String) -> String:
	var text := FileAccess.get_file_as_string(PLAYER_SCENE)
	for line in text.split("\n"):
		if line.begins_with(prop + " = "):
			return line.substr(prop.length() + 3)
	return ""


func run() -> Dictionary:
	var provider_id := OS.get_environment("GODOTFORGE_TEST_M6_FEEL")
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	EditorInterface.get_resource_filesystem().scan()
	await _wait(func(): return ResourceLoader.exists(MAIN), 15.0)
	ProbeControl.install(plugin)
	if OS.get_environment("GODOTFORGE_TEST_M6_WINDOW") != "1":
		ProjectSettings.set_setting("editor/run/main_run_args", "--headless")
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	_check("setup: connected, probe installed", ok and ProbeControl.installed())
	var before := await _measure_jump()
	_check("the fixture's jump is heavy: peak under 30 px (judge, before)", before > 0.0 and before < 30.0, before)
	var original := FileAccess.get_file_as_string(PLAYER_SCENE)
	var original_script := FileAccess.get_file_as_string(DIR + "/player.gd")
	plugin.context_push_now()
	var switched: bool = dock.select_provider(provider_id)
	if switched:
		switched = await _wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
	_check("provider %s selected" % provider_id, switched)
	dock._on_new_conversation()
	dock.set_mode("execute")
	var t0 := Time.get_ticks_msec()
	dock.submit(TASK)
	await _wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
	if dock.is_egress_confirm_visible():
		dock.press_egress(true)
	ok = await _wait(func(): return not plugin.session_id.is_empty(), 15.0)
	_check("task started", ok)
	var sid: String = plugin.session_id
	var steps := 0
	var unchanged_before_review := true
	var deadline := Time.get_ticks_msec() + 1500 * 1000
	while Time.get_ticks_msec() < deadline:
		var got: bool = await _wait(func(): return _needs_developer(sid), 300.0)
		if not got or _states.get(sid, "") in ["completed", "failed", "cancelled"]:
			break
		if dock.exec_card.visible and dock.exec_card.state() == "WAITING":
			dock.exec_card.press_allow()
			await _wait(func(): return dock.exec_card.state() != "SENDING", 10.0)
		elif dock.question_card.visible and dock.question_card.state() == "WAITING":
			var q: Dictionary = dock.question_card.question
			dock.question_card.choose(str(q.get("recommended", q.get("options", [{}])[0].get("id", ""))))
			dock.question_card.press_send()
			await _wait(func(): return dock.question_card.state() != "SENDING", 10.0)
		elif dock.plan_card.visible and dock.plan_card.state() == "PROPOSED":
			dock.plan_card.press("confirm")
			await _wait(func(): return dock.plan_card.state() != "PROPOSED", 10.0)
		elif dock.card.visible and dock.card.state() == "PROPOSED":
			steps += 1
			if steps == 1:
				unchanged_before_review = FileAccess.get_file_as_string(PLAYER_SCENE) == original 					and _script_text() == original_script
			dock.card.press("apply")
			await _wait(func(): return dock.card.state() != "PROPOSED", 60.0)
	var seconds := (Time.get_ticks_msec() - t0) / 1000.0
	var final_state: String = _states.get(sid, "timeout")
	if not final_state in ["completed", "failed", "cancelled"]:
		plugin._on_cancel()
		await _wait(func(): return _states.get(sid, "") in ["completed", "failed", "cancelled"], 15.0)
	var log_text: String = dock.log_text()
	var answer := log_text.substr(maxi(0, log_text.length() - 3000))
	var panel = plugin.runtime_panel
	var sampled := _log.any(func(l): return l.begins_with("TOOL runtime.sample ok") or l.begins_with("TOOL runtime.inject_input ok"))
	var digits := RegEx.create_from_string("\\d{2,}").search_all(answer).size()
	EditorInterface.save_all_scenes()
	var g := _saved_value("gravity")
	var j := _saved_value("jump_velocity")
	_check("completed", final_state == "completed", final_state)
	_check("exit 1: the model read the running game's curves (sampled while it played)", sampled and panel != null, _log.filter(func(l): return l.begins_with("TOOL runtime")))
	_check("exit 1: the explanation cites numbers and names the cause (gravity / launch speed)", digits >= 2
		and (answer.contains("重力") or answer.contains("gravity")) and (answer.contains("起跳") or answer.contains("jump")), answer.right(600))
	_check("exit 2: nothing was written before the developer reviewed a step", unchanged_before_review)
	# the values may be written as scene overrides (node.set_property) or as the script's defaults (script.edit): both are
	# reviewed steps; what matters is that a reviewed step changed them
	var script_now := _script_text()
	var script_changed := script_now != original_script and (not script_now.contains("-320.0") or not script_now.contains("2600.0"))
	_check("exit 2: the tuning was written back through a reviewed step", steps >= 1 and (g != "" or j != "" or script_changed),
		{"steps": steps, "scene_gravity": g, "scene_jump_velocity": j, "script_changed": script_changed})
	var after := await _measure_jump()
	_check("the jump is lighter now: peak at least 60 px (judge, after)", after >= 60.0, {"before": before, "after": after})
	if had_saved:
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	ProbeControl.remove(plugin)
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "provider": provider_id, "seconds": seconds, "steps": steps, "before_px": before, "after_px": after,
		"gravity": g, "jump_velocity": j, "script_changed": script_changed, "trail": _log, "answer": answer.right(2500), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
