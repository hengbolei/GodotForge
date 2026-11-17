@tool
extends RefCounted
## The debug probe in the developer's project (M6, ADR-0006): registered as the autoload "GodotForgeProbe" after the
## developer confirms it in the Dock (CP-IMPACT - it writes project.godot), removed when the developer asks or the
## plugin is disabled, and left out of every export (A-12).

const NAME := "GodotForgeProbe"
const PATH := "res://addons/godotforge/probe/godotforge_probe.gd"
const SETTING := "autoload/" + NAME


static func installed() -> bool:
	return ProjectSettings.has_setting(SETTING)


static func install(plugin: EditorPlugin) -> bool:
	if installed():
		return true
	if not FileAccess.file_exists(PATH):
		return false
	plugin.add_autoload_singleton(NAME, PATH)
	ProjectSettings.save()        # the developer's choice is kept in project.godot right away, not on the next save
	return installed()


static func remove(plugin: EditorPlugin) -> void:
	if installed():
		plugin.remove_autoload_singleton(NAME)
		ProjectSettings.save()


## Export: neither the probe nor the rest of GodotForge goes into the game, and the exported project settings have
## no "GodotForgeProbe" autoload (it is taken out for the export and put back afterwards).
class Exclude extends EditorExportPlugin:
	var _saved = null

	func _get_name() -> String:
		return "GodotForgeExclude"

	func _export_begin(_features: PackedStringArray, _is_debug: bool, _path: String, _flags: int) -> void:
		_saved = ProjectSettings.get_setting(SETTING) if ProjectSettings.has_setting(SETTING) else null
		if _saved != null:
			ProjectSettings.set_setting(SETTING, null)

	func _export_file(path: String, _type: String, _features: PackedStringArray) -> void:
		if path.begins_with("res://addons/godotforge/"):
			skip()

	func _export_end() -> void:
		if _saved != null:
			ProjectSettings.set_setting(SETTING, _saved)
			_saved = null
