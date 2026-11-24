@tool
extends RefCounted
## Starts and supervises this editor's Agent Runtime (ROADMAP G1-2).
## The Runtime gets our pid and exits on its own if the editor dies or stays disconnected.
## Not used when GODOTFORGE_INSTANCE is set (the Runtime is then started externally).

const SETTING_PYTHON := "godotforge/runtime/python"
const SETTING_SCRIPT := "godotforge/runtime/script"
const BACKOFF := [2.0, 5.0, 10.0, 30.0]
const BUNDLED_SCRIPT := "res://addons/godotforge/runtime/run.py"

var pid := -1
var last_error := ""
var _attempts := 0
var _next_try := 0.0


static func _repo_path(rel: String) -> String:
	return ProjectSettings.globalize_path("res://").path_join(rel).simplify_path()


## A release's own Python (M8): the embeddable Python on Windows; a standalone Python's bin/ elsewhere (M9).
static func bundled_python() -> String:
	if OS.get_name() == "Windows":
		return "res://addons/godotforge/runtime/python/python.exe"
	return "res://addons/godotforge/runtime/python/bin/python3"


## The development setup's virtual environment (runtime/.venv): Scripts\python.exe on Windows, bin/python elsewhere.
static func venv_python() -> String:
	return _repo_path("../runtime/.venv/Scripts/python.exe" if OS.get_name() == "Windows" else "../runtime/.venv/bin/python")


static func ensure_settings() -> void:
	var es := EditorInterface.get_editor_settings()
	if not es.has_setting(SETTING_PYTHON):
		es.set_setting(SETTING_PYTHON, venv_python())
	if not es.has_setting(SETTING_SCRIPT):
		es.set_setting(SETTING_SCRIPT, _repo_path("../runtime/run.py"))
	for key in [SETTING_PYTHON, SETTING_SCRIPT]:
		es.set_initial_value(key, es.get_setting(key), false)
		es.add_property_info({"name": key, "type": TYPE_STRING, "hint": PROPERTY_HINT_GLOBAL_FILE})


## Called every frame while not connected. Returns a short status for the Dock.
func ensure(ipc) -> String:
	var info: Dictionary = ipc.read_discovery()
	if not info.is_empty() and OS.is_process_running(int(info.get("pid", -1))):
		return "starting" if pid != -1 else "found"
	if pid != -1 and OS.is_process_running(pid):
		return "starting"
	var now := Time.get_ticks_msec() / 1000.0
	if now < _next_try:
		return "waiting"
	var es := EditorInterface.get_editor_settings()
	var python := str(es.get_setting(SETTING_PYTHON))
	var script := str(es.get_setting(SETTING_SCRIPT))
	# A release (M8) carries its own Python and Runtime inside the plugin: that one is used, from this project's own
	# plugin folder (editor settings are shared by every project, so they keep the developer's setup instead)
	var bundled_python := ProjectSettings.globalize_path(bundled_python())
	var bundled_script := ProjectSettings.globalize_path(BUNDLED_SCRIPT)
	if FileAccess.file_exists(bundled_python) and FileAccess.file_exists(bundled_script):
		python = bundled_python
		script = bundled_script
	if not FileAccess.file_exists(python) or not FileAccess.file_exists(script):
		last_error = "找不到 Runtime（编辑器设置 %s / %s）" % [SETTING_PYTHON, SETTING_SCRIPT]
		_schedule_retry(now)
		return "missing"
	pid = OS.create_process(python, [script, "--mode", "serve", "--instance", ipc.editor_instance_id,
		"--parent-pid", str(OS.get_process_id()), "--godot", OS.get_executable_path()])
	if pid <= 0:
		last_error = "Runtime 进程启动失败"
		pid = -1
	_schedule_retry(now)
	return "launched" if pid > 0 else "failed"


func on_connected() -> void:
	_attempts = 0
	last_error = ""


## Stop supervising. The Runtime is not killed: it exits by itself after session.bye or when
## the editor process ends (killing it would leave a stale discovery file behind).
func forget() -> void:
	pid = -1


func _schedule_retry(now: float) -> void:
	_next_try = now + BACKOFF[min(_attempts, BACKOFF.size() - 1)]
	_attempts += 1
