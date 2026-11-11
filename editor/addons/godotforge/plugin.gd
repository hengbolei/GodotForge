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

var ipc
var executor
var dock
var _autoquit := false


func _enter_tree() -> void:
	executor = ToolExecutor.new(self)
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
		ipc.close()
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


func _process(_delta: float) -> void:
	if ipc != null:
		ipc.poll()


func _on_connected(info: Dictionary) -> void:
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
		"mode": "execute",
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
