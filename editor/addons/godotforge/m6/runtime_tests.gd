@tool
extends RefCounted
## M6 in the real editor (scripts/m6_runtime.ps1). Step 2: installing the probe needs the developer's confirmation
## (CP-IMPACT) and writes the autoload to project.godot; removing it, and disabling the plugin, take it out again;
## an export takes the autoload out of the exported settings and puts it back afterwards.
## (The script restores editor/project.godot byte for byte after the run.)

const ProbeControl := preload("res://addons/godotforge/probe_control.gd")

var plugin
var checks: Array = []


func _init(p) -> void:
	plugin = p


func _frames(n := 3) -> void:
	for i in n:
		await plugin.get_tree().process_frame


func _check(name: String, ok: bool, detail = null) -> void:
	checks.append({"name": name, "ok": ok, "detail": detail})
	print("GodotForge M6 test: [%s] %s %s" % ["PASS" if ok else "FAIL", name, "" if detail == null else str(detail)])


## The autoload's script, whether Godot wrote it as a path or (4.7) as a uid; "*" marks a singleton.
func _probe_path() -> String:
	var v := str(ProjectSettings.get_setting(ProbeControl.SETTING, "")).trim_prefix("*")
	if v.begins_with("uid://"):
		var own := FileAccess.get_file_as_string(ProbeControl.PATH + ".uid").strip_edges()   # the probe script's own uid
		return ProbeControl.PATH if own == v else v
	return v


func _on_disk() -> bool:
	return FileAccess.get_file_as_string("res://project.godot").contains("GodotForgeProbe")


func run() -> Dictionary:
	var dock = plugin.dock
	await _frames(5)
	_check("probe not installed at first; the Dock says the AI cannot see the game",
		not ProbeControl.installed() and not dock.probe_installed() and not _on_disk())
	dock.press_probe()
	await _frames()
	_check("安装探针… asks first (CP-IMPACT): what it does, that it works only in editor debug runs and never in an export",
		dock.probe_confirm.visible and dock.probe_confirm.dialog_text.contains("只在从编辑器调试运行时工作")
		and dock.probe_confirm.dialog_text.contains("导出的游戏中不包含它"), dock.probe_confirm.dialog_text.left(200))
	dock.probe_confirm.get_cancel_button().pressed.emit()
	await _frames()
	_check("cancel: nothing installed", not ProbeControl.installed() and not _on_disk())
	dock.press_probe()
	await _frames()
	dock.probe_confirm.get_ok_button().pressed.emit()
	await _frames()
	_check("安装: the autoload is in the project settings and in project.godot", ProbeControl.installed() and _on_disk()
		and dock.probe_installed() and _probe_path() == ProbeControl.PATH,
		{"installed": ProbeControl.installed(), "on_disk": _on_disk(), "dock": dock.probe_installed(), "path": _probe_path()})
	var ex = ProbeControl.Exclude.new()
	ex._export_begin(PackedStringArray(), true, "x", 0)
	var during := ProbeControl.installed()
	ex._export_end()
	_check("export: the autoload is out of the settings while exporting and back afterwards", not during and ProbeControl.installed())
	dock.press_probe()
	await _frames()
	_check("移除探针: gone from the settings and project.godot", not ProbeControl.installed() and not _on_disk() and not dock.probe_installed())
	ProbeControl.install(plugin)
	plugin._disable_plugin()
	await _frames()
	_check("disabling the plugin removes the probe", not ProbeControl.installed() and not _on_disk())
	var all_ok := true
	for c in checks:
		all_ok = all_ok and c["ok"]
	return {"ok": all_ok, "display": DisplayServer.get_name(), "checks": checks,
		"generated_at": Time.get_datetime_string_from_system(true)}
