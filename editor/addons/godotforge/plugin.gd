@tool
extends EditorPlugin
## GodotForge editor plugin (M0 prototype, pure GDScript).
## Environment switches for automated M0 runs:
##   GODOTFORGE_M0_AUTOQUIT=1  quit the editor when the runtime sends m0.done
##   GODOTFORGE_M0_PROBE=1     run the editor API probe and write docs/m0/api_probe.json
##   GODOTFORGE_M0_PROBE_QUIT=1 quit after the probe

const IpcClient := preload("res://addons/godotforge/ipc_client.gd")
const ToolExecutor := preload("res://addons/godotforge/tool_executor.gd")
const AgentDock := preload("res://addons/godotforge/dock.gd")
const ApiProbe := preload("res://addons/godotforge/m0/api_probe.gd")
const RuntimeLauncher := preload("res://addons/godotforge/runtime_launcher.gd")
const ErrorCapture := preload("res://addons/godotforge/error_capture.gd")
const CONTEXT_DEBOUNCE := 0.3

var ipc
var executor
var dock
var launcher
var errors
var _autoquit := false
var _next_ensure := 0.0
var _context_dirty := false
var _context_due := 0.0
var _errors_seen := 0


func _enter_tree() -> void:
	executor = ToolExecutor.new(self)
	errors = ErrorCapture.new()
	OS.add_logger(errors)
	executor.errors = errors
	EditorInterface.get_selection().selection_changed.connect(_mark_context_dirty)
	EditorInterface.get_script_editor().editor_script_changed.connect(_mark_context_dirty)
	scene_changed.connect(_mark_context_dirty)
	RuntimeLauncher.ensure_settings()
	launcher = RuntimeLauncher.new()
	ipc = IpcClient.new()
	ipc.connected.connect(_on_connected)
	ipc.disconnected.connect(_on_disconnected)
	ipc.request_received.connect(_on_request)
	ipc.notification_received.connect(_on_notification)

	dock = AgentDock.new()
	dock.send_requested.connect(_on_send)
	add_control_to_dock(DOCK_SLOT_RIGHT_UL, dock)

	scene_changed.connect(executor.bump)
	var ur := get_undo_redo()
	if ur.has_signal("version_changed"):
		ur.version_changed.connect(executor.bump)

	_autoquit = OS.get_environment("GODOTFORGE_M0_AUTOQUIT") == "1"
	if OS.get_environment("GODOTFORGE_M0_PROBE") == "1":
		_run_probe.call_deferred()
	if OS.get_environment("GODOTFORGE_M0_BEHAVIOR") == "1":
		_run_behavior.call_deferred()
	set_process(true)


func _exit_tree() -> void:
	set_process(false)
	if ipc != null:
		# Graceful: a Runtime we started shuts itself down (and removes its discovery file).
		# If the editor is killed instead, the Runtime's parent-pid watchdog takes over.
		if ipc.is_open():
			ipc.notify("session.bye", {"reason": "plugin_exit"})
			ipc.flush()
		ipc.close()
		if launcher != null:
			launcher.forget()
	if errors != null:
		OS.remove_logger(errors)
		errors = null
	if EditorInterface.get_selection().selection_changed.is_connected(_mark_context_dirty):
		EditorInterface.get_selection().selection_changed.disconnect(_mark_context_dirty)
	if EditorInterface.get_script_editor().editor_script_changed.is_connected(_mark_context_dirty):
		EditorInterface.get_script_editor().editor_script_changed.disconnect(_mark_context_dirty)
	if scene_changed.is_connected(_mark_context_dirty):
		scene_changed.disconnect(_mark_context_dirty)
	if executor != null:
		if scene_changed.is_connected(executor.bump):
			scene_changed.disconnect(executor.bump)
		var ur := get_undo_redo()
		if ur.has_signal("version_changed") and ur.version_changed.is_connected(executor.bump):
			ur.version_changed.disconnect(executor.bump)
	if dock != null:
		remove_control_from_docks(dock)
		dock.queue_free()
	ipc = null
	executor = null
	dock = null
	launcher = null


func _process(_delta: float) -> void:
	if ipc == null:
		return
	if not ipc.is_open() and not ipc.external:
		var now := Time.get_ticks_msec() / 1000.0
		if now >= _next_ensure:
			_next_ensure = now + 0.5
			var st: String = launcher.ensure(ipc)
			match st:
				"launched", "starting":
					dock.set_status("Runtime: 启动中…")
				"missing", "failed":
					dock.set_status("Runtime: 离线（%s）" % launcher.last_error)
	ipc.poll()
	_push_context_if_due()


func _mark_context_dirty(_a = null) -> void:
	if not _context_dirty:
		_context_dirty = true
		_context_due = Time.get_ticks_msec() / 1000.0 + CONTEXT_DEBOUNCE


## Debounced context.update: selection / script / scene changes and new errors (ROADMAP G1-3).
func _push_context_if_due() -> void:
	if errors != null and errors.version() != _errors_seen:
		_errors_seen = errors.version()
		_mark_context_dirty()
	if _context_dirty and ipc.is_open() and Time.get_ticks_msec() / 1000.0 >= _context_due:
		_context_dirty = false
		ipc.notify("context.update", executor.context())


var _test_connects := 0


func _on_connected(info: Dictionary) -> void:
	launcher.on_connected()
	# Test hook (scripts/m1_lifecycle.ps1): quit after the N-th successful connection.
	var quit_after := OS.get_environment("GODOTFORGE_TEST_QUIT_AFTER_CONNECTS")
	if not quit_after.is_empty():
		_test_connects += 1
		print("GodotForge test: connected #%d" % _test_connects)
		if _test_connects >= int(quit_after):
			get_tree().quit(0)
	dock.set_status("Runtime: 已连接 (%s)" % str(info.get("runtime_version", "?")))
	ipc.notify("context.update", executor.context())


func _on_disconnected() -> void:
	dock.set_status("Runtime: 已断开，重试中…")


func _on_request(id: String, method: String, params: Dictionary) -> void:
	if method != "tool.invoke":
		ipc.respond_error(id, "UNSUPPORTED_OPERATION", "unknown method: %s" % method)
		return
	var t0 := Time.get_ticks_usec()
	var r: Dictionary = executor.invoke(params)
	var us := Time.get_ticks_usec() - t0
	if r.get("ok", false):
		r["result"]["exec_us"] = us
		ipc.respond(id, r["result"])
	else:
		ipc.respond_error(id, str(r.get("gf_code", "ENGINE_ERROR")), str(r.get("message", "")))
	dock.append("[color=gray]工具 %s → %s (%d µs)[/color]" % [str(params.get("tool", "")), "ok" if r.get("ok", false) else str(r.get("gf_code", "")), us])


func _on_notification(method: String, params: Dictionary) -> void:
	match method:
		"task.event":
			if params.has("session_id") and params.has("sequence"):
				var seq := int(params["sequence"])
				if params["session_id"] == ipc.resume_session_id and seq <= ipc.resume_sequence:
					return  # already shown (replayed after a reconnect)
				if params["session_id"] != ipc.resume_session_id:
					ipc.resume_session_id = params["session_id"]
				ipc.resume_sequence = seq
			var t := str(params.get("type", ""))
			if t == "text_delta":
				dock.append_delta(str(params.get("text", "")))
			elif t == "text_done":
				dock.append("")
			else:
				dock.append("[color=gray][%s] %s[/color]" % [t, str(params.get("message", ""))])
		"m0.done":
			dock.append("M0 演示结束：%s" % ("通过" if params.get("ok", false) else "失败"))
			if _autoquit:
				get_tree().quit(0 if params.get("ok", false) else 1)


func _on_send(text: String) -> void:
	if not ipc.is_open():
		dock.append("[color=orange]Runtime 未连接[/color]")
		return
	ipc.request("task.start", {
		"text": text,
		"mode": "ask",
		"origin": {"kind": "ui", "widget": "dock", "action": "send"},
		"context": executor.context(),
	})


func _run_behavior() -> void:
	var suite = load("res://addons/godotforge/m0/behavior_tests.gd").new(self)
	var report: Dictionary = await suite.run()
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m0/behavior_report.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	print("GodotForge behaviour report written: ", out)
	if OS.get_environment("GODOTFORGE_M0_PROBE_QUIT") == "1":
		get_tree().quit(0)


func _run_probe() -> void:
	var report: Dictionary = ApiProbe.run(self)
	var out := ProjectSettings.globalize_path("res://").path_join("../docs/m0/api_probe.json").simplify_path()
	var f := FileAccess.open(out, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify(report, "  "))
		f.close()
	print("GodotForge API probe written: ", out)
	if OS.get_environment("GODOTFORGE_M0_PROBE_QUIT") == "1":
		get_tree().quit(0)
