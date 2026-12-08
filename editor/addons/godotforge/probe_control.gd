@tool
extends RefCounted
## The debug probe in the developer's project (M6, ADR-0006): registered as the autoload "GodotForgeProbe" after the
## developer confirms it in the Dock (CP-IMPACT - it writes project.godot), removed when the developer asks or the
## plugin is disabled, and left out of every export (A-12).
const UI := preload("res://addons/godotforge/ui.gd")

const NAME := "GodotForgeProbe"
const PATH := "res://addons/godotforge/probe/godotforge_probe.gd"
const SETTING := "autoload/" + NAME
const PRESETS := "res://export_presets.cfg"
const EXCLUDE := "addons/godotforge/*"


## Every export preset excludes GodotForge (A-12). Godot's own export steps take scripts (compiled to .gdc) and
## GDExtensions before any export plugin sees them, so skipping files in an export plugin cannot keep them out - and
## an editor-only extension left in the exported extension list makes the game report errors at start. The preset's
## exclude filter keeps them out of the export entirely. Returns the presets it had to change.
static func ensure_export_exclusion() -> Array:
	if not FileAccess.file_exists(PRESETS):
		return []
	# edited as text, line by line: ConfigFile would rewrite the whole file (and drop empty sections such as
	# [preset.0.options], which the editor then reports as an error)
	var lines := FileAccess.get_file_as_string(PRESETS).split("\n")
	var section := ""
	var name := ""
	var changed: Array = []
	for i in lines.size():
		var line := lines[i]
		var s := line.strip_edges()
		if s.begins_with("[") and s.ends_with("]"):
			section = s.substr(1, s.length() - 2)
			continue
		if not (section.begins_with("preset.") and section.count(".") == 1):
			continue
		if s.begins_with("name="):
			name = s.substr(5).trim_prefix("\"").trim_suffix("\"")
		elif s.begins_with("exclude_filter="):
			var ex := s.substr(15).trim_prefix("\"").trim_suffix("\"")
			if EXCLUDE in ex.split(",", false):
				continue
			lines[i] = "exclude_filter=\"%s\"" % ((ex + "," if not ex.strip_edges().is_empty() else "") + EXCLUDE)
			changed.append(name if not name.is_empty() else section)
	if not changed.is_empty():
		var f := FileAccess.open(PRESETS, FileAccess.WRITE)
		if f == null:
			return []
		f.store_string("\n".join(lines))
		f.close()
	return changed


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
		# the preset loaded by this editor must already exclude GodotForge; if not, say so loudly
		var preset = get_export_preset() if has_method("get_export_preset") else null
		if preset != null and not EXCLUDE in str(preset.get_exclude_filter()).split(",", false):
			push_error(UI.t("GodotForge：导出预设“%s”没有排除 %s，这次导出会包含 GodotForge（编辑器专用）。插件已把排除项写入 export_presets.cfg，请重启编辑器后重新导出。")
				% [str(preset.get_preset_name()), EXCLUDE])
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
