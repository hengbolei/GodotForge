@tool
extends RefCounted
## Starts and supervises this editor's Agent Runtime (ROADMAP G1-2).
## The Runtime gets our pid and exits on its own if the editor dies or stays disconnected.
## Not used when GODOTFORGE_INSTANCE is set (the Runtime is then started externally).
const UI := preload("res://addons/godotforge/ui.gd")

const SETTING_PYTHON := "godotforge/runtime/python"
const SETTING_SCRIPT := "godotforge/runtime/script"
const BACKOFF := [2.0, 5.0, 10.0, 30.0]
const BUNDLED_SCRIPT := "res://addons/godotforge/runtime/run.py"
## Written by the release build (M10, G10-1): which shared Runtime this plugin goes with. Not in the repository.
const RELEASE_INFO := "res://addons/godotforge/release.json"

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


## The release this plugin came from ({} in the repository): {"version", "runtime", "build"}.
static func release_info() -> Dictionary:
	if not FileAccess.file_exists(RELEASE_INFO):
		return {}
	var info = JSON.parse_string(FileAccess.get_file_as_string(RELEASE_INFO))
	return info if info is Dictionary else {}


## From M10 on a release installs its Runtime once per machine (install.ps1), shared by every project the plugin is
## in: <data directory>/app/<runtime version>/, the same layout as addons/godotforge/runtime/ in an M8 release.
## Returns [python, run.py], or [] when this plugin is not from such a release.
static func shared_runtime(data_dir: String) -> Array:
	var info := release_info()
	var ver := str(info.get("runtime", ""))
	if ver.is_empty() or ver.contains("/") or ver.contains("\\") or ver.contains(".."):
		return []
	var dir := data_dir.path_join("app").path_join(ver)
	var py := dir.path_join("python/python.exe" if OS.get_name() == "Windows" else "python/bin/python3")
	return [py, dir.path_join("run.py")]


## The development setup's virtual environment (runtime/.venv): Scripts\python.exe on Windows, bin/python elsewhere.
static func venv_python() -> String:
	return _repo_path("../runtime/.venv/Scripts/python.exe" if OS.get_name() == "Windows" else "../runtime/.venv/bin/python")


static func ensure_settings() -> void:
	# A release plugin never uses these: its Runtime is bundled or shared (M8 / M10). It must not register them either -
	# editor settings are machine-wide, and defaults worked out from a release project's folder (no runtime/.venv
	# there) would then point the developer's own repository plugin at a Runtime that does not exist (M10: found when
	# CI started with empty editor settings and the release check ran first).
	if not release_info().is_empty():
		return
	var es := EditorInterface.get_editor_settings()
	# only a default that exists: a copy of the plugin in some other project (the A-12 export test's temporary one)
	# must not save paths to a Runtime that is not there
	if not es.has_setting(SETTING_PYTHON) and FileAccess.file_exists(venv_python()):
		es.set_setting(SETTING_PYTHON, venv_python())
	if not es.has_setting(SETTING_SCRIPT) and FileAccess.file_exists(_repo_path("../runtime/run.py")):
		es.set_setting(SETTING_SCRIPT, _repo_path("../runtime/run.py"))
	for key in [SETTING_PYTHON, SETTING_SCRIPT]:
		if not es.has_setting(key):
			continue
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
	var python := str(es.get_setting(SETTING_PYTHON)) if es.has_setting(SETTING_PYTHON) else ""
	var script := str(es.get_setting(SETTING_SCRIPT)) if es.has_setting(SETTING_SCRIPT) else ""
	# the repository's own setup when the saved paths are gone (moved checkout, or settings written from elsewhere)
	if (not FileAccess.file_exists(python) or not FileAccess.file_exists(script)) \
			and FileAccess.file_exists(venv_python()) and FileAccess.file_exists(_repo_path("../runtime/run.py")):
		python = venv_python()
		script = _repo_path("../runtime/run.py")
	# A release (M8) carries its own Python and Runtime inside the plugin: that one is used, from this project's own
	# plugin folder (editor settings are shared by every project, so they keep the developer's setup instead)
	var bundled_python := ProjectSettings.globalize_path(bundled_python())
	var bundled_script := ProjectSettings.globalize_path(BUNDLED_SCRIPT)
	var shared := shared_runtime(ipc.data_dir())
	if FileAccess.file_exists(bundled_python) and FileAccess.file_exists(bundled_script):
		python = bundled_python
		script = bundled_script
	elif not shared.is_empty():
		# a release plugin uses its own shared Runtime only (never the developer's settings)
		python = shared[0]
		script = shared[1]
		if not FileAccess.file_exists(python) or not FileAccess.file_exists(script):
			last_error = UI.t("找不到 Runtime %s：请运行发布包中的 install.cmd") % release_info().get("runtime", "")
			_schedule_retry(now)
			return "missing"
	if not FileAccess.file_exists(python) or not FileAccess.file_exists(script):
		last_error = UI.t("找不到 Runtime（编辑器设置 %s / %s）") % [SETTING_PYTHON, SETTING_SCRIPT]
		_schedule_retry(now)
		return "missing"
	pid = OS.create_process(python, [script, "--mode", "serve", "--instance", ipc.editor_instance_id,
		"--parent-pid", str(OS.get_process_id()), "--godot", OS.get_executable_path()])
	if pid <= 0:
		last_error = UI.t("Runtime 进程启动失败")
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
