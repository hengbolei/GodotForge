@tool
extends RefCounted
## M2 exit criterion 1 with real models (scripts/m2_s02.ps1), scenario S-02 "修复这个报错":
## a genuine runtime error is captured in the editor -> the Dock in 建议 mode -> the error is picked and
## "修复这条报错" pressed -> the model proposes a change group; nothing changes yet -> the diff is shown
## in the bottom panel -> 应用 -> the Runtime verifies with the editor's GDScript language server ->
## the developer saves (Ctrl+S) -> the code is run again: the error is gone and the result is right.
## Then 撤销这组修改 restores the script for the next provider.

const PROBE_PATH := "res://scripts/m2_s02_probe.gd"
const PROBE := """@tool
extends RefCounted
## S-02 probe: sums an array of scores.


func total(scores: Array) -> int:
	var sum := 0
	for i in range(scores.size() + 1):
		sum += scores[i]
	return sum
"""
const ERROR_LINE := 9

var plugin
var runs: Array = []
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


func _on_note(method: String, params: Dictionary) -> void:
	if method == "task.event" and params.get("type", "") == "session_state":
		_states[str(params.get("session_id", ""))] = str(params.get("message", ""))


## Runs the probe from the file on disk; returns its result (the engine logs the error, if any).
static func _run_probe() -> Variant:
	var script: GDScript = ResourceLoader.load(PROBE_PATH, "", ResourceLoader.CACHE_MODE_IGNORE)
	if script == null:
		return null
	return script.new().total([1, 2, 3])


func _is_proposed() -> bool:
	var card = plugin.dock.card
	return card.visible and card.state() == "PROPOSED" and str(card.step.get("session_id", "")) == plugin.session_id


func _proposed_or_ended() -> bool:
	return _is_proposed() or _states.get(plugin.session_id, "") in ["completed", "failed", "cancelled"]


func _probe_errors() -> int:
	var n := 0
	for e in plugin._shown_errors:
		if str(e.get("file", "")) == PROBE_PATH:
			n += 1
	return n


func _find_error() -> int:
	for i in plugin._shown_errors.size():
		var e: Dictionary = plugin._shown_errors[i]
		if str(e.get("file", "")) == PROBE_PATH and int(e.get("line", 0)) == ERROR_LINE:
			return i
	return -1


func _write(text: String) -> void:
	var f := FileAccess.open(PROBE_PATH, FileAccess.WRITE)
	f.store_string(text)
	f.close()
	EditorInterface.get_resource_filesystem().update_file(PROBE_PATH)


func _buffer() -> String:
	var ce: CodeEdit = plugin.executor.editing._open_code_edit(PROBE_PATH)
	return ce.text if ce != null else FileAccess.get_file_as_string(PROBE_PATH)


func run(providers: PackedStringArray) -> Dictionary:
	var dock = plugin.dock
	var card = dock.card
	var es := EditorInterface.get_editor_settings()
	var had_saved := es.has_setting(plugin.PROVIDER_SETTING)
	var saved_before = es.get_setting(plugin.PROVIDER_SETTING) if had_saved else null
	plugin.ipc.notification_received.connect(_on_note)
	var ready: bool = await _wait(func(): return plugin.ipc.is_open() and dock.provider_count() > 0, 60.0)
	dock.set_mode("suggest")
	for provider_id in providers:
		var r := {"provider": provider_id, "checks": {}}
		# a fresh, genuine runtime error from the probe on disk
		_write(PROBE)
		var before_errors := _probe_errors()
		_run_probe()
		var captured: bool = await _wait(func(): return _probe_errors() > before_errors and _find_error() >= 0, 10.0)
		r["checks"]["setup: connected, runtime error captured in the Dock"] = ready and captured
		var switched: bool = dock.select_provider(provider_id)
		if switched:
			switched = await _wait(func(): return dock.selected_provider() == provider_id and not dock.is_running(), 10.0)
		r["checks"]["switched in the picker; Dock in 建议 mode, button reads 修复这条报错"] = switched \
			and dock.mode() == "suggest" and dock.explain_label() == "修复这条报错"
		dock._on_new_conversation()
		var t0 := Time.get_ticks_msec()
		dock.select_error(_find_error())
		dock.press_explain()
		await _wait(func(): return dock.is_egress_confirm_visible() or not plugin.session_id.is_empty(), 15.0)
		r["egress_confirmation_shown"] = dock.is_egress_confirm_visible()
		if r["egress_confirmation_shown"]:
			dock.press_egress(true)
		var started: bool = await _wait(func(): return not plugin.session_id.is_empty(), 15.0)
		var proposed := false
		if started:
			proposed = await _wait(_proposed_or_ended, 240.0)
			proposed = proposed and _is_proposed()
		r["seconds_to_proposal"] = (Time.get_ticks_msec() - t0) / 1000.0
		r["final_state"] = _states.get(plugin.session_id, "")
		r["checks"]["a change group was proposed"] = proposed
		var items: Array = card.step.get("items", []) if proposed else []
		r["items"] = items.map(func(it): return str(it.get("summary", "")))
		r["checks"]["nothing changed before review (disk and editor)"] = FileAccess.get_file_as_string(PROBE_PATH) == PROBE \
			and _buffer() == PROBE
		var probe_item := {}
		for it in items:
			if str(it.get("proposed", {}).get("path", "")) == PROBE_PATH:
				probe_item = it
		var diff := ""
		if not probe_item.is_empty():
			card.open_diff(str(probe_item["item_id"]))
			await _wait(func(): return plugin.diff_panel.text().contains(PROBE_PATH), 10.0)
			diff = plugin.diff_panel.text()
		r["diff"] = diff
		r["checks"]["the diff of the probe script is shown in the bottom panel"] = diff.contains("scores.size() + 1") \
			and plugin.diff_panel.is_visible_in_tree()

		var applied := false
		if proposed and card.press("apply"):
			applied = await _wait(func(): return card.state() in ["APPLIED", "FAILED", "CONFLICTED"], 60.0)
			applied = applied and card.state() == "APPLIED"
		r["checks"]["applied"] = applied
		var v: Dictionary = card.step.get("verification", {}) if applied else {}
		r["verification"] = v
		r["checks"]["verified by the language server: no errors in the probe script"] = v.get("available", false) \
			and v.get("scripts", []).any(func(s): return s["path"] == PROBE_PATH and int(s["errors_after"]) == 0)
		# the developer saves (Ctrl+S) and runs the code again
		var fixed_text := _buffer()
		r["fixed_text"] = fixed_text
		var errors_before_rerun := _probe_errors()
		var result = null
		if applied:
			_write(fixed_text)
			result = _run_probe()
			for i in 10:
				await plugin.get_tree().process_frame
		r["rerun_result"] = result
		r["checks"]["after saving, the code runs: no new error, total([1, 2, 3]) == 6"] = applied and result == 6 \
			and _probe_errors() == errors_before_rerun
		r["seconds"] = (Time.get_ticks_msec() - t0) / 1000.0

		# leave the script as it was for the next provider: 撤销这组修改, then the original on disk
		if applied and card.press("undo"):
			await _wait(func(): return card.state() in ["UNDONE", "PARTIALLY_UNDONE"], 30.0)
		r["undo_state"] = card.state()
		r["checks"]["撤销这组修改 restores the editor buffer"] = _buffer() == PROBE
		r["ok"] = r["checks"].values().all(func(x): return x == true)
		print("GodotForge S-02 [%s] %s %.1fs" % ["PASS" if r["ok"] else "FAIL", provider_id, r["seconds"]])
		runs.append(r)
	_write(PROBE)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(PROBE_PATH))
	EditorInterface.get_resource_filesystem().update_file(PROBE_PATH)
	plugin.ipc.notification_received.disconnect(_on_note)
	if had_saved:
		es.set_setting(plugin.PROVIDER_SETTING, saved_before)
	else:
		es.erase(plugin.PROVIDER_SETTING)
	# Exit criterion: S-02 passes with the first provider; the others are recorded.
	var s02: bool = not runs.is_empty() and runs[0]["ok"]
	return {"ok": s02, "s02_first_provider": s02, "runs": runs, "display": DisplayServer.get_name(),
		"generated_at": Time.get_datetime_string_from_system(true)}
