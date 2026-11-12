@tool
extends RefCounted
## M1 exit criteria 1 and 2 with real models (scripts/m1_s01.ps1):
## a genuine script error is captured in the editor, picked in the Dock, "问为什么" is pressed,
## and the answer must cite the right file, line and node. The same question is then asked again
## after switching the Dock's picker to the next provider (cloud <-> local).

const S01 := preload("res://addons/godotforge/m1/s01.gd")
const CITE := "m1_s01_probe\\.gd\\s*[:：]\\s*(7|8)(?!\\d)|第\\s*(7|8)\\s*行|line\\s*(7|8)(?!\\d)"

var plugin
var runs: Array = []
var _answer := ""
var _states := {}   # session id -> last session_state


func _init(p) -> void:
	plugin = p


func _wait(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > int(timeout * 1000.0):
			return false
		await plugin.get_tree().process_frame
	return true


func _on_note(method: String, params: Dictionary) -> void:
	if method != "task.event":
		return
	var sid := str(params.get("session_id", ""))
	if params.get("type", "") == "text_delta" and sid == plugin.session_id:
		_answer += str(params.get("text", ""))
	elif params.get("type", "") == "session_state":
		_states[sid] = str(params.get("message", ""))


func _finished() -> bool:
	return _states.get(plugin.session_id, "") in ["completed", "failed", "cancelled"]


func run(providers: PackedStringArray) -> Dictionary:
	var dock = plugin.dock
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	var ok: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	S01.trigger_error()
	ok = ok and await _wait(func(): return S01.find_error(plugin) >= 0, 10.0)
	var cite := RegEx.create_from_string(CITE)
	for provider_id in providers:
		var r := {"provider": provider_id, "checks": {}}
		r["checks"]["setup: connected and the error is in the Dock picker"] = ok
		var switched: bool = dock.select_provider(provider_id)
		if switched:
			switched = await _wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
		r["checks"]["switched in the picker"] = switched
		dock._on_new_conversation()
		_answer = ""
		var t0 := Time.get_ticks_msec()
		dock.select_error(S01.find_error(plugin))
		dock.press_explain()
		# Wait for the Runtime's answer to task.start (the Dock shows "running" optimistically):
		# either a session id, or the egress confirmation card. Every await stands on its own line.
		await _wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
		r["egress_confirmation_shown"] = dock.is_egress_confirm_visible()
		if r["egress_confirmation_shown"]:
			dock.press_egress(true)
		var started: bool = await _wait(func(): return not plugin.session_id.is_empty(), 15.0)
		var finished := false
		if started:
			finished = await _wait(_finished, 240.0)
		r["final_state"] = _states.get(plugin.session_id, "")
		r["seconds"] = (Time.get_ticks_msec() - t0) / 1000.0
		r["answer"] = _answer
		r["checks"]["answer completed"] = finished and r["final_state"] == "completed" and not _answer.strip_edges().is_empty()
		r["checks"]["cites the file and line (m1_s01_probe.gd:7/8)"] = _answer.contains("m1_s01_probe.gd") and cite.search(_answer) != null
		r["checks"]["names the node (Plyer / Player)"] = _answer.contains("Plyer")
		r["ok"] = r["checks"].values().all(func(v): return v == true)
		r["completed"] = r["checks"]["answer completed"]
		print("GodotForge S-01 [%s] %s %.1fs" % ["PASS" if r["ok"] else "FAIL", provider_id, r["seconds"]])
		runs.append(r)
	S01.remove_probe()
	plugin.ipc.notification_received.disconnect(_on_note)
	if had_saved:   # the developer's own provider choice is restored
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	# Exit criterion 1 (S-01): the first provider passes every check. Exit criterion 2: the same
	# question, after switching providers in the Dock, completes with every provider.
	var s01: bool = not runs.is_empty() and runs[0]["ok"]
	var all_completed: bool = not runs.is_empty() and runs.all(func(r): return r["completed"])
	return {"ok": s01 and all_completed, "s01_first_provider": s01, "all_providers_completed": all_completed, "runs": runs,
		"generated_at": Time.get_datetime_string_from_system(true)}
