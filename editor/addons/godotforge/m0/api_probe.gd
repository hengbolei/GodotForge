@tool
extends RefCounted
## M0 editor API probe: checks via ClassDB which editor APIs GodotForge depends on
## exist in the pinned Godot build. Fills the matrix in docs/design/GODOT.md section 5.

const CLASSES := [
	"EditorPlugin", "EditorInterface", "EditorUndoRedoManager", "EditorSelection",
	"ScriptEditor", "ScriptEditorBase", "CodeEdit", "EditorInspectorPlugin",
	"EditorContextMenuPlugin", "EditorDebuggerPlugin", "EditorDebuggerSession",
	"EngineDebugger", "EditorFileSystem", "EditorExportPlugin", "EditorSettings",
	"Logger", "WebSocketPeer", "GDExtensionManager", "EditorDock",
]

const METHODS := {
	"EditorPlugin": ["get_undo_redo", "add_control_to_dock", "add_control_to_bottom_panel",
		"add_inspector_plugin", "add_context_menu_plugin", "add_debugger_plugin",
		"add_export_plugin", "add_autoload_singleton", "remove_autoload_singleton", "add_dock"],
	"EditorInterface": ["get_edited_scene_root", "open_scene_from_path", "save_scene",
		"get_open_scenes", "get_selection", "get_script_editor", "get_resource_filesystem",
		"get_editor_settings", "play_main_scene", "play_current_scene", "play_custom_scene",
		"stop_playing_scene", "is_playing_scene", "mark_scene_as_unsaved", "get_editor_undo_redo"],
	"EditorUndoRedoManager": ["create_action", "add_do_method", "add_undo_method",
		"add_do_property", "add_undo_property", "add_do_reference", "commit_action",
		"get_object_history_id", "get_history_undo_redo", "is_committing_action"],
	"UndoRedo": ["undo", "redo", "get_current_action_name", "get_version"],
	"EditorSelection": ["get_selected_nodes", "get_top_selected_nodes"],
	"ScriptEditor": ["get_current_editor", "get_current_script", "get_open_scripts",
		"get_open_script_editors", "goto_line"],
	"ScriptEditorBase": ["get_base_editor"],
	"TextEdit": ["begin_complex_operation", "end_complex_operation", "get_caret_line",
		"get_selected_text", "get_selection_from_line", "set_text", "insert_text"],
	"CodeEdit": ["add_code_completion_option", "update_code_completion_options"],
	"EditorFileSystem": ["update_file", "scan", "scan_sources", "reimport_files"],
	"EditorDebuggerSession": ["send_message", "is_active", "toggle_profiler"],
	"EngineDebugger": ["register_message_capture", "send_message", "is_active"],
	"OS": ["add_logger", "remove_logger"],
	"Input": ["parse_input_event"],
}

const SIGNALS := {
	"EditorPlugin": ["scene_changed", "resource_saved", "scene_closed"],
	"EditorUndoRedoManager": ["history_changed", "version_changed"],
	"EditorSelection": ["selection_changed"],
	"ScriptEditor": ["editor_script_changed", "script_close"],
	"EditorFileSystem": ["filesystem_changed", "resources_reimported", "sources_changed"],
	"TextEdit": ["text_changed", "caret_changed"],
	"EditorDebuggerSession": ["started", "stopped", "breaked"],
}

const SETTINGS := [
	"network/language_server/remote_host",
	"network/language_server/remote_port",
	"network/language_server/use_thread",
	"network/debug/remote_port",
]


static func run(plugin: EditorPlugin) -> Dictionary:
	var classes := {}
	for c in CLASSES:
		classes[c] = ClassDB.class_exists(c)
	var methods := {}
	for c in METHODS:
		var m := {}
		for name in METHODS[c]:
			m[name] = ClassDB.class_exists(c) and ClassDB.class_has_method(c, name)
		methods[c] = m
	var signals := {}
	for c in SIGNALS:
		var s := {}
		for name in SIGNALS[c]:
			s[name] = ClassDB.class_exists(c) and ClassDB.class_has_signal(c, name)
		signals[c] = s
	var settings := {}
	var es := EditorInterface.get_editor_settings()
	for key in SETTINGS:
		settings[key] = es.get_setting(key) if es.has_setting(key) else "<missing>"
	var runtime_checks := {
		"undo_redo_instance_has_version_changed": plugin.get_undo_redo().has_signal("version_changed"),
		"headless": DisplayServer.get_name() == "headless",
		"script_editor_available": EditorInterface.get_script_editor() != null,
	}
	var gdext := {"class_exists": ClassDB.class_exists("GfEditorHost")}
	if gdext["class_exists"]:
		var host = ClassDB.instantiate("GfEditorHost")
		gdext["version"] = host.version()
		gdext["edited_scene_path"] = host.edited_scene_path()
		var t0 := Time.get_ticks_usec()
		gdext["hash_tree"] = JSON.parse_string(host.hash_tree("res://"))
		gdext["hash_tree_call_us"] = Time.get_ticks_usec() - t0
		# Same work in GDScript for comparison.
		t0 = Time.get_ticks_usec()
		var n := _hash_tree_gd(ProjectSettings.globalize_path("res://"))
		gdext["gdscript_hash_tree"] = {"files": n, "elapsed_us": Time.get_ticks_usec() - t0}
	return {
		"generated_at": Time.get_datetime_string_from_system(true),
		"gdextension": gdext,
		"godot_version": Engine.get_version_info(),
		"classes": classes,
		"methods": methods,
		"signals": signals,
		"editor_settings": settings,
		"runtime_checks": runtime_checks,
		"notes": "ClassDB presence only; behaviour must be verified separately (see docs/m0).",
	}


static func _hash_tree_gd(dir: String) -> int:
	var count := 0
	var da := DirAccess.open(dir)
	if da == null:
		return 0
	da.include_hidden = true
	for f in da.get_files():
		FileAccess.get_sha256(dir.path_join(f))
		count += 1
	for d in da.get_directories():
		if d == ".godot" or d == ".git":
			continue
		count += _hash_tree_gd(dir.path_join(d))
	return count
